from dataclasses import FrozenInstanceError, replace
from datetime import datetime

import pytest

from school_lab.analyzers import AnalysisContext, LengthAnalyzer
from school_lab.hashing import stable_hash, submission_hash
from school_lab.job_repository import InMemoryJobRepository
from school_lab.jobs import (
    AnalysisJob,
    ExecutorConfig,
    JobIssue,
    JobServiceError,
    now,
    transition,
)
from school_lab.models import Assignment, Submission


def make_job(submission: Submission) -> AnalysisJob:
    context = AnalysisContext(Assignment(submission.assignment_id, "", ()))
    return AnalysisJob(
        "job-1",
        submission.submission_id,
        submission_hash(submission),
        "length",
        "1.0",
        stable_hash(context.config_payload()),
        "pending",
        1,
        now(),
    )


def test_job_is_immutable_and_has_timezone(submission: Submission) -> None:
    job = make_job(submission)
    assert datetime.fromisoformat(job.created_at).tzinfo is not None
    with pytest.raises(FrozenInstanceError):
        job.status = "running"  # type: ignore[misc]


def test_success_timestamps_and_final_state(submission: Submission) -> None:
    pending = make_job(submission)
    running = transition(pending, "running")
    finished = transition(running, "succeeded", report_id="report-1")
    assert pending.started_at is None and pending.finished_at is None
    assert running.started_at is not None and running.finished_at is None
    assert (
        finished.started_at == running.started_at and finished.finished_at is not None
    )
    assert finished.report_id == "report-1"
    assert pending.created_at <= running.started_at <= finished.finished_at
    with pytest.raises(JobServiceError, match="not allowed"):
        transition(finished, "running")


def test_pending_cancellation_has_no_start(submission: Submission) -> None:
    finished = transition(
        make_job(submission), "cancelled", error=JobIssue("cancelled", "cancelled")
    )
    assert finished.started_at is None and finished.finished_at is not None


def test_invalid_transitions_and_missing_results(submission: Submission) -> None:
    job = make_job(submission)
    with pytest.raises(JobServiceError):
        transition(job, "succeeded", report_id="report")
    running = transition(job, "running")
    with pytest.raises(JobServiceError):
        transition(running, "succeeded")
    with pytest.raises(JobServiceError):
        transition(running, "failed")
    with pytest.raises(JobServiceError):
        transition(
            running, "failed", report_id="report", error=JobIssue("error", "bad")
        )


@pytest.mark.parametrize(
    "config",
    [
        {"concurrency_limit": 0},
        {"concurrency_limit": True},
        {"queue_limit": -1},
        {"queue_limit": False},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": float("inf")},
        {"timeout_seconds": True},
    ],
)
def test_invalid_executor_config(config: dict[str, object]) -> None:
    with pytest.raises(JobServiceError):
        ExecutorConfig(**config)  # type: ignore[arg-type]


def test_report_and_success_saved_in_one_step(submission: Submission) -> None:
    repository = InMemoryJobRepository()
    job = make_job(submission)
    repository.add(job)
    repository.update(job.job_id, "running")
    with pytest.raises(JobServiceError):
        repository.update(job.job_id, "succeeded")
    assert repository.get(job.job_id).status == "running"
    report = LengthAnalyzer().analyze(
        submission, AnalysisContext(Assignment(submission.assignment_id, "", ()))
    )
    with pytest.raises(JobServiceError) as error:
        repository.update(
            job.job_id, "succeeded", report=replace(report, submission_hash="wrong")
        )
    assert error.value.code == "invalid_report"
    assert repository.get(job.job_id).status == "running"
    result = repository.update(job.job_id, "succeeded", report=report)
    assert result.report_id == report.report_id
    assert repository.report(job.job_id) == report
    with pytest.raises(JobServiceError):
        repository.get("missing")
    with pytest.raises(JobServiceError):
        repository.add(job)
    with pytest.raises(JobServiceError):
        repository.add(replace(job, job_id="not-pending", status="running"))
