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

    def unwrap(self) -> T:
        if not self.success:
            raise RuntimeError(f"TypedResult failed: {self.error}")
        return self.value  # type: ignore[return-value]

    def unwrap_or(self, default: T) -> T:
        return self.value if self.success else default  # type: ignore[return-value]
