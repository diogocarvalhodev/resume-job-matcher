"""Barrier against real calls, shared by the test process and the Python processes it starts."""

import socket

import httpx2


def _is_anthropic(host):
    name = host.decode() if isinstance(host, bytes) else str(host)
    return name.rstrip(".").lower().endswith(("anthropic.com", "claude.com"))


def block(setattr, on_attempt):
    """Replace the real transport of the SDK and refuse to resolve Anthropic hosts."""
    resolve = socket.getaddrinfo

    async def refuse_request(transport, request):
        on_attempt(str(request.url))
        raise httpx2.ConnectError("network is blocked in tests", request=request)

    def refuse_anthropic(host, *args, **kwargs):
        if _is_anthropic(host):
            on_attempt(str(host))
            raise socket.gaierror("network is blocked in tests")
        return resolve(host, *args, **kwargs)

    setattr(httpx2.AsyncHTTPTransport, "handle_async_request", refuse_request)
    setattr(socket, "getaddrinfo", refuse_anthropic)
