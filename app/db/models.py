from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class AnalysisCache(Base):
    __tablename__ = "analysis_cache"
    __table_args__ = (CheckConstraint("expires_at > created_at", name="ck_cache_expiration"),)

    key_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    prompt_version: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    result_json: Mapped[dict[str, object]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LLMBudgetDay(Base):
    __tablename__ = "llm_budget_day"
    __table_args__ = (CheckConstraint("committed_microusd >= 0", name="ck_budget_nonnegative"),)

    day: Mapped[date] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(Text, primary_key=True)
    committed_microusd: Mapped[int] = mapped_column(BigInteger)


class LLMUsage(Base):
    __tablename__ = "llm_usage"
    __table_args__ = (
        ForeignKeyConstraint(
            ["day", "provider"], ["llm_budget_day.day", "llm_budget_day.provider"]
        ),
        UniqueConstraint("analysis_id", "attempt", name="uq_usage_analysis_attempt"),
        CheckConstraint("attempt IN (1, 2)", name="ck_usage_attempt"),
        CheckConstraint("reserved_microusd >= 0", name="ck_usage_reserved_nonnegative"),
        CheckConstraint("cost_microusd >= 0", name="ck_usage_cost_nonnegative"),
        CheckConstraint("input_tokens >= 0", name="ck_usage_input_nonnegative"),
        CheckConstraint("output_tokens >= 0", name="ck_usage_output_nonnegative"),
        CheckConstraint("latency_ms >= 0", name="ck_usage_latency_nonnegative"),
        CheckConstraint(
            "(status IN ('reserved', 'unknown') AND cost_microusd IS NULL)"
            " OR (status = 'settled' AND cost_microusd IS NOT NULL)"
            " OR (status = 'refunded' AND cost_microusd IS NOT NULL AND cost_microusd = 0)",
            name="ck_usage_status_cost",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    analysis_id: Mapped[UUID]
    attempt: Mapped[int]
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    day: Mapped[date]
    provider: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    reserved_microusd: Mapped[int] = mapped_column(BigInteger)
    cost_microusd: Mapped[int | None] = mapped_column(BigInteger)
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    status: Mapped[str] = mapped_column(Text)
    latency_ms: Mapped[int | None]
