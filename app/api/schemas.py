from pydantic import BaseModel, ConfigDict, Field, field_validator


class AnalysisInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    resume_text: str = Field(min_length=1, max_length=20_000)
    job_text: str = Field(min_length=1, max_length=10_000)

    @field_validator("resume_text", "job_text")
    @classmethod
    def valid_text(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("invalid text")
        if any("\ud800" <= character <= "\udfff" for character in value):
            raise ValueError("invalid text")
        return value


class Health(BaseModel):
    status: str
