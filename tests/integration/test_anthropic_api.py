"""The whole API with the Anthropic adapter, over a synthetic transport."""

import httpx
import httpx2
import pytest
from sqlalchemy import select

from app.api import main
from app.db.models import AnalysisCache, LLMBudgetDay, LLMUsage
from app.llm import anthropic_provider
from app.llm.pricing import actual_cost_microusd
from tests.anthropic_api import KEY, VALID_TEXT, FakeAPI, failure, message
from tests.virtual_clock import run

HEADERS = {"X-API-Key": "local-synthetic-api-key"}
INPUT = {"resume_text": "Synthetic Python", "job_text": "Synthetic Python Docker"}
COST = actual_cost_microusd("anthropic", "claude-opus-5-6", input_tokens=1000, output_tokens=200)


@pytest.fixture
def analyze(clean_database, monkeypatch):
    """Post one analysis and return the response, the synthetic API and the usage rows."""
    for name in ("ANTHROPIC_CUSTOM_HEADERS", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("API_KEY", HEADERS["X-API-Key"])
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "1.00")
    monkeypatch.setenv("DATABASE_URL", clean_database.url.render_as_string(hide_password=False))

    def analyze(*script):
        api = FakeAPI(*script)
        real = anthropic_provider.AnthropicProvider
        monkeypatch.setattr(
            anthropic_provider, "AnthropicProvider", lambda key: real(key, transport=api)
        )

        async def scenario():
            async with main.app.router.lifespan_context(main.app):
                transport = httpx.ASGITransport(app=main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post("/analyses", json=INPUT, headers=HEADERS)
                assert not api.closed
            assert api.closed
            return response

        response = run(scenario())
        with clean_database.connect() as connection:
            query = select(LLMUsage.__table__).order_by(LLMUsage.attempt)
            rows = connection.execute(query).mappings().all()
        assert len(api.requests) == len(rows)
        assert all(request.headers["authorization"] == f"Bearer {KEY}" for request in api.requests)
        return response, rows

    return analyze


def committed(engine):
    with engine.connect() as connection:
        return connection.execute(select(LLMBudgetDay.committed_microusd)).scalar_one()


def summary(rows):
    return [(row["status"], row["cost_microusd"]) for row in rows]


def test_success(clean_database, analyze):
    response, rows = analyze(message())

    assert response.status_code == 200
    result = response.json()
    assert (result["simulated"], result["model"]) == (False, "claude-opus-5-6")
    assert (result["score"], result["summary"]) == (50, "Synthetic summary")
    assert summary(rows) == [("settled", COST)]
    assert rows[0]["reserved_microusd"] > COST
    assert committed(clean_database) == COST
    with clean_database.connect() as connection:
        assert connection.execute(select(AnalysisCache.prompt_version)).scalars().all() == ["2"]


@pytest.mark.parametrize(
    "invalid",
    [
        message("{broken"),
        message(content=[]),
        message(content=[{"type": "text", "text": VALID_TEXT}, {"type": "text", "text": None}]),
        message(stop="schema_enforcement_failed"),
    ],
)
def test_second_attempt(clean_database, analyze, invalid):
    response, rows = analyze(invalid, message())

    assert response.status_code == 200
    assert summary(rows) == [("settled", COST), ("settled", COST)]
    assert committed(clean_database) == 2 * COST


@pytest.mark.parametrize(
    ("stop", "code"),
    [
        ("refusal", "llm_refused"),
        ("max_tokens", "llm_invalid_output"),
        ("model_context_window_exceeded", "llm_invalid_output"),
    ],
)
def test_stops_without_retry_are_charged(clean_database, analyze, stop, code):
    # The text is valid on purpose: the stop reason alone must refuse it.
    response, rows = analyze(message(stop=stop))

    assert (response.status_code, response.json()) == (502, {"detail": code})
    assert summary(rows) == [("settled", COST)]
    assert committed(clean_database) == COST


def test_rate_limit_is_refunded_and_retried(clean_database, analyze):
    response, rows = analyze(failure(429, {"retry-after": "7"}), message())

    assert response.status_code == 200
    assert summary(rows) == [("refunded", 0), ("settled", COST)]
    assert committed(clean_database) == COST


def test_rate_limit_twice(clean_database, analyze):
    response, rows = analyze(failure(429), failure(429))

    assert (response.status_code, response.json()) == (502, {"detail": "llm_unavailable"})
    assert summary(rows) == [("refunded", 0), ("refunded", 0)]
    assert committed(clean_database) == 0


@pytest.mark.parametrize(
    "error",
    [
        failure(529),
        httpx2.ReadTimeout("synthetic"),
        message(usage=None),
        message(usage={"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 200}),
        message(usage={"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": "7"}),
    ],
)
def test_unknown_cost_keeps_the_reservation(clean_database, analyze, error):
    _, rows = analyze(error, message())

    assert summary(rows)[0] == ("unknown", None)
    settled = sum(row["cost_microusd"] or 0 for row in rows)
    assert committed(clean_database) == rows[0]["reserved_microusd"] + settled


def test_fake_neither_reads_the_key_nor_creates_the_client(clean_database, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the fake provider must not need this")

    monkeypatch.setenv("API_KEY", HEADERS["X-API-Key"])
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(main, "anthropic_api_key", forbidden)
    monkeypatch.setattr(anthropic_provider, "AnthropicProvider", forbidden)

    async def start():
        async with main.app.router.lifespan_context(main.app):
            pass

    run(start())
