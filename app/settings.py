import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.llm.pricing import model_price


def database_url() -> str:
    return os.environ["DATABASE_URL"]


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
    ttl_hours = int(os.environ.get("CACHE_TTL_HOURS", "24"))
    if ttl_hours <= 0:
        raise ValueError("cache TTL must be positive")
    return Settings(provider, model, _daily_budget_microusd(), ttl_hours)
