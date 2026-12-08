import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import cast

from pydantic import TypeAdapter
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from .analyzers import AnalysisContext
from .database import Database, JobRow, ReportRow, SubmissionRow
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
from .models import AnalysisReport, Submission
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
                    row.idempotency_scope, row.idempotency_key, row.cancel_requested)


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

    async def claim(self) -> SavedJob | None:
        async with self.database.sessions.begin() as session:
            row = await session.scalar(select(JobRow).where(JobRow.status == "pending")
                                       .order_by(JobRow.created_at, JobRow.job_id).with_for_update(skip_locked=True).limit(1))
            if row is None:
                return None
            apply_job(row, transition(saved_job(row).job, "running"))
            await session.flush()
            return saved_job(row)

    async def request_cancel(self, job_id: str) -> SavedJob:
        async with self.database.sessions.begin() as session:
            row = await session.get(JobRow, job_id, with_for_update=True)
            if row is None:
                raise JobServiceError("not_found", "Object not found")
            if row.status not in TERMINAL_STATUSES:
                row.cancel_requested = True
                if row.status == "pending":
                    apply_job(row, transition(saved_job(row).job, "cancelled", error=JobIssue("cancelled", "cancelled before start")))
            await session.flush()
            return saved_job(row)

    async def finish(
        self, job_id: str, status: JobStatus, *, report: AnalysisReport | None = None,
        error: JobIssue | None = None,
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
            if row.cancel_requested:
                status, report, error = "cancelled", None, JobIssue("cancelled", "analysis cancelled")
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
            await session.flush()
            return saved_job(row)

    async def reports(self, submission_id: str) -> tuple[AnalysisReport, ...]:
        async with self.database.sessions() as session:
            rows = await session.scalars(select(ReportRow).join(JobRow, ReportRow.job_id == JobRow.job_id)
                                         .where(JobRow.submission_id == submission_id).order_by(JobRow.created_at, JobRow.job_id))
            return tuple(TypeAdapter(AnalysisReport).validate_python(row.payload) for row in rows)

    async def recover(self) -> int:
        async with self.database.sessions.begin() as session:
            rows = list(await session.scalars(select(JobRow).where(JobRow.status == "running").with_for_update()))
            for row in rows:
                apply_job(row, transition(saved_job(row).job, "failed", error=JobIssue("interrupted", "server interrupted before result commit")))
            return len(rows)
