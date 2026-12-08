from typing import Protocol

from .jobs import AnalysisJob, JobIssue, JobServiceError, JobStatus, transition
from .models import AnalysisReport


class JobRepository(Protocol):
    def add(self, job: AnalysisJob) -> None: ...
    def get(self, job_id: str) -> AnalysisJob: ...
    def update(
        self,
        job_id: str,
        status: JobStatus,
        *,
        report: AnalysisReport | None = None,
        error: JobIssue | None = None,
    ) -> AnalysisJob: ...
    def report(self, job_id: str) -> AnalysisReport: ...


class InMemoryJobRepository:
    """История этапа А. Методы вызываются в одном event loop и не содержат await."""

    def __init__(self) -> None:
        self._jobs: dict[str, AnalysisJob] = {}
        self._reports: dict[str, AnalysisReport] = {}

    def add(self, job: AnalysisJob) -> None:
        if job.job_id in self._jobs:
            raise JobServiceError("conflict", "job_id already exists")
        if job.status != "pending" or job.report_id is not None:
            raise JobServiceError("invalid_transition", "new job must be pending")
        self._jobs[job.job_id] = job

    def get(self, job_id: str) -> AnalysisJob:
        try:
            return self._jobs[job_id]
        except KeyError as exc:
            raise JobServiceError("not_found", "job not found") from exc

    def update(
        self,
        job_id: str,
        status: JobStatus,
        *,
        report: AnalysisReport | None = None,
        error: JobIssue | None = None,
    ) -> AnalysisJob:
        if (status == "succeeded") != (report is not None):
            raise JobServiceError(
                "invalid_transition", "success and report must be saved together"
            )
        job = self.get(job_id)
        if report is not None and (
            report.submission_id != job.submission_id
            or report.submission_hash != job.submission_hash
            or report.analyzer_id != job.analyzer_id
            or report.analyzer_version != job.analyzer_version
            or report.config_hash != job.config_hash
        ):
            raise JobServiceError(
                "invalid_report", "report belongs to another job payload"
            )
        updated = transition(
            job, status, report_id=report.report_id if report else None, error=error
        )
        # Один синхронный шаг: опрос не увидит succeeded без результата.
        if report is not None:
            self._reports[job_id] = report
        self._jobs[job_id] = updated
        return updated

    def report(self, job_id: str) -> AnalysisReport:
        job = self.get(job_id)
        if job.status != "succeeded":
            raise JobServiceError("not_ready", "job has no successful report")
        return self._reports[job_id]
