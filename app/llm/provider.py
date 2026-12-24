"""What the service needs from an LLM provider. No SDK type crosses this boundary."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


# Texts stay out of every repr, so that logging one of these objects by mistake leaks nothing.
@dataclass(frozen=True)
class LLMRequest:
    model: str
    system: str
    message: str = field(repr=False)
    output_schema_json: str = field(repr=False)
    max_tokens: int


class StopReason(StrEnum):
    COMPLETE = "complete"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"
    SCHEMA_ENFORCEMENT_FAILED = "schema_enforcement_failed"
    OTHER = "other"  # never a success


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int

    def __post_init__(self) -> None:
        if self.input_tokens < 0 or self.output_tokens < 0:
            raise ValueError("token counts must be nonnegative")


@dataclass(frozen=True)
class LLMResponse:
    text: str = field(repr=False)
    stop_reason: StopReason
    usage: TokenUsage | None


class ProviderErrorKind(StrEnum):
    RATE_LIMITED = "rate_limited"  # 429
    REJECTED = "rejected"  # any other 4xx
    SERVER_ERROR = "server_error"  # 5xx
    CONNECTION = "connection"  # no usable answer arrived


class ProviderError(Exception):
    """A failed call, described only by a fixed code: provider messages may quote the input."""

    def __init__(self, kind: ProviderErrorKind, *, retry_after_s: float | None = None) -> None:
        super().__init__(kind.value)
        self.kind = kind
        self.retry_after_s = retry_after_s


class LLMProvider(Protocol):
    async def complete(self, request: LLMRequest) -> LLMResponse:
        """Make exactly one call, with no internal retry. Must stop when cancelled.

        Raises ProviderError when the call fails.
        """
        ...
