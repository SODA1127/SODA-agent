"""Follow a JSONL file by line number: backlog, then appended lines.

Line numbers are 1-based and count complete lines (ending in ``\\n``) only. A
partial last line is left for the next poll. When the file shrinks or is
replaced (another inode), the tail starts over and reports ``reset``.

An optional ``observer`` sees every complete line once per pass, in order: ``reset()`` when a
read starts from the top of the file, then ``feed_raw(raw)`` per line (``tasks.TaskTracker``).
"""

from __future__ import annotations

import os
from collections import deque
from pathlib import Path
from typing import Protocol

DEFAULT_BACKLOG_LINES = 200
MAX_BACKLOG_LINES = 2000

Line = tuple[int, bytes]


class LineObserver(Protocol):
    def reset(self) -> None: ...
    def feed_raw(self, raw: bytes) -> bool: ...


class TranscriptTail:
    def __init__(self, path: Path, observer: LineObserver | None = None) -> None:
        self.path = path
        self.observer = observer
        self.identity: tuple[int, int] | None = None
        self.offset = 0  # bytes up to the end of the last complete line read
        self.lines = 0  # complete lines read so far

    def backlog(self, since: int | None, last_n: int = DEFAULT_BACKLOG_LINES,
                max_lines: int = MAX_BACKLOG_LINES) -> tuple[bool, list[Line]]:
        """Read the file from the start and stop at the end of the last complete line.

        ``since`` given: lines after it (the newest ``max_lines`` of them).
        ``since`` omitted, or past the end of the file (it was truncated or
        replaced): the last ``last_n`` lines, with ``reset=True`` for the latter.
        """
        st = os.stat(self.path)
        keep: deque[Line] = deque(maxlen=last_n if since is None else max_lines)
        n = 0
        offset = 0
        if self.observer:
            self.observer.reset()
        with open(self.path, "rb") as f:
            for raw in f:
                if not raw.endswith(b"\n"):
                    break  # partial last line
                n += 1
                offset += len(raw)
                if self.observer:
                    self.observer.feed_raw(raw[:-1])
                if since is None or n > since:
                    keep.append((n, raw[:-1]))
        self.identity = (st.st_dev, st.st_ino)
        self.offset = offset
        self.lines = n
        if since is not None and since > n:
            # The client knows lines we no longer have: start over.
            return True, self._last(last_n)
        return False, list(keep)

    def _last(self, last_n: int) -> list[Line]:
        keep: deque[Line] = deque(maxlen=last_n)
        n = 0
        with open(self.path, "rb") as f:
            for raw in f:
                if n >= self.lines:
                    break
                n += 1
                keep.append((n, raw[:-1]))
        return list(keep)

    def poll(self) -> tuple[str, list[Line]]:
        """``("ok", new_lines)``, ``("reset", last_lines)`` or ``("missing", [])``."""
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return "missing", []
        if self.identity != (st.st_dev, st.st_ino) or st.st_size < self.offset:
            _, lines = self.backlog(None)
            return "reset", lines
        if st.st_size == self.offset:
            return "ok", []
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            data = f.read(st.st_size - self.offset)
        end = data.rfind(b"\n")
        if end < 0:
            return "ok", []  # only a partial line so far
        complete = data[: end + 1]
        out: list[Line] = []
        for raw in complete.split(b"\n")[:-1]:
            self.lines += 1
            out.append((self.lines, raw))
            if self.observer:
                self.observer.feed_raw(raw)
        self.offset += len(complete)
        return "ok", out
