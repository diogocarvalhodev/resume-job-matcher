from datetime import timedelta

from sqlalchemy import func, select, update

from app.db.cache import cache_key, clear_cache, load_cached_result, store_cached_result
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
