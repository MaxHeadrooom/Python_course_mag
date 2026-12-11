import asyncio
import secrets
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any, cast

import httpx

from school_lab.api import create_app
from school_lab.auth import Principal, TestAuthAdapter
from school_lab.backend_service import BackendService
from school_lab.backend_settings import BackendSettings
from school_lab.job_adapters import AsyncAnalyzerRegistry
from school_lab.jobs import TERMINAL_STATUSES
from school_lab.models import Assignment


def auth_fixture() -> tuple[TestAuthAdapter, dict[str, str], dict[str, Principal]]:
    principals = {
        "student": Principal("student", "student", "student-001"),
        "other_student": Principal("other-student", "student", "student-other"),
        "teacher": Principal("teacher", "teacher", assignment_ids=("assignment-01",)),
        "second_teacher": Principal("second-teacher", "teacher", assignment_ids=("assignment-01",)),
        "other_teacher": Principal("other-teacher", "teacher", assignment_ids=("assignment-other",)),
    }
    tokens = {name: secrets.token_urlsafe(24) for name in principals}
    return TestAuthAdapter({tokens[name]: actor for name, actor in principals.items()}), tokens, principals


def headers(tokens: dict[str, str], name: str = "student") -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens[name]}"}


def catalog() -> dict[str, Assignment]:
    return {name: Assignment(name, "import os\n", ()) for name in ("assignment-01", "assignment-other")}


@asynccontextmanager
async def api_client(
    settings: BackendSettings, auth: TestAuthAdapter, *, assignments: Mapping[str, Assignment] | None = None,
    registry: AsyncAnalyzerRegistry | None = None,
) -> AsyncIterator[tuple[httpx.AsyncClient, BackendService]]:
    app = create_app(settings, auth=auth, assignments=assignments or catalog(), registry=registry)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client, cast(BackendService, app.state.backend)


async def wait_job(client: httpx.AsyncClient, job_id: str, auth_headers: dict[str, str]) -> dict[str, Any]:
    async with asyncio.timeout(15):
        while True:
            response = await client.get(f"/jobs/{job_id}", headers=auth_headers)
            assert response.status_code == 200, response.text
            data = response.json()
            if data["status"] in TERMINAL_STATUSES:
                return cast(dict[str, Any], data)
            await asyncio.sleep(0.01)
