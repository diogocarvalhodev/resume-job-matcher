from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from app.db.models import LLMBudgetDay, LLMUsage


@pytest.mark.parametrize(
    "changes,constraint",
    [
        ({"attempt": 0}, "ck_usage_attempt"),
        ({"attempt": 3}, "ck_usage_attempt"),
        ({"reserved_microusd": -1}, "ck_usage_reserved_nonnegative"),
        ({"status": "settled", "cost_microusd": -1}, "ck_usage_cost_nonnegative"),
        ({"input_tokens": -1}, "ck_usage_input_nonnegative"),
        ({"output_tokens": -1}, "ck_usage_output_nonnegative"),
        ({"latency_ms": -1}, "ck_usage_latency_nonnegative"),
        ({"status": "invalid"}, "ck_usage_status_cost"),
        ({"status": "settled"}, "ck_usage_status_cost"),
        ({"status": "unknown", "cost_microusd": 1}, "ck_usage_status_cost"),
        ({"status": "reserved", "cost_microusd": 0}, "ck_usage_status_cost"),
        ({"status": "refunded"}, "ck_usage_status_cost"),
        ({"status": "refunded", "cost_microusd": 1}, "ck_usage_status_cost"),
        ({"provider": "missing"}, "llm_usage_day_provider_fkey"),
    ],
)
def test_usage_constraints(clean_database, changes, constraint):
    at = datetime.now(UTC)
    with clean_database.begin() as connection:
        connection.execute(
            insert(LLMBudgetDay).values(day=at.date(), provider="fake", committed_microusd=10)
        )
    fields = {
        "id": uuid4(),
        "analysis_id": uuid4(),
        "attempt": 1,
        "at": at,
        "day": at.date(),
        "provider": "fake",
        "model": "fake-1",
        "reserved_microusd": 10,
        "status": "reserved",
    }
    with pytest.raises(IntegrityError) as caught, clean_database.begin() as connection:
        connection.execute(insert(LLMUsage).values(**{**fields, **changes}))
    assert caught.value.orig.diag.constraint_name == constraint


def test_budget_nonnegative(clean_database):
    with pytest.raises(IntegrityError) as caught, clean_database.begin() as connection:
        connection.execute(
            insert(LLMBudgetDay).values(
                day=datetime.now(UTC).date(), provider="fake", committed_microusd=-1
            )
        )
    assert caught.value.orig.diag.constraint_name == "ck_budget_nonnegative"
