"""Создать локальные непрозрачные токены и пароль БД; значения в stdout не выводятся."""

import argparse
import json
import secrets
import socket
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path("data/local"))
    args = parser.parse_args()
    directory = (ROOT / args.directory).resolve()
    # Не записывать локальные секреты в каталог, который может попасть в Git.
    if not directory.is_relative_to(ROOT / "data/local"):
        raise ValueError("configuration directory must be inside data/local")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "backend.env"
    if target.exists():
        print("Local configuration already exists; credentials kept")
        return
    with socket.socket() as connection:
        connection.bind(("127.0.0.1", 0))
        port = connection.getsockname()[1]
        with socket.socket() as api_connection:
            api_connection.bind(("127.0.0.1", 0))
            api_port = api_connection.getsockname()[1]
    password = secrets.token_urlsafe(32)
    tokens = {name: secrets.token_urlsafe(32) for name in ("student", "other_student", "teacher", "other_teacher")}
    principals = {
        tokens["student"]: {"principal_id": "student-000", "role": "student", "student_id": "student-000", "assignment_ids": []},
        tokens["other_student"]: {"principal_id": "student-other", "role": "student", "student_id": "student-other", "assignment_ids": []},
        tokens["teacher"]: {"principal_id": "teacher-squares", "role": "teacher", "student_id": None, "assignment_ids": ["lr2-squares"]},
        tokens["other_teacher"]: {"principal_id": "teacher-unique", "role": "teacher", "student_id": None, "assignment_ids": ["lr2-unique"]},
    }
    (directory / "auth.json").write_text(json.dumps({"tokens": principals}, indent=2) + "\n", encoding="utf-8", newline="\n")
    lines = {
        "SCHOOL_LAB_DB_PASSWORD": password,
        "SCHOOL_LAB_POSTGRES_PORT": str(port),
        "SCHOOL_LAB_API_PORT": str(api_port),
        "SCHOOL_LAB_DATABASE_URL": f"postgresql+asyncpg://school_lab:{password}@127.0.0.1:{port}/school_lab",
        "SCHOOL_LAB_AUTH_FILE": (directory / "auth.json").relative_to(ROOT).as_posix(),
        "SCHOOL_LAB_ASSIGNMENTS_FILE": "data/lr2/assignments.json",
        **{f"SCHOOL_LAB_{key.upper()}_TOKEN": value for key, value in tokens.items()},
    }
    target.write_text("\n".join(f"{key}={value}" for key, value in lines.items()) + "\n", encoding="utf-8", newline="\n")
    print(f"Created ignored {directory.relative_to(ROOT).as_posix()}/backend.env and auth.json; credentials are local only")


if __name__ == "__main__":
    main()
