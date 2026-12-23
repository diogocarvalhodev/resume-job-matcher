"""Deterministic provider without network. A script can replace its answers in order."""

import asyncio
import json
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from app.llm.provider import LLMRequest, LLMResponse, StopReason, TokenUsage

BYTES_PER_TOKEN = 4


@dataclass(frozen=True)
class FakeStep:
    outcome: LLMResponse | Exception
    delay_s: float = 0


class FakeProvider:
    def __init__(self, script: Iterable[FakeStep] = ()) -> None:
        self._script = deque(script)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if not self._script:
            return _default_response(request)
        step = self._script.popleft()
        await asyncio.sleep(step.delay_s)
        if isinstance(step.outcome, Exception):
            raise step.outcome
        return step.outcome


def _default_response(request: LLMRequest) -> LLMResponse:
    # Only vocabulary terms are echoed, never the texts.
    data = json.loads(request.message)
    total, missing = len(data["job_terms"]), data["missing_terms"]
    suggestions = [
        {"term": term, "action": f"Se tiver experiência com {term}, descreva um projeto real."}
        for term in missing[:5]
    ] or [{"term": None, "action": "Descreva resultados concretos dos seus projetos."}]
    text = json.dumps(
        {
            "summary": f"Resposta simulada: o currículo cita {total - len(missing)} "
            f"de {total} termos reconhecidos na vaga.",
            "suggestions": suggestions,
        },
        ensure_ascii=False,
    )
    usage = TokenUsage(
        input_tokens=_estimate_tokens(
            request.system + request.message + request.output_schema_json
        ),
        output_tokens=_estimate_tokens(text),
    )
    return LLMResponse(text, StopReason.COMPLETE, usage)


def _estimate_tokens(text: str) -> int:
    return len(text.encode("utf-8")) // BYTES_PER_TOKEN + 1
