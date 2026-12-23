import hmac

import pytest

from app.db.cache import cache_key


@pytest.fixture
def fields():
    return {
        "api_key": "synthetic-key",
        "provider": "fake",
        "model": "fake-1",
        "prompt_version": "1",
        "vocabulary_version": "1",
        "redacted_resume": 'Python "SQL"',
        "redacted_job": "Docker",
    }


def test_key_is_stable_and_has_sha256_length(fields):
    assert cache_key(**fields) == cache_key(**fields)
    assert len(bytes.fromhex(cache_key(**fields))) == 32


def test_key_uses_hmac_sha256_over_unambiguous_json(fields):
    encoded = b'["fake","fake-1","1","1","Python \\"SQL\\"","Docker"]'
    assert cache_key(**fields) == hmac.digest(b"synthetic-key", encoded, "sha256").hex()


@pytest.mark.parametrize(
    "field",
    [
        "api_key",
        "provider",
        "model",
        "prompt_version",
        "vocabulary_version",
        "redacted_resume",
        "redacted_job",
    ],
)
def test_all_fields_affect_key(fields, field):
    changed = {**fields, field: fields[field] + "x"}
    assert cache_key(**fields) != cache_key(**changed)


def test_swapping_texts_changes_key(fields):
    swapped = {
        **fields,
        "redacted_resume": fields["redacted_job"],
        "redacted_job": fields["redacted_resume"],
    }
    assert cache_key(**fields) != cache_key(**swapped)


def test_moving_input_across_field_boundary_changes_key(fields):
    first = {**fields, "redacted_resume": 'a"', "redacted_job": "\\b"}
    second = {**fields, "redacted_resume": "a", "redacted_job": '"\\b'}
    assert cache_key(**first) != cache_key(**second)
