import asyncio
import os
import sys
from dataclasses import replace

import pytest

from school_lab.analyzers import AnalysisContext, LengthAnalyzer, make_report
from school_lab.app import build_application, build_job_service
from school_lab.job_adapters import (
    AsyncAnalyzerRegistry,
    ProcessAnalyzerAdapter,
    WorkerResult,
)
from school_lab.job_executor import JobExecutor
from school_lab.job_service import JobService
from school_lab.jobs import ExecutorConfig, JobServiceError
from school_lab.models import AnalysisReport, Assignment, Finding, Submission
from school_lab.repository import InMemorySubmissionRepository


class InfiniteAnalyzer:
    analyzer_id = "infinite"
    analyzer_version = "1.0"

    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        while True:
            pass


class CrashingAnalyzer:
    analyzer_id = "crashing"
    analyzer_version = "1.0"

    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        os._exit(7)


class PrintingAnalyzer(LengthAnalyzer):
    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        print("plugin output" * 10000)
        print("diagnostic" * 10000, file=sys.stderr)
        return super().analyze(submission, context)


class InvalidSyncAnalyzer(LengthAnalyzer):
    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        return replace(super().analyze(submission, context), analyzer_version="wrong")


class BigReportAnalyzer:
    analyzer_id = "large"
    analyzer_version = "1.0"

    def analyze(
        self, submission: Submission, context: AnalysisContext
    ) -> AnalysisReport:
        finding = Finding("rubric_feedback", None, (), "x" * 500_000)
        return make_report(
            submission, context, self.analyzer_id, self.analyzer_version, (finding,)
        )


def test_process_result_and_large_stderr_do_not_block(submission: Submission) -> None:
    async def scenario() -> None:
        adapter = ProcessAnalyzerAdapter(PrintingAnalyzer())
        context = AnalysisContext(Assignment(submission.assignment_id, "", ()))
        report = await asyncio.wait_for(adapter.analyze(submission, context), 10)
        assert report.findings == LengthAnalyzer().analyze(submission, context).findings
        assert adapter.active_processes == 0 and adapter.last_returncode == 0

    asyncio.run(scenario())


def test_large_report_pipe_is_drained(submission: Submission) -> None:
    async def scenario() -> None:
        adapter = ProcessAnalyzerAdapter(BigReportAnalyzer())
        context = AnalysisContext(Assignment(submission.assignment_id, "", ()))
        report = await asyncio.wait_for(adapter.analyze(submission, context), 10)
        assert len(report.findings[0].explanation) == 500_000
        assert adapter.active_processes == 0

    asyncio.run(scenario())


def test_cpu_cancel_stops_real_process_and_event_loop_remains_live(
    submission: Submission,
) -> None:
    async def scenario() -> None:
        adapter = ProcessAnalyzerAdapter(InfiniteAnalyzer())
        registry = AsyncAnalyzerRegistry()
        registry.register("infinite", lambda: adapter)
        repo = InMemorySubmissionRepository()
        repo.add(submission)
        service = JobService(repo, registry, JobExecutor(ExecutorConfig(1, 1)))
        context = AnalysisContext(Assignment(submission.assignment_id, "", ()))
        async with service:
            job = service.enqueue(submission.submission_id, "infinite", context)
            await asyncio.wait_for(adapter.started.wait(), 10)
            assert adapter.last_pid is not None and adapter.last_pid != os.getpid()
            assert adapter.active_processes == 1
            pulse = asyncio.Event()
            asyncio.get_running_loop().call_soon(pulse.set)
            await asyncio.wait_for(pulse.wait(), 1)
            assert service.get(job.job_id).status == "running"
            result = await asyncio.wait_for(service.cancel(job.job_id), 10)
            assert result.status == "cancelled"
            assert adapter.active_processes == 0 and adapter.last_returncode is not None
            assert service.executor.active_count == 0

    asyncio.run(scenario())


def test_cpu_timeout_stops_process(submission: Submission) -> None:
    async def scenario() -> None:
        adapter = ProcessAnalyzerAdapter(InfiniteAnalyzer())
        registry = AsyncAnalyzerRegistry()
        registry.register("infinite", lambda: adapter)
        repo = InMemorySubmissionRepository()
        repo.add(submission)
        async with JobService(
            repo, registry, JobExecutor(ExecutorConfig(1, 0, 0.1))
        ) as service:
            job = service.enqueue(
                submission.submission_id,
                "infinite",
                AnalysisContext(Assignment(submission.assignment_id, "", ())),
            )
            result = await asyncio.wait_for(service.wait(job.job_id), 10)
            assert result.status == "timed_out"
            assert adapter.active_processes == 0 and adapter.last_returncode is not None

    asyncio.run(scenario())


def test_cancel_before_process_startup_finishes_is_reaped(
    submission: Submission,
) -> None:
    async def scenario() -> None:
        adapter = ProcessAnalyzerAdapter(InfiniteAnalyzer())
        context = AnalysisContext(Assignment(submission.assignment_id, "", ()))
        entered = asyncio.Event()

        async def running() -> AnalysisReport:
            entered.set()
            return await adapter.analyze(submission, context)

        task = asyncio.create_task(running())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 10)
        assert adapter.active_processes == 0
        assert adapter.last_pid is not None and adapter.last_returncode is not None

    asyncio.run(scenario())


@pytest.mark.parametrize("analyzer", [CrashingAnalyzer(), InvalidSyncAnalyzer()])
def test_sync_failure_and_invalid_report_are_explained(
    submission: Submission, analyzer: CrashingAnalyzer | InvalidSyncAnalyzer
) -> None:
    async def scenario() -> None:
        adapter = ProcessAnalyzerAdapter(analyzer)
        context = AnalysisContext(Assignment(submission.assignment_id, "", ()))
        with pytest.raises(JobServiceError) as error:
            await asyncio.wait_for(adapter.analyze(submission, context), 10)
        expected = (
            "worker_error"
            if isinstance(analyzer, CrashingAnalyzer)
            else "invalid_report"
        )
        assert error.value.code == expected
        assert adapter.active_processes == 0 and adapter.last_returncode is not None

    asyncio.run(scenario())


def test_context_exit_reaps_running_process_and_pending_jobs(
    submission: Submission,
) -> None:
    async def scenario() -> None:
        adapter = ProcessAnalyzerAdapter(InfiniteAnalyzer())
        app = build_application()
        app.submission_service.accept(submission)
        registry = AsyncAnalyzerRegistry()
        registry.register("infinite", lambda: adapter)
        service = JobService(
            app.repository, registry, JobExecutor(ExecutorConfig(1, 1))
        )
        context = AnalysisContext(Assignment(submission.assignment_id, "", ()))
        async with service:
            first = service.enqueue(submission.submission_id, "infinite", context)
            second = service.enqueue(submission.submission_id, "infinite", context)
            await asyncio.wait_for(adapter.started.wait(), 10)
        assert (
            service.get(first.job_id).status
            == service.get(second.job_id).status
            == "cancelled"
        )
        assert adapter.active_processes == service.executor.active_count == 0
        assert adapter.last_returncode is not None

    asyncio.run(scenario())


def test_sync_analyzers_keep_original_contract(submission: Submission) -> None:
    async def scenario() -> None:
        app = build_application()
        app.submission_service.accept(submission)
        context = AnalysisContext(Assignment(submission.assignment_id, "", ()))
        async with build_job_service(app) as service:
            jobs = [
                service.enqueue(submission.submission_id, name, context)
                for name in app.registry.names()
            ]
            for job in jobs:
                result = await asyncio.wait_for(service.wait(job.job_id), 10)
                assert result.status == "succeeded", result.error
                report = service.report(job.job_id)
                direct = app.analysis_service.run(
                    submission.submission_id, job.analyzer_id, context
                )
                assert (
                    report.findings,
                    report.config_hash,
                    report.submission_hash,
                ) == (direct.findings, direct.config_hash, direct.submission_hash)

    asyncio.run(scenario())


class SlowStartAdapter(ProcessAnalyzerAdapter):
    def __init__(self) -> None:
        super().__init__(InfiniteAnalyzer())
        self.spawn_entered = asyncio.Event()
        self.allow_spawn = asyncio.Event()
        self.cleanup_entered = asyncio.Event()

    async def _spawn(self) -> asyncio.subprocess.Process:
        self.spawn_entered.set()
        await self.allow_spawn.wait()
        return await super()._spawn()

    async def _cleanup(
        self,
        startup: asyncio.Task[asyncio.subprocess.Process],
        exchange: asyncio.Task[WorkerResult] | None,
    ) -> None:
        self.cleanup_entered.set()
        await super()._cleanup(startup, exchange)


def test_repeated_cancellation_during_startup_does_not_orphan_process(
    submission: Submission,
) -> None:
    async def scenario() -> None:
        adapter = SlowStartAdapter()
        context = AnalysisContext(Assignment(submission.assignment_id, "", ()))
        task = asyncio.create_task(adapter.analyze(submission, context))
        await adapter.spawn_entered.wait()
        task.cancel()
        await adapter.cleanup_entered.wait()
        task.cancel()
        adapter.allow_spawn.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 10)
        assert adapter.active_processes == 0 and adapter.last_returncode is not None

    asyncio.run(scenario())
