"""Проверки ЛР4 А с реальной PostgreSQL и установленным wheel; без пропусков."""

import asyncio
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from xml.etree import ElementTree

from check_lr3 import passed, postgres_version
from check_lr3_stage_a import ROOT, run
from dotenv import load_dotenv

from school_lab.hashing import stable_hash


def main() -> None:
    load_dotenv(ROOT / "data/local/backend.env", override=False)
    pg_version = asyncio.run(postgres_version())
    run(["-m", "alembic", "upgrade", "head"])
    run(["-m", "alembic", "check"])
    started = perf_counter()
    with tempfile.TemporaryDirectory(prefix="lr4-stage-a-check-") as temporary:
        junit = Path(temporary) / "results.xml"
        count = passed(run(["-m", "pytest", "-q", "--tb=short", f"--junitxml={junit}"]))
        suite = ElementTree.parse(junit)
        experiments = [{"test": item.attrib["name"], "module": item.attrib["classname"],
                        "seconds": float(item.attrib["time"]), "result": "passed"}
                       for item in suite.iter("testcase") if "reliability" in item.attrib["classname"]]
        run(["-m", "mypy", "src", "tests", "benchmarks", "examples"])
        run(["-m", "ruff", "check", "."])
        target = Path(temporary) / "installed"
        run(["-m", "pip", "install", "--no-index", "--no-deps", "--no-build-isolation", "--target", str(target), str(ROOT)])
        env = os.environ.copy()
        env["PYTHONPATH"] = str(target)
        run(["-c", "import pathlib, school_lab; assert pathlib.Path(school_lab.__file__).resolve().is_relative_to(pathlib.Path(" + repr(str(target)) + "))"], cwd=Path(temporary), env=env)
        installed_count = passed(run(["-m", "pytest", "-q", "--tb=short", str(ROOT / "tests")], cwd=Path(temporary), env=env))
        assert installed_count == count
    sources = sorted((ROOT / "src/school_lab").glob("*.py"))
    result = {
        "checked_at_utc": datetime.now(UTC).isoformat(), "tests": count,
        "installed_package_tests": installed_count, "postgres_integration": "passed, no skips",
        "alembic_upgrade_and_check": "passed", "mypy": "passed", "ruff": "passed",
        "non_editable_install": "passed", "python": sys.version, "postgresql": pg_version,
        "wall_seconds": perf_counter() - started, "experiments": experiments,
        "source_hash": stable_hash({str(path.relative_to(ROOT)): path.read_text(encoding="utf-8") for path in sources}),
    }
    output = ROOT / "docs/lr4_stage_a/validation.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
