import random
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import cast

from pydantic import TypeAdapter
from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from .analyzers import AnalysisContext
from .database import (
    AttemptRow,
    Database,
    DecisionRow,
    JobRow,
    ReportRow,
    SubmissionRow,
)
from .diagnostics import SAFE_CODES, correlation_id, job_event
from .hashing import stable_hash, submission_hash
from .jobs import (
    TERMINAL_STATUSES,
    AnalysisJob,
    JobIssue,
    JobServiceError,
    JobStatus,
    now,
    transition,
    validate_timeout,
)
from .models import AnalysisReport, DecisionOutcome, Submission, TeacherDecision
from .reliability import RetryPolicy, error_kind
from .service import Acceptance


class SubmissionConflict(JobServiceError):
    def __init__(self, existing: Submission) -> None:
        super().__init__("conflict", "submission_id already used with different content")
        self.existing = existing


@dataclass(frozen=True, slots=True)
class SavedJob:
    job: AnalysisJob
    context: AnalysisContext
    scope: str
    idempotency_key: str
    cancel_requested: bool
    correlation_id: str
    retry_policy: RetryPolicy
    recovery_safe: bool
    next_run_at: datetime | None


@dataclass(frozen=True, slots=True)
class ExecutionAttempt:
    job_id: str
    attempt_no: int
    status: str
    started_at: str
    finished_at: str | None
    duration_ms: float
    error_code: str | None
    retryable: bool


def execution_attempt(row: AttemptRow) -> ExecutionAttempt:
    return ExecutionAttempt(row.job_id, row.attempt_no, row.status, row.started_at.isoformat(),
                            row.finished_at.isoformat() if row.finished_at else None,
                            row.duration_ms, row.error_code, row.retryable)


def teacher_decision(row: DecisionRow) -> TeacherDecision:
    return TeacherDecision(row.decision_id, row.report_id, row.teacher_id, cast(DecisionOutcome, row.outcome),
                           row.rationale, row.created_at.isoformat(), row.feedback)


def end_attempt(row: AttemptRow, status: str, error_code: str | None) -> None:
    row.status = status
    row.finished_at = datetime.fromisoformat(now())
    row.duration_ms = max(0, (row.finished_at - row.started_at).total_seconds() * 1000)
    row.error_code = error_code if error_code in SAFE_CODES else "analysis_error" if error_code else None
    row.retryable = error_kind(error_code) == "transient"


def reschedule(row: JobRow, delay: float) -> None:
    # Внутренний retry — отдельный переход; терминальные jobs сюда не попадают.
    apply_job(row, replace(saved_job(row).job, status="pending", started_at=None, finished_at=None, error=None))
    row.next_run_at = datetime.fromisoformat(now()) + timedelta(seconds=delay)


def saved_job(row: JobRow) -> SavedJob:
    job = AnalysisJob(
        row.job_id, row.submission_id, row.submission_hash, row.analyzer_id,
        row.analyzer_version, row.config_hash, cast(JobStatus, row.status), row.attempt_no,
        row.created_at.isoformat(), row.timeout_seconds,
        row.started_at.isoformat() if row.started_at else None,
        row.finished_at.isoformat() if row.finished_at else None,
        row.report_id,
        TypeAdapter(JobIssue).validate_python(row.error_payload) if row.error_payload else None,
    )
    return SavedJob(job, TypeAdapter(AnalysisContext).validate_python(row.context_payload),
                    row.idempotency_scope, row.idempotency_key, row.cancel_requested,
                    row.correlation_id, TypeAdapter(RetryPolicy).validate_python(row.retry_policy),
                    row.recovery_safe, row.next_run_at)


def apply_job(row: JobRow, job: AnalysisJob) -> None:
    row.status = job.status
    row.started_at = datetime.fromisoformat(job.started_at) if job.started_at else None
    row.finished_at = datetime.fromisoformat(job.finished_at) if job.finished_at else None
    row.report_id = job.report_id
    row.error_payload = asdict(job.error) if job.error else None


class PostgresStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def replay(self, scope: str, key: str, digest: str, analyzer_id: str, config_hash: str) -> SavedJob | None:
        async with self.database.sessions() as session:
            row = await session.scalar(select(JobRow).where(JobRow.idempotency_scope == scope, JobRow.idempotency_key == key))
            if row is None:
                return None
            if (row.submission_hash, row.analyzer_id, row.config_hash) != (digest, analyzer_id, config_hash):
                raise JobServiceError("conflict", "idempotency_key already used with another payload")
            return saved_job(row)

    async def accept(self, submission: Submission) -> Acceptance:
        digest = submission_hash(submission)
        async with self.database.sessions.begin() as session:
            inserted = await session.scalar(
                insert(SubmissionRow).values(
                    submission_id=submission.submission_id, student_id=submission.student_id,
                    assignment_id=submission.assignment_id, content_hash=digest, payload=asdict(submission),
                ).on_conflict_do_nothing(index_elements=["submission_id"]).returning(SubmissionRow.submission_id)
            )
            if inserted is not None:
                return Acceptance("accepted", submission.submission_id, digest)
            previous = await session.get(SubmissionRow, submission.submission_id)
            assert previous is not None
            if previous.content_hash != digest:
                raise SubmissionConflict(TypeAdapter(Submission).validate_python(previous.payload))
            return Acceptance("duplicate", submission.submission_id, digest)

    async def submission(self, submission_id: str) -> Submission:
        async with self.database.sessions() as session:
            row = await session.get(SubmissionRow, submission_id)
            if row is None:
                raise JobServiceError("not_found", "Object not found")
            return TypeAdapter(Submission).validate_python(row.payload)

    async def enqueue(
        self, submission: Submission, context: AnalysisContext, analyzer_id: str,
        analyzer_version: str, scope: str, key: str, timeout_seconds: float,
        *, recovery_safe: bool = False, correlation: str | None = None,
    ) -> SavedJob:
        validate_timeout(timeout_seconds)
        if not key.strip() or len(key) > 200 or not scope.strip() or len(scope) > 300:
            raise JobServiceError("invalid_request", "Invalid idempotency key or scope")
        digest = submission_hash(submission)
        config_hash = stable_hash(context.config_payload())
        async with self.database.sessions.begin() as session:
            # Межпроцессный lock: capacity и attempt_no проверяются в той же транзакции.
            await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": self.database.lock_key("admission")})
            existing = await session.scalar(select(JobRow).where(JobRow.idempotency_scope == scope, JobRow.idempotency_key == key))
            if existing is not None:
                if (existing.submission_hash, existing.analyzer_id, existing.config_hash) != (digest, analyzer_id, config_hash):
                    raise JobServiceError("conflict", "idempotency_key already used with another payload")
                return saved_job(existing)
            count = await session.scalar(select(func.count()).select_from(JobRow).where(JobRow.status.in_(("pending", "running"))))
            config = self.database.settings.executor
            if (count or 0) >= config.concurrency_limit + config.queue_limit:
                raise JobServiceError("queue_full", "analysis queue is full")
            previous_attempt = await session.scalar(select(func.max(JobRow.attempt_no)).where(
                JobRow.submission_hash == digest, JobRow.analyzer_id == analyzer_id, JobRow.config_hash == config_hash,
            ))
            row = JobRow(
                job_id=str(uuid.uuid4()), submission_id=submission.submission_id, submission_hash=digest,
                analyzer_id=analyzer_id, analyzer_version=analyzer_version, config_hash=config_hash,
                context_payload=asdict(context), idempotency_scope=scope, idempotency_key=key,
                status="pending", attempt_no=(previous_attempt or 0) + 1, timeout_seconds=timeout_seconds,
                created_at=datetime.fromisoformat(now()), cancel_requested=False,
                correlation_id=correlation_id(correlation), retry_policy=asdict(self.database.settings.retry),
                recovery_safe=recovery_safe,
            )
            session.add(row)
            await session.flush()
            return saved_job(row)

    async def get_job(self, job_id: str) -> SavedJob:
        async with self.database.sessions() as session:
            row = await session.get(JobRow, job_id)
            if row is None:
                raise JobServiceError("not_found", "Object not found")
            return saved_job(row)

    async def claim(self, exclude: tuple[str, ...] = ()) -> SavedJob | None:
        async with self.database.sessions.begin() as session:
            row = await session.scalar(select(JobRow).where(JobRow.status == "pending")
                                       .where(JobRow.job_id.not_in(exclude))
                                       .where(or_(JobRow.next_run_at.is_(None), JobRow.next_run_at <= datetime.fromisoformat(now())))
                                       .order_by(JobRow.created_at, JobRow.job_id).with_for_update(skip_locked=True).limit(1))
            if row is None:
                return None
            apply_job(row, transition(saved_job(row).job, "running"))
            await session.flush()
            return saved_job(row)

    async def begin_attempt(self, job_id: str) -> ExecutionAttempt:
        async with self.database.sessions.begin() as session:
            row = await session.get(JobRow, job_id, with_for_update=True)
            if row is None or row.status != "running":
                raise JobServiceError("invalid_transition", "job is not running")
            previous = await session.scalar(select(AttemptRow).where(AttemptRow.job_id == job_id).order_by(AttemptRow.attempt_no.desc()).limit(1))
            if previous is not None and previous.status == "running":
                return execution_attempt(previous)
            number = previous.attempt_no + 1 if previous else 1
            if number > saved_job(row).retry_policy.max_attempts:
                raise JobServiceError("retry_exhausted", "execution budget exhausted")
            attempt = AttemptRow(job_id=job_id, attempt_no=number, status="running",
                                 started_at=datetime.fromisoformat(now()), duration_ms=0, retryable=False)
            session.add(attempt)
            await session.flush()
            return execution_attempt(attempt)

    async def attempts(self, job_id: str) -> tuple[ExecutionAttempt, ...]:
        async with self.database.sessions() as session:
            rows = await session.scalars(select(AttemptRow).where(AttemptRow.job_id == job_id).order_by(AttemptRow.attempt_no))
            return tuple(execution_attempt(row) for row in rows)

    async def request_cancel(self, job_id: str) -> SavedJob:
        async with self.database.sessions.begin() as session:
            row = await session.get(JobRow, job_id, with_for_update=True)
            if row is None:
                raise JobServiceError("not_found", "Object not found")
            if row.status not in TERMINAL_STATUSES:
                row.cancel_requested = True
                if row.status == "pending":
                    apply_job(row, transition(saved_job(row).job, "cancelled", error=JobIssue("cancelled", "cancelled before start")))
                    row.next_run_at = None
            await session.flush()
            return saved_job(row)

    async def finish(
        self, job_id: str, status: JobStatus, *, report: AnalysisReport | None = None,
        error: JobIssue | None = None,
        execution_no: int | None = None, retry_delay: float | None = None,
    ) -> SavedJob:
        if status not in TERMINAL_STATUSES:
            raise JobServiceError("invalid_transition", "finish requires terminal status")
        async with self.database.sessions.begin() as session:
            row = await session.get(JobRow, job_id, with_for_update=True)
            if row is None:
                raise JobServiceError("not_found", "Object not found")
            current = saved_job(row)
            if current.job.status in TERMINAL_STATUSES:
                return current
            attempt = None
            if execution_no is None:
                attempt = await session.scalar(select(AttemptRow).where(AttemptRow.job_id == job_id, AttemptRow.status == "running").with_for_update())
            if execution_no is not None:
                attempt = await session.get(AttemptRow, (job_id, execution_no), with_for_update=True)
                if attempt is None:
                    raise JobServiceError("invalid_transition", "execution attempt not found")
                if attempt.status != "running":
                    return current  # повтор доставки уже сохранённого исхода
            if row.cancel_requested:
                status, report, error = "cancelled", None, JobIssue("cancelled", "analysis cancelled")
                retry_delay = None
            if attempt is not None:
                end_attempt(attempt, status, error.code if error else None)
            if retry_delay is not None:
                if (attempt is None or status != "failed" or report is not None or error is None or error_kind(error.code) != "transient"
                        or attempt.attempt_no >= current.retry_policy.max_attempts or not 0 <= retry_delay <= 3600):
                    raise JobServiceError("invalid_transition", "unsafe retry")
                reschedule(row, retry_delay)
                await session.flush()
                return saved_job(row)
            if (status == "succeeded") != (report is not None):
                raise JobServiceError("invalid_report", "success and report must be saved together")
            if report is not None:
                if (report.submission_id, report.submission_hash, report.analyzer_id, report.analyzer_version, report.config_hash) != (
                    row.submission_id, row.submission_hash, row.analyzer_id, row.analyzer_version, row.config_hash,
                ):
                    raise JobServiceError("invalid_report", "report belongs to another job payload")
                session.add(ReportRow(report_id=report.report_id, job_id=row.job_id, payload=asdict(report)))
                await session.flush()
            updated = transition(current.job, status, report_id=report.report_id if report else None, error=error)
            apply_job(row, updated)
            row.next_run_at = None
            await session.flush()
            return saved_job(row)

    async def reports(self, submission_id: str) -> tuple[AnalysisReport, ...]:
        async with self.database.sessions() as session:
            rows = await session.scalars(select(ReportRow).join(JobRow, ReportRow.job_id == JobRow.job_id)
                                         .where(JobRow.submission_id == submission_id).order_by(JobRow.created_at, JobRow.job_id))
            return tuple(TypeAdapter(AnalysisReport).validate_python(row.payload) for row in rows)

    async def report(self, report_id: str) -> AnalysisReport:
        async with self.database.sessions() as session:
            row = await session.get(ReportRow, report_id)
            if row is None:
                raise JobServiceError("not_found", "Object not found")
            return TypeAdapter(AnalysisReport).validate_python(row.payload)

    async def record_decision(self, report_id: str, teacher_id: str, outcome: DecisionOutcome,
                              rationale: str, feedback: str, decision_id: str | None = None) -> tuple[TeacherDecision, bool]:
        key = str(uuid.UUID(decision_id)) if decision_id else str(uuid.uuid4())
        async with self.database.sessions.begin() as session:
            report = await session.get(ReportRow, report_id, with_for_update=True)
            if report is None:
                raise JobServiceError("not_found", "Object not found")
            decision = TeacherDecision(key, report_id, teacher_id, outcome, rationale, now(), feedback)
            values = asdict(decision)
            values["created_at"] = datetime.fromisoformat(decision.created_at)
            inserted = await session.scalar(insert(DecisionRow).values(**values).on_conflict_do_nothing(index_elements=["decision_id"]).returning(DecisionRow.decision_id))
            if inserted is not None:
                return decision, True
            previous = await session.get(DecisionRow, key)
            assert previous is not None
            if previous.report_id != report_id:
                raise JobServiceError("not_found", "Object not found")
            if (previous.teacher_id, previous.outcome, previous.rationale, previous.feedback) != (teacher_id, outcome, rationale, feedback):
                raise JobServiceError("conflict", "decision_id already used with another payload")
            return teacher_decision(previous), False

    async def decisions(self, report_id: str) -> tuple[TeacherDecision, ...]:
        async with self.database.sessions() as session:
            rows = await session.scalars(select(DecisionRow).where(DecisionRow.report_id == report_id).order_by(DecisionRow.created_at, DecisionRow.decision_id))
            return tuple(teacher_decision(row) for row in rows)

    async def recover(self, random_value: Callable[[], float] = random.random) -> int:
        recovered: list[tuple[SavedJob, ExecutionAttempt]] = []
        async with self.database.sessions.begin() as session:
            rows = list(await session.scalars(select(JobRow).where(JobRow.status == "running").with_for_update()))
            for row in rows:
                record = saved_job(row)
                attempt = await session.scalar(select(AttemptRow).where(AttemptRow.job_id == row.job_id).order_by(AttemptRow.attempt_no.desc()).limit(1))
                if attempt is None:
                    attempt = AttemptRow(job_id=row.job_id, attempt_no=1, status="running",
                                         started_at=row.started_at, duration_ms=0, retryable=False)
                    session.add(attempt)
                if attempt.status == "running":
                    end_attempt(attempt, "interrupted", "interrupted")
                if row.cancel_requested:
                    apply_job(row, transition(record.job, "cancelled", error=JobIssue("cancelled", "analysis cancelled")))
                elif record.recovery_safe and attempt.attempt_no < record.retry_policy.max_attempts:
                    reschedule(row, record.retry_policy.delay(attempt.attempt_no, random_value))
                else:
                    apply_job(row, transition(record.job, "failed", error=JobIssue("interrupted", "server interrupted before result commit")))
                recovered.append((saved_job(row), execution_attempt(attempt)))
        for record, ended in recovered:
            job_event("startup_recovered", correlation=record.correlation_id, job_id=record.job.job_id,
                      attempt_no=ended.attempt_no, status=record.job.status, duration_ms=ended.duration_ms,
                      error_code=ended.error_code, analyzer_version=record.job.analyzer_version)
        return len(recovered)

    async def summary(self, assignment_ids: tuple[str, ...]) -> dict[str, object]:
        async with self.database.sessions() as session:
            jobs = select(JobRow.job_id).join(SubmissionRow).where(SubmissionRow.assignment_id.in_(assignment_ids))
            states = await session.execute(select(JobRow.status, func.count()).where(JobRow.job_id.in_(jobs)).group_by(JobRow.status))
            counts = {status: 0 for status in ("pending", "running", "succeeded", "failed", "cancelled", "timed_out")}
            counts.update({str(status): int(count) for status, count in states})
            attempts = await session.execute(select(func.count(), func.coalesce(func.sum(AttemptRow.duration_ms), 0),
                                                    func.count(func.distinct(AttemptRow.job_id)))
                                             .where(AttemptRow.job_id.in_(jobs)))
            count, duration, started_jobs = attempts.one()
            return {"jobs_by_status": counts, "execution_attempts": count,
                    "duration_ms": float(duration), "retries": count - started_jobs}
