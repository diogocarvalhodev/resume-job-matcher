import asyncio
import json
import subprocess
import sys
import traceback

import httpx2
import pytest

from app.llm.anthropic_provider import SDK_TIMEOUT_S, AnthropicProvider
from app.llm.prompt import build_request
from app.llm.provider import LLMResponse, ProviderError, ProviderErrorKind, StopReason, TokenUsage
from app.service import TOTAL_TIMEOUT_S
from tests.anthropic_api import KEY, VALID_TEXT, FakeAPI, failure, message

MARKER = "MARKED_SYNTHETIC_TEXT"
REQUEST = build_request(
    model="claude-opus-5-6",
    redacted_resume=f"{MARKER} currículo",
    redacted_job="Python",
    job_terms=("Python",),
    missing_terms=("Python",),
)
SDK_VARIABLES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS",
    "ANTHROPIC_LOG",
    "ANTHROPIC_PROFILE",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in SDK_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def complete(*script):
    api = FakeAPI(*script)

    async def call():
        provider = AnthropicProvider(KEY, transport=api)
        try:
            return await provider.complete(REQUEST)
        finally:
            await provider.aclose()

    try:
        return api, asyncio.run(call())
    except ProviderError as error:
        return api, error


def test_request_format():
    api, response = complete(message())

    assert response == LLMResponse(VALID_TEXT, StopReason.COMPLETE, TokenUsage(1000, 200))
    [request] = api.requests
    assert (request.method, str(request.url)) == ("POST", "https://api.anthropic.com/v1/messages")
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert "anthropic-beta" not in request.headers
    # Exact: no tools, thinking, sampling, prompt cache or fallbacks.
    assert json.loads(request.content) == {
        "model": "claude-opus-5-6",
        "system": REQUEST.system,
        "messages": [{"role": "user", "content": REQUEST.message}],
        "max_tokens": 8000,
        "output_config": {
            "effort": "medium",
            "format": {"type": "json_schema", "schema": json.loads(REQUEST.output_schema_json)},
        },
    }
    # The budget counts the bytes of this same text.
    assert REQUEST.output_schema_json.encode() in request.content


def test_environment_cannot_change_address_or_credential(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://other.example")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "other-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "other-token")
    monkeypatch.setenv("ANTHROPIC_PROFILE", "other-profile")
    api, _ = complete(message())

    [request] = api.requests
    assert request.url.host == "api.anthropic.com"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert "x-api-key" not in request.headers


def test_custom_headers_are_refused(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", f"Authorization: Bearer {MARKER}")
    with pytest.raises(ValueError, match="ANTHROPIC_CUSTOM_HEADERS") as caught:
        AnthropicProvider(KEY, transport=FakeAPI())
    assert MARKER not in str(caught.value)


@pytest.mark.parametrize(
    ("stop", "expected"),
    [
        ("end_turn", StopReason.COMPLETE),
        ("max_tokens", StopReason.MAX_TOKENS),
        ("refusal", StopReason.REFUSAL),
        ("schema_enforcement_failed", StopReason.SCHEMA_ENFORCEMENT_FAILED),
        ("model_context_window_exceeded", StopReason.OTHER),
        ("tool_use", StopReason.OTHER),
        ("pause_turn", StopReason.OTHER),
        ("stop_sequence", StopReason.OTHER),
        ("reason_of_the_future", StopReason.OTHER),
        (None, StopReason.OTHER),
    ],
)
def test_stop_reasons_keep_the_usage(stop, expected):
    _, response = complete(message(stop=stop))
    assert (response.stop_reason, response.usage) == (expected, TokenUsage(1000, 200))


@pytest.mark.parametrize(
    ("content", "text"),
    [
        ([], ""),
        ([{"type": "thinking", "thinking": "hidden", "signature": "x"}], ""),
        (
            [
                {"type": "thinking", "thinking": "hidden", "signature": "x"},
                {"type": "text", "text": "first"},
                {"type": "text", "text": "last"},
                {"type": "block_of_the_future", "text": "other"},
            ],
            "last",
        ),
        *(
            ([{"type": "text", "text": VALID_TEXT}, {"type": "text", "text": value}], "")
            for value in (None, 7, {}, [])
        ),
        ([{"type": "text", "text": VALID_TEXT}, {"type": "text"}], ""),
        (["text", None], ""),
    ],
)
def test_text_comes_from_the_last_text_block(content, text):
    _, response = complete(message(content=content))
    assert (response.text, response.usage) == (text, TokenUsage(1000, 200))


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (
            {
                "input_tokens": 10,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": None,
                "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
                "output_tokens": 0,
            },
            TokenUsage(10, 0),
        ),
        ({"input_tokens": 10, "cache_creation": None, "output_tokens": 5}, TokenUsage(10, 5)),
        *(
            ({"input_tokens": 10, "output_tokens": 5, field: value}, None)
            for field in ("cache_creation_input_tokens", "cache_read_input_tokens")
            for value in (200, -1, False, True, "", "7", [], {}, 0.0, 1.0)
        ),
        *(
            ({"input_tokens": 10, "output_tokens": 5, **total, "cache_creation": details}, None)
            for total in ({}, {"cache_creation_input_tokens": None})
            + ({"cache_creation_input_tokens": 0},)
            for details in ({"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 300},)
            + ({"ephemeral_5m_input_tokens": False}, [], "")
        ),
        *(
            ({"input_tokens": 10, "output_tokens": 5, field: value}, None)
            for field in ("input_tokens", "output_tokens")
            for value in (None, True, False, "10", 10.0)
        ),
        ([10, 5], None),
        (None, None),
        ({}, None),
        ({"input_tokens": 10}, None),
        ({"output_tokens": 5}, None),
        ({"input_tokens": -1, "output_tokens": 5}, None),
    ],
)
def test_usage(usage, expected):
    _, response = complete(message(usage=usage))
    assert response.usage == expected


@pytest.mark.parametrize(
    ("answer", "kind", "retry_after"),
    [
        (failure(429, {"retry-after": "7"}), "rate_limited", 7),
        (failure(429), "rate_limited", None),
        (failure(429, {"retry-after": "-7"}), "rate_limited", None),
        (failure(429, {"retry-after": "nan"}), "rate_limited", None),
        (failure(429, {"retry-after": "9" * 400}), "rate_limited", None),
        (failure(429, {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}), "rate_limited", None),
        *((failure(status), "rejected", None) for status in (400, 401, 403, 404, 408, 409, 413)),
        *((failure(status), "server_error", None) for status in (500, 503, 529)),
        (failure(500, {"x-should-retry": "true"}), "server_error", None),
        (httpx2.ConnectError(MARKER), "connection", None),
        (httpx2.ConnectTimeout(MARKER), "connection", None),
        (httpx2.ReadTimeout(MARKER), "connection", None),
        (httpx2.RemoteProtocolError(MARKER), "connection", None),
        (failure(307, {"location": "https://other.example/"}), "connection", None),
        (httpx2.Response(200, text=f"<html>{MARKER}"), "connection", None),
        (httpx2.Response(200, content=b"{broken", headers={"content-type": "application/json"}),)
        + ("connection", None),
        (httpx2.Response(200, content=b"\xff", headers={"content-type": "application/json"}),)
        + ("connection", None),
        (httpx2.Response(200, json=[MARKER]), "connection", None),
        (httpx2.Response(200, json={"type": "error", "error": {"message": MARKER}}),)
        + ("connection", None),
        (message(type="error"), "connection", None),
        (message(type=None), "connection", None),
        *((message(content=value), "connection", None) for value in (None, {}, MARKER)),
    ],
)
def test_failures_make_one_request_and_carry_no_content(answer, kind, retry_after):
    api, error = complete(answer)

    assert isinstance(error, ProviderError)
    assert (error.kind, error.retry_after_s) == (ProviderErrorKind(kind), retry_after)
    assert len(api.requests) == 1
    assert (error.__cause__, error.__context__) == (None, None)
    assert MARKER not in "".join(traceback.format_exception(error))


def test_cancellation_interrupts_the_request():
    async def scenario():
        started = asyncio.Event()
        interrupted = []

        async def stalled(request):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                interrupted.append(request)
                raise

        provider = AnthropicProvider(KEY, transport=httpx2.MockTransport(stalled))
        task = asyncio.create_task(provider.complete(REQUEST))
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        assert len(interrupted) == 1
        await provider.aclose()

    asyncio.run(scenario())


def test_close_reaches_the_transport_and_the_sdk_timeout_is_not_the_main_rule():
    api, _ = complete(message())
    assert api.closed
    assert SDK_TIMEOUT_S >= TOTAL_TIMEOUT_S


LOG_SCRIPT = """
import logging, sys
logging.basicConfig(level=logging.DEBUG)
import anthropic, httpx2
if sys.argv[1] == "children":
    for name in ("anthropic", "anthropic._base_client", "httpx2", "httpcore2.http11"):
        logging.getLogger(name).setLevel(logging.DEBUG)
if sys.argv[1] == "control":
    logging.Logger.setLevel = lambda self, level: None
from tests.unit.test_anthropic_provider import KEY, MARKER, complete, failure, message
if sys.argv[1] == "children":
    from app.llm.anthropic_provider import AnthropicProvider
    AnthropicProvider(KEY)
    for name in ("anthropic._base_client", "httpcore2.http11"):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO), name
complete(message())
complete(failure(400, text=MARKER))
complete(httpx2.ConnectError(f"{MARKER} {KEY}"))
logging.getLogger("app").debug("process is in DEBUG")
"""


def test_debug_logs_carry_neither_texts_nor_key(monkeypatch):
    # New processes, because the SDK reads ANTHROPIC_LOG when it is imported. They run together.
    monkeypatch.setenv("ANTHROPIC_LOG", "debug")
    processes = {
        mode: subprocess.Popen(
            [sys.executable, "-c", LOG_SCRIPT, mode],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for mode in ("variable", "children", "control")
    }
    try:
        logs = {mode: process.communicate(timeout=60)[0] for mode, process in processes.items()}
    finally:
        for process in processes.values():
            process.kill()
    for mode, text in logs.items():
        assert processes[mode].returncode == 0, text
        assert "process is in DEBUG" in text
        # Control: without the adapter's log levels, the same calls do log both.
        assert (MARKER in text, KEY in text) == (
            (True, True) if mode == "control" else (False,) * 2
        )


def test_network_guard_catches_the_real_transport(network_attempts):
    async def call():
        provider = AnthropicProvider(KEY)
        try:
            await provider.complete(REQUEST)
        finally:
            await provider.aclose()

    with pytest.raises(ProviderError):
        asyncio.run(call())
    assert network_attempts.read_text() == "https://api.anthropic.com/v1/messages\n"
    network_attempts.unlink()


GUARD_SCRIPT = """
import asyncio, httpcore2
from app.llm.anthropic_provider import AnthropicProvider
from app.llm.provider import ProviderError
from tests.unit.test_anthropic_provider import KEY, REQUEST

# If the guard were missing, the call would stop here, still inside the process.
async def refuse(pool, request):
    raise httpcore2.ConnectError("second barrier")
httpcore2.AsyncConnectionPool.handle_async_request = refuse
try:
    asyncio.run(AnthropicProvider(KEY).complete(REQUEST))
except ProviderError:
    print("the adapter hid the attempt")
"""


def test_network_guard_works_in_child_processes(network_attempts):
    result = subprocess.run(
        [sys.executable, "-c", GUARD_SCRIPT], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 97, result.stdout + result.stderr
    assert "hid the attempt" not in result.stdout
    # Left in place, this file fails the test that started the process.
    assert network_attempts.read_text() == "https://api.anthropic.com/v1/messages\n"
    network_attempts.unlink()
