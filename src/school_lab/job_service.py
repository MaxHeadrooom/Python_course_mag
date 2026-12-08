from types import TracebackType
from typing import Self

from .analyzers import AnalysisContext
from .job_adapters import AsyncAnalyzerRegistry
from .job_executor import JobExecutor
from .jobs import AnalysisJob, JobServiceError
from .models import AnalysisReport
from .repository import SubmissionRepository


class JobService:
    def __init__(
        self,
        submissions: SubmissionRepository,
        registry: AsyncAnalyzerRegistry,
        executor: JobExecutor | None = None,
    ) -> None:
        self.submissions = submissions
        self.registry = registry
        self.executor = executor or JobExecutor()

    def enqueue(
        self,
        submission_id: str,
        analyzer_id: str,
        context: AnalysisContext,
        *,
        timeout_seconds: float | None = None,
    ) -> AnalysisJob:
        submission = self.submissions.get(submission_id)
        if submission is None:
            raise JobServiceError("not_found", "submission not found")
        if submission.assignment_id != context.assignment.assignment_id:
            raise JobServiceError(
                "invalid_request", "context belongs to another assignment"
            )
        analyzer = self.registry.create(analyzer_id)
        return self.executor.submit(submission, context, analyzer, timeout_seconds)

    def get(self, job_id: str) -> AnalysisJob:
        return self.executor.get(job_id)

    def report(self, job_id: str) -> AnalysisReport:
        return self.executor.report(job_id)

    async def wait(self, job_id: str) -> AnalysisJob:
        return await self.executor.wait(job_id)

    async def cancel(self, job_id: str) -> AnalysisJob:
        return await self.executor.cancel(job_id)

    async def close(self) -> None:
        await self.executor.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()
