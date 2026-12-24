"""Adapter for the official Anthropic SDK. No SDK type or exception leaves this module."""

import json
import logging
import math
import os

import anthropic
import httpx2

from app.llm.provider import (
    LLMRequest,
    LLMResponse,
    ProviderError,
    ProviderErrorKind,
    StopReason,
    TokenUsage,
)

BASE_URL = "https://api.anthropic.com"
# Per network operation. The service deadline, which is shorter, limits the whole call.
SDK_TIMEOUT_S = 90.0
STOP_REASONS = {
    "end_turn": StopReason.COMPLETE,
    "max_tokens": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSAL,
    "schema_enforcement_failed": StopReason.SCHEMA_ENFORCEMENT_FAILED,
}


class AnthropicProvider:
    def __init__(self, api_key: str, *, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        if os.environ.get("ANTHROPIC_CUSTOM_HEADERS"):
            # The SDK would add them to every request, where they can replace the credential.
            raise ValueError("ANTHROPIC_CUSTOM_HEADERS is not supported; unset it")
        # After the import of the SDK, which sets levels from ANTHROPIC_LOG.
        _silence_sdk_loggers()
        # The SDK follows redirects by default, which would send the texts to another address.
        http_client = (
            anthropic.DefaultAsyncHttpxClient(follow_redirects=False)
            if transport is None
            else anthropic.DefaultAsyncHttpxClient(follow_redirects=False, transport=transport)
        )
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key,
            base_url=BASE_URL,
            max_retries=0,
            timeout=SDK_TIMEOUT_S,
            open_telemetry=False,
            http_client=http_client,
        )

    async def aclose(self) -> None:
        await self._client.close()

    async def complete(self, request: LLMRequest) -> LLMResponse:
        try:
            # Raw, because the SDK models coerce values, such as a token count sent as text.
            raw = await self._client.messages.with_raw_response.create(
                model=request.model,
                system=request.system,
                messages=[{"role": "user", "content": request.message}],
                max_tokens=request.max_tokens,
                output_config={
                    "effort": "medium",
                    "format": {
                        "type": "json_schema",
                        "schema": json.loads(request.output_schema_json),
                    },
                },
            )
            response = _read_message(await raw.json())
        except anthropic.APIStatusError as error:
            failure = _status_failure(error)
        except (anthropic.AnthropicError, ValueError, RecursionError):
            # The last two come from a body that is not readable JSON.
            failure = ProviderError(ProviderErrorKind.CONNECTION)
        else:
            if response is not None:
                return response
            failure = ProviderError(ProviderErrorKind.CONNECTION)
        # Raised outside the handlers: the SDK exception may quote the request.
        raise failure


def _status_failure(error: anthropic.APIStatusError) -> ProviderError:
    status = error.status_code
    if status == 429:
        return ProviderError(
            ProviderErrorKind.RATE_LIMITED,
            retry_after_s=_seconds(error.response.headers.get("retry-after", "")),
        )
    if 400 <= status < 500:
        return ProviderError(ProviderErrorKind.REJECTED)
    if status >= 500:
        return ProviderError(ProviderErrorKind.SERVER_ERROR)
    # A redirect: nothing says whether the call was charged.
    return ProviderError(ProviderErrorKind.CONNECTION)


def _seconds(value: str) -> float | None:
    if not (value.isascii() and value.isdigit()):
        return None
    seconds = float(value)
    return seconds if math.isfinite(seconds) else None


def _read_message(body: object) -> LLMResponse | None:
    """Read the parsed JSON strictly. Return None when it is not a message."""
    if not isinstance(body, dict) or body.get("type") != "message":
        return None
    content = body.get("content")
    if not isinstance(content, list):
        return None
    texts = [
        block.get("text")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    text = texts[-1] if texts else None
    stop_reason = body.get("stop_reason")
    return LLMResponse(
        # Never the text of an earlier block. The contract refuses an empty one.
        text=text if isinstance(text, str) else "",
        stop_reason=STOP_REASONS.get(stop_reason, StopReason.OTHER)
        if isinstance(stop_reason, str)
        else StopReason.OTHER,
        usage=_read_usage(body.get("usage")),
    )


def _read_usage(usage: object) -> TokenUsage | None:
    """Return None unless the cost is certain, which keeps the whole reservation."""
    if not isinstance(usage, dict):
        return None
    details = usage.get("cache_creation")
    cache_counts = [
        usage.get("cache_creation_input_tokens"),
        usage.get("cache_read_input_tokens"),
        *(details.values() if isinstance(details, dict) else [details]),
    ]
    # The request does not use the cache, which has other prices.
    if any(count is not None and _count(count) != 0 for count in cache_counts):
        return None
    fresh, output = _count(usage.get("input_tokens")), _count(usage.get("output_tokens"))
    if fresh is None or output is None:
        return None
    return TokenUsage(input_tokens=fresh, output_tokens=output)


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _silence_sdk_loggers() -> None:
    """At DEBUG these log the request body, and connection errors that may quote it."""
    names = ("anthropic", "httpx2", "httpcore2")
    # A level set on a child wins over the one of its parent.
    children = [name for name in logging.root.manager.loggerDict if name.split(".")[0] in names]
    for name in (*names, *children):
        logging.getLogger(name).setLevel(logging.WARNING)
