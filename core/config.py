from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Optional, List

PROFILES = ("read-only", "workspace-write", "full")


class HarnessConfig(BaseModel):
    backend: str = Field(default="lm_studio", description="LLM backend to use ('lm_studio', 'claude', or 'gemini')")
    max_retries: int = Field(default=3, ge=0, le=10, description="Max planning/generation retries")
    pause_on_review: bool = Field(default=False, description="Pause and ask for human review after each phase")
    model: Optional[str] = Field(default=None, description="LLM model name override")
    # ── repo sprints (tool loop in a git worktree) ───────────────────────
    repo: Optional[str] = Field(default=None, description="Target git repo; None keeps the text-only sprint")
    profile: str = Field(default="workspace-write", description="Permission profile for the tool loop")
    max_rounds: int = Field(default=30, ge=1, le=200, description="Tool loop LLM calls per attempt")
    interactive: bool = Field(default=False, description="Ask on the console for ASK decisions")
    sandbox: Optional[bool] = Field(
        default=None,
        description="Run shell and verify commands under sandbox-exec; None = on unless profile is full",
    )

    @field_validator("backend")
    @classmethod
    def validate_backend(cls, v: str) -> str:
        allowed = ["lm_studio", "claude", "gemini"]
        if v not in allowed:
            raise ValueError(f"backend must be one of {allowed}, got '{v}'")
        return v

    @field_validator("profile")
    @classmethod
    def validate_profile(cls, v: str) -> str:
        if v not in PROFILES:
            raise ValueError(f"profile must be one of {list(PROFILES)}, got '{v}'")
        return v

    @model_validator(mode="after")
    def sandbox_off_needs_full(self) -> "HarnessConfig":
        if self.sandbox is False and self.profile != "full":
            raise ValueError("sandbox can be turned off only with profile 'full'")
        return self

    @property
    def use_sandbox(self) -> bool:
        if self.sandbox is None:
            return self.profile != "full"
        return self.sandbox
