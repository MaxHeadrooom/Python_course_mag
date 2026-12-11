"""Проверить Compose-релиз, его перезапуск, секреты и Linux-тесты."""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any
from urllib.request import Request, urlopen

from check_lr3 import passed

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "examples"))
from release_demo import demonstrate, read_local_config

from school_lab.hashing import stable_hash


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("data/local/release-check/backend.env"))
    parser.add_argument("--project", default="school-lab-release-check")
    args = parser.parse_args()
    config = read_local_config(ROOT / args.config)
    secrets = [value for key, value in config.items() if "PASSWORD" in key or key.endswith("_TOKEN")]
    commands: list[list[str]] = []

    def run(command: list[str]) -> str:
        commands.append(command)
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
        safe_output = result.stdout + result.stderr
        for secret in secrets:
            safe_output = safe_output.replace(secret, "<redacted>")
        if result.returncode:
            print(safe_output, flush=True)
            raise RuntimeError(f"release command failed: {command[0]}, exit {result.returncode}")
        return result.stdout

    compose = ["docker", "compose", "--env-file", str(args.config), "-p", args.project]
    started = perf_counter()
    run([*compose, "build", "api", "tests"])
    run([*compose, "up", "-d", "--wait", "api"])
    demo = demonstrate(ROOT / args.config)
    base = f"http://127.0.0.1:{config.get('SCHOOL_LAB_API_PORT', '8000')}"

    def get(path: str, actor: str = "TEACHER") -> Any:
        req = Request(base + path, headers={"Authorization": f"Bearer {config[f'SCHOOL_LAB_{actor}_TOKEN']}"})
        with urlopen(req, timeout=15) as response:
            return json.loads(response.read())

    path = f"/reports/{demo['report_id']}"
    decisions = get(path + "/decisions")
    report = get(path)
    published = get(path + "/feedback", "STUDENT")
    container_id = run([*compose, "ps", "-q", "api"]).strip()
    old_pid = run(["docker", "inspect", "--format", "{{.State.Pid}}", container_id]).strip()
    run([*compose, "restart", "api"])
    run([*compose, "up", "-d", "--wait", "api"])
    new_pid = run(["docker", "inspect", "--format", "{{.State.Pid}}", container_id]).strip()
    assert old_pid != new_pid
    assert get(path) == report
    assert get(path + "/decisions") == decisions
    assert get(path + "/feedback", "STUDENT") == published
    logs = run([*compose, "logs", "--no-color", "api"])
    assert not any(secret in logs for secret in secrets)
    assert "INTERNAL_SYNTHETIC_REVIEW_NOTE" not in logs
    linux_tests = passed(run([*compose, "--profile", "checks", "run", "--rm", "tests"]))
    code = (
        "import json,os,platform,pathlib,school_lab; from importlib.metadata import version; from school_lab.hashing import stable_hash; "
        "root=pathlib.Path(school_lab.__file__).parent; "
        "assert not pathlib.Path('/app/data/local').exists(); assert not any(k.startswith('SCHOOL_LAB_') for k in os.environ); "
        "print(json.dumps({'python':platform.python_version(),'uid':os.getuid(),'version':version('school-lab'), "
        "'source_hash':stable_hash({'src/school_lab/'+p.name:p.read_text(encoding='utf-8') for p in root.glob('*.py')})}))"
    )
    runtime = json.loads(run(["docker", "run", "--rm", "--entrypoint", "python", "school-lab:1.0.0", "-c", code]))
    assert runtime["uid"] == 10001 and runtime["version"] == "1.0.0"
    host_hash = stable_hash({path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8") for path in sorted((ROOT / "src/school_lab").glob("*.py"))})
    assert runtime["source_hash"] == host_hash
    run(["docker", "run", "--rm", "--entrypoint", "python", "school-lab:1.0.0", "-m", "pip", "check"])
    image = run(["docker", "image", "inspect", "--format", "{{.Id}}", "school-lab:1.0.0"]).strip()
    result = {"checked_at_utc": datetime.now(UTC).isoformat(), "verification_kind": "automated",
              "fresh_compose_project": args.project, "linux_tests": linux_tests, "no_skips": True,
              "runtime": runtime, "image_id": image, "history_after_api_restart": "same report, decisions and feedback",
              "api_pid_changed": True, "secrets_in_api_logs": False, "local_config_in_image": False,
              "wall_seconds": perf_counter() - started, "demo": demo, "commands": commands,
              "external_person_verification": "pending; this automated run is not another person's check"}
    output = ROOT / "docs/lr4/container_validation.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"linux_tests": linux_tests, "restart": "passed", "image_source_hash": "matches", "secrets": "not found"}))


if __name__ == "__main__":
    main()
