import asyncio
import uuid
from dataclasses import FrozenInstanceError, asdict, replace
from datetime import UTC, datetime

import pytest
from backend_helpers import api_client, auth_fixture, headers, wait_job
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from school_lab.backend_settings import BackendSettings
from school_lab.database import DecisionRow
from school_lab.models import Submission, TeacherDecision


def test_decision_is_immutable_and_requires_human_reason() -> None:
    decision = TeacherDecision("id", "report", "teacher", "no_issue", "", "2026-12-11T00:00:00Z")
    with pytest.raises(FrozenInstanceError):
        decision.outcome = "policy_violation"  # type: ignore[misc]
    with pytest.raises(ValueError, match="requires rationale"):
        replace(decision, outcome="policy_violation", rationale=" \t\n\u2003")


@pytest.mark.postgres
def test_human_decision_history_feedback_and_restart(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        async with api_client(pg_settings, auth) as (client, backend):
            await client.post("/submissions", json=asdict(submission), headers=headers(tokens))
            queued = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"idempotency_key": "human-review"}, headers=headers(tokens))
            job = await wait_job(client, queued.json()["job_id"], headers(tokens))
            report_id = job["report_id"]
            before = (await client.get(f"/reports/{report_id}", headers=headers(tokens, "teacher"))).json()
            assert "outcome" not in before
            assert (await client.get(f"/reports/{report_id}/decisions", headers=headers(tokens, "teacher"))).json() == []
            async with backend.database.sessions() as session:
                assert await session.scalar(select(func.count()).select_from(DecisionRow)) == 0
            first = await client.post(f"/reports/{report_id}/decisions", json={"outcome": "needs_clarification", "rationale": "INTERNAL_REVIEW_NOTE", "feedback": "Поясните выбранный алгоритм"}, headers=headers(tokens, "teacher"))
            assert first.status_code == 201 and first.json()["teacher_id"] == "teacher"
            second = await client.post(f"/reports/{report_id}/decisions", json={"outcome": "no_issue", "rationale": "Пояснение проверено", "feedback": "Работа принята"}, headers=headers(tokens, "second_teacher"))
            assert second.status_code == 201 and second.json()["teacher_id"] == "second-teacher"
            assert first.json()["decision_id"] != second.json()["decision_id"]
            history = (await client.get(f"/reports/{report_id}/decisions", headers=headers(tokens, "teacher"))).json()
            assert history == [first.json(), second.json()]
            published = await client.get(f"/reports/{report_id}/feedback", headers=headers(tokens))
            assert published.status_code == 200 and "INTERNAL_REVIEW_NOTE" not in published.text
            assert all("rationale" not in item and "teacher_id" not in item for item in published.json())
            assert [item["feedback"] for item in published.json()] == ["Поясните выбранный алгоритм", "Работа принята"]
            assert (await client.get(f"/reports/{report_id}", headers=headers(tokens))).json() == before
            assert await backend.store.submission(submission.submission_id) == submission
            assert (await client.get(f"/reports/{report_id}/decisions", headers=headers(tokens))).status_code == 403
        async with api_client(pg_settings, auth) as (client, _):
            assert (await client.get(f"/reports/{report_id}/decisions", headers=headers(tokens, "teacher"))).json() == history
            assert (await client.get(f"/reports/{report_id}/feedback", headers=headers(tokens))).json() == published.json()
    asyncio.run(scenario())


@pytest.mark.postgres
def test_decision_authorization_validation_and_database_guard(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        async with api_client(pg_settings, auth) as (client, backend):
            await client.post("/submissions", json=asdict(submission), headers=headers(tokens))
            queued = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"idempotency_key": "one"}, headers=headers(tokens))
            report_id = (await wait_job(client, queued.json()["job_id"], headers(tokens)))["report_id"]
            route = f"/reports/{report_id}"
            payload = {"outcome": "policy_violation", "rationale": "Основания проверены вручную", "feedback": "Обратитесь к преподавателю"}
            assert (await client.post(route + "/decisions", json=payload)).status_code == 401
            assert (await client.post(route + "/decisions", json=payload, headers=headers(tokens))).status_code == 403
            for name in ("other_student", "other_teacher"):
                for suffix in ("", "/decisions", "/feedback"):
                    denied = await client.get(route + suffix, headers=headers(tokens, name))
                    absent = await client.get("/reports/missing" + suffix, headers=headers(tokens, name))
                    assert denied.status_code == absent.status_code == 404
                    assert denied.json() == absent.json()
                assert (await client.post(route + "/decisions", json=payload, headers=headers(tokens, name))).status_code == 404
            for invalid in ({**payload, "rationale": " \t\n\u2003"}, {**payload, "teacher_id": "spoof"}, {**payload, "score": 1},
                            {**payload, "outcome": "automatic_violation"}, {**payload, "decision_id": "invalid"}):
                assert (await client.post(route + "/decisions", json=invalid, headers=headers(tokens, "teacher"))).status_code == 422
            valid = await client.post(route + "/decisions", json=payload, headers=headers(tokens, "teacher"))
            assert valid.status_code == 201
            async with backend.database.sessions() as session:
                assert await session.scalar(select(func.count()).select_from(DecisionRow)) == 1
            with pytest.raises(IntegrityError, match="ck_decision_rationale"):
                async with backend.database.sessions.begin() as session:
                    session.add(DecisionRow(decision_id=str(uuid.uuid4()), report_id=report_id, teacher_id="teacher", outcome="policy_violation",
                                            rationale=" \t\n", feedback="", created_at=datetime.now(UTC)))
    asyncio.run(scenario())


@pytest.mark.postgres
def test_concurrent_repeated_decision_is_idempotent(pg_settings: BackendSettings, submission: Submission) -> None:
    async def scenario() -> None:
        auth, tokens, _ = auth_fixture()
        async with api_client(pg_settings, auth) as (client, backend):
            await client.post("/submissions", json=asdict(submission), headers=headers(tokens))
            queued = await client.post(f"/submissions/{submission.submission_id}/analysis", json={"idempotency_key": "one"}, headers=headers(tokens))
            report_id = (await wait_job(client, queued.json()["job_id"], headers(tokens)))["report_id"]
            payload = {"decision_id": str(uuid.uuid4()), "outcome": "no_issue", "rationale": "Проверено", "feedback": "Работа принята"}
            responses = await asyncio.gather(*(client.post(f"/reports/{report_id}/decisions", json=payload, headers=headers(tokens, "teacher")) for _ in range(10)))
            assert sum(response.status_code == 201 for response in responses) == 1
            assert sum(response.status_code == 200 for response in responses) == 9
            assert all(response.json() == responses[0].json() for response in responses)
            conflict = await client.post(f"/reports/{report_id}/decisions", json={**payload, "outcome": "needs_clarification"}, headers=headers(tokens, "teacher"))
            assert conflict.status_code == 409
            assert len(await backend.store.decisions(report_id)) == 1
    asyncio.run(scenario())
