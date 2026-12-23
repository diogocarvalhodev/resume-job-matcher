"""Application service: one complete analysis, with the LLM as an untrusted dependency.

Errors are raised outside the handler of the original exception. Suppressing the display alone
would keep it in __context__, and it may quote the resume or the LLM output.
"""

import asyncio
import logging
from dataclasses import dataclass
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.db.budget import SettlementStatus, reserve, settle
from app.db.cache import CacheDatabaseError, cache_key, load_cached_result, store_cached_result
from app.domain.contract import LLMOutput, Suggestion, parse_llm_output
from app.domain.matching import match
from app.domain.redaction import redact_contacts
from app.domain.vocabulary import VOCABULARY_VERSION
from app.llm.pricing import actual_cost_microusd, maximum_cost_microusd
from app.llm.prompt import PROMPT_VERSION, build_request
from app.llm.provider import (
    LLMProvider,
    LLMRequest,
    ProviderError,
    ProviderErrorKind,
    StopReason,
    TokenUsage,
)
from app.settings import Settings

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2
TOTAL_TIMEOUT_S = 60.0
RETRY_DELAY_S = 1.0


class AnalysisError(Exception):
    """Base of the service errors. The code is fixed and carries no content."""

    code: str

    def __init__(self) -> None:
        super().__init__(self.code)


class LLMInvalidOutputError(AnalysisError):
    code = "llm_invalid_output"


class LLMUnavailableError(AnalysisError):
    code = "llm_unavailable"


class LLMRefusedError(AnalysisError):
    code = "llm_refused"


class LLMTimeoutError(AnalysisError):
    code = "llm_timeout"


class BudgetExceededError(AnalysisError):
    code = "budget_exceeded"


class BudgetDatabaseError(AnalysisError):
    code = "budget_database_error"


@dataclass(frozen=True)
class AnalysisResult:
    id: UUID
    score: int | None
    matched_terms: tuple[str, ...]
    missing_terms: tuple[str, ...]
    summary: str
    suggestions: tuple[Suggestion, ...]
    cached: bool
    simulated: bool
    model: str


@dataclass(frozen=True)
class _Failure:
    """How a call failed and, when another one is allowed, how long to wait before it."""

    error: AnalysisError
    retry: bool = False
    wait_s: float = 0


@dataclass(frozen=True)
class _Call:
    outcome: LLMOutput | _Failure
    status: SettlementStatus
    usage: TokenUsage | None = None


class AnalysisService:
    def __init__(
        self, *, engine: Engine, provider: LLMProvider, settings: Settings, cache_secret: str
    ) -> None:
        self._engine = engine
        self._provider = provider
        self._settings = settings
        self._cache_secret = cache_secret

    async def analyze(self, resume_text: str, job_text: str) -> AnalysisResult:
        """Raise AnalysisError when the LLM part fails: there is no partial result."""
        analysis_id = uuid4()
        model = self._settings.llm_model
        # Everything below uses the redacted texts: "github.com/..." must not count as GitHub.
        resume, job = redact_contacts(resume_text), redact_contacts(job_text)
        matching = match(resume, job)
        job_terms = matching.matched_terms + matching.missing_terms
        key_hash = cache_key(
            api_key=self._cache_secret,
            provider=self._settings.llm_provider,
            model=model,
            prompt_version=PROMPT_VERSION,
            vocabulary_version=VOCABULARY_VERSION,
            redacted_resume=resume,
            redacted_job=job,
        )

        output = await self._load_cached(analysis_id, key_hash, job_terms)
        cached = output is not None
        if output is None:
            request = build_request(
                model=model,
                redacted_resume=resume,
                redacted_job=job,
                job_terms=job_terms,
                missing_terms=matching.missing_terms,
            )
            output = await self._generate(analysis_id, request, job_terms)
            await self._store_cached(analysis_id, key_hash, output)
        return AnalysisResult(
            id=analysis_id,
            score=matching.score,
            matched_terms=matching.matched_terms,
            missing_terms=matching.missing_terms,
            summary=output.summary,
            suggestions=tuple(output.suggestions),
            cached=cached,
            simulated=self._settings.llm_provider == "fake",
            model=model,
        )

    async def _generate(
        self, analysis_id: UUID, request: LLMRequest, job_terms: tuple[str, ...]
    ) -> LLMOutput:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + TOTAL_TIMEOUT_S
        attempt = 1
        while True:
            usage_id = await self._reserve(analysis_id, attempt, request, deadline)
            started = loop.time()
            call = await self._call(analysis_id, request, job_terms, deadline)
            latency_ms = round((loop.time() - started) * 1000)
            await self._settle(analysis_id, attempt, usage_id, call, latency_ms)
            if isinstance(call.outcome, LLMOutput):
                return call.outcome
            failure = call.outcome
            if not failure.retry or attempt == MAX_ATTEMPTS:
                raise failure.error
            if failure.wait_s:
                if failure.wait_s >= deadline - loop.time():
                    raise failure.error
                await asyncio.sleep(failure.wait_s)
            attempt += 1

    async def _reserve(
        self, analysis_id: UUID, attempt: int, request: LLMRequest, deadline: float
    ) -> UUID:
        # An expired asyncio.timeout_at would still let the thread start.
        if asyncio.get_running_loop().time() >= deadline:
            raise LLMTimeoutError()
        usage_id: UUID | None = None
        error: AnalysisError = BudgetExceededError()
        try:
            # If this expires, the thread may still commit: the reservation stays counted.
            async with asyncio.timeout_at(deadline):
                usage_id = await asyncio.to_thread(
                    reserve,
                    self._engine,
                    analysis_id=analysis_id,
                    attempt=attempt,
                    provider=self._settings.llm_provider,
                    model=request.model,
                    reserved_microusd=maximum_cost_microusd(
                        self._settings.llm_provider,
                        request.model,
                        system=request.system,
                        message=request.message,
                        output_schema_json=request.output_schema_json,
                        max_tokens=request.max_tokens,
                    ),
                    daily_budget_microusd=self._settings.llm_daily_budget_microusd,
                )
        except TimeoutError:
            error = LLMTimeoutError()
        except SQLAlchemyError:
            error = BudgetDatabaseError()
        if usage_id is None:
            logger.warning(
                "llm_not_called analysis_id=%s attempt=%d code=%s", analysis_id, attempt, error.code
            )
            raise error
        return usage_id

    async def _call(
        self,
        analysis_id: UUID,
        request: LLMRequest,
        job_terms: tuple[str, ...],
        deadline: float,
    ) -> _Call:
        scope = asyncio.timeout_at(deadline)
        try:
            async with scope:
                response = await self._provider.complete(request)
        except ProviderError as error:
            # A provider may translate the cancellation caused by the deadline.
            if scope.expired():
                return _Call(_Failure(LLMTimeoutError()), "unknown")
            return _provider_failure(error)
        except Exception as error:
            if scope.expired():
                return _Call(_Failure(LLMTimeoutError()), "unknown")
            # A defect in the provider: only the type is safe to log.
            logger.error(
                "llm_unexpected_error analysis_id=%s type=%s", analysis_id, type(error).__name__
            )
            return _Call(_Failure(LLMUnavailableError()), "unknown")

        status: SettlementStatus = "unknown" if response.usage is None else "settled"
        outcome: LLMOutput | _Failure
        if scope.expired():
            # The provider ignored the cancellation: the cost is known, the answer is late.
            return _Call(_Failure(LLMTimeoutError()), status, response.usage)
        match response.stop_reason:
            case StopReason.REFUSAL:
                outcome = _Failure(LLMRefusedError())
            case StopReason.MAX_TOKENS:
                outcome = _Failure(LLMInvalidOutputError())
            case StopReason.SCHEMA_ENFORCEMENT_FAILED:
                outcome = _Failure(LLMInvalidOutputError(), retry=True)
            case StopReason.COMPLETE:
                try:
                    outcome = parse_llm_output(response.text, job_terms)
                except ValidationError:
                    outcome = _Failure(LLMInvalidOutputError(), retry=True)
        return _Call(outcome, status, response.usage)

    async def _settle(
        self, analysis_id: UUID, attempt: int, usage_id: UUID, call: _Call, latency_ms: int
    ) -> None:
        usage = call.usage
        cost: int | None = None
        if usage is not None:
            cost = actual_cost_microusd(
                self._settings.llm_provider,
                self._settings.llm_model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            )
        elif call.status == "refunded":
            cost = 0
        input_tokens = usage.input_tokens if usage else None
        output_tokens = usage.output_tokens if usage else None
        logger.info(
            "llm_call analysis_id=%s attempt=%d code=%s status=%s"
            " input_tokens=%s output_tokens=%s latency_ms=%d",
            analysis_id,
            attempt,
            call.outcome.error.code if isinstance(call.outcome, _Failure) else "ok",
            call.status,
            input_tokens,
            output_tokens,
            latency_ms,
        )
        try:
            await asyncio.to_thread(
                settle,
                self._engine,
                usage_id,
                status=call.status,
                cost_microusd=cost,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                latency_ms=latency_ms,
            )
        except SQLAlchemyError:
            # The reservation stays counted, which is the safe side.
            logger.error(
                "analysis_id=%s attempt=%d code=settlement_database_error", analysis_id, attempt
            )

    async def _load_cached(
        self, analysis_id: UUID, key_hash: str, job_terms: tuple[str, ...]
    ) -> LLMOutput | None:
        try:
            return await asyncio.to_thread(load_cached_result, self._engine, key_hash, job_terms)
        except CacheDatabaseError as error:
            logger.warning("cache_read_failed analysis_id=%s code=%s", analysis_id, error)
            return None

    async def _store_cached(self, analysis_id: UUID, key_hash: str, output: LLMOutput) -> None:
        try:
            await asyncio.to_thread(
                store_cached_result,
                self._engine,
                key_hash=key_hash,
                prompt_version=PROMPT_VERSION,
                model=self._settings.llm_model,
                result=output,
                ttl_hours=self._settings.cache_ttl_hours,
            )
        except CacheDatabaseError as error:
            logger.warning("cache_write_failed analysis_id=%s code=%s", analysis_id, error)


def _provider_failure(error: ProviderError) -> _Call:
    match error.kind:
        case ProviderErrorKind.RATE_LIMITED | ProviderErrorKind.SERVER_ERROR:
            wait_s = max(RETRY_DELAY_S, error.retry_after_s or 0)
            failure = _Failure(LLMUnavailableError(), retry=True, wait_s=wait_s)
        case ProviderErrorKind.CONNECTION:
            failure = _Failure(LLMUnavailableError(), retry=True)
        case ProviderErrorKind.REJECTED:
            failure = _Failure(LLMUnavailableError())
    refunded = error.kind in (ProviderErrorKind.RATE_LIMITED, ProviderErrorKind.REJECTED)
    return _Call(failure, "refunded" if refunded else "unknown")
