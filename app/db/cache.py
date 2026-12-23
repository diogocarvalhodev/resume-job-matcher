"""Store validated results with expiration evaluated by PostgreSQL."""

import hashlib
import hmac
import json
from collections.abc import Collection
from datetime import timedelta

from pydantic import ValidationError
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.db.models import AnalysisCache
from app.domain.contract import LLMOutput


class CacheDatabaseError(RuntimeError):
    """A database failure with a fixed, content-free error code."""

    def __init__(self) -> None:
        super().__init__("cache_database_error")


def cache_key(
    *,
    api_key: str,
    provider: str,
    model: str,
    prompt_version: str,
    vocabulary_version: str,
    redacted_resume: str,
    redacted_job: str,
) -> str:
    fields = [provider, model, prompt_version, vocabulary_version, redacted_resume, redacted_job]
    message = json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hmac.new(api_key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def load_cached_result(
    engine: Engine, key_hash: str, job_terms: Collection[str]
) -> LLMOutput | None:
    try:
        with engine.connect() as connection:
            result = connection.execute(
                select(AnalysisCache.result_json).where(
                    AnalysisCache.key_hash == key_hash,
                    AnalysisCache.expires_at > func.statement_timestamp(),
                )
            ).scalar_one_or_none()
    except SQLAlchemyError:
        pass
    else:
        if result is None:
            return None
        try:
            return LLMOutput.model_validate(result, context={"job_terms": frozenset(job_terms)})
        except ValidationError:
            return None
    # Raise outside the handler so the database error is absent from the exception chain.
    raise CacheDatabaseError()


def store_cached_result(
    engine: Engine,
    *,
    key_hash: str,
    prompt_version: str,
    model: str,
    result: LLMOutput,
    ttl_hours: int,
) -> None:
    if ttl_hours <= 0:
        raise ValueError("cache TTL must be positive")
    try:
        with engine.begin() as connection:
            connection.execute(
                delete(AnalysisCache).where(AnalysisCache.expires_at <= func.statement_timestamp())
            )
            statement = insert(AnalysisCache).values(
                key_hash=key_hash,
                prompt_version=prompt_version,
                model=model,
                result_json=result.model_dump(mode="json"),
                created_at=func.statement_timestamp(),
                expires_at=func.statement_timestamp() + timedelta(hours=ttl_hours),
            )
            connection.execute(
                statement.on_conflict_do_update(
                    index_elements=[AnalysisCache.key_hash],
                    set_={
                        "prompt_version": statement.excluded.prompt_version,
                        "model": statement.excluded.model,
                        "result_json": statement.excluded.result_json,
                        "created_at": statement.excluded.created_at,
                        "expires_at": statement.excluded.expires_at,
                    },
                )
            )
    except SQLAlchemyError:
        pass
    else:
        return
    # Suppressing display alone would still leave the original error in __context__.
    raise CacheDatabaseError()


def clear_cache(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(delete(AnalysisCache))
