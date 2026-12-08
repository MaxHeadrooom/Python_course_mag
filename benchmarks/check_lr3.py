"""Полная проверка ЛР3, включая реальный PostgreSQL и установленный wheel."""

import asyncio
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from check_lr3_stage_a import ROOT, run
from dotenv import load_dotenv
from sqlalchemy import text

from school_lab.backend_settings import BackendSettings
from school_lab.database import Database


async def postgres_version() -> str:
    database = Database(BackendSettings.from_env())
    try:
        async with database.engine.connect() as connection:
            return str(await connection.scalar(text("SHOW server_version")))
    finally:
        await database.engine.dispose()


def passed(output: str) -> int:
    matched = re.search(r"(\d+) passed", output)
    if matched is None or re.search(r"\d+ (?:failed|skipped|error)", output):
        raise RuntimeError("all tests must pass without PostgreSQL skips")
    return int(matched.group(1))


def main() -> None:
    load_dotenv(ROOT / "data/local/backend.env", override=False)
    pg_version = asyncio.run(postgres_version())
    run(["-m", "alembic", "upgrade", "head"])
    run(["-m", "alembic", "check"])
    count = passed(run(["-m", "pytest", "-q"]))
    run(["-m", "mypy", "src", "tests", "benchmarks", "examples"])
    run(["-m", "ruff", "check", "."])
    with tempfile.TemporaryDirectory(prefix="lr3-package-") as temporary:
        target = Path(temporary) / "installed"
        run(["-m", "pip", "install", "--no-index", "--no-deps", "--no-build-isolation", "--target", str(target), str(ROOT)])
        env = os.environ.copy()
        env["PYTHONPATH"] = str(target)
        run(["-c", "import pathlib, school_lab; assert pathlib.Path(school_lab.__file__).resolve().is_relative_to(pathlib.Path(" + repr(str(target)) + "))"], cwd=Path(temporary), env=env)
        installed_count = passed(run(["-m", "pytest", "-q", str(ROOT / "tests")], cwd=Path(temporary), env=env))
        assert installed_count == count
    result = {
        "checked_at_utc": datetime.now(UTC).isoformat(),
        "tests": count, "installed_package_tests": installed_count,
        "postgres_integration": "passed, no skips", "alembic_upgrade_and_check": "passed",
        "mypy": "passed", "ruff": "passed", "non_editable_install": "passed",
        "python": sys.version, "postgresql": pg_version,
        "dependencies": {name: version(name) for name in ("fastapi", "sqlalchemy", "alembic", "asyncpg", "uvicorn", "httpx", "psutil")},
    }
    output = ROOT / "docs/lr3/validation.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
