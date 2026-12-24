import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, time, timedelta
from math import ceil

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from app.api.middleware import API_KEY_HEADER, RequestBoundary
from app.api.schemas import AnalysisInput, Health
from app.db.budget import UsageSummary, usage_summary
from app.db.cache import clear_cache
from app.llm.fake import FakeProvider
from app.llm.provider import LLMProvider
from app.service import AnalysisError, AnalysisResult, AnalysisService
from app.settings import Settings, anthropic_api_key, api_key, database_url, load_settings

logger = logging.getLogger(__name__)
ERROR_STATUS = {
    "llm_invalid_output": 502,
    "llm_unavailable": 502,
    "llm_refused": 502,
    "llm_timeout": 504,
    "budget_exceeded": 429,
    "budget_database_error": 503,
}


@asynccontextmanager
async def llm_provider(settings: Settings) -> AsyncIterator[LLMProvider]:
    if settings.llm_provider == "fake":
        yield FakeProvider()
        return
    # Imported only when used: importing the SDK already configures logging from ANTHROPIC_LOG.
    from app.llm.anthropic_provider import AnthropicProvider

    provider = AnthropicProvider(anthropic_api_key())
    try:
        yield provider
    finally:
        await provider.aclose()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Uvicorn configures logging before startup, so set these here. DEBUG on the engine
    # logs fetched rows even when hide_parameters is enabled.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine.Engine").setLevel(logging.WARNING)

    key = api_key()
    settings = load_settings()
    async with llm_provider(settings) as provider:
        engine = create_engine(
            database_url(),
            hide_parameters=True,
            pool_pre_ping=True,
            pool_timeout=5,
            connect_args={"connect_timeout": 5, "options": "-c statement_timeout=5000"},
        )
        try:
            app.state.api_key = key.encode("ascii")
            app.state.engine = engine
            app.state.settings = settings
            app.state.service = AnalysisService(
                engine=engine, provider=provider, settings=settings, cache_secret=key
            )
            yield
        finally:
            engine.dispose()


app = FastAPI(title="Resume Job Matcher", lifespan=lifespan, redoc_url=None, redirect_slashes=False)
app.add_middleware(RequestBoundary)
router = APIRouter(dependencies=[Depends(APIKeyHeader(name=API_KEY_HEADER))])


@app.exception_handler(RequestValidationError)
def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
    # The default error includes client-controlled field names and values.
    return JSONResponse({"detail": "invalid_request"}, status_code=422)


@app.exception_handler(HTTPException)
def http_error(request: Request, error: HTTPException) -> JSONResponse:
    status = 422 if error.status_code == 400 else error.status_code
    code = {422: "invalid_request", 404: "not_found", 405: "method_not_allowed"}.get(
        status, "http_error"
    )
    return JSONResponse({"detail": code}, status_code=status, headers=error.headers)


@app.exception_handler(AnalysisError)
def analysis_failed(request: Request, error: AnalysisError) -> JSONResponse:
    status = ERROR_STATUS.get(error.code)
    if status is None:
        logger.error("internal_error")
        return JSONResponse({"detail": "internal_error"}, status_code=500)
    headers = None
    if status == 429:
        now = datetime.now(UTC)
        midnight = datetime.combine(now.date() + timedelta(days=1), time.min, tzinfo=UTC)
        headers = {"Retry-After": str(ceil((midnight - now).total_seconds()))}
    return JSONResponse({"detail": error.code}, status_code=status, headers=headers)


@app.exception_handler(SQLAlchemyError)
def database_unavailable(request: Request, error: SQLAlchemyError) -> JSONResponse:
    logger.error("database_unavailable")
    return JSONResponse({"detail": "database_unavailable"}, status_code=503)


@router.post("/analyses")
async def analyze(body: AnalysisInput, request: Request) -> AnalysisResult:
    service: AnalysisService = request.app.state.service
    return await service.analyze(body.resume_text, body.job_text)


@router.delete("/cache", status_code=204)
def delete_cache(request: Request) -> Response:
    clear_cache(request.app.state.engine)
    return Response(status_code=204)


@router.get("/usage/summary")
def summary(request: Request) -> UsageSummary:
    settings = request.app.state.settings
    return usage_summary(
        request.app.state.engine,
        provider=settings.llm_provider,
        daily_budget_microusd=settings.llm_daily_budget_microusd,
    )


@app.get("/health")
def health() -> Health:
    return Health(status="ok")


app.include_router(router)
