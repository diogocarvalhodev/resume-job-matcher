"""Short, independent transactions for committing and settling usage."""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import Date, Engine, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.models import LLMBudgetDay, LLMUsage

logger = logging.getLogger(__name__)

SettlementStatus = Literal["settled", "unknown", "refunded"]


@dataclass(frozen=True)
class UsageSummary:
    day: date
    provider: str
    daily_budget_microusd: int
    committed_microusd: int
    spent_microusd: int
    reserved_microusd: int
    calls_by_status: dict[str, int]


def usage_summary(engine: Engine, *, provider: str, daily_budget_microusd: int) -> UsageSummary:
    # One statement uses one PostgreSQL snapshot and one UTC day, even across settlement
    # or midnight. An untouched day still has a summary with zero values.
    day = func.timezone("UTC", func.statement_timestamp()).cast(Date)
    committed = (
        select(LLMBudgetDay.committed_microusd)
        .where(LLMBudgetDay.day == day, LLMBudgetDay.provider == provider)
        .scalar_subquery()
    )
    statuses = ("reserved", "unknown", "settled", "refunded")
    query = select(
        day.label("day"),
        func.coalesce(committed, 0).label("committed"),
        func.coalesce(func.sum(LLMUsage.cost_microusd), 0).label("spent"),
        func.coalesce(
            func.sum(LLMUsage.reserved_microusd).filter(
                LLMUsage.status.in_(("reserved", "unknown"))
            ),
            0,
        ).label("reserved_amount"),
        *(func.count().filter(LLMUsage.status == status).label(status) for status in statuses),
    ).where(LLMUsage.day == day, LLMUsage.provider == provider)
    with engine.connect() as connection:
        row = connection.execute(query).mappings().one()
    return UsageSummary(
        day=row["day"],
        provider=provider,
        daily_budget_microusd=daily_budget_microusd,
        committed_microusd=int(row["committed"]),
        spent_microusd=int(row["spent"]),
        reserved_microusd=int(row["reserved_amount"]),
        calls_by_status={status: row[status] for status in statuses},
    )


def reserve(
    engine: Engine,
    *,
    analysis_id: UUID,
    attempt: int,
    provider: str,
    model: str,
    reserved_microusd: int,
    daily_budget_microusd: int,
) -> UUID | None:
    """Return the committed usage ID, or None when the daily budget is exhausted."""
    if reserved_microusd < 0 or daily_budget_microusd < 0:
        raise ValueError("budget and reservation must be nonnegative")
    if reserved_microusd > daily_budget_microusd:
        return None

    usage_id = uuid4()
    with engine.begin() as connection:
        at: datetime = connection.execute(select(func.statement_timestamp())).scalar_one()
        day = at.astimezone(UTC).date()
        connection.execute(
            pg_insert(LLMBudgetDay)
            .values(day=day, provider=provider, committed_microusd=0)
            .on_conflict_do_nothing(index_elements=[LLMBudgetDay.day, LLMBudgetDay.provider])
        )
        updated = connection.execute(
            update(LLMBudgetDay)
            .where(
                LLMBudgetDay.day == day,
                LLMBudgetDay.provider == provider,
                LLMBudgetDay.committed_microusd <= daily_budget_microusd - reserved_microusd,
            )
            .values(committed_microusd=LLMBudgetDay.committed_microusd + reserved_microusd)
            .returning(LLMBudgetDay.day)
        ).scalar_one_or_none()
        if updated is None:
            connection.rollback()
            return None
        connection.execute(
            insert(LLMUsage).values(
                id=usage_id,
                analysis_id=analysis_id,
                attempt=attempt,
                at=at,
                day=day,
                provider=provider,
                model=model,
                reserved_microusd=reserved_microusd,
                status="reserved",
            )
        )
    return usage_id


def settle(
    engine: Engine,
    usage_id: UUID,
    *,
    status: SettlementStatus,
    cost_microusd: int | None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    latency_ms: int | None = None,
) -> bool:
    """Finalize an open reservation once. Return False if it is already closed or missing."""
    if status not in ("settled", "unknown", "refunded"):
        raise ValueError("invalid settlement status")

    with engine.begin() as connection:
        usage = connection.execute(
            update(LLMUsage)
            .where(LLMUsage.id == usage_id, LLMUsage.status == "reserved")
            .values(
                status=status,
                cost_microusd=cost_microusd,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                latency_ms=latency_ms,
            )
            .returning(
                LLMUsage.day,
                LLMUsage.provider,
                LLMUsage.reserved_microusd,
                LLMUsage.analysis_id,
            )
        ).one_or_none()
        if usage is None:
            return False

        if cost_microusd is not None:
            delta = cost_microusd - usage.reserved_microusd
            connection.execute(
                update(LLMBudgetDay)
                .where(LLMBudgetDay.day == usage.day, LLMBudgetDay.provider == usage.provider)
                .values(committed_microusd=LLMBudgetDay.committed_microusd + delta)
            )

    if cost_microusd is not None and cost_microusd > usage.reserved_microusd:
        logger.warning(
            "reservation_cost_exceeded analysis_id=%s reserved_microusd=%d cost_microusd=%d",
            usage.analysis_id,
            usage.reserved_microusd,
            cost_microusd,
        )
    return True
