import socket

import httpx2
import pytest


def _is_anthropic(host):
    name = host.decode() if isinstance(host, bytes) else str(host)
    return name.rstrip(".").lower().endswith(("anthropic.com", "claude.com"))


@pytest.fixture(autouse=True)
def network_attempts(monkeypatch):
    """Fail any test that reaches the real transport of the SDK or resolves an Anthropic host.

    The adapter turns connection failures into fixed errors, so raising alone could go unnoticed.
    """
    attempts = []
    resolve = socket.getaddrinfo

    async def refuse_request(transport, request):
        attempts.append(str(request.url))
        raise httpx2.ConnectError("network is blocked in tests", request=request)

    def refuse_anthropic(host, *args, **kwargs):
        if _is_anthropic(host):
            attempts.append(str(host))
            raise socket.gaierror("network is blocked in tests")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", refuse_request)
    monkeypatch.setattr(socket, "getaddrinfo", refuse_anthropic)
    yield attempts
    assert attempts == [], "a test tried to reach the network"
