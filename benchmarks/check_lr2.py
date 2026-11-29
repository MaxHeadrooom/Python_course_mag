"""Проверки проекта и установка без -e. Результат -> docs/lr2/validation.json."""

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
        [sys.executable, *args], cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    print(result.stdout, end="")
    if result.returncode:
        print(result.stderr, end="")
        raise RuntimeError(f"check failed: {args}")
    return result.stdout


def main() -> None:
    output = run(["-m", "pytest", "-q"])
    matched = re.search(r"(\d+) passed", output)
    if matched is None:
        raise RuntimeError("pytest did not report successful tests")
    run(["-m", "mypy", "src", "tests", "benchmarks"])
    run(["-m", "ruff", "check", "."])
    with tempfile.TemporaryDirectory(prefix="lr2-package-") as tmp:
        target = Path(tmp) / "installed"
        run(
            [
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--no-build-isolation",
                "--no-index",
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
            cwd=Path(tmp),
            env=env,
        )
        run(["-m", "pytest", "-q", str(ROOT / "tests")], cwd=Path(tmp), env=env)
    path = ROOT / "docs" / "lr2" / "validation.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "tests": int(matched.group(1)),
                "pytest": "passed",
                "mypy": "passed",
                "ruff": "passed",
                "non_editable_install": "passed",
                "interpreter": sys.version,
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
