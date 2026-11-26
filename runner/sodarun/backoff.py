"""Reconnect delays: exponential from 1 s to 60 s, with jitter."""

from __future__ import annotations

import random
from collections.abc import Callable

BASE_SECONDS = 1.0
CAP_SECONDS = 60.0
JITTER = 0.2  # ±20 %
# A connection that stayed up this long counts as healthy and resets the backoff.
HEALTHY_SECONDS = 30.0


def backoff_delay(attempt: int, rand: Callable[[], float] = random.random) -> float:
    """Delay before reconnect attempt ``attempt`` (0 = first retry).

    ``1, 2, 4, … 60`` seconds, each scaled by a random factor in ``[0.8, 1.2]``
    and kept inside ``[1, 60]``, so many runners do not reconnect in step.
    """
    base = min(CAP_SECONDS, BASE_SECONDS * (2 ** max(0, min(attempt, 16))))
    factor = 1 - JITTER + 2 * JITTER * rand()
    return max(BASE_SECONDS, min(CAP_SECONDS, base * factor))


def next_attempt(attempt: int, connected_seconds: float | None) -> int:
    """Attempt counter after a connection ended.

    ``connected_seconds`` is ``None`` when the connection never opened.
    """
    if connected_seconds is not None and connected_seconds >= HEALTHY_SECONDS:
        return 0
    return attempt + 1
