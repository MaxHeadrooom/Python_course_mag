import math
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

from .errors import AnalysisFailure

JobStatus = Literal[
    "pending", "running", "succeeded", "failed", "cancelled", "timed_out"
]
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled", "timed_out"})


class JobServiceError(AnalysisFailure):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class JobIssue:
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class AnalysisJob:
    job_id: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    analyzer_version: str
    config_hash: str
    status: JobStatus
    attempt_no: int
    created_at: str
    timeout_seconds: float = 30.0
    started_at: str | None = None
    finished_at: str | None = None
    report_id: str | None = None
    error: JobIssue | None = None


@dataclass(frozen=True, slots=True)
class ExecutorConfig:
    concurrency_limit: int = 3
    queue_limit: int = 20
    timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        if type(self.concurrency_limit) is not int or self.concurrency_limit < 1:
            raise JobServiceError(
                "invalid_config", "concurrency_limit must be a positive integer"
            )
        if type(self.queue_limit) is not int or self.queue_limit < 0:
            raise JobServiceError(
                "invalid_config", "queue_limit must be a nonnegative integer"
            )
        validate_timeout(self.timeout_seconds)


def validate_timeout(value: float) -> None:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise JobServiceError(
            "invalid_config", "timeout_seconds must be finite and positive"
        )


def now() -> str:
    return datetime.now(UTC).isoformat()


def transition(
    job: AnalysisJob,
    status: JobStatus,
    *,
    report_id: str | None = None,
    error: JobIssue | None = None,
) -> AnalysisJob:
    allowed = {
        "pending": {"running", "cancelled"},
        "running": TERMINAL_STATUSES,
    }
    if status not in allowed.get(job.status, frozenset()):
        raise JobServiceError(
            "invalid_transition", f"{job.status} -> {status} is not allowed"
        )
    if status == "succeeded" and (not report_id or error is not None):
        raise JobServiceError(
            "invalid_transition", "succeeded requires report_id and no error"
        )
    if status != "succeeded" and report_id is not None:
        raise JobServiceError(
            "invalid_transition", "only succeeded can contain a report"
        )
    if status in {"failed", "cancelled", "timed_out"} and error is None:
        raise JobServiceError(
            "invalid_transition", "unsuccessful result requires an error"
        )
    if status == "running" and error is not None:
        raise JobServiceError("invalid_transition", "running must not contain an error")
    return replace(
        job,
        status=status,
        report_id=report_id,
        error=error,
        started_at=now() if status == "running" else job.started_at,
        finished_at=now() if status in TERMINAL_STATUSES else None,
    )
