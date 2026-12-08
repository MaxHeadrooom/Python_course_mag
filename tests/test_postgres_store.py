import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from backend_helpers import catalog
from sqlalchemy import Connection, event, func, inspect, select, update
from sqlalchemy.exc import IntegrityError

from alembic import command
from school_lab.analyzers import AnalysisContext, make_report
from school_lab.backend_service import BackendService
from school_lab.backend_settings import BackendSettings
from school_lab.database import Database, JobRow, ReportRow
from school_lab.job_adapters import AsyncAnalyzerRegistry, ControlledAnalyzer
from school_lab.jobs import JobIssue, JobServiceError
from school_lab.models import Submission
from school_lab.postgres_store import PostgresStore, SubmissionConflict

pytestmark = pytest.mark.postgres


def test_result_transaction_rolls_back_after_report_insert(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        database = Database(pg_settings)
        store = PostgresStore(database)
        context = AnalysisContext(catalog()[submission.assignment_id])
        await store.accept(submission)
        record = await store.enqueue(submission, context, "controlled", "1.0", "student:one", "one", 30)
        await store.claim()
        report = make_report(submission, context, "controlled", "1.0", ())
        inserted = False

        def fail_update(connection: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool) -> None:
            nonlocal inserted
            if statement.startswith("INSERT INTO analysis_reports"):
                inserted = True
            if inserted and statement.startswith("UPDATE analysis_jobs"):
                raise RuntimeError("injected failure after report INSERT")

        event.listen(database.engine.sync_engine, "before_cursor_execute", fail_update)
        try:
            with pytest.raises(RuntimeError, match="injected failure"):
                await store.finish(record.job.job_id, "succeeded", report=report)
        finally:
            event.remove(database.engine.sync_engine, "before_cursor_execute", fail_update)
        assert inserted
        assert (await store.get_job(record.job.job_id)).job.status == "running"
        assert await store.reports(submission.submission_id) == ()
        async with database.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(ReportRow)) == 0
        # Та же попытка после rollback может завершиться корректно.
        result = await store.finish(record.job.job_id, "succeeded", report=report)
        assert result.job.report_id == report.report_id
        assert await store.reports(submission.submission_id) == (report,)
        await database.engine.dispose()
    asyncio.run(scenario())


def test_database_constraints_and_immutable_submission(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        database = Database(pg_settings)
        store = PostgresStore(database)
        await store.accept(submission)
        with pytest.raises(SubmissionConflict):
            await store.accept(replace(submission, code="changed = True\n"))
        assert await store.submission(submission.submission_id) == submission
        context = AnalysisContext(catalog()[submission.assignment_id])
        first = await store.enqueue(submission, context, "controlled", "1.0", "student:one", "key", 30)
        await store.claim()
        with pytest.raises(IntegrityError):
            async with database.sessions.begin() as session:
                await session.execute(update(JobRow).where(JobRow.job_id == first.job.job_id).values(status="succeeded", finished_at=JobRow.started_at))
        assert (await store.get_job(first.job.job_id)).job.status == "running"
        # Обход сервиса всё равно не позволяет обойти UNIQUE(scope, key).
        async with database.sessions() as session:
            original = await session.get(JobRow, first.job.job_id)
            assert original is not None
            values = {column.name: getattr(original, column.name) for column in JobRow.__table__.columns}
        values.update(job_id="duplicate", attempt_no=2)
        with pytest.raises(IntegrityError):
            async with database.sessions.begin() as session:
                session.add(JobRow(**values))
        for changed_context in (AnalysisContext(context.assignment, "2"),):
            with pytest.raises(JobServiceError, match="another payload"):
                await store.enqueue(submission, changed_context, "controlled", "1.0", "student:one", "key", 30)
        other = replace(submission, submission_id="second")
        await store.accept(other)
        with pytest.raises(JobServiceError, match="another payload"):
            await store.enqueue(other, context, "controlled", "1.0", "student:one", "key", 30)
        # У другого principal тот же ключ независим; номер попытки общий для payload.
        second = await store.enqueue(submission, context, "controlled", "1.0", "teacher:one", "key", 30)
        assert second.job.job_id != first.job.job_id and second.job.attempt_no == 2
        await database.engine.dispose()
    asyncio.run(scenario())


def test_restart_recovery_pending_and_exclusive_owner(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        database = Database(pg_settings)
        store = PostgresStore(database)
        context = AnalysisContext(catalog()[submission.assignment_id])
        await store.accept(submission)
        interrupted = await store.enqueue(submission, context, "controlled", "1.0", "student:one", "old", 30)
        await store.claim()
        pending = await store.enqueue(submission, context, "controlled", "1.0", "student:one", "waiting", 30)
        await database.engine.dispose()
        registry = AsyncAnalyzerRegistry()
        registry.register("controlled", ControlledAnalyzer)
        backend = BackendService(Database(pg_settings), catalog(), registry)
        duplicate = BackendService(Database(pg_settings), catalog(), registry)
        await backend.start()
        try:
            assert backend.recovered_interrupted == 1
            old = (await backend.store.get_job(interrupted.job.job_id)).job
            assert old.status == "failed" and old.error == JobIssue("interrupted", "server interrupted before result commit")
            assert old.attempt_no == 1
            with pytest.raises(JobServiceError, match="One backend"):
                await duplicate.start()
            async with asyncio.timeout(10):
                while (await backend.store.get_job(pending.job.job_id)).job.status != "succeeded":
                    await asyncio.sleep(0.01)
            assert (await backend.store.get_job(pending.job.job_id)).job.attempt_no == 2
        finally:
            await duplicate.close()
            await backend.close()
        again = BackendService(Database(pg_settings), catalog(), registry)
        await again.start()
        try:
            assert again.recovered_interrupted == 0
            assert (await again.store.get_job(interrupted.job.job_id)).job == old
            assert len(await again.store.reports(submission.submission_id)) == 1
        finally:
            await again.close()
    asyncio.run(scenario())


def test_alembic_round_trip_matches_metadata(pg_settings: BackendSettings) -> None:
    async def scenario() -> None:
        database = Database(pg_settings)
        config = Config(str(Path(__file__).parent.parent / "alembic.ini"))

        def round_trip(connection: Connection) -> None:
            config.attributes["connection"] = connection
            command.check(config)
            command.downgrade(config, "base")
            assert not ({"submissions", "analysis_jobs", "analysis_reports"} & set(inspect(connection).get_table_names()))
            command.upgrade(config, "head")
            command.check(config)
        try:
            async with database.engine.begin() as connection:
                await connection.run_sync(round_trip)
        finally:
            await database.engine.dispose()
    asyncio.run(scenario())
