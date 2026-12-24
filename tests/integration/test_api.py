import asyncio
import json
import logging
import math
import os
import queue
import re
import subprocess
import sys
import threading
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text, update

from app import service as service_module
from app.api.main import app
from app.api.middleware import MAX_BODY_BYTES
from app.api.schemas import AnalysisInput
from app.db.budget import reserve, settle, usage_summary
from app.db.models import AnalysisCache, LLMBudgetDay, LLMUsage
from app.llm.fake import FakeProvider, FakeStep
from app.llm.provider import LLMResponse, ProviderError, ProviderErrorKind, StopReason, TokenUsage
from tests.virtual_clock import run

KEY = "local-synthetic-api-key"
HEADERS = {"X-API-Key": KEY}
MARKER = "SYNTHETIC_PRIVATE_MARKER"
CACHED_MARKER = "SYNTHETIC_CACHED_RESULT_MARKER"
INPUT = {"resume_text": f"{MARKER} Python", "job_text": f"{MARKER} Python Docker"}
VALID_OUTPUT = {
    "summary": "Synthetic summary",
    "suggestions": [{"term": None, "action": "Add detail"}],
}


@pytest.fixture
def api_environment(clean_database, monkeypatch):
    monkeypatch.setenv("API_KEY", KEY)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "1.00")
    monkeypatch.setenv("CACHE_TTL_HOURS", "24")
    return clean_database


@pytest.fixture
def client(api_environment):
    with TestClient(app) as client:
        yield client


def database_rows(engine, table):
    with engine.connect() as connection:
        return connection.execute(select(table.__table__)).mappings().all()


def test_engine_limits_and_logging(client):
    engine = app.state.engine
    assert engine.hide_parameters
    assert engine.pool._pre_ping
    assert engine.pool.timeout() == 5
    with engine.connect() as connection:
        assert connection.execute(text("SHOW statement_timeout")).scalar_one() == "5s"
    assert logging.getLogger("sqlalchemy.engine.Engine").getEffectiveLevel() > logging.DEBUG
    assert logging.getLogger("uvicorn.access").disabled


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "incorrect"}, HEADERS])
def test_key_on_every_route(client, api_environment, headers):
    authorized = headers == HEADERS
    for method, path, success in (
        ("POST", "/analyses", 200),
        ("GET", "/usage/summary", 200),
        ("DELETE", "/cache", 204),
        ("GET", f"/analyses/{MARKER}", 404),
        ("GET", "/docs/oauth2-redirect", 200),
    ):
        response = client.request(method, path, json=INPUT, headers=headers)
        assert response.status_code == (success if authorized else 401)
        if response.status_code == 204:
            assert response.content == b""
    for path in ("/health", "/docs", "/openapi.json"):
        assert client.get(path, headers=headers).status_code == 200
    assert len(database_rows(api_environment, LLMUsage)) == int(authorized)


def test_analysis_cache_and_delete(client, api_environment):
    first = client.post("/analyses", json=INPUT, headers=HEADERS)
    assert first.status_code == 200
    result = first.json()
    assert set(result) == {
        "id",
        "score",
        "matched_terms",
        "missing_terms",
        "summary",
        "suggestions",
        "cached",
        "simulated",
        "model",
    }
    assert result["score"] == 50
    assert result["matched_terms"] == ["Python"]
    assert result["missing_terms"] == ["Docker"]
    assert (result["cached"], result["simulated"], result["model"]) == (False, True, "fake-1")
    second = client.post("/analyses", json=INPUT, headers=HEADERS).json()
    assert second["cached"] is True
    assert second["id"] != result["id"]
    assert len(database_rows(api_environment, LLMUsage)) == 1
    assert client.delete("/cache", headers=HEADERS).status_code == 204
    assert not database_rows(api_environment, AnalysisCache)
    assert client.post("/analyses", json=INPUT, headers=HEADERS).json()["cached"] is False
    assert len(database_rows(api_environment, LLMUsage)) == 2


def test_readme_demo_matches_api(client):
    root = Path(__file__).resolve().parents[2]
    request = (root / "demo/request.json").read_text(encoding="utf-8")
    AnalysisInput.model_validate_json(request)
    readme = (root / "README.md").read_text(encoding="utf-8")
    example = json.loads(readme.split("```json\n", 1)[1].split("\n```", 1)[0])
    response = client.post(
        "/analyses",
        content=request.encode("utf-8"),
        headers={**HEADERS, "Content-Type": "application/json"},
    )
    assert response.status_code == 200
    result = response.json()
    assert UUID(result.pop("id")).version == UUID(example.pop("id")).version == 4
    assert result == example
    assert result["matched_terms"] and result["missing_terms"]


@pytest.mark.parametrize("field,limit", [("resume_text", 20_000), ("job_text", 10_000)])
def test_character_limit(client, api_environment, field, limit):
    valid = {**INPUT, field: "\U0001f680" * limit}
    assert client.post("/analyses", json=valid, headers=HEADERS).status_code == 200
    invalid = {**valid, field: valid[field] + "x"}
    response = client.post("/analyses", json=invalid, headers=HEADERS)
    assert response.status_code == 422
    assert response.json() == {"detail": "invalid_request"}
    assert len(database_rows(api_environment, LLMUsage)) == 1


@pytest.mark.parametrize("field", ["resume_text", "job_text"])
@pytest.mark.parametrize(
    "value", ["", " \n\t", f"{MARKER}\x00", f"{MARKER}\ud800", f"{MARKER}\udfff", 12, None]
)
def test_invalid_text(client, api_environment, field, value):
    body = json.dumps({**INPUT, field: value}).encode()
    response = client.post(
        "/analyses", content=body, headers={**HEADERS, "Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "invalid_request"}
    assert not database_rows(api_environment, LLMUsage)


def test_extra_field_and_bad_json(client, api_environment):
    for content in (json.dumps({**INPUT, MARKER: MARKER}), f'{{"{MARKER}": '):
        response = client.post(
            "/analyses", content=content, headers={**HEADERS, "Content-Type": "application/json"}
        )
        assert response.status_code == 422
        assert response.json() == {"detail": "invalid_request"}
    assert not database_rows(api_environment, LLMUsage)


@pytest.mark.parametrize(
    "content",
    [
        b'{"resume_text":"\xff", "job_text":"' + MARKER.encode() + b'"}',
        b"[" * 10_000 + json.dumps(MARKER).encode() + b"]" * 10_000,
        b'{"resume_text":"' + MARKER.encode() + b'", "job_text":' + b"9" * 6_000 + b"}",
    ],
    ids=["invalid-utf8", "nested-json", "oversized-integer"],
)
def test_unreadable_body_is_invalid_request(client, api_environment, content):
    response = client.post(
        "/analyses", content=content, headers={**HEADERS, "Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "invalid_request"}
    assert not database_rows(api_environment, LLMUsage)


def test_not_found_has_fixed_code(client):
    response = client.get(f"/analyses/{MARKER}", headers=HEADERS)
    assert response.status_code == 404
    assert response.json() == {"detail": "not_found"}


def test_method_not_allowed_has_fixed_code_and_allow_header(client):
    response = client.get("/analyses", headers=HEADERS)
    assert response.status_code == 405
    assert response.json() == {"detail": "method_not_allowed"}
    assert response.headers["Allow"] == "POST"


def test_trailing_slash_does_not_redirect(client, api_environment):
    response = client.post(
        f"/analyses/?tag={MARKER}", json=INPUT, headers=HEADERS, follow_redirects=False
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "not_found"}
    assert "Location" not in response.headers
    assert not database_rows(api_environment, LLMUsage)


def raw_request(chunks, *, key=KEY, length=None):
    """Drive ASGI receive directly, including headers an HTTP parser would normalize."""
    messages = []
    received = 0
    headers = [(b"content-type", b"application/json")]
    if key is not None:
        headers.append((b"x-api-key", key.encode()))
    if length is not None:
        headers.append((b"content-length", str(length).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/analyses",
        "root_path": "",
        "query_string": b"",
        "headers": headers,
    }

    async def receive():
        nonlocal received
        chunk = chunks[received]
        received += 1
        return {"type": "http.request", "body": chunk, "more_body": received < len(chunks)}

    async def send(message):
        messages.append(message)

    run(app(scope, receive, send))
    return messages[0]["status"], json.loads(messages[-1]["body"]), received


@pytest.mark.parametrize("key", [None, "invalid"])
def test_authentication_precedes_any_body_read(client, api_environment, key):
    assert raw_request([], key=key) == (401, {"detail": "unauthorized"}, 0)
    assert not database_rows(api_environment, LLMUsage)


@pytest.mark.parametrize("length", [None, 1, MAX_BODY_BYTES])
def test_body_limit_is_measured_from_chunks(client, api_environment, length):
    content = json.dumps(INPUT).encode()
    padding = b" " * (MAX_BODY_BYTES - len(content))
    status, result, received = raw_request([content, padding], length=length)
    assert (status, received) == (200, 2)
    assert result["cached"] is False
    assert raw_request([content, padding, b"x", b"ignored"], length=length) == (
        413,
        {"detail": "request_too_large"},
        3,
    )
    assert len(database_rows(api_environment, LLMUsage)) == 1


def provider_response(stop=StopReason.COMPLETE, body=None):
    return LLMResponse(
        json.dumps(VALID_OUTPUT) if body is None else body, stop, TokenUsage(100, 20)
    )


@pytest.mark.parametrize(
    "outcome,code,status,attempts",
    [
        (provider_response(body=MARKER), "llm_invalid_output", 502, 2),
        (
            provider_response(stop=StopReason.SCHEMA_ENFORCEMENT_FAILED),
            "llm_invalid_output",
            502,
            2,
        ),
        (provider_response(stop=StopReason.MAX_TOKENS), "llm_invalid_output", 502, 1),
        (provider_response(stop=StopReason.REFUSAL), "llm_refused", 502, 1),
        (ProviderError(ProviderErrorKind.CONNECTION), "llm_unavailable", 502, 2),
        (ProviderError(ProviderErrorKind.RATE_LIMITED), "llm_unavailable", 502, 2),
        (ProviderError(ProviderErrorKind.SERVER_ERROR), "llm_unavailable", 502, 2),
        (ProviderError(ProviderErrorKind.REJECTED), "llm_unavailable", 502, 1),
    ],
)
def test_llm_error_table(api_environment, monkeypatch, outcome, code, status, attempts):
    monkeypatch.setattr(service_module, "RETRY_DELAY_S", 0)
    with TestClient(app) as client:
        app.state.service._provider = FakeProvider([FakeStep(outcome)] * attempts)
        response = client.post("/analyses", json=INPUT, headers=HEADERS)
    assert response.status_code == status
    assert response.json() == {"detail": code}
    assert len(database_rows(api_environment, LLMUsage)) == attempts
    assert not database_rows(api_environment, AnalysisCache)


def test_timeout_uses_real_service_with_virtual_clock(api_environment):
    async def scenario():
        async with app.router.lifespan_context(app):
            app.state.service._provider = FakeProvider([FakeStep(provider_response(), delay_s=61)])
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post("/analyses", json=INPUT, headers=HEADERS)
            assert response.status_code == 504
            assert response.json() == {"detail": "llm_timeout"}

    run(scenario())
    [usage] = database_rows(api_environment, LLMUsage)
    assert usage["status"] == "unknown"


def test_budget_exceeded_and_retry_after(api_environment, monkeypatch):
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "0")
    before = datetime.now(UTC)
    with TestClient(app) as client:
        response = client.post("/analyses", json=INPUT, headers=HEADERS)
    after = datetime.now(UTC)
    assert response.status_code == 429
    assert response.json() == {"detail": "budget_exceeded"}
    midnight = datetime.combine(before.date() + timedelta(days=1), time.min, UTC)
    assert (
        math.ceil((midnight - after).total_seconds())
        <= int(response.headers["Retry-After"])
        <= math.ceil((midnight - before).total_seconds())
    )
    assert not database_rows(api_environment, LLMUsage)


def test_database_unavailable(api_environment, monkeypatch):
    url = api_environment.url.set(database=f"missing_{uuid4().hex}")
    monkeypatch.setenv("DATABASE_URL", url.render_as_string(hide_password=False))
    with TestClient(app) as client:
        for method, path, code in (
            ("POST", "/analyses", "budget_database_error"),
            ("GET", "/usage/summary", "database_unavailable"),
            ("DELETE", "/cache", "database_unavailable"),
        ):
            response = client.request(method, path, json=INPUT, headers=HEADERS)
            assert response.status_code == 503
            assert response.json() == {"detail": code}


def test_unexpected_error_is_fixed(client, monkeypatch, caplog):
    async def fail(*args):
        raise RuntimeError(MARKER)

    monkeypatch.setattr(app.state.service, "analyze", fail)
    response = client.post("/analyses", json=INPUT, headers=HEADERS)
    assert response.status_code == 500
    assert response.json() == {"detail": "internal_error"}
    assert MARKER not in caplog.text


def test_usage_summary_includes_all_states_and_only_today_and_provider(client, api_environment):
    assert (
        usage_summary(
            api_environment, provider="fake", daily_budget_microusd=1_000_000
        ).committed_microusd
        == 0
    )
    empty = client.get("/usage/summary", headers=HEADERS).json()
    assert empty == {
        "day": datetime.now(UTC).date().isoformat(),
        "provider": "fake",
        "daily_budget_microusd": 1_000_000,
        "committed_microusd": 0,
        "spent_microusd": 0,
        "reserved_microusd": 0,
        "calls_by_status": {"reserved": 0, "unknown": 0, "settled": 0, "refunded": 0},
    }
    for status, cost in (("reserved", None), ("unknown", None), ("settled", 2), ("refunded", 0)):
        usage_id = reserve(
            api_environment,
            analysis_id=uuid4(),
            attempt=1,
            provider="fake",
            model="fake-1",
            reserved_microusd=10,
            daily_budget_microusd=1_000_000,
        )
        assert usage_id is not None
        if status != "reserved":
            assert settle(api_environment, usage_id, status=status, cost_microusd=cost)
    reserve(
        api_environment,
        analysis_id=uuid4(),
        attempt=1,
        provider="anthropic",
        model="claude-opus-5-6",
        reserved_microusd=777,
        daily_budget_microusd=1_000_000,
    )
    previous = reserve(
        api_environment,
        analysis_id=uuid4(),
        attempt=1,
        provider="fake",
        model="fake-1",
        reserved_microusd=999,
        daily_budget_microusd=1_000_000,
    )
    with api_environment.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO llm_budget_day (day, provider, committed_microusd) "
                "VALUES ((timezone('UTC', statement_timestamp())::date - 1), 'fake', 999)"
            )
        )
        connection.execute(
            update(LLMUsage)
            .where(LLMUsage.id == previous)
            .values(day=LLMUsage.day - 1, at=LLMUsage.at - timedelta(days=1))
        )
        connection.execute(
            update(LLMBudgetDay)
            .where(LLMBudgetDay.provider == "fake", LLMBudgetDay.day == datetime.now(UTC).date())
            .values(committed_microusd=LLMBudgetDay.committed_microusd - 999)
        )
    assert client.get("/usage/summary", headers=HEADERS).json() == {
        **empty,
        "committed_microusd": 22,
        "spent_microusd": 2,
        "reserved_microusd": 20,
        "calls_by_status": {"reserved": 1, "unknown": 1, "settled": 1, "refunded": 1},
    }


def test_usage_summary_reads_one_snapshot(client, api_environment):
    usage_id = reserve(
        api_environment,
        analysis_id=uuid4(),
        attempt=1,
        provider="fake",
        model="fake-1",
        reserved_microusd=10,
        daily_budget_microusd=1_000_000,
    )
    statements = []

    def record_sql(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(app.state.engine, "before_cursor_execute", record_sql)
    try:
        with api_environment.begin() as connection:
            connection.execute(
                update(LLMUsage)
                .where(LLMUsage.id == usage_id)
                .values(status="settled", cost_microusd=3)
            )
            connection.execute(
                update(LLMBudgetDay)
                .where(LLMBudgetDay.provider == "fake")
                .values(committed_microusd=3)
            )
            before = client.get("/usage/summary", headers=HEADERS).json()
            assert (
                before["committed_microusd"],
                before["spent_microusd"],
                before["reserved_microusd"],
            ) == (10, 0, 10)
        after = client.get("/usage/summary", headers=HEADERS).json()
        assert (
            after["committed_microusd"],
            after["spent_microusd"],
            after["reserved_microusd"],
        ) == (3, 3, 0)
        assert len(statements) == 2
    finally:
        event.remove(app.state.engine, "before_cursor_execute", record_sql)


def test_uvicorn_does_not_log_input_or_cached_rows(api_environment):
    # A real HTTP server with DEBUG in the entire process (not just Uvicorn).
    command = (
        "import logging; import uvicorn; logging.basicConfig(level=logging.DEBUG); "
        "logging.getLogger('sqlalchemy.engine').setLevel(logging.DEBUG); "
        "logging.getLogger('sqlalchemy.engine.Engine').setLevel(logging.DEBUG); "
        "uvicorn.run('app.api.main:app', host='127.0.0.1', port=0, log_level='debug')"
    )
    lines = []
    ready = queue.Queue()
    with subprocess.Popen(
        [sys.executable, "-c", command],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=os.environ.copy(),
    ) as process:

        def collect():
            for line in process.stdout:
                lines.append(line)
                match = re.search(r"Uvicorn running on (http://127\.0\.0\.1:\d+)", line)
                if match:
                    ready.put(match[1])

        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        try:
            with httpx.Client(base_url=ready.get(timeout=15), headers=HEADERS) as client:
                response = client.post(f"/analyses?tag={MARKER}", json={**INPUT, MARKER: MARKER})
                assert response.status_code == 422
                assert MARKER not in response.text
                assert client.post("/analyses", json=INPUT).status_code == 200
                for table in (AnalysisCache, LLMBudgetDay, LLMUsage):
                    assert MARKER not in str(database_rows(api_environment, table))
                with api_environment.begin() as connection:
                    connection.execute(
                        update(AnalysisCache).values(
                            result_json={**VALID_OUTPUT, "summary": CACHED_MARKER}
                        )
                    )
                result = client.post("/analyses", json=INPUT).json()
                assert result["cached"] is True and result["summary"] == CACHED_MARKER
                assert client.get(f"/health?tag={MARKER}").status_code == 200
        finally:
            process.terminate()
            process.wait(timeout=10)
            reader.join(timeout=10)
    logs = "".join(lines)
    assert "Uvicorn running" in logs
    assert MARKER not in logs
    assert CACHED_MARKER not in logs
    assert "POST /analyses" not in logs


@pytest.mark.parametrize("name", ["redact_contacts", "match"])
def test_text_processing_does_not_block_loop(api_environment, monkeypatch, name):
    real = getattr(service_module, name)
    resume, job = "x" * 20_000, "y" * 10_000
    calls = []

    async def scenario():
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()

        def waits_for_loop(*args):
            assert threading.get_ident() != loop_thread
            # Every call has its own handshake with the event loop.
            released = threading.Event()
            loop.call_soon_threadsafe(released.set)
            assert released.wait(5)
            calls.append(args)
            return real(*args)

        monkeypatch.setattr(service_module, name, waits_for_loop)
        async with app.router.lifespan_context(app):
            await app.state.service.analyze(resume, job)

    run(scenario())
    assert calls == ([(resume,), (job,)] if name == "redact_contacts" else [(resume, job)])
