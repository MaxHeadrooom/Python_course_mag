import asyncio
import os
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from alembic.config import Config
from dotenv import load_dotenv
from sqlalchemy import Connection, text

from alembic import command
from school_lab.backend_settings import BackendSettings
from school_lab.database import Database
from school_lab.models import AIDeclaration, Submission
from school_lab.repository import InMemorySubmissionRepository
from school_lab.service import SubmissionService


@pytest.fixture
def submission() -> Submission:
    return Submission(
        schema_version=1,
        submission_id="sub-001",
        student_id="student-001",
        assignment_id="assignment-01",
        submitted_at="2026-09-01T10:01:00+03:00",
        text="Учебное решение с пояснением алгоритма.",
        code="def solve(values):\n    return sum(x * x for x in values if x >= 0)\n",
        template_id="template-01",
        ai_declaration=AIDeclaration(
            used=False, tool=None, purpose=None, verified_by_student=True
        ),
    )


@pytest.fixture
def repo() -> InMemorySubmissionRepository:
    return InMemorySubmissionRepository()


@pytest.fixture
def service(repo: InMemorySubmissionRepository) -> SubmissionService:
    return SubmissionService(repo)


@pytest.fixture
def pg_settings(tmp_path: Path) -> Iterator[BackendSettings]:
    root = Path(__file__).parent.parent
    load_dotenv(root / "data/local/backend.env", override=False)
    url = os.environ.get("SCHOOL_LAB_TEST_DATABASE_URL") or os.environ.get("SCHOOL_LAB_DATABASE_URL")
    if not url:
        pytest.skip("PostgreSQL not configured; run examples/setup_backend.py and docker compose")
    settings = BackendSettings(url, auth_file=tmp_path / "unused-auth.json",
                               database_schema=f"test_lr3_{uuid.uuid4().hex}")

    async def prepare() -> None:
        admin = Database(replace(settings, database_schema="public"))
        try:
            async with admin.engine.begin() as connection:
                await connection.execute(text(f'CREATE SCHEMA "{settings.database_schema}"'))
        finally:
            await admin.engine.dispose()
        database = Database(settings)
        try:
            async with database.engine.begin() as connection:
                def upgrade(sync_connection: Connection) -> None:
                    config = Config(str(root / "alembic.ini"))
                    config.attributes["connection"] = sync_connection
                    command.upgrade(config, "head")
                await connection.run_sync(upgrade)
        finally:
            await database.engine.dispose()

    async def cleanup() -> None:
        assert settings.database_schema.startswith("test_lr3_")
        admin = Database(replace(settings, database_schema="public"))
        try:
            async with admin.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{settings.database_schema}" CASCADE'))
        finally:
            await admin.engine.dispose()

    try:
        asyncio.run(prepare())
        yield settings
    finally:
        asyncio.run(cleanup())
