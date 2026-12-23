import pytest

from app.settings import load_settings


@pytest.fixture(autouse=True)
def default_environment(monkeypatch):
    for name in ("LLM_PROVIDER", "LLM_MODEL", "LLM_DAILY_BUDGET_USD", "CACHE_TTL_HOURS"):
        monkeypatch.delenv(name, raising=False)


def test_default_settings():
    settings = load_settings()
    assert settings.llm_provider == "fake"
    assert settings.llm_model == "fake-1"
    assert settings.llm_daily_budget_microusd == 1_000_000
    assert settings.cache_ttl_hours == 24


def test_real_settings(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "0.000003")
    monkeypatch.setenv("CACHE_TTL_HOURS", "3")
    settings = load_settings()
    assert settings.llm_model == "claude-opus-5-6"
    assert settings.llm_daily_budget_microusd == 3
    assert settings.cache_ttl_hours == 3


def test_fake_has_own_model(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "unknown")
    assert load_settings().llm_model == "fake-1"


def test_unknown_real_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_MODEL", "unknown")
    with pytest.raises(ValueError, match="no price"):
        load_settings()


def test_unknown_provider(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "unknown")
    with pytest.raises(ValueError, match="no price"):
        load_settings()


@pytest.mark.parametrize("value", ["-1", "NaN", "Infinity", "0.0000001", "bad", "1e20"])
def test_bad_budget(monkeypatch, value):
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", value)
    with pytest.raises(ValueError):
        load_settings()


@pytest.mark.parametrize("value", ["0", "-1", "bad"])
def test_bad_ttl(monkeypatch, value):
    monkeypatch.setenv("CACHE_TTL_HOURS", value)
    with pytest.raises(ValueError):
        load_settings()
