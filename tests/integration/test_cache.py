import logging
import traceback
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, func, select, update

from app.db.cache import (
    CacheDatabaseError,
    cache_key,
    clear_cache,
    load_cached_result,
    store_cached_result,
)
from app.db.models import AnalysisCache
from app.domain.contract import LLMOutput


def key(resume):
    return cache_key(
        api_key="synthetic-key",
        provider="fake",
        model="fake-1",
        prompt_version="1",
        vocabulary_version="1",
        redacted_resume=resume,
        redacted_job="Python",
    )


def result(summary="Synthetic summary"):
    return LLMOutput.model_validate(
        {"summary": summary, "suggestions": [{"term": "Python", "action": "Add example"}]},
        context={"job_terms": ["Python"]},
    )


def store(engine, key_hash, output):
    store_cached_result(
        engine,
        key_hash=key_hash,
        prompt_version="1",
        model="fake-1",
        result=output,
        ttl_hours=24,
    )


def test_read_write_expiry_purge_and_clear(clean_database):
    engine = clean_database
    expired_key = key("synthetic resume A")
    fresh_key = key("synthetic resume B")
    output = result()
    assert load_cached_result(engine, expired_key, ["Python"]) is None
    store(engine, expired_key, output)
    assert load_cached_result(engine, expired_key, ["Python"]) == output
    with engine.begin() as connection:
        row = connection.execute(select(AnalysisCache.__table__)).mappings().one()
        assert row["expires_at"] - row["created_at"] == timedelta(hours=24)
        assert row["result_json"] == output.model_dump()
        connection.execute(
            update(AnalysisCache)
            .where(AnalysisCache.key_hash == expired_key)
            .values(
                created_at=func.statement_timestamp() - timedelta(hours=25),
                expires_at=func.statement_timestamp() - timedelta(hours=1),
            )
        )
    assert load_cached_result(engine, expired_key, ["Python"]) is None
    with engine.connect() as connection:
        assert connection.execute(select(AnalysisCache.key_hash)).scalar_one() == expired_key

    store(engine, fresh_key, output)
    assert load_cached_result(engine, fresh_key, ["Python"]) == output
    with engine.connect() as connection:
        assert connection.execute(select(AnalysisCache.key_hash)).scalar_one() == fresh_key
    refreshed = result("Updated summary")
    store(engine, fresh_key, refreshed)
    assert load_cached_result(engine, fresh_key, ["Python"]) == refreshed

    clear_cache(engine)
    assert load_cached_result(engine, fresh_key, ["Python"]) is None
    with engine.connect() as connection:
        assert connection.execute(select(AnalysisCache.key_hash)).all() == []


def assert_safe_database_error(operation, marker, caplog):
    with pytest.raises(CacheDatabaseError) as caught:
        try:
            operation()
        except CacheDatabaseError:
            logging.getLogger(__name__).exception("cache operation failed")
            raise

    error = caught.value
    assert str(error) == "cache_database_error"
    assert error.__cause__ is None
    assert error.__context__ is None
    assert marker not in str(error)
    assert marker not in "".join(traceback.format_exception(error))
    assert marker not in caplog.text


def test_write_database_error_does_not_expose_result(clean_database, caplog):
    engine = clean_database
    marker = "MARKED_SYNTHETIC_SUMMARY"
    # Bypass validation to exercise the separate database-error boundary.
    invalid = result().model_copy(update={"summary": marker + "\x00"})
    key_hash = key("synthetic write failure")
    assert_safe_database_error(lambda: store(engine, key_hash, invalid), marker, caplog)
    assert load_cached_result(engine, key_hash, ["Python"]) is None


def test_read_database_error_does_not_expose_result(clean_database, caplog):
    engine = clean_database
    marker = "MARKED_SYNTHETIC_SUMMARY"
    key_hash = key("synthetic read failure")
    store(engine, key_hash, result(marker))

    def reject_summary_cast(conn, cursor, statement, parameters, context, executemany):
        # PostgreSQL reports the value that cannot be cast, even with hidden parameters.
        statement = statement.replace(
            "analysis_cache.result_json", "(analysis_cache.result_json->>'summary')::integer"
        )
        return statement, parameters

    event.listen(engine, "before_cursor_execute", reject_summary_cast, retval=True)
    try:
        assert_safe_database_error(
            lambda: load_cached_result(engine, key_hash, ["Python"]), marker, caplog
        )
    finally:
        event.remove(engine, "before_cursor_execute", reject_summary_cast)
    assert load_cached_result(engine, key_hash, ["Python"]) == result(marker)


def test_stale_contract_is_a_cache_miss_without_logging_content(clean_database, caplog):
    engine = clean_database
    marker = "MARKED_SYNTHETIC_TERM"
    key_hash = key("synthetic old contract")
    output = LLMOutput.model_validate(
        {
            "summary": "Synthetic summary",
            "suggestions": [{"term": marker, "action": "Add example"}],
        },
        context={"job_terms": [marker]},
    )
    store(engine, key_hash, output)
    assert load_cached_result(engine, key_hash, ["Docker"]) is None
    assert marker not in caplog.text
    assert load_cached_result(engine, key_hash, [marker]) == output


def test_cache_expiration_uses_database_clock(clean_database):
    engine = clean_database
    key_hash = key("synthetic clock test")
    output = result()
    store(engine, key_hash, output)
    expires = datetime(2000, 1, 2, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(
            update(AnalysisCache)
            .where(AnalysisCache.key_hash == key_hash)
            .values(created_at=expires - timedelta(hours=24), expires_at=expires)
        )

    database_time = "2000-01-01 23:59:59+00"

    def substitute_database_clock(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(
            "statement_timestamp()", f"TIMESTAMPTZ '{database_time}'"
        ), parameters

    event.listen(engine, "before_cursor_execute", substitute_database_clock, retval=True)
    try:
        assert load_cached_result(engine, key_hash, ["Python"]) == output
        database_time = "2000-01-02 00:00:00+00"
        assert load_cached_result(engine, key_hash, ["Python"]) is None
    finally:
        event.remove(engine, "before_cursor_execute", substitute_database_clock)
