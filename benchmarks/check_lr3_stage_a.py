"""Проверки ЛР 3 А с сохранением результатов отдельно от артефактов ЛР 2."""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(args: list[str], cwd: Path = ROOT, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        [sys.executable, *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    print(result.stdout, end="", flush=True)
    if result.returncode:
        print(result.stderr, end="", flush=True)
        raise RuntimeError(f"check failed: {args}")
    return result.stdout


def main() -> None:
    output = run(["-m", "pytest", "-q"])
    matched = re.search(r"(\d+) passed", output)
    if matched is None:
        raise RuntimeError("pytest did not report completed tests")
    run(["-m", "mypy", "src", "tests", "benchmarks", "examples"])
    run(["-m", "ruff", "check", "."])
    with tempfile.TemporaryDirectory(prefix="lr3-stage-a-package-") as temporary:
        target = Path(temporary) / "installed"
        run(
            [
                "-m",
                "pip",
                "install",
                "--no-index",
                "--no-deps",
                "--no-build-isolation",
                "--target",
                str(target),
                str(ROOT),
            ]
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = str(target)
        run(
            [
                "-c",
                "import pathlib, school_lab; "
                "assert pathlib.Path(school_lab.__file__).resolve().is_relative_to(pathlib.Path("
                + repr(str(target))
                + "))",
            ],
            cwd=Path(temporary),
            env=env,
        )
        run(["-m", "pytest", "-q", str(ROOT / "tests")], cwd=Path(temporary), env=env)
    target_file = ROOT / "docs/lr3_stage_a/validation.json"
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_text(
        json.dumps(
            {
                "tests": int(matched.group(1)),
                "pytest": "passed",
                "mypy": "passed",
                "ruff": "passed",
                "non_editable_install": "passed",
                "installed_package_tests": "passed",
                "python": sys.version,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )


if __name__ == "__main__":
    main()
