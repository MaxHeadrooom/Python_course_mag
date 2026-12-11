import asyncio
import json
import os
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from backend_helpers import auth_fixture, catalog
from reliability_helpers import FlakyAnalyzer
from sqlalchemy import func, select

from school_lab.backend_service import BackendService
from school_lab.backend_settings import BackendSettings
from school_lab.database import Database, ReportRow
from school_lab.job_adapters import AsyncAnalyzerRegistry
from school_lab.jobs import TERMINAL_STATUSES
from school_lab.models import Submission
from school_lab.reliability import RetryPolicy

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("point,crash_count", [("before", 1), ("after", 1), ("before", 3)])
def test_real_crash_windows_and_bounded_recovery(pg_settings: BackendSettings, submission: Submission, point: str, crash_count: int) -> None:
    env = os.environ.copy()
    env.update(SCHOOL_LAB_DATABASE_URL=pg_settings.database_url, SCHOOL_LAB_DB_SCHEMA=pg_settings.database_schema,
               SCHOOL_LAB_CRASH_SUBMISSION=json.dumps(asdict(submission)), SCHOOL_LAB_CRASH_POINT=point,
               SCHOOL_LAB_BACKOFF="0", SCHOOL_LAB_BACKOFF_CAP="0", SCHOOL_LAB_JITTER="0", SCHOOL_LAB_MAX_ATTEMPTS="3")
    results = []
    for _ in range(crash_count):
        process = subprocess.run([sys.executable, str(Path(__file__).with_name("reliability_crash.py"))],
                                 capture_output=True, text=True, timeout=20, env=env, check=False)
        assert process.returncode == 89, process.stderr
        results.append(json.loads(process.stdout))
    assert len({item["job_id"] for item in results}) == 1
    assert len({item["report_id"] for item in results}) == 1
    job_id = results[0]["job_id"]

    async def scenario() -> None:
        analyzer = FlakyAnalyzer()
        registry = AsyncAnalyzerRegistry()
        registry.register("flaky", lambda: analyzer)
        settings = replace(pg_settings, retry=RetryPolicy(1))  # уже принятый policy=3 не меняется
        backend = BackendService(Database(settings), catalog(), registry)
        _, _, actors = auth_fixture()
        await backend.start()
        try:
            async with asyncio.timeout(10):
                while (await backend.get(job_id, actors["student"])).job.status not in TERMINAL_STATUSES:
                    await asyncio.sleep(0.01)
            job = await backend.get(job_id, actors["student"])
            attempts = await backend.attempts(job_id, actors["student"])
            expected_statuses = ["succeeded"] if point == "after" else ["interrupted"] * crash_count + (["succeeded"] if crash_count < 3 else [])
            assert [attempt.status for attempt in attempts] == expected_statuses
            assert job.job.status == ("failed" if crash_count == 3 else "succeeded")
            assert analyzer.calls == (1 if point == "before" and crash_count < 3 else 0)
            replay = await backend.enqueue(submission.submission_id, actors["student"], "flaky", "crash-window")
            assert replay.job == job.job
            async with backend.database.sessions() as session:
                assert await session.scalar(select(func.count()).select_from(ReportRow)) == (0 if crash_count == 3 else 1)
            if job.job.status == "succeeded":
                assert job.job.report_id == results[0]["report_id"]
            original_history = attempts
        finally:
            await backend.close()
        again = BackendService(Database(settings), catalog(), registry)
        await again.start()
        try:
            assert (await again.get(job_id, actors["student"])).job == job.job
            assert await again.attempts(job_id, actors["student"]) == original_history
        finally:
            await again.close()
    asyncio.run(scenario())
