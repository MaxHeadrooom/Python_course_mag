import asyncio
from dataclasses import asdict, replace
from typing import Any, cast

import httpx
import pytest
from backend_helpers import api_client, auth_fixture, catalog, headers, wait_job
from sqlalchemy import func, select

from school_lab.analyzers import AnalysisContext
from school_lab.backend_settings import BackendSettings
from school_lab.database import Database, JobRow
from school_lab.job_adapters import AsyncAnalyzerRegistry, ControlledAnalyzer
from school_lab.jobs import ExecutorConfig, JobIssue
from school_lab.models import Submission
from school_lab.postgres_store import PostgresStore

pytestmark = pytest.mark.postgres


def test_http_submission_job_reports_and_restart(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        async with api_client(pg_settings, auth) as (client, backend):
            response = await client.post("/submissions", json=asdict(submission), headers=headers(tokens))
            assert response.status_code == 201
            assert (await client.post("/submissions", json=asdict(submission), headers=headers(tokens)) ).status_code == 200
            response = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"idempotency_key": "first"}, headers=headers(tokens))
            assert response.status_code == 202
            job_id = response.json()["job_id"]
            finished = await wait_job(client, job_id, headers(tokens))
            assert finished["status"] == "succeeded", finished
            reports = (await client.get(f"/submissions/{submission.submission_id}/reports", headers=headers(tokens))).json()
            assert len(reports) == 1 and reports[0]["report_id"] == finished["report_id"]
            repeated = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"idempotency_key": "first"}, headers=headers(tokens))
            assert repeated.status_code == 202 and repeated.json()["job_id"] == job_id
            conflicting = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"idempotency_key": "first", "analyzer_id": "template"}, headers=headers(tokens))
            assert conflicting.status_code == 409
            assert await backend.store.submission(submission.submission_id) == submission
        async with api_client(pg_settings, auth) as (client, _):
            after = await client.get(f"/jobs/{job_id}", headers=headers(tokens))
            assert after.status_code == 200 and after.json() == finished
            assert (await client.get(f"/submissions/{submission.submission_id}/reports", headers=headers(tokens))).json() == reports
    asyncio.run(scenario())


def test_unauthorized_resources_and_student_id_forgery(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        async with api_client(pg_settings, auth) as (client, _):
            assert (await client.post("/submissions", json=asdict(submission))).status_code == 401
            assert (await client.post("/submissions", json=asdict(submission), headers={"Authorization": "Bearer invalid"})).status_code == 401
            assert (await client.post("/submissions", json=asdict(submission), headers=headers(tokens))).status_code == 201
            job = (await client.post(f"/submissions/{submission.submission_id}/analysis", json={"idempotency_key": "own"}, headers=headers(tokens))).json()
            await wait_job(client, job["job_id"], headers(tokens))
            for name in ("other_student", "other_teacher"):
                for path in (f"/jobs/{job['job_id']}", f"/submissions/{submission.submission_id}/reports"):
                    denied = await client.get(path, headers=headers(tokens, name))
                    absent = await client.get(path.replace(job["job_id"], "missing").replace(submission.submission_id, "missing"), headers=headers(tokens, name))
                    assert denied.status_code == absent.status_code == 404
                    assert denied.json() == absent.json()
                assert (await client.post(f"/jobs/{job['job_id']}/cancel", headers=headers(tokens, name))).status_code == 404
                assert (await client.post(f"/submissions/{submission.submission_id}/analysis", json={"idempotency_key": "own"}, headers=headers(tokens, name))).status_code == 404
            forged = await client.post("/submissions", json=asdict(submission), headers=headers(tokens, "other_student"))
            assert forged.status_code == 403
            collision = await client.post("/submissions", json=asdict(replace(submission, student_id="student-other")), headers=headers(tokens, "other_student"))
            assert collision.status_code == 404
            assert (await client.get(f"/jobs/{job['job_id']}", headers=headers(tokens, "teacher"))).status_code == 200
            assert (await client.get(f"/submissions/{submission.submission_id}/reports", headers=headers(tokens, "teacher"))).status_code == 200
    asyncio.run(scenario())


def test_racing_same_key_is_one_database_job(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        gate = asyncio.Event()
        analyzer = ControlledAnalyzer(release=gate)
        registry = AsyncAnalyzerRegistry()
        registry.register("controlled", lambda: analyzer)
        async with api_client(pg_settings, auth, registry=registry) as (client, backend):
            await client.post("/submissions", json=asdict(submission), headers=headers(tokens))
            ready = asyncio.Event()
            async def submit_once() -> httpx.Response:
                await ready.wait()
                return await client.post(f"/submissions/{submission.submission_id}/analysis",
                                         json={"analyzer_id": "controlled", "idempotency_key": "race"}, headers=headers(tokens))
            requests = [asyncio.create_task(submit_once()) for _ in range(20)]
            ready.set()
            responses = await asyncio.gather(*requests)
            assert all(response.status_code == 202 for response in responses)
            ids = {response.json()["job_id"] for response in responses}
            assert len(ids) == 1
            async with backend.database.sessions() as session:
                assert await session.scalar(select(func.count()).select_from(JobRow)) == 1
            gate.set()
            finished = await wait_job(client, ids.pop(), headers(tokens))
            assert finished["attempt_no"] == 1 and finished["status"] == "succeeded"
    asyncio.run(scenario())


def test_cancel_queue_full_and_timeout(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        settings = replace(pg_settings, executor=ExecutorConfig(1, 1, 30))
        auth, tokens, _ = auth_fixture()
        analyzer = ControlledAnalyzer(hang=True)
        registry = AsyncAnalyzerRegistry()
        registry.register("controlled", lambda: analyzer)
        async with api_client(settings, auth, registry=registry) as (client, backend):
            await client.post("/submissions", json=asdict(submission), headers=headers(tokens))
            async def enqueue(key: str, **extra: object) -> httpx.Response:
                return await client.post(f"/submissions/{submission.submission_id}/analysis", json={"analyzer_id": "controlled", "idempotency_key": key, **extra}, headers=headers(tokens))
            first = (await enqueue("one")).json()
            await asyncio.wait_for(analyzer.probe.wait_started(1), 5)
            second = (await enqueue("two")).json()
            assert (await enqueue("three")).status_code == 503
            assert (await enqueue("one")).json()["job_id"] == first["job_id"]
            cancelled = await client.post(f"/jobs/{second['job_id']}/cancel", headers=headers(tokens))
            assert cancelled.json()["status"] == "cancelled" and cancelled.json()["started_at"] is None
            await client.post(f"/jobs/{first['job_id']}/cancel", headers=headers(tokens))
            assert (await wait_job(client, first["job_id"], headers(tokens)))["status"] == "cancelled"
            timeout = (await enqueue("timeout", timeout_seconds=0.03)).json()
            result = await wait_job(client, timeout["job_id"], headers(tokens))
            assert result["status"] == "timed_out" and result["error"]["code"] == "timeout"
            assert await backend.store.submission(submission.submission_id) == submission
    asyncio.run(scenario())


def test_new_key_after_failed_preserves_attempt_history(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        failing = ControlledAnalyzer(fail_ids=frozenset({submission.submission_id}))
        registry = AsyncAnalyzerRegistry()
        registry.register("controlled", lambda: failing)
        async with api_client(pg_settings, auth, registry=registry) as (client, _):
            await client.post("/submissions", json=asdict(submission), headers=headers(tokens))
            async def enqueue(key: str) -> dict[str, Any]:
                return cast(dict[str, Any], (await client.post(f"/submissions/{submission.submission_id}/analysis", json={"analyzer_id": "controlled", "idempotency_key": key}, headers=headers(tokens))).json())
            first = await enqueue("failed-one")
            old = await wait_job(client, first["job_id"], headers(tokens))
            assert old["status"] == "failed" and old["attempt_no"] == 1
            assert (await enqueue("failed-one"))["job_id"] == first["job_id"]
            failing.fail_ids = frozenset()
            second = await enqueue("try-again")
            fresh = await wait_job(client, second["job_id"], headers(tokens))
            assert fresh["status"] == "succeeded" and fresh["attempt_no"] == 2
            assert (await client.get(f"/jobs/{first['job_id']}", headers=headers(tokens))).json() == old
    asyncio.run(scenario())


def test_twenty_database_jobs_limit_three_collect_errors(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        release = asyncio.Event()
        failing_ids = frozenset({"batch-5", "batch-15"})
        analyzer = ControlledAnalyzer(release=release, fail_ids=failing_ids)
        registry = AsyncAnalyzerRegistry()
        registry.register("controlled", lambda: analyzer)
        async with api_client(replace(pg_settings, executor=ExecutorConfig(3, 20, 30)), auth, registry=registry) as (client, _):
            ids = []
            for number in range(20):
                source = replace(submission, submission_id=f"batch-{number}")
                assert (await client.post("/submissions", json=asdict(source), headers=headers(tokens))).status_code == 201
                response = await client.post(f"/submissions/{source.submission_id}/analysis", json={"analyzer_id": "controlled", "idempotency_key": f"batch-{number}"}, headers=headers(tokens))
                assert response.status_code == 202
                ids.append(response.json()["job_id"])
            await asyncio.wait_for(analyzer.probe.wait_started(3), 5)
            assert analyzer.probe.active == analyzer.probe.peak == 3
            release.set()
            results = await asyncio.gather(*(wait_job(client, job_id, headers(tokens)) for job_id in ids))
            assert sum(job["status"] == "succeeded" for job in results) == 18
            assert sum(job["status"] == "failed" for job in results) == 2
            assert analyzer.probe.active == 0 and analyzer.probe.peak == 3
    asyncio.run(scenario())


def test_request_validation_and_public_error_mask(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        database = Database(pg_settings)
        store = PostgresStore(database)
        await store.accept(submission)
        context = AnalysisContext(catalog()[submission.assignment_id])
        saved = await store.enqueue(submission, context, "length", "1.0", "manual", "secret-error", 30)
        await store.claim()
        await store.finish(saved.job.job_id, "failed", error=JobIssue("worker_error", "PRIVATE_PROVIDER_CREDENTIAL"))
        await database.engine.dispose()
        async with api_client(pg_settings, auth) as (client, _):
            for payload in ({"idempotency_key": " "}, {"idempotency_key": "ok", "timeout_seconds": 0},
                            {"idempotency_key": "ok", "timeout_seconds": "30"}, {"idempotency_key": "ok", "extra": True}):
                response = await client.post(f"/submissions/{submission.submission_id}/analysis", json=payload, headers=headers(tokens))
                assert response.status_code == 422
            response = await client.get(f"/jobs/{saved.job.job_id}", headers=headers(tokens))
            assert response.status_code == 200 and "PRIVATE_PROVIDER_CREDENTIAL" not in response.text
            assert response.json()["error"] == {"code": "worker_error", "message": "Analysis worker failed"}
    asyncio.run(scenario())
