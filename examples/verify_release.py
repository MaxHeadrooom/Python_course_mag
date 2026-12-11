"""Зафиксировать запуск одногруппником; программа не удостоверяет личность проверяющего."""

import argparse
import json
import platform
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from release_demo import ROOT, demonstrate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tester", required=True, help="Имя или псевдоним проверяющего")
    parser.add_argument("--clean-environment", action="store_true", help="Проверяющий подтверждает новый checkout/окружение")
    parser.add_argument("--config", type=Path, default=ROOT / "data/local/backend.env")
    parser.add_argument("--output", type=Path, default=ROOT / "data/local/peer_verification.json")
    args = parser.parse_args()
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    result = {"checked_at_utc": datetime.now(UTC).isoformat(), "tester_self_reported": args.tester,
              "clean_environment_self_reported": args.clean_environment, "commit": commit,
              "platform": platform.platform(), "python": sys.version, "verification_kind": "person_run_with_self_reported_identity",
              "command": "python examples/verify_release.py --tester <name> --clean-environment",
              "http_demonstration": demonstrate(args.config), "result": "passed"}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"Verification passed; send {args.output.name} back to the author. Tokens and passwords are not included.")


if __name__ == "__main__":
    main()
