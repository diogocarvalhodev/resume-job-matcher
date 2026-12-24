import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.settings import load_settings


@pytest.fixture(autouse=True)
def default_environment(monkeypatch):
    for name in (
        "LLM_PROVIDER",
        "LLM_MODEL",
        "LLM_DAILY_BUDGET_USD",
        "CACHE_TTL_HOURS",
        "ANTHROPIC_API_KEY",
    ):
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


@pytest.mark.parametrize("value", ["0", "-1", "bad", "10000000000000000"])
def test_bad_ttl(monkeypatch, value):
    monkeypatch.setenv("CACHE_TTL_HOURS", value)
    with pytest.raises(ValueError):
        load_settings()


@pytest.mark.parametrize(
    "key", [None, "", "short", " xxxxxxxxxxxxxxxx", "xxxxxxxxxxxxxxxx\n", "é" * 16]
)
def test_api_refuses_missing_or_weak_key(monkeypatch, key):
    if key is None:
        monkeypatch.delenv("API_KEY", raising=False)
    else:
        monkeypatch.setenv("API_KEY", key)
    with pytest.raises(ValueError, match="API_KEY"), TestClient(app):
        pytest.fail("startup accepted an invalid API key")


@pytest.mark.parametrize(
    "variables,message",
    [
        ({"LLM_PROVIDER": "anthropic"}, "requires ANTHROPIC_API_KEY"),
        ({"LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": ""}, "requires ANTHROPIC_API_KEY"),
        ({"LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "  "}, "requires ANTHROPIC_API_KEY"),
        ({"LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "a\n"}, "requires ANTHROPIC_API_KEY"),
        ({"LLM_PROVIDER": "anthropic", "LLM_MODEL": "unknown"}, "no price"),
        ({"LLM_PROVIDER": "unknown"}, "no price"),
        ({"LLM_DAILY_BUDGET_USD": "-1"}, "daily budget"),
        ({"CACHE_TTL_HOURS": "0"}, "cache TTL"),
        ({"CACHE_TTL_HOURS": "invalid"}, "cache TTL"),
    ],
)
def test_api_validates_settings_on_startup(monkeypatch, variables, message):
    monkeypatch.setenv("API_KEY", "local-synthetic-api-key")
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=message), TestClient(app):
        pytest.fail("startup accepted invalid settings")
