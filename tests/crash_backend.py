"""Отдельный процесс для проверки аварии: намеренно завершает только себя."""

import asyncio
import json
import os

from backend_helpers import auth_fixture, catalog
from pydantic import TypeAdapter

from school_lab.backend_service import BackendService
from school_lab.backend_settings import BackendSettings
from school_lab.database import Database
from school_lab.job_adapters import (
    AsyncAnalyzerRegistry,
    CpuTokenAnalyzer,
    ProcessAnalyzerAdapter,
)
from school_lab.models import Submission


async def main() -> None:
    settings = BackendSettings.from_env()
    submission = TypeAdapter(Submission).validate_json(os.environ["SCHOOL_LAB_CRASH_SUBMISSION"])
    _, _, actors = auth_fixture()
    adapter = ProcessAnalyzerAdapter(CpuTokenAnalyzer(rounds=10**9))
    registry = AsyncAnalyzerRegistry()
    registry.register("cpu_tokens", lambda: adapter)
    backend = BackendService(Database(settings), catalog(), registry)
    await backend.start()
    await backend.accept(submission, actors["student"])
    running = await backend.enqueue(submission.submission_id, actors["student"], "cpu_tokens", "crash")
    await asyncio.wait_for(adapter.started.wait(), 10)
    pending = await backend.enqueue(submission.submission_id, actors["student"], "cpu_tokens", "pending")
    print(json.dumps({"running": running.job.job_id, "pending": pending.job.job_id, "worker_pid": adapter.last_pid}), flush=True)
    # Без finally, dispose, cancel и graceful shutdown: моделируем исчезновение сервера.
    os._exit(0)


if __name__ == "__main__":
    asyncio.run(main())
