import asyncio
from collections.abc import Callable
from dataclasses import asdict, replace

import pytest

from school_lab.analyzers import AnalysisContext
from school_lab.app import AppConfig, build_application, build_job_service
from school_lab.job_adapters import (
    ActivityProbe,
    AsyncAnalyzer,
    AsyncAnalyzerRegistry,
    ControlledAnalyzer,
)
from school_lab.job_executor import JobExecutor
from school_lab.job_service import JobService
from school_lab.jobs import ExecutorConfig, JobServiceError
from school_lab.models import AnalysisReport, Assignment, Submission
from school_lab.repository import InMemorySubmissionRepository


def make_service(
    submission: Submission,
    factory: Callable[[], AsyncAnalyzer],
    *,
    config: ExecutorConfig | None = None,
) -> tuple[JobService, AnalysisContext]:
    submissions = InMemorySubmissionRepository()
    submissions.add(submission)
    registry = AsyncAnalyzerRegistry()
    registry.register("controlled", factory)
    return JobService(submissions, registry, JobExecutor(config)), AnalysisContext(
        Assignment(submission.assignment_id, "", ())
    )


def test_twenty_jobs_limit_three(submission: Submission) -> None:
    async def scenario() -> None:
        release = asyncio.Event()
        probe = ActivityProbe()
        analyzer = ControlledAnalyzer(release=release, probe=probe)
        service, context = make_service(
            submission, lambda: analyzer, config=ExecutorConfig(3, 17)
        )
        async with service:
            jobs = [
                service.enqueue(submission.submission_id, "controlled", context)
                for _ in range(20)
            ]
            await asyncio.wait_for(probe.wait_started(3), 3)
            assert probe.active == probe.peak == service.executor.peak_active == 3
            assert service.executor.pending_count == 17
            release.set()
            results = await asyncio.wait_for(
                asyncio.gather(*(service.wait(job.job_id) for job in jobs)), 3
            )
            assert all(job.status == "succeeded" for job in results)
            assert probe.started == 20 and probe.peak == 3 and probe.active == 0
            assert [job.attempt_no for job in results] == list(range(1, 21))
            assert service.executor.active_count == service.executor.pending_count == 0
            assert all(
                service.report(job.job_id).submission_id == submission.submission_id
                for job in jobs
            )

    asyncio.run(scenario())


def test_queue_full_keeps_submission_and_cancelling_pending_frees_slot(
    submission: Submission,
) -> None:
    async def scenario() -> None:
        analyzer = ControlledAnalyzer(hang=True)
        service, context = make_service(
            submission, lambda: analyzer, config=ExecutorConfig(1, 1)
        )
        before = asdict(submission)
        async with service:
            first = service.enqueue(submission.submission_id, "controlled", context)
            await analyzer.probe.wait_started(1)
            second = service.enqueue(submission.submission_id, "controlled", context)
            assert second.status == "pending"
            with pytest.raises(JobServiceError) as error:
                service.enqueue(submission.submission_id, "controlled", context)
            assert error.value.code == "queue_full"
            assert service.submissions.get(submission.submission_id) == submission
            assert asdict(submission) == before
            for _ in range(25):
                result = await service.cancel(second.job_id)
                assert result.status == "cancelled" and result.started_at is None
                assert service.executor.pending_count == 0
                second = service.enqueue(
                    submission.submission_id, "controlled", context
                )
            await service.cancel(second.job_id)
            assert analyzer.probe.started == 1
            result = await service.cancel(first.job_id)
            assert result.status == "cancelled" and analyzer.cancelled.is_set()
            assert analyzer.probe.active == 0

    asyncio.run(scenario())


def test_cancel_before_first_task_step(submission: Submission) -> None:
    async def scenario() -> None:
        analyzer = ControlledAnalyzer(hang=True)
        service, context = make_service(submission, lambda: analyzer)
        async with service:
            job = service.enqueue(submission.submission_id, "controlled", context)
            result = await asyncio.wait_for(service.cancel(job.job_id), 3)
            assert result.status == "cancelled"
            assert analyzer.probe.started == 0
            assert service.executor.active_count == 0
            assert (await service.wait(job.job_id)).status == "cancelled"

    asyncio.run(scenario())


def test_timeout_and_next_job_continue(submission: Submission) -> None:
    async def scenario() -> None:
        blocked = ControlledAnalyzer(hang=True)
        quick = ControlledAnalyzer()
        adapters = iter((blocked, quick))
        service, context = make_service(
            submission, lambda: next(adapters), config=ExecutorConfig(1, 1, 0.03)
        )
        async with service:
            first = service.enqueue(submission.submission_id, "controlled", context)
            second = service.enqueue(
                submission.submission_id, "controlled", context, timeout_seconds=1
            )
            await blocked.probe.wait_started(1)
            a, b = await asyncio.wait_for(
                asyncio.gather(service.wait(first.job_id), service.wait(second.job_id)),
                3,
            )
            assert (
                a.status == "timed_out"
                and a.error is not None
                and a.error.code == "timeout"
            )
            assert blocked.cancelled.is_set() and blocked.probe.active == 0
            assert b.status == "succeeded"
            assert second.started_at is None
            assert (
                b.started_at is not None
                and a.finished_at is not None
                and b.started_at >= a.finished_at
            )

    asyncio.run(scenario())


def test_error_does_not_discard_successes(submission: Submission) -> None:
    async def scenario() -> None:
        failing = ControlledAnalyzer(fail_ids=frozenset({submission.submission_id}))
        successful = ControlledAnalyzer()
        adapters = iter((failing, successful, successful))
        service, context = make_service(submission, lambda: next(adapters))
        async with service:
            jobs = [
                service.enqueue(submission.submission_id, "controlled", context)
                for _ in range(3)
            ]
            results = await asyncio.gather(*(service.wait(job.job_id) for job in jobs))
            assert [job.status for job in results] == [
                "failed",
                "succeeded",
                "succeeded",
            ]
            assert (
                results[0].error is not None
                and results[0].error.code == "analysis_error"
            )
            assert service.report(results[1].job_id).analyzer_id == "controlled"
            assert (await service.cancel(results[1].job_id)).status == "succeeded"
            with pytest.raises(JobServiceError):
                service.report(results[0].job_id)

    asyncio.run(scenario())


class InvalidAnalyzer(ControlledAnalyzer):
    async def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        return replace(
            await super().analyze(submission, context), submission_hash="wrong"
        )


def test_invalid_report_is_distinct_from_adapter_failure(
    submission: Submission,
) -> None:
    async def scenario() -> None:
        service, context = make_service(submission, InvalidAnalyzer)
        async with service:
            job = service.enqueue(submission.submission_id, "controlled", context)
            result = await service.wait(job.job_id)
            assert result.status == "failed" and result.error is not None
            assert result.error.code == "invalid_report"

    asyncio.run(scenario())


def test_shutdown_cancels_pending_and_running_and_rejects_new_jobs(
    submission: Submission,
) -> None:
    async def scenario() -> None:
        analyzer = ControlledAnalyzer(hang=True)
        service, context = make_service(
            submission, lambda: analyzer, config=ExecutorConfig(1, 3)
        )
        jobs = [
            service.enqueue(submission.submission_id, "controlled", context)
            for _ in range(4)
        ]
        await analyzer.probe.wait_started(1)
        await service.close()
        await service.close()
        assert all(service.get(job.job_id).status == "cancelled" for job in jobs)
        assert (
            service.executor.active_count
            == service.executor.pending_count
            == analyzer.probe.active
            == 0
        )
        assert not [
            task for task in asyncio.all_tasks() if task is not asyncio.current_task()
        ]
        with pytest.raises(JobServiceError) as error:
            service.enqueue(submission.submission_id, "controlled", context)
        assert error.value.code == "executor_closed"

    asyncio.run(scenario())


def test_waiter_cancellation_does_not_cancel_job(submission: Submission) -> None:
    async def scenario() -> None:
        release = asyncio.Event()
        analyzer = ControlledAnalyzer(release=release)
        service, context = make_service(submission, lambda: analyzer)
        async with service:
            job = service.enqueue(submission.submission_id, "controlled", context)
            await analyzer.probe.wait_started(1)
            entered = asyncio.Event()

            async def waiting() -> None:
                entered.set()
                await service.wait(job.job_id)

            waiter = asyncio.create_task(waiting())
            await entered.wait()
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            assert service.get(job.job_id).status == "running"
            release.set()
            assert (await service.wait(job.job_id)).status == "succeeded"

    asyncio.run(scenario())


class CleanupAnalyzer(ControlledAnalyzer):
    def __init__(self) -> None:
        super().__init__(hang=True)
        self.cleanup_started = asyncio.Event()
        self.cleanup_release = asyncio.Event()

    async def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        try:
            return await super().analyze(submission, context)
        except asyncio.CancelledError:
            self.cleanup_started.set()
            await self.cleanup_release.wait()
            raise


def test_cancelled_close_waits_for_cleanup_then_propagates(
    submission: Submission,
) -> None:
    async def scenario() -> None:
        analyzer = CleanupAnalyzer()
        service, context = make_service(submission, lambda: analyzer)
        job = service.enqueue(submission.submission_id, "controlled", context)
        await analyzer.probe.wait_started(1)
        closing = asyncio.create_task(service.close())
        await analyzer.cleanup_started.wait()
        closing.cancel()
        analyzer.cleanup_release.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
        assert service.get(job.job_id).status == "cancelled"
        assert service.executor.active_count == 0

    asyncio.run(scenario())


def test_no_waiting_queue_and_invalid_requests(submission: Submission) -> None:
    async def scenario() -> None:
        analyzer = ControlledAnalyzer(hang=True)
        service, context = make_service(
            submission, lambda: analyzer, config=ExecutorConfig(1, 0)
        )
        async with service:
            with pytest.raises(JobServiceError):
                service.enqueue("missing", "controlled", context)
            with pytest.raises(JobServiceError):
                service.enqueue(submission.submission_id, "unknown", context)
            with pytest.raises(JobServiceError):
                service.enqueue(
                    submission.submission_id,
                    "controlled",
                    AnalysisContext(Assignment("wrong", "", ())),
                )
            with pytest.raises(JobServiceError):
                service.enqueue(
                    submission.submission_id, "controlled", context, timeout_seconds=-1
                )
            with pytest.raises(JobServiceError):
                service.get("missing")
            job = service.enqueue(submission.submission_id, "controlled", context)
            with pytest.raises(JobServiceError) as error:
                service.enqueue(submission.submission_id, "controlled", context)
            assert error.value.code == "queue_full"
            assert (await service.cancel(job.job_id)).status == "cancelled"

    asyncio.run(scenario())


def test_application_uses_enabled_sync_analyzers_only(submission: Submission) -> None:
    async def scenario() -> None:
        app = build_application(AppConfig(analyzers=("length",)))
        app.submission_service.accept(submission)
        async with build_job_service(app) as service:
            context = AnalysisContext(Assignment(submission.assignment_id, "", ()))
            job = service.enqueue(submission.submission_id, "length", context)
            result = await asyncio.wait_for(service.wait(job.job_id), 10)
            assert result.status == "succeeded", result.error
            assert (
                service.report(job.job_id).findings
                == app.analysis_service.run(
                    submission.submission_id, "length", context
                ).findings
            )
            with pytest.raises(JobServiceError):
                service.enqueue(submission.submission_id, "template", context)

    asyncio.run(scenario())


class InternalTimeoutAnalyzer(ControlledAnalyzer):
    async def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        raise TimeoutError("adapter-local timeout")


def test_adapter_timeout_is_not_confused_with_job_deadline(
    submission: Submission,
) -> None:
    async def scenario() -> None:
        service, context = make_service(submission, InternalTimeoutAnalyzer)
        async with service:
            job = service.enqueue(submission.submission_id, "controlled", context)
            result = await service.wait(job.job_id)
            assert result.status == "failed" and result.error is not None
            assert result.error.code == "analysis_error"

    asyncio.run(scenario())


def test_registry_rejects_empty_repeated_or_mismatched_names() -> None:
    registry = AsyncAnalyzerRegistry()
    with pytest.raises(JobServiceError):
        registry.register(" ", ControlledAnalyzer)
    registry.register("controlled", ControlledAnalyzer)
    with pytest.raises(JobServiceError):
        registry.register("controlled", ControlledAnalyzer)
    registry.register("wrong", ControlledAnalyzer)
    with pytest.raises(JobServiceError):
        registry.create("wrong")
