import asyncio
import json
import os
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path

import psutil  # type: ignore[import-untyped]
import pytest
from backend_helpers import auth_fixture, catalog

from school_lab.backend_service import BackendService
from school_lab.backend_settings import BackendSettings
from school_lab.database import Database
from school_lab.job_adapters import (
    AsyncAnalyzerRegistry,
    CpuTokenAnalyzer,
    ProcessAnalyzerAdapter,
)
from school_lab.jobs import ExecutorConfig
from school_lab.models import Submission

pytestmark = pytest.mark.postgres


def test_hard_crash_stops_cpu_worker_and_recovers_history(pg_settings: BackendSettings, submission: Submission) -> None:
    env = os.environ.copy()
    env.update(SCHOOL_LAB_DATABASE_URL=pg_settings.database_url,
               SCHOOL_LAB_DB_SCHEMA=pg_settings.database_schema,
               SCHOOL_LAB_CONCURRENCY="1", SCHOOL_LAB_TIMEOUT="120",
               SCHOOL_LAB_CRASH_SUBMISSION=json.dumps(asdict(submission)))
    result = subprocess.run([sys.executable, str(Path(__file__).with_name("crash_backend.py"))],
                            capture_output=True, text=True, env=env, timeout=25, check=True)
    data = json.loads(result.stdout)
    # Проверяется именно PID реального CPU worker после os._exit его родителя.
    try:
        process = psutil.Process(data["worker_pid"])
    except psutil.NoSuchProcess:
        pass
    else:
        try:
            process.wait(timeout=10)
        except psutil.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
            pytest.fail("CPU worker survived parent crash")

    async def scenario() -> None:
        settings = replace(pg_settings, executor=ExecutorConfig(1, 20, 30))
        registry = AsyncAnalyzerRegistry()
        registry.register("cpu_tokens", lambda: ProcessAnalyzerAdapter(CpuTokenAnalyzer(1)))
        backend = BackendService(Database(settings), catalog(), registry)
        _, _, actors = auth_fixture()
        await backend.start()
        try:
            assert backend.recovered_interrupted == 1
            old = (await backend.get(data["running"], actors["student"])).job
            assert old.status == "failed" and old.error is not None and old.error.code == "interrupted"
            replay = await backend.enqueue(submission.submission_id, actors["student"], "cpu_tokens", "crash")
            assert replay.job == old and replay.job.attempt_no == 1
            async with asyncio.timeout(15):
                while (await backend.get(data["pending"], actors["student"])).job.status != "succeeded":
                    await asyncio.sleep(0.01)
            reports = await backend.reports(submission.submission_id, actors["student"])
            assert len(reports) == 1
            assert (await backend.get(data["pending"], actors["student"])).job.attempt_no == 2
        finally:
            await backend.close()
    asyncio.run(scenario())
