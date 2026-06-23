from __future__ import annotations

from dataclasses import dataclass, field
from typing import Generic, Optional, TypeVar

T = TypeVar("T")


@dataclass
class TypedResult(Generic[T]):
    """Typed wrapper for LLM call results — replaces bare str returns."""

    success: bool
    value: Optional[T] = None
    error: Optional[str] = None
    metadata: dict = field(default_factory=dict)

    @classmethod
    def ok(cls, value: T, **metadata) -> "TypedResult[T]":
        return cls(success=True, value=value, metadata=metadata)

    @classmethod
    def fail(cls, error: str, **metadata) -> "TypedResult[T]":
        return cls(success=False, error=error, metadata=metadata)

    def is_ok(self) -> bool:
        """Returns True if the result was successful."""
        return self.success

    def unwrap(self) -> T:
        if not self.success:
            raise RuntimeError(f"TypedResult failed: {self.error}")
        return self.value  # type: ignore[return-value]

    def unwrap_or(self, default: T) -> T:
        return self.value if self.success else default  # type: ignore[return-value]

    def unwrap_or_raise(self) -> T:
        """unwrap() but with a descriptive error including the full TypedResult repr."""
        if not self.success:
            raise RuntimeError(f"TypedResult failed: success={self.success}, error={self.error!r}, metadata={self.metadata}")
        return self.value  # type: ignore[return-value]

    def __repr__(self) -> str:
        status = "OK" if self.success else f"FAIL: {self.error}"
        return f"TypedResult({status}, value={self.value!r}, metadata={self.metadata})"
