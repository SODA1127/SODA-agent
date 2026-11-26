"""Older transcript pages for "이전 대화 불러오기".

A :class:`LineIndex` keeps the byte offset of every complete line of a JSONL file, built lazily
and extended as the file grows; a shrink or a new inode rebuilds it. A page then reads only its
own byte range: no re-parsing of the whole file per page.

Pages go through the same mapper (redaction, caps) as live events. One page is at most
:data:`MAX_PAGE_LINES` lines and :data:`MAX_PAGE_BYTES` of events; a page that maps to more is cut
from its old end (``fromSeq`` moves up, ``hasMore`` stays true) and the console asks again.
"""

from __future__ import annotations

import json
import os
from array import array
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

MAX_PAGE_LINES = 200
MAX_PAGE_BYTES = 4 * 1024 * 1024
_BLOCK = 1024 * 1024
_CACHE_FILES = 16


class LineIndex:
    """Start offsets of the complete lines of one file (1-based line ``n`` starts at ``starts[n-1]``)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.identity: tuple[int, int] | None = None
        self.starts = array("Q")
        self.end = 0  # offset just after the last complete line
        self.builds = 0  # full rebuilds (tests)

    @property
    def count(self) -> int:
        return len(self.starts)

    def refresh(self) -> None:
        st = os.stat(self.path)
        ident = (st.st_dev, st.st_ino)
        if ident != self.identity or st.st_size < self.end:
            self.identity = ident
            self.starts = array("Q")
            self.end = 0
            self.builds += 1
        if st.st_size == self.end:
            return
        with open(self.path, "rb") as f:
            f.seek(self.end)
            pos = self.end
            start = self.end
            while True:
                block = f.read(_BLOCK)
                if not block:
                    break
                i = 0
                while (j := block.find(b"\n", i)) >= 0:
                    self.starts.append(start)
                    start = pos + j + 1
                    i = j + 1
                pos += len(block)
            self.end = start  # a partial last line waits for the next refresh

    def read(self, first: int, last: int) -> list[tuple[int, bytes]]:
        """Lines ``first``…``last`` (1-based, inclusive, complete lines only)."""
        if first > last or first < 1 or last > self.count:
            return []
        lo = self.starts[first - 1]
        hi = self.starts[last] if last < self.count else self.end
        with open(self.path, "rb") as f:
            f.seek(lo)
            data = f.read(hi - lo)
        raws = data.split(b"\n")[:-1]
        return [(first + k, raw) for k, raw in enumerate(raws)]


_indexes: "OrderedDict[Path, LineIndex]" = OrderedDict()


def index_for(path: Path) -> LineIndex:
    """The cached index of a file (a few files at most), refreshed."""
    idx = _indexes.pop(path, None) or LineIndex(path)
    _indexes[path] = idx
    while len(_indexes) > _CACHE_FILES:
        _indexes.popitem(last=False)
    idx.refresh()
    return idx


@dataclass
class Page:
    events: list[dict[str, Any]]
    from_seq: int  # first line read (1 = the start of the transcript)
    to_seq: int  # last line read
    has_more: bool


def history_page(path: Path, before_seq: int, limit: int, map_lines: Callable[[list[tuple[int, bytes]]], list[dict[str, Any]]],
                 *, max_bytes: int = MAX_PAGE_BYTES, index: LineIndex | None = None) -> Page:
    """Mapped events of the lines strictly before ``before_seq`` (at most ``limit`` ≤ 200 lines).

    ``before_seq`` past the end (the file was cut or replaced) counts from the end instead.
    """
    idx = index or index_for(path)
    if index is not None:
        idx.refresh()
    limit = max(1, min(limit, MAX_PAGE_LINES))
    last = min(before_seq - 1, idx.count)
    if last < 1:
        return Page([], 1, 0, False)
    first = max(1, last - limit + 1)
    lines = idx.read(first, last)
    events = map_lines(lines)
    # Too many bytes: drop old lines (their events) until it fits; the console asks again for them.
    sizes = [len(json.dumps(e, ensure_ascii=False).encode()) for e in events]
    total = sum(sizes)
    k = 0
    while total > max_bytes and k < len(events):
        total -= sizes[k]
        k += 1
    if k:
        # Whole lines only: cut after the last line that lost an event. Always keep the newest line,
        # so a page is never empty while there are lines (the console would ask for it forever).
        first = min(events[k - 1]["seq"] + 1, events[-1]["seq"])
        events = [e for e in events if e["seq"] >= first]
    return Page(events, first, last, first > 1)
