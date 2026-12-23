import logging
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, func, insert, select
from sqlalchemy.exc import IntegrityError

from app.db.budget import reserve, settle
from app.db.models import LLMBudgetDay, LLMUsage


def make_reservation(engine, *, amount=30, limit=100, analysis_id=None, attempt=1, provider="fake"):
    return reserve(
        engine,
        analysis_id=analysis_id or uuid4(),
        attempt=attempt,
        provider=provider,
        model="fake-1" if provider == "fake" else "claude-opus-5-6",
        reserved_microusd=amount,
        daily_budget_microusd=limit,
    )


def budget_rows(engine):
    with engine.connect() as connection:
        return connection.execute(
            select(LLMBudgetDay.day, LLMBudgetDay.provider, LLMBudgetDay.committed_microusd)
        ).all()


def usage_rows(engine):
    with engine.connect() as connection:
        return connection.execute(select(LLMUsage)).mappings().all()


def race(engine, count, statement_prefix, operation):
    """Release all workers at the same database statement, before any can execute it."""
    barrier = Barrier(count)

    def synchronize(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith(statement_prefix):
            barrier.wait(timeout=10)

    event.listen(engine, "before_cursor_execute", synchronize)
    try:
        with ThreadPoolExecutor(max_workers=count) as executor:
            futures = [executor.submit(operation, index) for index in range(count)]
            return [future.result(timeout=15) for future in futures]
    finally:
        event.remove(engine, "before_cursor_execute", synchronize)


def test_concurrent_reservations_near_ceiling(clean_database):
    engine = clean_database
    assert make_reservation(engine, amount=75)
    results = race(
        engine,
        8,
        "UPDATE llm_budget_day",
        lambda _: make_reservation(engine, amount=10),
    )
    assert sum(result is not None for result in results) == 2
    assert budget_rows(engine)[0].committed_microusd == 95
    assert len(usage_rows(engine)) == 3
    assert sum(row["reserved_microusd"] for row in usage_rows(engine)) == 95


def test_simultaneous_first_reservation_of_day(clean_database):
    engine = clean_database
    results = race(
        engine,
        8,
        "INSERT INTO llm_budget_day",
        lambda _: make_reservation(engine, amount=30),
    )
    assert sum(result is not None for result in results) == 3
    rows = budget_rows(engine)
    assert len(rows) == 1
    assert rows[0].committed_microusd == 90
    assert len(usage_rows(engine)) == 3


def test_refusal_writes_nothing(clean_database):
    engine = clean_database
    assert make_reservation(engine, amount=101) is None
    assert budget_rows(engine) == []
    assert usage_rows(engine) == []
    assert make_reservation(engine, amount=100)
    assert make_reservation(engine, amount=1) is None
    assert budget_rows(engine)[0].committed_microusd == 100
    assert len(usage_rows(engine)) == 1


def test_failed_usage_insert_rolls_back_reservation(clean_database):
    engine = clean_database
    analysis_id = uuid4()
    assert make_reservation(engine, analysis_id=analysis_id, amount=30)
    with pytest.raises(IntegrityError):
        make_reservation(engine, analysis_id=analysis_id, amount=30)
    assert budget_rows(engine)[0].committed_microusd == 30
    assert len(usage_rows(engine)) == 1
    assert make_reservation(engine, analysis_id=analysis_id, attempt=2, amount=30)
    assert budget_rows(engine)[0].committed_microusd == 60


def test_failed_first_usage_insert_rolls_back_day(clean_database):
    with pytest.raises(IntegrityError):
        make_reservation(clean_database, attempt=3)
    assert budget_rows(clean_database) == []
    assert usage_rows(clean_database) == []


def test_providers_have_independent_daily_budgets(clean_database):
    assert make_reservation(clean_database, provider="fake", amount=100)
    assert make_reservation(clean_database, provider="anthropic", amount=100)
    assert make_reservation(clean_database, provider="fake", amount=1) is None
    assert {row.provider: row.committed_microusd for row in budget_rows(clean_database)} == {
        "fake": 100,
        "anthropic": 100,
    }


@pytest.mark.parametrize(
    "status,cost,committed", [("settled", 12, 12), ("unknown", None, 30), ("refunded", 0, 0)]
)
def test_settlement_outcomes(clean_database, status, cost, committed):
    engine = clean_database
    usage_id = make_reservation(engine)
    assert settle(engine, usage_id, status=status, cost_microusd=cost, latency_ms=10)
    assert budget_rows(engine)[0].committed_microusd == committed
    row = usage_rows(engine)[0]
    assert row["status"] == status
    assert row["cost_microusd"] == cost
    assert row["reserved_microusd"] == 30
    assert row["latency_ms"] == 10
    assert not settle(engine, usage_id, status="refunded", cost_microusd=0)
    assert budget_rows(engine)[0].committed_microusd == committed


def test_simultaneous_settlement_is_applied_once(clean_database):
    engine = clean_database
    usage_id = make_reservation(engine)
    costs = [11, 19]
    results = race(
        engine,
        2,
        "UPDATE llm_usage",
        lambda index: settle(
            engine,
            usage_id,
            status="settled",
            cost_microusd=costs[index],
            input_tokens=1,
            output_tokens=2,
        ),
    )
    assert results.count(True) == 1
    winner = costs[results.index(True)]
    assert budget_rows(engine)[0].committed_microusd == winner
    row = usage_rows(engine)[0]
    assert row["cost_microusd"] == winner
    assert (row["input_tokens"], row["output_tokens"]) == (1, 2)


def test_actual_cost_above_reservation_is_recorded_and_logged(clean_database, caplog):
    engine = clean_database
    usage_id = make_reservation(engine, amount=90)
    with caplog.at_level(logging.WARNING):
        assert settle(engine, usage_id, status="settled", cost_microusd=120)
    assert budget_rows(engine)[0].committed_microusd == 120
    assert usage_rows(engine)[0]["cost_microusd"] == 120
    assert "reservation_cost_exceeded" in caplog.text
    assert make_reservation(engine, amount=1) is None


def test_invalid_settlement_rolls_back(clean_database):
    engine = clean_database
    usage_id = make_reservation(engine)
    with pytest.raises(IntegrityError):
        settle(engine, usage_id, status="refunded", cost_microusd=1)
    assert usage_rows(engine)[0]["status"] == "reserved"
    assert budget_rows(engine)[0].committed_microusd == 30
    assert settle(engine, usage_id, status="refunded", cost_microusd=0)


def test_process_death_keeps_open_reservation(clean_database):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
from uuid import uuid4
from sqlalchemy import create_engine
from app.db.budget import reserve
engine = create_engine(os.environ["DATABASE_URL"], hide_parameters=True)
usage_id = reserve(engine, analysis_id=uuid4(), attempt=1, provider="fake", model="fake-1",
                   reserved_microusd=80, daily_budget_microusd=100)
assert usage_id is not None
os._exit(9)
""",
        ],
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 9, result.stderr.decode()
    assert make_reservation(clean_database, amount=30) is None
    assert budget_rows(clean_database)[0].committed_microusd == 80
    row = usage_rows(clean_database)[0]
    assert row["status"] == "reserved"
    assert row["cost_microusd"] is None


def test_settlement_after_utc_midnight_uses_reservation_day(clean_database):
    engine = clean_database
    usage_id = uuid4()
    with engine.begin() as connection:
        now = connection.execute(select(func.statement_timestamp())).scalar_one().astimezone(UTC)
        at = datetime.combine(now.date(), time.min, tzinfo=UTC) - timedelta(microseconds=1)
        connection.execute(
            insert(LLMBudgetDay).values(day=at.date(), provider="fake", committed_microusd=30)
        )
        connection.execute(
            insert(LLMUsage).values(
                id=usage_id,
                analysis_id=uuid4(),
                attempt=1,
                at=at,
                day=at.date(),
                provider="fake",
                model="fake-1",
                reserved_microusd=30,
                status="reserved",
            )
        )
    assert make_reservation(engine, amount=80)
    assert settle(engine, usage_id, status="settled", cost_microusd=10)
    days = {row.day: row.committed_microusd for row in budget_rows(engine)}
    assert days[at.date()] == 10
    assert len(days) == 2
    assert sum(days.values()) == 90


@pytest.mark.parametrize("zone", ["Etc/GMT+12", "Pacific/Kiritimati"])
def test_reservation_day_is_utc_even_in_non_utc_database_session(clean_database, zone):
    engine = create_engine(clean_database.url, connect_args={"options": f"-c timezone={zone}"})
    try:
        assert make_reservation(engine)
        row = usage_rows(engine)[0]
        assert row["day"] == row["at"].astimezone(UTC).date()
        assert budget_rows(engine)[0].day == row["day"]
    finally:
        engine.dispose()


def test_reservation_uses_database_clock(clean_database):
    engine = clean_database

    def substitute_database_clock(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(
            "statement_timestamp()", "TIMESTAMPTZ '2000-01-02 00:00:01+00'"
        ), parameters

    event.listen(engine, "before_cursor_execute", substitute_database_clock, retval=True)
    try:
        assert make_reservation(engine)
    finally:
        event.remove(engine, "before_cursor_execute", substitute_database_clock)

    expected = datetime(2000, 1, 2, 0, 0, 1, tzinfo=UTC)
    row = usage_rows(engine)[0]
    assert row["at"] == expected
    assert row["day"] == expected.date()
    assert budget_rows(engine)[0].day == expected.date()
