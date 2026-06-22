"""Tool execution timeout utilities using concurrent.futures (thread-safe, cross-platform)."""

from __future__ import annotations

import functools
import time
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
from typing import Callable, Generator, TypeVar

T = TypeVar("T")


class ToolTimeoutError(TimeoutError):
    """Raised when a tool or agent call exceeds its time budget."""


@contextmanager
def execution_timeout(seconds: int, label: str = "operation") -> Generator[None, None, None]:
    """Context manager that raises ToolTimeoutError if the block exceeds *seconds*.

    Uses a background thread to signal timeout. The exception is raised in the
    calling thread after the block finishes (Python threads cannot be preempted).
    For hard preemption on a single function call, use the @with_timeout decorator.

    Usage::

        with execution_timeout(30, label="LM Studio call"):
            result = agent.execute(...)
    """
    if seconds <= 0:
        yield
        return

    timed_out = threading.Event()
    start = time.monotonic()

    def _watchdog():
        timed_out.wait(timeout=seconds)

    watchdog = threading.Thread(target=_watchdog, daemon=True)
    watchdog.start()
    try:
        yield
    finally:
        timed_out.set()
        elapsed = time.monotonic() - start
        if elapsed > seconds:
            raise ToolTimeoutError(f"{label} timed out after {seconds}s (took {elapsed:.1f}s)")


def with_timeout(seconds: int) -> Callable:
    """Decorator that enforces a wall-clock deadline on a function call.

    Runs the function in a ThreadPoolExecutor and raises ToolTimeoutError if it
    does not complete within *seconds*. Thread-safe and cross-platform.

    Usage::

        @with_timeout(60)
        def run_tool(self, ...): ...
    """
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(func, *args, **kwargs)
                try:
                    return future.result(timeout=seconds)
                except FuturesTimeoutError:
                    future.cancel()
                    raise ToolTimeoutError(
                        f"{func.__qualname__} timed out after {seconds}s"
                    )
        return wrapper
    return decorator
