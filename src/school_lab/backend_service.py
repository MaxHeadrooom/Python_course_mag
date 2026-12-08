import asyncio
import logging
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncConnection

from .analyzers import AnalysisContext
from .auth import Principal
from .database import Database
from .hashing import stable_hash, submission_hash
from .job_adapters import AsyncAnalyzerRegistry, finish_cleanup
from .job_executor import JobExecutor
from .jobs import TERMINAL_STATUSES, ExecutorConfig, JobIssue, JobServiceError
from .models import AnalysisReport, Assignment, Submission
from .postgres_store import PostgresStore, SavedJob, SubmissionConflict
from .service import Acceptance

logger = logging.getLogger(__name__)


class BackendService:
    def __init__(self, database: Database, assignments: Mapping[str, Assignment], registry: AsyncAnalyzerRegistry) -> None:
        self.database = database
        self.store = PostgresStore(database)
        self.assignments = dict(assignments)
        self.registry = registry
        self._workers: list[asyncio.Task[None]] = []
        self._executions: dict[str, asyncio.Task[None]] = {}
        self._wake = asyncio.Event()
        self._owner: AsyncConnection | None = None
        self._started = False
        self._closing = False
        self._shutdown: asyncio.Task[None] | None = None
        self._fatal = False
        self.recovered_interrupted = 0

    async def start(self) -> None:
        if self._started:
            return
        self._owner = await self.database.acquire_owner()
        try:
            self.recovered_interrupted = await self.store.recover()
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
        record = await self.store.enqueue(submission, context, analyzer_id, analyzer.analyzer_version, principal.scope, key, timeout)
        self._wake.set()
        return record

    async def get(self, job_id: str, principal: Principal) -> SavedJob:
        record = await self.store.get_job(job_id)
        await self.owned_submission(record.job.submission_id, principal)
        return record

    async def reports(self, submission_id: str, principal: Principal) -> tuple[AnalysisReport, ...]:
        await self.owned_submission(submission_id, principal)
        return await self.store.reports(submission_id)

    async def cancel(self, job_id: str, principal: Principal) -> SavedJob:
        await self.get(job_id, principal)
        record = await self.store.request_cancel(job_id)
        task = self._executions.get(job_id)
        if record.job.status not in TERMINAL_STATUSES and task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._wake.set()
        return await self.store.get_job(job_id)

    async def _execute(self, record: SavedJob) -> None:
        job_id = record.job.job_id
        executor = JobExecutor(ExecutorConfig(1, 0, record.job.timeout_seconds))
        local_id: str | None = None
        try:
            record = await self.store.get_job(job_id)
            if record.cancel_requested:
                await self.store.finish(job_id, "cancelled", error=JobIssue("cancelled", "analysis cancelled"))
                return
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
            await self.store.finish(job_id, result.status, report=report, error=result.error)
        except asyncio.CancelledError:
            async def cleanup() -> None:
                if local_id is not None:
                    await executor.cancel(local_id)
                await self.store.finish(job_id, "cancelled", error=JobIssue("cancelled", "analysis cancelled"))
            await finish_cleanup(asyncio.create_task(cleanup()))
            raise
        except JobServiceError as exc:
            await self.store.finish(job_id, "failed", error=JobIssue(exc.code, exc.message))
        except Exception:
            logger.exception("Job execution or result transaction failed")
            await self.store.finish(job_id, "failed", error=JobIssue("persistence_error", "Result transaction failed"))
        finally:
            await finish_cleanup(asyncio.create_task(executor.close()))

    async def _worker(self) -> None:
        try:
            while not self._closing:
                self._wake.clear()
                claiming = asyncio.create_task(self.store.claim())
                try:
                    record = await asyncio.shield(claiming)
                except asyncio.CancelledError:
                    await finish_cleanup(asyncio.create_task(self._cancel_claim(claiming)))
                    raise
                if record is None:
                    # Периодический опрос также видит постановки из другого соединения.
                    try:
                        await asyncio.wait_for(self._wake.wait(), self.database.settings.poll_interval)
                    except TimeoutError:
                        pass
                    continue
                job_id = record.job.job_id
                task = asyncio.create_task(self._execute(record), name=f"saved-analysis:{job_id}")
                self._executions[job_id] = task
                try:
                    await task
                except asyncio.CancelledError:
                    # В том числе отмена до первого шага _execute.
                    await finish_cleanup(asyncio.create_task(self._finish_cancel(job_id)))
                    if self._closing:
                        raise
                finally:
                    self._executions.pop(job_id, None)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._fatal = True
            logger.exception("Database dispatcher stopped; pending jobs remain saved")

    async def _finish_cancel(self, job_id: str) -> None:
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
                await self.database.release_owner(self._owner)
                self._owner = None
            await self.database.engine.dispose()

    async def close(self) -> None:
        if self._shutdown is None:
            self._closing = True
            self._shutdown = asyncio.create_task(self._close())
        await finish_cleanup(self._shutdown)
