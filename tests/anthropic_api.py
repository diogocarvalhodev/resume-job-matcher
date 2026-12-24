"""Synthetic Anthropic API, plugged in as the transport of the HTTP client the SDK accepts."""

import json

import httpx2

KEY = "synthetic-provider-key"
VALID_TEXT = json.dumps(
    {"summary": "Synthetic summary", "suggestions": [{"term": None, "action": "Add detail"}]}
)


def message(text=VALID_TEXT, *, stop="end_turn", **changes):
    body = {
        "id": "msg_synthetic",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-6",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 200},
        **changes,
    }
    return httpx2.Response(200, json=body)


def failure(status, headers=None, text="synthetic failure"):
    body = {"type": "error", "error": {"type": "synthetic_error", "message": text}}
    return httpx2.Response(status, json=body, headers=headers)


class FakeAPI(httpx2.MockTransport):
    """Answers in order and keeps the requests. An exception in the script is raised."""

    def __init__(self, *script):
        super().__init__(self._answer)
        self.script = list(script)
        self.requests = []
        self.closed = False

    def _answer(self, request):
        self.requests.append(request)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    async def aclose(self):
        self.closed = True
