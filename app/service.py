"""Application service: one complete analysis, with the LLM as an untrusted dependency.

Errors are raised outside the handler of the original exception. Suppressing the display alone
would keep it in __context__, and it may quote the resume or the LLM output.
"""

import asyncio
import logging
from dataclasses import dataclass, replace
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
    LLMResponse,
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
    # Arguments of the CancelledError received from outside. The exception itself is not kept.
    cancelled: tuple[object, ...] | None = None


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
        resume = await asyncio.to_thread(redact_contacts, resume_text)
        job = await asyncio.to_thread(redact_contacts, job_text)
        matching = await asyncio.to_thread(match, resume, job)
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
            if call.cancelled is not None:
                if call.status != "unknown":
                    await self._settle(analysis_id, attempt, usage_id, call, latency_ms, deadline)
                raise asyncio.CancelledError(*call.cancelled)
            if isinstance(call.outcome, LLMOutput):
                await self._settle(analysis_id, attempt, usage_id, call, latency_ms)
                return call.outcome
            failure = call.outcome
            if not failure.retry or attempt == MAX_ATTEMPTS or not _fits(failure, deadline):
                await self._settle(analysis_id, attempt, usage_id, call, latency_ms)
                raise failure.error
            if not await self._settle(analysis_id, attempt, usage_id, call, latency_ms, deadline):
                raise LLMTimeoutError()
            if not _fits(failure, deadline):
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
        loop = asyncio.get_running_loop()
        analysis = asyncio.current_task()
        assert analysis is not None  # a coroutine always runs in a task here
        # Not zero if the caller is itself cleaning up after an earlier cancellation.
        cancellations = analysis.cancelling()

        async def complete_in_time() -> LLMResponse | None:
            # The reservation may have used up the time, or the analysis may have been cancelled
            # while this task was queued. Checked where the call really starts.
            if loop.time() >= deadline or analysis.cancelling() > cancellations:
                return None
            return await self._provider.complete(request)

        # In its own task, whatever the provider raises, even while being cancelled, stays there:
        # a cancellation from outside reaches this coroutine clean, and cannot be absorbed.
        task = asyncio.create_task(complete_in_time())
        cancelled: tuple[object, ...] | None = None
        timed_out = False
        try:
            async with asyncio.timeout_at(deadline):
                await asyncio.wait({task})
        except TimeoutError:
            timed_out = True
        except asyncio.CancelledError as error:
            cancelled = error.args
        while not task.done():
            task.cancel()
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError as error:
                cancelled = error.args

        call = _read_call(analysis_id, task, job_terms)
        # One rule for every outcome: after the deadline the analysis fails, and what is known
        # about the cost still counts. The timer may fire just before the clock gets there.
        if timed_out or loop.time() >= deadline:
            call = replace(call, outcome=_Failure(LLMTimeoutError()))
        return replace(call, cancelled=cancelled)

    async def _settle(
        self,
        analysis_id: UUID,
        attempt: int,
        usage_id: UUID,
        call: _Call,
        latency_ms: int,
        deadline: float | None = None,
    ) -> bool:
        """Return False if the deadline passed first. The thread then finishes by itself."""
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

        def settle_and_log_failure() -> None:
            try:
                settle(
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
                    "analysis_id=%s attempt=%d code=settlement_database_error",
                    analysis_id,
                    attempt,
                )
            except Exception as error:
                # Handled here because nobody may be waiting: asyncio would log it in full.
                logger.error(
                    "analysis_id=%s attempt=%d code=settlement_unexpected_error type=%s",
                    analysis_id,
                    attempt,
                    type(error).__name__,
                )

        work = asyncio.get_running_loop().run_in_executor(None, settle_and_log_failure)
        try:
            async with asyncio.timeout_at(deadline):
                # Unlike awaiting it, wait() does not cancel work still queued for a thread.
                await asyncio.wait({work})
        except TimeoutError:
            return False
        return True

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


def _fits(failure: _Failure, deadline: float) -> bool:
    """Whether the wait fits. Without a wait, the next reservation checks the deadline."""
    return not failure.wait_s or failure.wait_s < deadline - asyncio.get_running_loop().time()


def _read_call(
    analysis_id: UUID, task: asyncio.Task[LLMResponse | None], job_terms: tuple[str, ...]
) -> _Call:
    if task.cancelled():
        return _Call(_Failure(LLMUnavailableError()), "unknown")
    error = task.exception()
    if isinstance(error, ProviderError):
        return _provider_failure(error)
    if error is not None:
        # A defect in the provider: only the type is safe to log.
        logger.error(
            "llm_unexpected_error analysis_id=%s type=%s", analysis_id, type(error).__name__
        )
        return _Call(_Failure(LLMUnavailableError()), "unknown")
    response = task.result()
    if response is None:
        return _Call(_Failure(LLMTimeoutError()), "unknown")

    status: SettlementStatus = "unknown" if response.usage is None else "settled"
    outcome: LLMOutput | _Failure
    match response.stop_reason:
        case StopReason.REFUSAL:
            outcome = _Failure(LLMRefusedError())
        case StopReason.MAX_TOKENS | StopReason.OTHER:
            outcome = _Failure(LLMInvalidOutputError())
        case StopReason.SCHEMA_ENFORCEMENT_FAILED:
            outcome = _Failure(LLMInvalidOutputError(), retry=True)
        case StopReason.COMPLETE:
            try:
                outcome = parse_llm_output(response.text, job_terms)
            except ValidationError:
                outcome = _Failure(LLMInvalidOutputError(), retry=True)
    return _Call(outcome, status, response.usage)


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
