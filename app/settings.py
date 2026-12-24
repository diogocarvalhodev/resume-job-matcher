import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from app.llm.pricing import model_price


def database_url() -> str:
    return os.environ["DATABASE_URL"]


def api_key() -> str:
    """The key clients send in X-API-Key. Raises ValueError without echoing it."""
    value = os.environ.get("API_KEY", "")
    if len(value) < 16 or value != value.strip() or not (value.isascii() and value.isprintable()):
        raise ValueError(
            "API_KEY must have at least 16 printable ASCII characters, without surrounding spaces"
        )
    return value


def anthropic_api_key() -> str:
    """Call only when LLM_PROVIDER=anthropic. Raises ValueError without echoing the key."""
    value = os.environ.get("ANTHROPIC_API_KEY", "")
    if not value or value != value.strip() or not (value.isascii() and value.isprintable()):
        raise ValueError(
            "LLM_PROVIDER=anthropic requires ANTHROPIC_API_KEY in printable ASCII characters, "
            "without surrounding spaces"
        )
    return value


def _daily_budget_microusd() -> int:
    try:
        amount = Decimal(os.environ.get("LLM_DAILY_BUDGET_USD", "1.00"))
    except InvalidOperation:
        raise ValueError("invalid daily budget") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError("daily budget must be finite and nonnegative")
    numerator, denominator = amount.as_integer_ratio()
    microusd, remainder = divmod(numerator * 1_000_000, denominator)
    if remainder or microusd > 2**63 - 1:
        raise ValueError("daily budget must fit in whole micro-USD")
    return microusd


@dataclass(frozen=True)
class Settings:
    llm_provider: str
    llm_model: str
    llm_daily_budget_microusd: int
    cache_ttl_hours: int


def load_settings() -> Settings:
    provider = os.environ.get("LLM_PROVIDER", "fake")
    model = "fake-1" if provider == "fake" else os.environ.get("LLM_MODEL", "claude-opus-5-6")
    model_price(provider, model)
    try:
        ttl_hours = int(os.environ.get("CACHE_TTL_HOURS", "24"))
    except ValueError:
        raise ValueError("cache TTL must be a positive integer") from None
    if ttl_hours <= 0:
        raise ValueError("cache TTL must be positive")
    try:
        datetime.now(UTC) + timedelta(hours=ttl_hours)
    except OverflowError:
        raise ValueError("cache TTL is too large") from None
    return Settings(provider, model, _daily_budget_microusd(), ttl_hours)
