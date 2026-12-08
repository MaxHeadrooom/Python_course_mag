from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from functools import partial
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from .app import build_application
from .auth import Principal, TestAuthAdapter
from .backend_service import BackendService
from .backend_settings import BackendSettings
from .corpus import load_assignments
from .database import Database
from .errors import SubmissionError
from .job_adapters import AsyncAnalyzer, AsyncAnalyzerRegistry, ProcessAnalyzerAdapter
from .jobs import TERMINAL_STATUSES, JobIssue, JobServiceError, JobStatus
from .models import AnalysisReport, Assignment
from .postgres_store import SavedJob
from .schemas import SubmissionIn
from .service import Acceptance


class AnalysisRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    analyzer_id: str = Field(default="length", min_length=1, max_length=100, pattern=r".*\S.*")
    idempotency_key: str = Field(min_length=1, max_length=200, pattern=r".*\S.*")
    config_version: str = Field(default="1", min_length=1, max_length=100, pattern=r".*\S.*")
    timeout_seconds: float | None = Field(default=None, gt=0)


class JobResponse(BaseModel):
    job_id: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    analyzer_version: str
    config_hash: str
    status: JobStatus
    attempt_no: int
    created_at: str
    timeout_seconds: float
    started_at: str | None
    finished_at: str | None
    report_id: str | None
    error: JobIssue | None
    cancel_requested: bool


PUBLIC_ERRORS = {
    "analysis_error": "Analysis failed",
    "worker_error": "Analysis worker failed",
    "invalid_report": "Analyzer returned an invalid report",
    "timeout": "Analysis timeout",
    "cancelled": "Analysis cancelled",
    "interrupted": "Execution interrupted by server restart",
    "persistence_error": "Result could not be saved",
    "config_incompatible": "Saved analyzer version unavailable",
}


def public_job(record: SavedJob) -> JobResponse:
    job = record.job
    if job.error is not None:
        job = replace(job, error=JobIssue(job.error.code, PUBLIC_ERRORS.get(job.error.code, "Analysis failed")))
    return JobResponse.model_validate({**asdict(job), "cancel_requested": record.cancel_requested})


def default_registry() -> AsyncAnalyzerRegistry:
    application = build_application()
    registry = AsyncAnalyzerRegistry()

    def create(name: str) -> AsyncAnalyzer:
        return ProcessAnalyzerAdapter(application.registry.create(name))

    for name in application.registry.names():
        registry.register(name, partial(create, name))
    return registry


def create_app(
    settings: BackendSettings | None = None, *, auth: TestAuthAdapter | None = None,
    assignments: Mapping[str, Assignment] | None = None, registry: AsyncAnalyzerRegistry | None = None,
) -> FastAPI:
    settings = settings or BackendSettings.from_env()
    auth_adapter = auth if auth is not None else TestAuthAdapter.load(settings.auth_file)
    catalog = dict(assignments) if assignments is not None else load_assignments(settings.assignments_file)
    backend = BackendService(Database(settings), catalog, registry or default_registry())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            await backend.start()
            yield
        finally:
            await backend.close()

    app = FastAPI(title="School Lab Backend", version="0.3.0", lifespan=lifespan)
    app.state.backend = backend
    security = HTTPBearer(auto_error=False)

    async def principal(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)]) -> Principal:
        if credentials is None:
            raise JobServiceError("unauthorized", "Authentication required")
        return auth_adapter.authenticate(credentials.credentials)

    @app.exception_handler(JobServiceError)
    async def job_error(request: Request, exc: JobServiceError) -> JSONResponse:
        codes = {"unauthorized": 401, "forbidden": 403, "not_found": 404, "conflict": 409,
                 "queue_full": 503, "unavailable": 503, "executor_closed": 503}
        status = codes.get(exc.code, 400)
        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
        return JSONResponse({"code": exc.code, "message": exc.message}, status_code=status, headers=headers)

    @app.exception_handler(SubmissionError)
    async def submission_error(request: Request, exc: SubmissionError) -> JSONResponse:
        return JSONResponse(exc.to_dict(), status_code=409 if exc.code == "conflict" else 400)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        return JSONResponse({"code": "unavailable", "message": "Database unavailable"}, status_code=503)

    @app.get("/health")
    async def health(response: Response) -> dict[str, bool]:
        response.status_code = 200 if backend.ready else 503
        return {"ready": backend.ready}

    @app.post("/submissions", response_model=Acceptance)
    async def submit(body: SubmissionIn, response: Response, actor: Annotated[Principal, Depends(principal)]) -> Acceptance:
        if body.schema_version != 1:
            raise SubmissionError("unsupported_version", "schema_version", "Unsupported schema version")
        if any(len(value) > 200 for value in (body.submission_id, body.student_id, body.assignment_id)):
            raise JobServiceError("invalid_request", "Identifiers must not exceed 200 characters")
        result = await backend.accept(body.to_domain(), actor)
        response.status_code = 201 if result.status == "accepted" else 200
        return result

    @app.post("/submissions/{submission_id}/analysis", status_code=202, response_model=JobResponse)
    async def analyze(submission_id: str, body: AnalysisRequest, actor: Annotated[Principal, Depends(principal)]) -> JobResponse:
        record = await backend.enqueue(submission_id, actor, body.analyzer_id, body.idempotency_key,
                                       body.config_version, body.timeout_seconds)
        return public_job(record)

    @app.get("/jobs/{job_id}", response_model=JobResponse)
    async def status(job_id: str, actor: Annotated[Principal, Depends(principal)]) -> JobResponse:
        return public_job(await backend.get(job_id, actor))

    @app.get("/submissions/{submission_id}/reports", response_model=tuple[AnalysisReport, ...])
    async def reports(submission_id: str, actor: Annotated[Principal, Depends(principal)]) -> tuple[AnalysisReport, ...]:
        return await backend.reports(submission_id, actor)

    @app.post("/jobs/{job_id}/cancel", response_model=JobResponse)
    async def cancel(job_id: str, response: Response, actor: Annotated[Principal, Depends(principal)]) -> JobResponse:
        record = await backend.cancel(job_id, actor)
        response.status_code = 200 if record.job.status in TERMINAL_STATUSES else 202
        return public_job(record)

    return app
