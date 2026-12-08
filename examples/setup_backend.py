"""Создать локальные непрозрачные токены и пароль БД; значения в stdout не выводятся."""

import json
import secrets
import socket
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    directory = ROOT / "data/local"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "backend.env"
    if target.exists():
        print("Local configuration already exists; credentials kept")
        return
    with socket.socket() as connection:
        connection.bind(("127.0.0.1", 0))
        port = connection.getsockname()[1]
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
        "SCHOOL_LAB_DATABASE_URL": f"postgresql+asyncpg://school_lab:{password}@127.0.0.1:{port}/school_lab",
        "SCHOOL_LAB_AUTH_FILE": "data/local/auth.json",
        "SCHOOL_LAB_ASSIGNMENTS_FILE": "data/lr2/assignments.json",
        **{f"SCHOOL_LAB_{key.upper()}_TOKEN": value for key, value in tokens.items()},
    }
    target.write_text("\n".join(f"{key}={value}" for key, value in lines.items()) + "\n", encoding="utf-8", newline="\n")
    print("Created ignored data/local/backend.env and auth.json; credentials are local only")


if __name__ == "__main__":
    main()
