import asyncio
import uuid
from collections import deque
from dataclasses import dataclass
from functools import partial

from .analyzers import AnalysisContext
from .hashing import stable_hash, submission_hash
from .job_adapters import AsyncAnalyzer, finish_cleanup, validate_result
from .job_repository import InMemoryJobRepository, JobRepository
from .jobs import (
    TERMINAL_STATUSES,
    AnalysisJob,
    ExecutorConfig,
    JobIssue,
    JobServiceError,
    now,
    validate_timeout,
)
from .models import AnalysisReport, Submission


@dataclass(frozen=True, slots=True)
class JobRequest:
    job_id: str
    submission: Submission
    context: AnalysisContext
    analyzer: AsyncAnalyzer
    timeout_seconds: float


class JobExecutor:
    """Один event loop, FIFO и не более concurrency_limit живых задач, включая cleanup."""

    def __init__(
        self,
        config: ExecutorConfig | None = None,
        repository: JobRepository | None = None,
    ) -> None:
        self.config = config or ExecutorConfig()
        self.repository = (
            repository if repository is not None else InMemoryJobRepository()
        )
        self._pending: deque[JobRequest] = deque()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._done: dict[str, asyncio.Event] = {}
        self._attempts: dict[tuple[str, str, str, str], int] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None
        self.peak_active = 0

    @property
    def active_count(self) -> int:
        return len(self._tasks)

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def _check_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        elif self._loop is not loop:
            raise JobServiceError(
                "wrong_loop", "executor belongs to another event loop"
            )

    def submit(
        self,
        submission: Submission,
        context: AnalysisContext,
        analyzer: AsyncAnalyzer,
        timeout_seconds: float | None = None,
    ) -> AnalysisJob:
        self._check_loop()
        if self._closed:
            raise JobServiceError("executor_closed", "executor is closed")
        timeout = (
            self.config.timeout_seconds if timeout_seconds is None else timeout_seconds
        )
        validate_timeout(timeout)
        if submission.assignment_id != context.assignment.assignment_id:
            raise JobServiceError(
                "invalid_request", "context belongs to another assignment"
            )
        if (
            self.active_count >= self.config.concurrency_limit
            and self.pending_count >= self.config.queue_limit
        ):
            raise JobServiceError("queue_full", "analysis queue is full")

        digest = submission_hash(submission)
        config_hash = stable_hash(context.config_payload())
        key = (digest, analyzer.analyzer_id, analyzer.analyzer_version, config_hash)
        attempt = self._attempts.get(key, 0) + 1
        job = AnalysisJob(
            str(uuid.uuid4()),
            submission.submission_id,
            digest,
            analyzer.analyzer_id,
            analyzer.analyzer_version,
            config_hash,
            "pending",
            attempt,
            now(),
            timeout_seconds=timeout,
        )
        self.repository.add(job)
        self._attempts[key] = attempt
        self._done[job.job_id] = asyncio.Event()
        self._pending.append(
            JobRequest(job.job_id, submission, context, analyzer, timeout)
        )
        self._dispatch()
        return self.repository.get(job.job_id)

    def _dispatch(self) -> None:
        while (
            not self._closed
            and self._pending
            and self.active_count < self.config.concurrency_limit
        ):
            request = self._pending.popleft()
            self.repository.update(request.job_id, "running")
            task = asyncio.create_task(
                self._run(request), name=f"analysis:{request.job_id}"
            )
            self._tasks[request.job_id] = task
            self.peak_active = max(self.peak_active, self.active_count)
            task.add_done_callback(partial(self._completed, request.job_id))

    async def _run(self, request: JobRequest) -> None:
        job = self.repository.get(request.job_id)
        timer = asyncio.timeout(request.timeout_seconds)
        try:
            async with timer:
                report = await request.analyzer.analyze(
                    request.submission, request.context
                )
                validate_result(
                    report,
                    request.submission,
                    request.context,
                    job.analyzer_id,
                    job.analyzer_version,
                )
            self.repository.update(request.job_id, "succeeded", report=report)
        except asyncio.CancelledError:
            self.repository.update(
                request.job_id,
                "cancelled",
                error=JobIssue("cancelled", "analysis cancelled"),
            )
            raise
        except TimeoutError as exc:
            if timer.expired():
                self.repository.update(
                    request.job_id,
                    "timed_out",
                    error=JobIssue("timeout", "analysis execution timeout"),
                )
            else:
                self.repository.update(
                    request.job_id, "failed", error=JobIssue("analysis_error", str(exc))
                )
        except JobServiceError as exc:
            self.repository.update(
                request.job_id, "failed", error=JobIssue(exc.code, exc.message)
            )
        except Exception as exc:  # noqa: BLE001 -- граница выполнения произвольного адаптера
            self.repository.update(
                request.job_id, "failed", error=JobIssue("analysis_error", str(exc))
            )

    def _completed(self, job_id: str, task: asyncio.Task[None]) -> None:
        job = self.repository.get(job_id)
        # cancel может прийти ещё до первого шага корутины: её try/finally не запустится.
        if job.status not in TERMINAL_STATUSES:
            if task.cancelled():
                self.repository.update(
                    job_id,
                    "cancelled",
                    error=JobIssue(
                        "cancelled", "analysis cancelled before adapter start"
                    ),
                )
            else:
                error = task.exception()
                self.repository.update(
                    job_id, "failed", error=JobIssue("worker_error", str(error))
                )
        elif not task.cancelled():
            task.exception()
        del self._tasks[job_id]
        self._done[job_id].set()
        self._dispatch()

    def get(self, job_id: str) -> AnalysisJob:
        return self.repository.get(job_id)

    def report(self, job_id: str) -> AnalysisReport:
        return self.repository.report(job_id)

    async def wait(self, job_id: str) -> AnalysisJob:
        self._check_loop()
        self.get(job_id)
        await self._done[job_id].wait()
        return self.get(job_id)

    async def cancel(self, job_id: str) -> AnalysisJob:
        self._check_loop()
        job = self.get(job_id)
        if job.status in TERMINAL_STATUSES:
            return job
        for request in self._pending:
            if request.job_id == job_id:
                self._pending.remove(request)
                updated = self.repository.update(
                    job_id,
                    "cancelled",
                    error=JobIssue("cancelled", "cancelled before start"),
                )
                self._done[job_id].set()
                return updated
        task = self._tasks[job_id]
        task.cancel()
        # CancelledError принадлежащей нам задачи — ожидаемый результат отмены.
        # Отмена вызывающего cancel кода при этом не перехватывается.
        await asyncio.gather(task, return_exceptions=True)
        return self.get(job_id)

    async def _drain(self) -> None:
        await asyncio.gather(*tuple(self._tasks.values()), return_exceptions=True)

    async def close(self) -> None:
        self._check_loop()
        if self._close_task is None:
            self._closed = True
            while self._pending:
                request = self._pending.popleft()
                self.repository.update(
                    request.job_id,
                    "cancelled",
                    error=JobIssue("cancelled", "executor shutdown before start"),
                )
                self._done[request.job_id].set()
            for task in self._tasks.values():
                if not task.done():
                    task.cancel()
            self._close_task = asyncio.create_task(
                self._drain(), name="analysis-shutdown"
            )
        await finish_cleanup(self._close_task)
