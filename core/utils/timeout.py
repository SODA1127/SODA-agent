"""Tool execution timeout utilities using SIGALRM (POSIX-only)."""

from __future__ import annotations

import functools
import signal
from contextlib import contextmanager
from typing import Callable, Generator, TypeVar

T = TypeVar("T")


class ToolTimeoutError(TimeoutError):
    """Raised when a tool or agent call exceeds its time budget."""


@contextmanager
def execution_timeout(seconds: int, label: str = "operation") -> Generator[None, None, None]:
    """Context manager that raises ToolTimeoutError if the block exceeds *seconds*.

    Usage::

        with execution_timeout(30, label="LM Studio call"):
            result = agent.execute(...)
    """
    if seconds <= 0:
        yield
        return

    def _handler(signum: int, frame: object) -> None:
        raise ToolTimeoutError(f"{label} timed out after {seconds}s")

    old_handler = signal.signal(signal.SIGALRM, _handler)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old_handler)


def with_timeout(seconds: int) -> Callable:
    """Decorator that wraps a function with execution_timeout.

    Usage::

        @with_timeout(60)
        def run_tool(self, ...): ...
    """
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            with execution_timeout(seconds, label=func.__qualname__):
                return func(*args, **kwargs)
        return wrapper
    return decorator
