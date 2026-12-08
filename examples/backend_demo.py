"""Два запуска реального HTTP-сервера: сохранённый результат читается после рестарта."""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

import httpx
from dotenv import dotenv_values

from school_lab.models import AIDeclaration, Submission

ROOT = Path(__file__).resolve().parent.parent


@contextmanager
def server(port: int, log: IO[str]) -> Iterator[httpx.Client]:
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "school_lab.api:create_app", "--factory", "--host", "127.0.0.1", "--port", str(port), "--workers", "1"],
        cwd=ROOT, stdout=log, stderr=log,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
            deadline = time.monotonic() + 15
            while True:
                try:
                    if client.get("/health").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("Demo server did not start; check PostgreSQL and migrations")
                time.sleep(0.05)
            yield client
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    config = dotenv_values(ROOT / "data/local/backend.env")
    token = config.get("SCHOOL_LAB_STUDENT_TOKEN")
    other_token = config.get("SCHOOL_LAB_OTHER_TEACHER_TOKEN")
    if not token or not other_token:
        raise RuntimeError("Run examples/setup_backend.py first")
    auth = {"Authorization": f"Bearer {token}"}
    foreign_auth = {"Authorization": f"Bearer {other_token}"}
    with socket.socket() as connection:
        connection.bind(("127.0.0.1", 0))
        port = connection.getsockname()[1]
    source = Submission(1, f"lr3-demo-{uuid.uuid4().hex}", "student-000", "lr2-squares",
                        datetime.now(UTC).isoformat(), "Synthetic demonstration", "answer = 42\n", None,
                        AIDeclaration(True, "Codex", "Synthetic demo", True))
    path = f"/submissions/{source.submission_id}"
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as log:
        with server(port, log) as client:
            accepted = client.post("/submissions", json=asdict(source), headers=auth)
            assert accepted.status_code == 201
            response = client.post(path + "/analysis", json={"idempotency_key": "demo"}, headers=auth)
            assert response.status_code == 202
            job_id = response.json()["job_id"]
            deadline = time.monotonic() + 15
            while True:
                result = client.get(f"/jobs/{job_id}", headers=auth).json()
                if result["status"] == "succeeded":
                    break
                if result["status"] in {"failed", "cancelled", "timed_out"} or time.monotonic() > deadline:
                    raise RuntimeError("Demo analysis did not succeed")
                time.sleep(0.02)
            reports = client.get(path + "/reports", headers=auth).json()
            assert len(reports) == 1 and reports[0]["report_id"] == result["report_id"]
            assert client.get(path + "/reports", headers=foreign_auth).status_code == 404
        with server(port, log) as client:
            assert client.get(f"/jobs/{job_id}", headers=auth).json() == result
            assert client.get(path + "/reports", headers=auth).json() == reports
            repeat = client.post(path + "/analysis", json={"idempotency_key": "demo"}, headers=auth)
            assert repeat.status_code == 202 and repeat.json()["job_id"] == job_id
    summary = {"real_http": True, "server_processes": 2, "submit": 201, "enqueue": 202,
               "status": result["status"], "report_count": len(reports), "foreign_teacher": 404,
               "history_after_restart": "same job and report", "idempotency_after_restart": "same job",
               "submission_id": source.submission_id, "job_id": job_id, "report_id": result["report_id"]}
    text = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8", newline="\n")
    print(text, end="")


if __name__ == "__main__":
    main()
