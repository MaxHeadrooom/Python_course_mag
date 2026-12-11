import asyncio
import json
import logging
import socket
from dataclasses import asdict, replace
from typing import Any

import pytest
from backend_helpers import api_client, auth_fixture, catalog, headers, wait_job
from reliability_helpers import FlakyAnalyzer
from sqlalchemy import event, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from school_lab.analyzers import AnalysisContext
from school_lab.backend_settings import BackendSettings
from school_lab.database import Database, ReportRow
from school_lab.job_adapters import AsyncAnalyzerRegistry
from school_lab.job_executor import JobExecutor
from school_lab.jobs import JobIssue
from school_lab.models import Submission
from school_lab.postgres_store import PostgresStore, SavedJob
from school_lab.reliability import RetryPolicy

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("failures,expected,calls", [
    (("dependency_unavailable", "dependency_unavailable"), "succeeded", 3),
    (("dependency_unavailable",) * 5, "failed", 3),
    (("schema_error",), "failed", 1), (("invalid_code",), "failed", 1),
    (("invalid_report",), "failed", 1), (("timeout",), "failed", 1),
    (("PRIVATE_TOKEN",), "failed", 1),
])
def test_persistent_retries_and_permanent_errors(pg_settings: BackendSettings, submission: Submission,
                                               failures: tuple[str, ...], expected: str, calls: int,
                                               caplog: pytest.LogCaptureFixture) -> None:
    async def scenario() -> None:
        settings = replace(pg_settings, retry=RetryPolicy(3, 0, 0, 0))
        auth, tokens, _ = auth_fixture()
        analyzer = FlakyAnalyzer(failures)
        registry = AsyncAnalyzerRegistry()
        registry.register("flaky", lambda: analyzer)
        correlation = "11111111-2222-4333-8444-555555555555"
        with caplog.at_level(logging.INFO, logger="school_lab.events"):
            async with api_client(settings, auth, registry=registry) as (client, backend):
                assert (await client.post("/submissions", json=asdict(submission), headers=headers(tokens))).status_code == 201
                response = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"analyzer_id": "flaky", "idempotency_key": "one"}, headers={**headers(tokens), "X-Correlation-ID": correlation})
                assert response.status_code == 202
                job_id = response.json()["job_id"]
                result = await wait_job(client, job_id, headers(tokens))
                async with asyncio.timeout(5):
                    while job_id in backend._executions:
                        await asyncio.sleep(0.01)
                assert result["status"] == expected and analyzer.calls == calls
                assert "PRIVATE_TOKEN" not in json.dumps(result)
                attempts = (await client.get(f"/jobs/{job_id}/attempts", headers=headers(tokens))).json()
                assert [attempt["attempt_no"] for attempt in attempts] == list(range(1, calls + 1))
                assert all(attempt["finished_at"] for attempt in attempts)
                assert all(attempt["error_code"] == "dependency_unavailable" for attempt in attempts[:-1])
                replay = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"analyzer_id": "flaky", "idempotency_key": "one"}, headers=headers(tokens))
                assert replay.json()["job_id"] == job_id and analyzer.calls == calls
                assert len(await backend.store.reports(submission.submission_id)) == (expected == "succeeded")
                own = await client.get("/diagnostics", headers=headers(tokens, "teacher"))
                summary = own.json()
                assert summary["jobs_by_status"][expected] == 1 and summary["retries"] == calls - 1
                assert summary["duration_ms"] >= 0 and summary["execution_attempts"] == calls
                assert (await client.get("/diagnostics", headers=headers(tokens))).status_code == 403
                assert (await client.get("/diagnostics", headers=headers(tokens, "other_teacher"))).json()["execution_attempts"] == 0
                assert (await client.get(f"/jobs/{job_id}/attempts", headers=headers(tokens, "other_student"))).status_code == 404
                assert (await client.get("/live")).status_code == 200
                assert (await client.get("/ready")).status_code == 200
                assert await backend.store.submission(submission.submission_id) == submission
        events = [json.loads(record.message) for record in caplog.records if record.name == "school_lab.events" and record.message.startswith("{")]
        ended = [item for item in events if item["event"] in {"retry_scheduled", "attempt_finished"}]
        assert len(ended) == calls
        assert sorted(item["attempt_no"] for item in ended) == list(range(1, calls + 1))
        assert all(item["correlation_id"] == correlation and item["job_id"] == job_id for item in ended)
        assert "PRIVATE_TOKEN" not in caplog.text and submission.code not in caplog.text
        assert not any(token in caplog.text for token in tokens.values())
    asyncio.run(scenario())


@pytest.mark.parametrize("after_commit", [False, True])
def test_result_delivery_retry_does_not_repeat_analysis(pg_settings: BackendSettings, submission: Submission, after_commit: bool,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        analyzer = FlakyAnalyzer()
        registry = AsyncAnalyzerRegistry()
        registry.register("flaky", lambda: analyzer)
        async with api_client(replace(pg_settings, retry=RetryPolicy(3, 0, 0, 0)), auth, registry=registry) as (client, backend):
            await client.post("/submissions", json=asdict(submission), headers=headers(tokens))
            original = backend.store.finish
            delivery_calls = 0
            delivery_complete = asyncio.Event()

            async def fail_once(*args: Any, **kwargs: Any) -> SavedJob:
                nonlocal delivery_calls
                delivery_calls += 1
                result = await original(*args, **kwargs)
                if after_commit and delivery_calls == 1:
                    raise OperationalError("COMMIT acknowledgement lost", {}, ConnectionError("SECRET_DATABASE_URL"))
                delivery_complete.set()
                return result

            inserted = False
            def rollback_once(connection: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool) -> None:
                nonlocal inserted
                if statement.startswith("INSERT INTO analysis_reports"):
                    inserted = True
                if inserted and statement.startswith("UPDATE analysis_jobs"):
                    inserted = False
                    if delivery_calls == 1:
                        raise OperationalError("commit transaction error", {}, ConnectionError("SECRET_DATABASE_URL"))

            monkeypatch.setattr(backend.store, "finish", fail_once)
            if not after_commit:
                event.listen(backend.database.engine.sync_engine, "before_cursor_execute", rollback_once)
            try:
                response = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"analyzer_id": "flaky", "idempotency_key": "write-once"}, headers=headers(tokens))
                job_id = response.json()["job_id"]
                result = await wait_job(client, job_id, headers(tokens))
                await asyncio.wait_for(delivery_complete.wait(), 5)
                assert result["status"] == "succeeded" and analyzer.calls == 1 and delivery_calls == 2
                assert len(await backend.store.attempts(job_id)) == 1
                async with backend.database.sessions() as session:
                    assert len(list(await session.scalars(select(ReportRow)))) == 1
            finally:
                if not after_commit:
                    event.remove(backend.database.engine.sync_engine, "before_cursor_execute", rollback_once)
    asyncio.run(scenario())


def test_lost_owner_connection_makes_ready_false_but_process_live(pg_settings: BackendSettings, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        auth, _, _ = auth_fixture()
        async with api_client(pg_settings, auth) as (client, backend):
            assert (await client.get("/ready")).status_code == 200
            assert backend._owner is not None
            pid = await backend._owner.scalar(text("SELECT pg_backend_pid()"))
            await backend._owner.commit()
            async with backend.database.engine.begin() as connection:
                assert await connection.scalar(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
            assert (await client.get("/ready")).status_code == 503
            assert (await client.get("/live")).json() == {"alive": True}
    asyncio.run(scenario())


def test_durable_backoff_survives_restart_and_can_be_cancelled(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        database = Database(pg_settings)
        store = PostgresStore(database)
        await store.accept(submission)
        context = AnalysisContext(catalog()[submission.assignment_id])
        saved = await store.enqueue(submission, context, "flaky", "1.0", "student:student", "delayed", 30, recovery_safe=True)
        await store.claim()
        attempt = await store.begin_attempt(saved.job.job_id)
        pending = await store.finish(saved.job.job_id, "failed", execution_no=attempt.attempt_no,
                                     error=JobIssue("dependency_unavailable", "temporary"), retry_delay=300)
        assert pending.job.status == "pending" and pending.next_run_at is not None
        first_history = await store.attempts(saved.job.job_id)
        await database.engine.dispose()
        auth, tokens, _ = auth_fixture()
        analyzer = FlakyAnalyzer()
        registry = AsyncAnalyzerRegistry()
        registry.register("flaky", lambda: analyzer)
        async with api_client(pg_settings, auth, registry=registry) as (client, backend):
            assert await backend.store.claim() is None
            replay = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"analyzer_id": "flaky", "idempotency_key": "delayed"}, headers=headers(tokens))
            assert replay.json()["job_id"] == saved.job.job_id
            assert replay.json()["next_run_at"] == pending.next_run_at.isoformat()
            cancelled = await client.post(f"/jobs/{saved.job.job_id}/cancel", headers=headers(tokens))
            assert cancelled.json()["status"] == "cancelled" and cancelled.json()["next_run_at"] is None
            assert analyzer.calls == 0
            assert await backend.store.attempts(saved.job.job_id) == first_history
    asyncio.run(scenario())


def test_unavailable_database_at_start_keeps_liveness(pg_settings: BackendSettings, submission: Submission, caplog: pytest.LogCaptureFixture) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        with socket.socket() as blocked:
            blocked.bind(("127.0.0.1", 0))
            unavailable = make_url(pg_settings.database_url).set(port=blocked.getsockname()[1])
            settings = replace(pg_settings, database_url=unavailable.render_as_string(hide_password=False))
            async with api_client(settings, auth) as (client, _):
                assert (await client.get("/live")).status_code == 200
                assert (await client.get("/ready")).status_code == 503
                assert (await client.post("/submissions", json=asdict(submission), headers=headers(tokens))).status_code == 503
                assert settings.database_url not in caplog.text
                assert not any(token in caplog.text for token in tokens.values())
    asyncio.run(scenario())


def test_delivery_exhaustion_fails_closed_and_recovers_without_duplicate(pg_settings: BackendSettings, submission: Submission,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        analyzer = FlakyAnalyzer()
        registry = AsyncAnalyzerRegistry()
        registry.register("flaky", lambda: analyzer)
        settings = replace(pg_settings, retry=RetryPolicy(3, 0, 0, 0))
        async with api_client(settings, auth, registry=registry) as (client, backend):
            await client.post("/submissions", json=asdict(submission), headers=headers(tokens))
            deliveries = 0
            async def fail(*args: Any, **kwargs: Any) -> SavedJob:
                nonlocal deliveries
                deliveries += 1
                raise OperationalError("COMMIT unavailable", {}, ConnectionError("SECRET_DATABASE_URL"))
            monkeypatch.setattr(backend.store, "finish", fail)
            response = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"analyzer_id": "flaky", "idempotency_key": "delivery"}, headers=headers(tokens))
            job_id = response.json()["job_id"]
            async with asyncio.timeout(5):
                while backend.ready:
                    await asyncio.sleep(0.01)
            assert deliveries == 3 and analyzer.calls == 1
            assert (await client.get("/ready")).status_code == 503
            assert (await client.get("/live")).status_code == 200
            assert (await backend.store.get_job(job_id)).job.status == "running"
        async with api_client(settings, auth, registry=registry) as (client, backend):
            result = await wait_job(client, job_id, headers(tokens))
            assert result["status"] == "succeeded" and analyzer.calls == 2
            assert [attempt.status for attempt in await backend.store.attempts(job_id)] == ["interrupted", "succeeded"]
            assert len(await backend.store.reports(submission.submission_id)) == 1
    asyncio.run(scenario())


def test_zero_backoff_waits_for_previous_execution_cleanup(pg_settings: BackendSettings, submission: Submission,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        analyzer = FlakyAnalyzer(("dependency_unavailable",))
        registry = AsyncAnalyzerRegistry()
        registry.register("flaky", lambda: analyzer)
        cleanup_started, cleanup_release, probed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        original_close = JobExecutor.close
        closes = 0
        async def hold_first_cleanup(executor: JobExecutor) -> None:
            nonlocal closes
            closes += 1
            if closes == 1:
                cleanup_started.set()
                await cleanup_release.wait()
            await original_close(executor)
        monkeypatch.setattr(JobExecutor, "close", hold_first_cleanup)
        async with api_client(replace(pg_settings, retry=RetryPolicy(3, 0, 0, 0)), auth, registry=registry) as (client, backend):
            original_claim = backend.store.claim
            async def observe_claim(exclude: tuple[str, ...] = ()) -> SavedJob | None:
                record = await original_claim(exclude)
                if cleanup_started.is_set():
                    probed.set()
                return record
            monkeypatch.setattr(backend.store, "claim", observe_claim)
            try:
                await client.post("/submissions", json=asdict(submission), headers=headers(tokens))
                response = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"analyzer_id": "flaky", "idempotency_key": "cleanup-race"}, headers=headers(tokens))
                job_id = response.json()["job_id"]
                await asyncio.wait_for(cleanup_started.wait(), 5)
                await asyncio.wait_for(probed.wait(), 5)
                assert analyzer.calls == 1 and job_id in backend._executions
                assert len(await backend.store.attempts(job_id)) == 1
                cleanup_release.set()
                result = await wait_job(client, job_id, headers(tokens))
                assert result["status"] == "succeeded" and analyzer.calls == 2
                assert [item.attempt_no for item in await backend.store.attempts(job_id)] == [1, 2]
            finally:
                cleanup_release.set()
    asyncio.run(scenario())
