"""Adapter for the official Anthropic SDK. No SDK type or exception leaves this module."""

import json
import logging
import math
import os

import anthropic
import httpx2
from anthropic.types import Message, Usage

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
        # At DEBUG the SDK logs request bodies. Set after its import, which reads ANTHROPIC_LOG.
        for name in ("anthropic", "httpx2", "httpcore2"):
            logging.getLogger(name).setLevel(logging.WARNING)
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
            message = await self._client.messages.create(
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
        except anthropic.APIStatusError as error:
            failure = _status_failure(error)
        except (anthropic.AnthropicError, ValueError, RecursionError):
            # The last two come from a body that is not readable JSON.
            failure = ProviderError(ProviderErrorKind.CONNECTION)
        else:
            # For a body that is not a JSON object, the SDK returns it as it came.
            if isinstance(message, Message):
                return _read_message(message)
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


def _read_message(message: Message) -> LLMResponse:
    # The SDK does not validate responses, so any field may be missing or have another type.
    content = getattr(message, "content", None)
    text = ""
    for block in content if isinstance(content, list) else []:
        value = getattr(block, "text", None)
        if getattr(block, "type", None) == "text" and isinstance(value, str):
            text = value
    return LLMResponse(
        text=text,
        stop_reason=STOP_REASONS.get(str(getattr(message, "stop_reason", None)), StopReason.OTHER),
        usage=_read_usage(getattr(message, "usage", None)),
    )


def _read_usage(usage: Usage | None) -> TokenUsage | None:
    """Return None unless every count is known: a partial one would settle too low a cost."""
    fresh = _count(getattr(usage, "input_tokens", None))
    output = _count(getattr(usage, "output_tokens", None))
    # The API may omit the cache fields or send null.
    created = _count(getattr(usage, "cache_creation_input_tokens", None) or 0)
    read = _count(getattr(usage, "cache_read_input_tokens", None) or 0)
    if fresh is None or output is None or created is None or read is None:
        return None
    return TokenUsage(input_tokens=fresh + created + read, output_tokens=output)


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None
