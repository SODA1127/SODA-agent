from pydantic import BaseModel, Field, field_validator
from typing import Optional, List

class HarnessConfig(BaseModel):
    backend: str = Field(default="lm_studio", description="LLM backend to use ('lm_studio', 'claude', or 'gemini')")
    max_retries: int = Field(default=3, ge=0, le=10, description="Max planning/generation retries")
    pause_on_review: bool = Field(default=False, description="Pause and ask for human review after each phase")
    model: Optional[str] = Field(default=None, description="LLM model name override")

    @field_validator("backend")
    @classmethod
    def validate_backend(cls, v: str) -> str:
        allowed = ["lm_studio", "claude", "gemini"]
        if v not in allowed:
            raise ValueError(f"backend must be one of {allowed}, got '{v}'")
        return v
