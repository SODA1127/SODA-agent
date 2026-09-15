"""Tool execution timeout utilities using concurrent.futures (thread-safe, cross-platform)."""

from __future__ import annotations

import functools
import logging
import time
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
from typing import Callable, Generator, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class ToolTimeoutError(TimeoutError):
    """Raised when a tool or agent call exceeds its time budget."""


class Deadline:
    """`execution_timeout` 이 넘겨주는 마감 시각 핸들.

    파이썬은 임의의 블록을 밖에서 중단시키지 못한다. 그래서 **실제로 일을
    멈추려면 안에서 직접 물어봐야 한다.** 긴 루프라면 회차마다 `expired` 를
    보거나 `check()` 를 불러 스스로 빠져나오는 식이다.
    """

    __slots__ = ("seconds", "label", "_start", "_event")

    def __init__(self, seconds: float, label: str):
        self.seconds = seconds
        self.label = label
        self._start = time.monotonic()
        self._event = threading.Event()

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self._start

    @property
    def remaining(self) -> float:
        return max(0.0, self.seconds - self.elapsed)

    @property
    def expired(self) -> bool:
        return self.elapsed > self.seconds

    def check(self) -> None:
        """마감을 넘겼으면 즉시 ToolTimeoutError 를 던진다."""
        if self.expired:
            raise ToolTimeoutError(
                f"{self.label} timed out after {self.seconds}s "
                f"(elapsed {self.elapsed:.1f}s)"
            )


@contextmanager
def execution_timeout(
    seconds: int, label: str = "operation"
) -> Generator[Deadline, None, None]:
    """블록에 마감 시각을 붙이고, 넘기면 ToolTimeoutError 를 던진다.

    ⚠️ **이 컨텍스트 매니저는 블록을 강제로 중단시키지 못한다.**
       파이썬 스레드는 선점할 수 없어서, 밖에서 끼어들 방법이 없다.
       하드 중단이 필요하면 단일 함수 호출에 `@with_timeout` 을 쓴다
       (별도 스레드에서 돌리고 `future.result(timeout=...)` 로 끊는다).

    2026-09-15 이전 동작의 문제 두 가지를 고쳤다.

    1. **감시 스레드가 아무 일도 안 했다.** `timed_out.wait(seconds)` 만 하고
       만료돼도 무반응이라, 마감을 넘긴 사실이 **블록이 다 끝난 뒤에야**
       드러났다. 1초 예산에 3초짜리 작업을 넣으면 3초를 통째로 다 돌고 나서
       "1초 초과" 를 알렸다. 이제는 마감이 지나는 순간 경고를 남겨 진행 중인
       로그에서 바로 보인다.

    2. **원래 예외를 덮어썼다.** `finally` 에서 무조건 던지는 바람에, 블록이
       ValueError 로 죽고 마감도 넘겼다면 ValueError 가 사라지고 타임아웃으로
       둔갑했다. 진짜 원인을 잃는 쪽이 훨씬 나쁘다. 이제는 블록이 **정상
       종료했을 때만** 타임아웃을 던진다.

    사용법::

        # 초과를 사후에 보고만 받으면 되는 경우
        with execution_timeout(30, label="LM Studio call"):
            result = agent.execute(...)

        # 실제로 중간에 빠져나오고 싶은 경우 (협조적 취소)
        with execution_timeout(300, label="리뷰 루프") as deadline:
            for item in items:
                if deadline.expired:
                    break
                process(item)
    """
    if seconds <= 0:
        yield Deadline(float("inf"), label)
        return

    deadline = Deadline(seconds, label)

    def _watchdog():
        # 블록이 먼저 끝나면 이벤트가 세팅돼 그냥 빠져나간다.
        # 마감까지 안 끝났으면 그 시점에 경고를 남긴다 — 사후가 아니라 실시간으로
        # 보이는 게 이 스레드의 존재 이유다.
        if not deadline._event.wait(timeout=seconds):
            logger.warning(
                "[timeout] %s 가 %ss 예산을 넘겼다 — 파이썬은 강제 중단을 못 하므로 "
                "블록이 스스로 끝날 때까지 계속 돈다.",
                label, seconds,
            )

    watchdog = threading.Thread(
        target=_watchdog, name=f"deadline-{label}", daemon=True
    )
    watchdog.start()
    try:
        yield deadline
    finally:
        deadline._event.set()

    # ⚠️ finally 가 아니라 **밖**이다. 블록이 예외로 끝났으면 여기에 닿지 않아
    #    원래 예외가 그대로 올라간다.
    deadline.check()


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
            # ⚠️ `with ThreadPoolExecutor(...)` 를 쓰면 안 된다 (2026-09-15 수정).
            #    with 를 빠져나갈 때 shutdown(wait=True) 가 걸려 **작업 스레드가
            #    끝날 때까지 기다린다.** 그래서 5초짜리 작업에 1초 예산을 줘도
            #    호출부는 5초를 그대로 기다렸다 — 타임아웃이 이름값을 못 했다.
            #    future.cancel() 도 이미 실행 중인 작업에는 듣지 않는다.
            executor = ThreadPoolExecutor(max_workers=1)
            try:
                future = executor.submit(func, *args, **kwargs)
                try:
                    return future.result(timeout=seconds)
                except FuturesTimeoutError:
                    future.cancel()
                    raise ToolTimeoutError(
                        f"{func.__qualname__} timed out after {seconds}s"
                    ) from None
            finally:
                # wait=False 로 즉시 반환한다. 파이썬은 돌고 있는 스레드를 죽이지
                # 못하므로 그 스레드는 자기 일을 마칠 때까지 남는다 — 어쩔 수
                # 없는 대가다. 다만 **호출부는 붙잡지 않는다.**
                executor.shutdown(wait=False)
        return wrapper
    return decorator
