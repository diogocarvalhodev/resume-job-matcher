"""Shape the LLM output must have before anything uses it."""

from collections.abc import Collection

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator


def _require_text(value: str) -> str:
    if not value.strip():
        raise ValueError("text is blank")
    if "\x00" in value or any("\ud800" <= character <= "\udfff" for character in value):
        raise ValueError("text contains unsupported Unicode characters")
    return value


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    term: str | None
    action: str = Field(max_length=300)

    @field_validator("term")
    @classmethod
    def term_belongs_to_job(cls, term: str | None, info: ValidationInfo) -> str | None:
        # Without the job terms in the context, only null is accepted.
        job_terms = (info.context or {}).get("job_terms", ())
        if term is not None and term not in job_terms:
            raise ValueError("term is not one of the job terms")
        return term

    @field_validator("action")
    @classmethod
    def action_is_not_blank(cls, action: str) -> str:
        return _require_text(action)


class LLMOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    summary: str = Field(max_length=600)
    suggestions: list[Suggestion] = Field(min_length=1, max_length=5)

    @field_validator("summary")
    @classmethod
    def summary_is_not_blank(cls, summary: str) -> str:
        return _require_text(summary)


def parse_llm_output(raw: str, job_terms: Collection[str]) -> LLMOutput:
    """Validate raw provider text. Raises pydantic.ValidationError when it breaks the contract."""
    return LLMOutput.model_validate_json(raw, context={"job_terms": frozenset(job_terms)})
