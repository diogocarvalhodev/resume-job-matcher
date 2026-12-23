import asyncio

import pytest

from app.domain.contract import parse_llm_output
from app.llm.fake import FakeProvider, FakeStep
from app.llm.prompt import build_request
from app.llm.provider import (
    LLMResponse,
    ProviderError,
    ProviderErrorKind,
    StopReason,
    TokenUsage,
)
from tests.virtual_clock import run


def make_request(job_terms=("Python", "Docker"), missing_terms=("Docker",)):
    return build_request(
        model="fake-1",
        redacted_resume="MARKED resume",
        redacted_job="MARKED job",
        job_terms=job_terms,
        missing_terms=missing_terms,
    )


@pytest.mark.parametrize(
    ("job_terms", "missing_terms"),
    [
        (("Python", "Docker"), ("Docker",)),
        (("Python",), ()),
        ((), ()),
        (tuple("ABCDEFG"), tuple("ABCDEFG")),
    ],
)
def test_default_answer_is_deterministic_and_valid(job_terms, missing_terms):
    request = make_request(job_terms, missing_terms)
    first = run(FakeProvider().complete(request))

    assert first == run(FakeProvider().complete(request))
    assert first.stop_reason is StopReason.COMPLETE
    assert first.usage is not None
    assert "MARKED" not in first.text
    parse_llm_output(first.text, job_terms)


def test_script_controls_answers_errors_delay_and_usage():
    response = LLMResponse("scripted", StopReason.MAX_TOKENS, TokenUsage(7, 11))
    error = ProviderError(ProviderErrorKind.SERVER_ERROR)
    provider = FakeProvider([FakeStep(response, delay_s=30), FakeStep(error)])

    async def scenario():
        assert await provider.complete(make_request()) == response
        assert asyncio.get_running_loop().time() == pytest.approx(30)
        with pytest.raises(ProviderError) as caught:
            await provider.complete(make_request())
        assert caught.value is error
        assert (await provider.complete(make_request())).stop_reason is StopReason.COMPLETE

    run(scenario())


def test_response_representation_hides_the_text():
    assert "MARKED" not in repr(LLMResponse("MARKED", StopReason.COMPLETE, None))


@pytest.mark.parametrize("tokens", [(-1, 0), (0, -1)])
def test_negative_usage_is_refused(tokens):
    with pytest.raises(ValueError):
        TokenUsage(*tokens)
