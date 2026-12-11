"""Синтетические отказы и диагностика в собственной временной схеме PostgreSQL."""

import argparse
import asyncio
import json
import logging
import random
import uuid
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from alembic.config import Config
from sqlalchemy import Connection, text

from alembic import command
from school_lab.analyzers import AnalysisContext, make_report
from school_lab.auth import Principal
from school_lab.backend_service import BackendService
from school_lab.backend_settings import BackendSettings
from school_lab.database import Database
from school_lab.diagnostics import LOGGER
from school_lab.job_adapters import AsyncAnalyzerRegistry
from school_lab.jobs import TERMINAL_STATUSES, JobServiceError
from school_lab.models import AIDeclaration, AnalysisReport, Assignment, Submission
from school_lab.reliability import RetryPolicy, TransientAnalysisError

ROOT = Path(__file__).resolve().parent.parent


class FailingPlugin:
    analyzer_id = "failure_demo"
    analyzer_version = "1.0"
    recovery_safe = True

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}

    async def analyze(self, source: Submission, context: AnalysisContext) -> AnalysisReport:
        name = source.submission_id
        self.calls[name] = self.calls.get(name, 0) + 1
        if name == "exhausted" or name == "transient_recovery" and self.calls[name] <= 2:
            raise TransientAnalysisError()
        if name in {"permanent", "invalid_result"}:
            raise JobServiceError("schema_error" if name == "permanent" else "invalid_report", "Synthetic permanent error")
        return make_report(source, context, self.analyzer_id, self.analyzer_version, ())


async def demonstrate(output: Path | None) -> dict[str, object]:
    settings = replace(BackendSettings.from_env(), database_schema=f"demo_lr4_{uuid.uuid4().hex}",
                       retry=RetryPolicy(3, 0.01, 0.1, 0.2))
    admin = Database(replace(settings, database_schema="public"))
    database = Database(settings)
    backend: BackendService | None = None
    handler = None
    try:
        async with admin.engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{settings.database_schema}"'))
        async with database.engine.begin() as connection:
            def migrate(sync_connection: Connection) -> None:
                config = Config(str(ROOT / "alembic.ini"))
                config.attributes["connection"] = sync_connection
                command.upgrade(config, "head")
            await connection.run_sync(migrate)
        if output:
            output.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(output.with_suffix(".events.jsonl"), mode="w", encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(message)s"))
            LOGGER.addHandler(handler)
        assignment = Assignment("demo-reliability", "", ())
        analyzer = FailingPlugin()
        registry = AsyncAnalyzerRegistry()
        registry.register(analyzer.analyzer_id, lambda: analyzer)
        backend = BackendService(database, {assignment.assignment_id: assignment}, registry, random_value=random.Random(7).random)
        student = Principal("demo-student", "student", "demo-student")
        teacher = Principal("demo-teacher", "teacher", assignment_ids=(assignment.assignment_id,))
        await backend.start()
        started = perf_counter()
        jobs = {}
        for case in ("transient_recovery", "exhausted", "permanent", "invalid_result", "healthy"):
            source = Submission(1, case, "demo-student", assignment.assignment_id, datetime.now(UTC).isoformat(),
                                "Synthetic reliability fixture", "answer = 42\n", None,
                                AIDeclaration(True, "Codex", "Synthetic demonstration", True))
            await backend.accept(source, student)
            saved = await backend.enqueue(source.submission_id, student, analyzer.analyzer_id, case)
            jobs[case] = saved.job.job_id
        async with asyncio.timeout(15):
            while any([(await backend.get(job_id, student)).job.status not in TERMINAL_STATUSES for job_id in jobs.values()]):
                await asyncio.sleep(0.01)
        cases = {}
        for name, job_id in jobs.items():
            record = await backend.get(job_id, student)
            cases[name] = {"job_id": job_id, "correlation_id": record.correlation_id,
                           "status": record.job.status, "calls": analyzer.calls[name],
                           "attempts": [asdict(item) for item in await backend.attempts(job_id, student)]}
        summary = await backend.summary(teacher)
        assert summary["retries"] == 4 and summary["execution_attempts"] == 9
        assert summary["jobs_by_status"] == {"pending": 0, "running": 0, "succeeded": 2, "failed": 3, "cancelled": 0, "timed_out": 0}
        return {"seed": 7, "retry_policy": asdict(settings.retry), "cases": cases, "summary": summary,
                "wall_seconds": perf_counter() - started, "scope": "synthetic backend with real PostgreSQL, separate temporary schema"}
    finally:
        if backend:
            await backend.close()
        else:
            await database.engine.dispose()
        if handler:
            LOGGER.removeHandler(handler)
            handler.close()
        try:
            assert settings.database_schema.startswith("demo_lr4_")
            async with admin.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA IF EXISTS "{settings.database_schema}" CASCADE'))
        finally:
            await admin.engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = asyncio.run(demonstrate(args.output))
    data = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(data, encoding="utf-8", newline="\n")
    print(data, end="")


if __name__ == "__main__":
    main()
