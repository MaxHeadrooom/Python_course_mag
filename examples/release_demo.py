"""HTTP-сценарий ЛР4: сдача, анализ, два ручных решения и публичная обратная связь."""

import argparse
import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent


def read_local_config(path: Path) -> dict[str, str]:
    # Генератор пишет только KEY=value без shell-подстановок и кавычек.
    return {key: value for line in path.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#") for key, _, value in [line.partition("=")]}


def demonstrate(config_file: Path, base_url: str | None = None) -> dict[str, Any]:
    config = read_local_config(config_file)
    base = base_url or f"http://127.0.0.1:{config.get('SCHOOL_LAB_API_PORT', '8000')}"

    def request(method: str, path: str, actor: str = "STUDENT", payload: dict[str, Any] | None = None) -> tuple[int, Any]:
        token = config[f"SCHOOL_LAB_{actor}_TOKEN"]
        data = json.dumps(payload).encode() if payload is not None else None
        req = Request(base + path, data=data, method=method,
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=15) as response:
                return response.status, json.loads(response.read())
        except HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def expect(method: str, path: str, status: int, actor: str = "STUDENT", payload: dict[str, Any] | None = None) -> Any:
        actual, body = request(method, path, actor, payload)
        if actual != status:
            raise RuntimeError(f"HTTP demonstration: expected {status}, got {actual} at {path}")
        return body

    expect("GET", "/live", 200)
    expect("GET", "/ready", 200)
    source_id = f"release-demo-{uuid.uuid4().hex}"
    analysis_key = f"release-demo:{source_id}"
    source = {
        "schema_version": 1, "submission_id": source_id, "student_id": "student-000",
        "assignment_id": "lr2-squares", "submitted_at": datetime.now(UTC).isoformat(),
        "text": "Синтетическое решение для демонстрации ручного разбора.",
        "code": "def solve(values):\n    return sum(x * x for x in values if x >= 0)\n",
        "template_id": None,
        "ai_declaration": {"used": True, "tool": "Codex", "purpose": "Synthetic demonstration", "verified_by_student": True},
    }
    expect("POST", "/submissions", 201, payload=source)
    job = expect("POST", f"/submissions/{source_id}/analysis", 202, payload={"idempotency_key": analysis_key})
    deadline = time.monotonic() + 30
    while True:
        job = expect("GET", f"/jobs/{job['job_id']}", 200)
        if job["status"] == "succeeded":
            break
        if job["status"] in {"failed", "cancelled", "timed_out"} or time.monotonic() > deadline:
            raise RuntimeError("Demonstration analysis did not succeed")
        time.sleep(0.02)
    report_id = job["report_id"]
    path = f"/reports/{report_id}"
    report = expect("GET", path, 200, "TEACHER")
    assert "outcome" not in report
    assert expect("GET", path + "/decisions", 200, "TEACHER") == []
    expect("POST", path + "/decisions", 403, payload={"outcome": "no_issue", "rationale": "student cannot decide"})
    expect("POST", path + "/decisions", 404, "OTHER_TEACHER", {"outcome": "no_issue", "rationale": "foreign assignment"})
    expect("POST", path + "/decisions", 422, "TEACHER", {"outcome": "policy_violation", "rationale": " "})
    first_payload = {"decision_id": str(uuid.uuid4()), "outcome": "needs_clarification", "rationale": "INTERNAL_SYNTHETIC_REVIEW_NOTE",
                     "feedback": "Поясните выбранный алгоритм"}
    first = expect("POST", path + "/decisions", 201, "TEACHER", first_payload)
    assert expect("POST", path + "/decisions", 200, "TEACHER", first_payload) == first
    second = expect("POST", path + "/decisions", 201, "TEACHER", {
        "decision_id": str(uuid.uuid4()), "outcome": "no_issue", "rationale": "Синтетическое пояснение проверено вручную",
        "feedback": "Работа принята после пояснения",
    })
    assert first["decision_id"] != second["decision_id"]
    assert expect("GET", path + "/decisions", 200, "TEACHER") == [first, second]
    published = expect("GET", path + "/feedback", 200)
    assert len(published) == 2
    assert "INTERNAL_SYNTHETIC_REVIEW_NOTE" not in json.dumps(published)
    assert all("rationale" not in item and "teacher_id" not in item for item in published)
    assert expect("GET", path, 200) == report
    expect("GET", path + "/decisions", 403)
    for actor in ("OTHER_STUDENT", "OTHER_TEACHER"):
        expect("GET", path, 404, actor)
        expect("GET", path + "/feedback", 404, actor)
    replay = expect("POST", f"/submissions/{source_id}/analysis", 202, payload={"idempotency_key": analysis_key})
    assert replay["job_id"] == job["job_id"]
    return {
        "checked_at_utc": datetime.now(UTC).isoformat(), "real_http": True,
        "submission_id": source_id, "job_id": job["job_id"], "report_id": report_id,
        "analysis_status": job["status"], "ai_declaration_submitted": True,
        "analyzer_created_decisions": 0, "manual_decisions": 2,
        "outcomes": [item["outcome"] for item in published],
        "decision_replay": "same decision", "analysis_replay": "same job",
        "student_reads_report": True, "private_rationale_hidden": True,
        "foreign_report": 404, "foreign_decision": 404, "student_decision": 403,
        "blank_violation_rationale": 422,
        "decision_ids": [first["decision_id"], second["decision_id"]],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "data/local/backend.env")
    parser.add_argument("--base-url")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = demonstrate(args.config, args.base_url)
    data = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(data, encoding="utf-8", newline="\n")
    print(data, end="")


if __name__ == "__main__":
    main()
