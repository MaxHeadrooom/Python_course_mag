"""Изолированный crash на границе вычисление/commit/подтверждение."""

import asyncio
import json
import os
from typing import Any

from backend_helpers import auth_fixture, catalog
from pydantic import TypeAdapter
from reliability_helpers import FlakyAnalyzer

from school_lab.backend_service import BackendService
from school_lab.backend_settings import BackendSettings
from school_lab.database import Database
from school_lab.job_adapters import AsyncAnalyzerRegistry
from school_lab.models import Submission
from school_lab.postgres_store import SavedJob


async def main() -> None:
    settings = BackendSettings.from_env()
    source = TypeAdapter(Submission).validate_json(os.environ["SCHOOL_LAB_CRASH_SUBMISSION"])
    point = os.environ["SCHOOL_LAB_CRASH_POINT"]
    registry = AsyncAnalyzerRegistry()
    registry.register("flaky", FlakyAnalyzer)
    backend = BackendService(Database(settings), catalog(), registry)
    original = backend.store.finish

    async def crash(*args: Any, **kwargs: Any) -> SavedJob:
        if args[1] == "succeeded":
            if point == "after":
                await original(*args, **kwargs)
            print(json.dumps({"job_id": args[0], "report_id": kwargs["report"].report_id}), flush=True)
            os._exit(89)  # без finally и подтверждения вызывающему коду
        return await original(*args, **kwargs)

    backend.store.finish = crash  # type: ignore[method-assign]
    await backend.start()
    _, _, actors = auth_fixture()
    await backend.accept(source, actors["student"])
    await backend.enqueue(source.submission_id, actors["student"], "flaky", "crash-window")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
