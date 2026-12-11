import asyncio
import logging
import random
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import cast

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as DatabaseTimeout
from sqlalchemy.ext.asyncio import AsyncConnection

from .analyzers import AnalysisContext
from .auth import Principal
from .database import Database
from .diagnostics import configure_events, job_event
from .hashing import stable_hash, submission_hash
from .job_adapters import AsyncAnalyzerRegistry, finish_cleanup
from .job_executor import JobExecutor
from .jobs import (
    TERMINAL_STATUSES,
    ExecutorConfig,
    JobIssue,
    JobServiceError,
    JobStatus,
)
from .models import (
    AnalysisReport,
    Assignment,
    DecisionOutcome,
    StudentFeedback,
    Submission,
    TeacherDecision,
)
from .postgres_store import (
    ExecutionAttempt,
    PostgresStore,
    SavedJob,
    SubmissionConflict,
)
from .reliability import error_kind
from .service import Acceptance

logger = logging.getLogger(__name__)


class BackendService:
    def __init__(self, database: Database, assignments: Mapping[str, Assignment], registry: AsyncAnalyzerRegistry,
                 *, random_value: Callable[[], float] = random.random,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        configure_events()
        self.database = database
        self.store = PostgresStore(database)
        self.assignments = dict(assignments)
        self.registry = registry
        self._workers: list[asyncio.Task[None]] = []
        self._executions: dict[str, asyncio.Task[None]] = {}
        self._worker_jobs: dict[asyncio.Task[None], str] = {}
        self._wake = asyncio.Event()
        self._owner: AsyncConnection | None = None
        self._started = False
        self._closing = False
        self._shutdown: asyncio.Task[None] | None = None
        self._fatal = False
        self.recovered_interrupted = 0
        self._random = random_value
        self._sleep = sleep
        self._health_lock = asyncio.Lock()
        self._dispatch_lock = asyncio.Lock()

    async def start(self) -> None:
        if self._started:
            return
        self._owner = await self.database.acquire_owner()
        try:
            self.recovered_interrupted = await self.store.recover(self._random)
            self._started = True
            self._workers = [asyncio.create_task(self._worker(), name=f"db-analysis:{i}")
                             for i in range(self.database.settings.executor.concurrency_limit)]
            self._wake.set()
        except BaseException:
            await self.database.release_owner(self._owner)
            self._owner = None
            raise

    @property
    def ready(self) -> bool:
        return self._started and not self._closing and not self._fatal

    def _ensure_ready(self) -> None:
        if not self.ready:
            raise JobServiceError("unavailable", "Analysis service unavailable")

    def fail_closed(self) -> None:
        self._fatal = True
        for task in self._workers:
            job_id = self._worker_jobs.get(task)
            current_execution = self._executions.get(job_id) if job_id else None
            if task is not asyncio.current_task() and current_execution is not asyncio.current_task():
                task.cancel()

    async def readiness(self) -> bool:
        if not self.ready or self._owner is None:
            return False
        try:
            async with asyncio.timeout(1), self._health_lock:
                # Проверяем то же соединение, которое держит singleton lock.
                if self._owner.invalidated:
                    self.fail_closed()
                    return False
                key = self.database.lock_key("owner")
                held = await self._owner.scalar(text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory' "
                    "AND pid=pg_backend_pid() AND classid=CAST(:high AS oid) AND objid=CAST(:low AS oid) AND objsubid=1)"
                ), {"high": (key >> 32) & 0xFFFFFFFF, "low": key & 0xFFFFFFFF})
                await self._owner.commit()
                if not held:
                    self.fail_closed()
                return bool(held) and self.ready
        except (SQLAlchemyError, OSError, TimeoutError):
            self.fail_closed()
            return False

    async def owned_submission(self, submission_id: str, principal: Principal) -> Submission:
        submission = await self.store.submission(submission_id)
        if not principal.can_access(submission):
            raise JobServiceError("not_found", "Object not found")
        return submission

    async def accept(self, submission: Submission, principal: Principal) -> Acceptance:
        self._ensure_ready()
        if not principal.can_access(submission):
            raise JobServiceError("forbidden", "Submission identity not allowed")
        if submission.assignment_id not in self.assignments:
            raise JobServiceError("invalid_request", "Unknown assignment")
        try:
            return await self.store.accept(submission)
        except SubmissionConflict as exc:
            if not principal.can_access(exc.existing):
                raise JobServiceError("not_found", "Object not found") from None
            raise

    async def enqueue(
        self, submission_id: str, principal: Principal, analyzer_id: str, key: str,
        config_version: str = "1", timeout_seconds: float | None = None,
        *, correlation: str | None = None,
    ) -> SavedJob:
        self._ensure_ready()
        submission = await self.owned_submission(submission_id, principal)
        assignment = self.assignments.get(submission.assignment_id)
        if assignment is None:
            raise JobServiceError("invalid_request", "Assignment configuration unavailable")
        context = AnalysisContext(assignment, config_version)
        existing = await self.store.replay(principal.scope, key, submission_hash(submission), analyzer_id, stable_hash(context.config_payload()))
        if existing is not None:
            return existing
        analyzer = self.registry.create(analyzer_id)
        timeout = self.database.settings.executor.timeout_seconds if timeout_seconds is None else timeout_seconds
        record = await self.store.enqueue(submission, context, analyzer_id, analyzer.analyzer_version, principal.scope, key, timeout,
                                          recovery_safe=getattr(analyzer, "recovery_safe", False) is True, correlation=correlation)
        self._wake.set()
        return record

    async def get(self, job_id: str, principal: Principal) -> SavedJob:
        record = await self.store.get_job(job_id)
        await self.owned_submission(record.job.submission_id, principal)
        return record

    async def reports(self, submission_id: str, principal: Principal) -> tuple[AnalysisReport, ...]:
        await self.owned_submission(submission_id, principal)
        return await self.store.reports(submission_id)

    async def report(self, report_id: str, principal: Principal) -> AnalysisReport:
        report = await self.store.report(report_id)
        await self.owned_submission(report.submission_id, principal)
        return report

    async def decide(self, report_id: str, principal: Principal, outcome: DecisionOutcome,
                     rationale: str, feedback: str = "", decision_id: str | None = None) -> tuple[TeacherDecision, bool]:
        self._ensure_ready()
        await self.report(report_id, principal)
        if principal.role != "teacher":
            raise JobServiceError("forbidden", "Teacher access required")
        return await self.store.record_decision(report_id, principal.principal_id, outcome, rationale, feedback, decision_id)

    async def decisions(self, report_id: str, principal: Principal) -> tuple[TeacherDecision, ...]:
        await self.report(report_id, principal)
        if principal.role != "teacher":
            raise JobServiceError("forbidden", "Teacher access required")
        return await self.store.decisions(report_id)

    async def feedback(self, report_id: str, principal: Principal) -> tuple[StudentFeedback, ...]:
        await self.report(report_id, principal)
        decisions = await self.store.decisions(report_id)
        return tuple(StudentFeedback(item.decision_id, item.report_id, item.outcome, item.feedback, item.created_at) for item in decisions)

    async def cancel(self, job_id: str, principal: Principal) -> SavedJob:
        await self.get(job_id, principal)
        record = await self.store.request_cancel(job_id)
        task = self._executions.get(job_id)
        if record.job.status not in TERMINAL_STATUSES and task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._wake.set()
        record = await self.store.get_job(job_id)
        attempts = await self.store.attempts(job_id)
        self._event("cancel_confirmed" if record.job.status in TERMINAL_STATUSES else "cancel_requested", record, attempts[-1] if attempts else None)
        return record

    async def attempts(self, job_id: str, principal: Principal) -> tuple[ExecutionAttempt, ...]:
        await self.get(job_id, principal)
        return await self.store.attempts(job_id)

    async def summary(self, principal: Principal) -> dict[str, object]:
        if principal.role != "teacher":
            raise JobServiceError("forbidden", "Teacher access required")
        return await self.store.summary(principal.assignment_ids)

    def _event(self, event: str, record: SavedJob, attempt: ExecutionAttempt | None = None) -> None:
        job_event(event, correlation=record.correlation_id, job_id=record.job.job_id,
                  attempt_no=attempt.attempt_no if attempt else 0, status=record.job.status,
                  duration_ms=attempt.duration_ms if attempt else 0,
                  error_code=attempt.error_code if attempt else record.job.error.code if record.job.error else None,
                  analyzer_version=record.job.analyzer_version)

    async def _outcome_event(self, record: SavedJob, execution_no: int | None, event: str = "attempt_finished") -> None:
        history = await self.store.attempts(record.job.job_id)
        ended = next((item for item in history if item.attempt_no == execution_no), None)
        self._event(event, record, ended)

    async def _persist(self, record: SavedJob, status: str, *, execution_no: int | None,
                       report: AnalysisReport | None = None, error: JobIssue | None = None,
                       retry_delay: float | None = None) -> SavedJob:
        policy = record.retry_policy
        for delivery in range(1, policy.max_attempts + 1):
            try:
                return await self.store.finish(record.job.job_id, cast(JobStatus, status), report=report,
                                               error=error, execution_no=execution_no, retry_delay=retry_delay)
            except (SQLAlchemyError, OSError, TimeoutError) as exc:
                state = getattr(getattr(exc, "orig", None), "sqlstate", "") or ""
                transient = (isinstance(exc, (OperationalError, InterfaceError, DatabaseTimeout, OSError, TimeoutError))
                             or isinstance(exc, DBAPIError) and (exc.connection_invalidated or state.startswith("08") or state in {"40001", "40P01", "57P01", "57P02", "57P03"}))
                if not transient or delivery >= policy.max_attempts:
                    raise
                # Тот же job/attempt/report: повторяем доставку, а не вычисление.
                job_event("result_delivery_retry", correlation=record.correlation_id, job_id=record.job.job_id,
                          attempt_no=execution_no or 0, status=record.job.status, duration_ms=0,
                          error_code="persistence_error", analyzer_version=record.job.analyzer_version)
                await self._sleep(policy.delay(delivery, self._random))
        raise AssertionError("unreachable")

    async def _execute(self, record: SavedJob) -> None:
        job_id = record.job.job_id
        executor = JobExecutor(ExecutorConfig(1, 0, record.job.timeout_seconds))
        local_id: str | None = None
        attempt: ExecutionAttempt | None = None
        try:
            record = await self.store.get_job(job_id)
            if record.cancel_requested:
                finished = await self.store.finish(job_id, "cancelled", error=JobIssue("cancelled", "analysis cancelled"))
                self._event("attempt_finished", finished)
                return
            attempt = await self.store.begin_attempt(job_id)
            self._event("attempt_started", record, attempt)
            submission = await self.store.submission(record.job.submission_id)
            if submission_hash(submission) != record.job.submission_hash or stable_hash(record.context.config_payload()) != record.job.config_hash:
                raise JobServiceError("invalid_report", "saved input hash mismatch")
            analyzer = self.registry.create(record.job.analyzer_id)
            if analyzer.analyzer_version != record.job.analyzer_version:
                raise JobServiceError("config_incompatible", "saved analyzer version is unavailable")
            local = executor.submit(submission, record.context, analyzer, record.job.timeout_seconds)
            local_id = local.job_id
            result = await executor.wait(local_id)
            report = executor.report(local_id) if result.status == "succeeded" else None
            if report is not None:
                report = replace(report, report_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"school-lab:report:{job_id}")))
            delay = None
            if result.status == "failed" and result.error and error_kind(result.error.code) == "transient" and attempt.attempt_no < record.retry_policy.max_attempts:
                delay = record.retry_policy.delay(attempt.attempt_no, self._random)
            finished = await self._persist(record, result.status, execution_no=attempt.attempt_no,
                                           report=report, error=result.error, retry_delay=delay)
            await self._outcome_event(finished, attempt.attempt_no, "retry_scheduled" if finished.job.status == "pending" else "attempt_finished")
            self._wake.set()
        except asyncio.CancelledError:
            async def cleanup() -> None:
                if local_id is not None:
                    await executor.cancel(local_id)
                if not self._fatal:
                    finished = await self._persist(record, "cancelled", execution_no=attempt.attempt_no if attempt else None,
                                                   error=JobIssue("cancelled", "analysis cancelled"))
                    await self._outcome_event(finished, attempt.attempt_no if attempt else None)
            await finish_cleanup(asyncio.create_task(cleanup()))
            raise
        except JobServiceError as exc:
            finished = await self._persist(record, "failed", execution_no=attempt.attempt_no if attempt else None,
                                           error=JobIssue(exc.code, "Analysis failed"))
            await self._outcome_event(finished, attempt.attempt_no if attempt else None)
        except (SQLAlchemyError, OSError, TimeoutError):
            # Не заявлять failed при неизвестном результате commit. Startup сверится с БД.
            job_event("database_unavailable", correlation=record.correlation_id, job_id=job_id,
                      attempt_no=attempt.attempt_no if attempt else 0, status=record.job.status, duration_ms=0,
                      error_code="database_unavailable", analyzer_version=record.job.analyzer_version)
            self.fail_closed()
        except Exception:  # noqa: BLE001 -- граница исполнения, без потенциально секретного traceback
            finished = await self._persist(record, "failed", execution_no=attempt.attempt_no if attempt else None,
                                           error=JobIssue("persistence_error", "Result transaction failed"))
            await self._outcome_event(finished, attempt.attempt_no if attempt else None)
        finally:
            await finish_cleanup(asyncio.create_task(executor.close()))

    async def _worker(self) -> None:
        worker = asyncio.current_task()
        assert worker is not None
        try:
            while not self._closing and not self._fatal:
                async with self._dispatch_lock:
                    self._wake.clear()
                    claiming = asyncio.create_task(self.store.claim(tuple(self._executions)))
                    try:
                        record = await asyncio.shield(claiming)
                    except asyncio.CancelledError:
                        await finish_cleanup(asyncio.create_task(self._cancel_claim(claiming)))
                        raise
                    if record is not None:
                        job_id = record.job.job_id
                        task = asyncio.create_task(self._execute(record), name=f"saved-analysis:{job_id}")
                        self._executions[job_id] = task
                        self._worker_jobs[worker] = job_id
                if record is None:
                    # Периодический опрос также видит постановки из другого соединения.
                    try:
                        await asyncio.wait_for(self._wake.wait(), self.database.settings.poll_interval)
                    except TimeoutError:
                        pass
                    continue
                try:
                    await task
                except asyncio.CancelledError:
                    # В том числе отмена до первого шага _execute.
                    await finish_cleanup(asyncio.create_task(self._finish_cancel(job_id)))
                    if self._closing:
                        raise
                finally:
                    self._executions.pop(job_id, None)
                    self._worker_jobs.pop(worker, None)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- dispatcher остаётся недоступным до рестарта
            self.fail_closed()
            # Ни str(exc), ни traceback: исключение может содержать URL/параметры.
            logging.getLogger("school_lab.events").warning('{"event":"dispatcher_stopped","error_code":"database_unavailable"}')

    async def _finish_cancel(self, job_id: str) -> None:
        if not self._fatal:
            await self.store.finish(job_id, "cancelled", error=JobIssue("cancelled", "analysis cancelled"))

    async def _cancel_claim(self, claiming: asyncio.Task[SavedJob | None]) -> None:
        record = await claiming
        if record is not None:
            await self._finish_cancel(record.job.job_id)

    async def _close(self) -> None:
        try:
            for worker in self._workers:
                worker.cancel()
            await asyncio.gather(*self._workers, return_exceptions=True)
        finally:
            if self._owner is not None:
                try:
                    await self.database.release_owner(self._owner)
                except (SQLAlchemyError, OSError, TimeoutError):
                    pass
                self._owner = None
            await self.database.engine.dispose()

    async def close(self) -> None:
        if self._shutdown is None:
            self._closing = True
            self._shutdown = asyncio.create_task(self._close())
        await finish_cleanup(self._shutdown)
