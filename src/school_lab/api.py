import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from functools import partial
from typing import Annotated

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import Response as StarletteResponse

from .app import build_application
from .auth import Principal, TestAuthAdapter
from .backend_service import BackendService
from .backend_settings import BackendSettings
from .corpus import load_assignments
from .database import Database
from .diagnostics import SAFE_CODES, correlation_id
from .errors import SubmissionError
from .job_adapters import AsyncAnalyzer, AsyncAnalyzerRegistry, ProcessAnalyzerAdapter
from .jobs import TERMINAL_STATUSES, JobIssue, JobServiceError, JobStatus
from .models import (
    AnalysisReport,
    Assignment,
    DecisionOutcome,
    StudentFeedback,
    TeacherDecision,
)
from .postgres_store import ExecutionAttempt, SavedJob
from .schemas import SubmissionIn
from .service import Acceptance


class AnalysisRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    analyzer_id: str = Field(default="length", min_length=1, max_length=100, pattern=r".*\S.*")
    idempotency_key: str = Field(min_length=1, max_length=200, pattern=r".*\S.*")
    config_version: str = Field(default="1", min_length=1, max_length=100, pattern=r".*\S.*")
    timeout_seconds: float | None = Field(default=None, gt=0)


class DecisionRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    outcome: DecisionOutcome
    rationale: str = Field(max_length=10000)
    feedback: str = Field(default="", max_length=10000)
    decision_id: str | None = Field(default=None, max_length=36)

    @model_validator(mode="after")
    def validate_decision(self) -> "DecisionRequest":
        if self.outcome == "policy_violation" and not self.rationale.strip():
            raise ValueError("policy_violation requires rationale")
        if self.decision_id is not None:
            self.decision_id = str(uuid.UUID(self.decision_id))
        return self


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
    correlation_id: str
    max_attempts: int
    next_run_at: str | None


PUBLIC_ERRORS = {
    "analysis_error": "Analysis failed",
    "worker_error": "Analysis worker failed",
    "invalid_report": "Analyzer returned an invalid report",
    "timeout": "Analysis timeout",
    "cancelled": "Analysis cancelled",
    "interrupted": "Execution interrupted by server restart",
    "persistence_error": "Result could not be saved",
    "config_incompatible": "Saved analyzer version unavailable",
    "dependency_unavailable": "Dependency unavailable; execution attempts exhausted",
    "rate_limited": "Dependency rate limit; execution attempts exhausted",
    "retry_exhausted": "Execution attempts exhausted",
    "schema_error": "Invalid submission schema",
    "invalid_code": "Invalid submitted code",
}


def public_job(record: SavedJob) -> JobResponse:
    job = record.job
    if job.error is not None:
        code = job.error.code if job.error.code in SAFE_CODES else "analysis_error"
        job = replace(job, error=JobIssue(code, PUBLIC_ERRORS.get(code, "Analysis failed")))
    return JobResponse.model_validate({**asdict(job), "cancel_requested": record.cancel_requested,
                                       "correlation_id": record.correlation_id, "max_attempts": record.retry_policy.max_attempts,
                                       "next_run_at": record.next_run_at.isoformat() if record.next_run_at else None})


def default_registry() -> AsyncAnalyzerRegistry:
    application = build_application()
    registry = AsyncAnalyzerRegistry()

    def create(name: str) -> AsyncAnalyzer:
        # Известные локальные анализаторы не выполняют внешних записей.
        return ProcessAnalyzerAdapter(application.registry.create(name), recovery_safe=True)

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
            try:
                await backend.start()
            except (SQLAlchemyError, OSError, TimeoutError):
                backend.fail_closed()
            yield
        finally:
            await backend.close()

    app = FastAPI(title="School Lab Backend", version="1.0.0", lifespan=lifespan)
    app.state.backend = backend
    security = HTTPBearer(auto_error=False)

    @app.middleware("http")
    async def correlate(request: Request, call_next: Callable[[Request], Awaitable[StarletteResponse]]) -> StarletteResponse:
        request.state.correlation_id = correlation_id(request.headers.get("X-Correlation-ID"))
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = request.state.correlation_id
        return response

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
        ready = await backend.readiness()
        response.status_code = 200 if ready else 503
        return {"ready": ready}

    @app.get("/live")
    async def live() -> dict[str, bool]:
        return {"alive": True}

    @app.get("/ready")
    async def readiness(response: Response) -> dict[str, bool]:
        return await health(response)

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
    async def analyze(submission_id: str, body: AnalysisRequest, request: Request, actor: Annotated[Principal, Depends(principal)]) -> JobResponse:
        record = await backend.enqueue(submission_id, actor, body.analyzer_id, body.idempotency_key,
                                       body.config_version, body.timeout_seconds, correlation=request.state.correlation_id)
        return public_job(record)

    @app.get("/jobs/{job_id}", response_model=JobResponse)
    async def status(job_id: str, actor: Annotated[Principal, Depends(principal)]) -> JobResponse:
        return public_job(await backend.get(job_id, actor))

    @app.get("/jobs/{job_id}/attempts", response_model=tuple[ExecutionAttempt, ...])
    async def attempts(job_id: str, actor: Annotated[Principal, Depends(principal)]) -> tuple[ExecutionAttempt, ...]:
        return await backend.attempts(job_id, actor)

    @app.get("/diagnostics")
    async def diagnostics(actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return await backend.summary(actor)

    @app.get("/submissions/{submission_id}/reports", response_model=tuple[AnalysisReport, ...])
    async def reports(submission_id: str, actor: Annotated[Principal, Depends(principal)]) -> tuple[AnalysisReport, ...]:
        return await backend.reports(submission_id, actor)

    @app.post("/jobs/{job_id}/cancel", response_model=JobResponse)
    async def cancel(job_id: str, response: Response, actor: Annotated[Principal, Depends(principal)]) -> JobResponse:
        record = await backend.cancel(job_id, actor)
        response.status_code = 200 if record.job.status in TERMINAL_STATUSES else 202
        return public_job(record)

    @app.get("/reports/{report_id}", response_model=AnalysisReport)
    async def report(report_id: str, actor: Annotated[Principal, Depends(principal)]) -> AnalysisReport:
        return await backend.report(report_id, actor)

    @app.post("/reports/{report_id}/decisions", response_model=TeacherDecision)
    async def decide(report_id: str, body: DecisionRequest, response: Response, actor: Annotated[Principal, Depends(principal)]) -> TeacherDecision:
        result, created = await backend.decide(report_id, actor, body.outcome, body.rationale, body.feedback, body.decision_id)
        response.status_code = 201 if created else 200
        return result

    @app.get("/reports/{report_id}/decisions", response_model=tuple[TeacherDecision, ...])
    async def decisions(report_id: str, actor: Annotated[Principal, Depends(principal)]) -> tuple[TeacherDecision, ...]:
        return await backend.decisions(report_id, actor)

    @app.get("/reports/{report_id}/feedback", response_model=tuple[StudentFeedback, ...])
    async def feedback(report_id: str, actor: Annotated[Principal, Depends(principal)]) -> tuple[StudentFeedback, ...]:
        return await backend.feedback(report_id, actor)

    return app
