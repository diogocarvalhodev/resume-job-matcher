import json
import logging
import traceback
from typing import Any

import pytest
from pydantic import ValidationError

from app.domain.contract import LLMOutput, parse_llm_output


def payload(**changes: Any) -> dict[str, Any]:
    suggestion = {"term": "Python", "action": "Descreva um projeto."}
    return {"summary": "Boa aderência.", "suggestions": [suggestion]} | changes


def parse(data: dict[str, Any]) -> LLMOutput:
    return parse_llm_output(json.dumps(data), ("Python",))


def test_valid_output() -> None:
    output = parse(payload())

    assert output.summary == "Boa aderência."
    assert output.suggestions[0].term == "Python"
    assert output.suggestions[0].action == "Descreva um projeto."


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_blank_summary_is_refused(blank: str) -> None:
    with pytest.raises(ValidationError):
        parse(payload(summary=blank))


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_blank_action_is_refused(blank: str) -> None:
    with pytest.raises(ValidationError):
        parse(payload(suggestions=[{"term": None, "action": blank}]))


def test_limits_are_inclusive() -> None:
    suggestions = [{"term": None, "action": "a" * 300}] * 5

    assert len(parse(payload(summary="s" * 600, suggestions=suggestions)).suggestions) == 5


@pytest.mark.parametrize(
    "changes",
    [
        {"score": 100},
        {"summary": "s" * 601},
        {"summary": None},
        {"suggestions": []},
        {"suggestions": [{"term": None, "action": "a"}] * 6},
        {"suggestions": [{"term": None, "action": "a" * 301}]},
        {"suggestions": [{"term": "Docker", "action": "a"}]},
        {"suggestions": [{"term": "python", "action": "a"}]},
        {"suggestions": [{"action": "a"}]},
        {"suggestions": [{"term": None, "action": "a", "weight": 1}]},
    ],
)
def test_output_outside_the_contract_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse(payload(**changes))


@pytest.mark.parametrize("raw", ["", "not json", "[]", '{"summary": "cut'])
def test_broken_json_is_refused(raw: str) -> None:
    with pytest.raises(ValidationError):
        parse_llm_output(raw, ("Python",))


def test_term_without_context_is_refused() -> None:
    with pytest.raises(ValidationError):
        LLMOutput.model_validate(payload())


@pytest.mark.parametrize("field", ["summary", "action"])
@pytest.mark.parametrize("invalid", ["\x00", "\ud800", "\udfff"])
@pytest.mark.parametrize("as_json", [True, False])
def test_unstorable_text_is_refused_without_exposing_input(field, invalid, as_json, caplog):
    marker = "MARKED_SYNTHETIC_TEXT"
    value = marker + invalid
    changes = (
        {"summary": value}
        if field == "summary"
        else {"suggestions": [{"term": "Python", "action": value}]}
    )
    data = payload(**changes)

    with pytest.raises(ValidationError) as caught:
        try:
            if as_json:
                parse(data)
            else:
                LLMOutput.model_validate(data, context={"job_terms": ("Python",)})
        except ValidationError:
            logging.getLogger(__name__).exception("invalid output")
            raise

    assert marker not in str(caught.value)
    assert marker not in "".join(traceback.format_exception(caught.value))
    assert marker not in caplog.text


def test_valid_unicode_characters_are_preserved() -> None:
    text = "Résumé 🚀\nPython"
    output = parse(payload(summary=text, suggestions=[{"term": "Python", "action": text}]))
    assert output.summary == text
    assert output.suggestions[0].action == text
