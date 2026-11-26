"""Media references in transcript lines: inline images and image/video file paths.

Pure helpers shared by the mapper (``transcript.py``) and the media server (``media.py``).
No bytes ever go into chat events: an event only carries a ``ref``.

* Inline image: ``"<line>:<index>"``. ``index`` counts the base64 image blocks of the line's
  ``message.content`` depth first (tool_result content included), so the same line always gives
  the same refs.
* File path: ``"p:" + sha1(normalized path)[:16]``. The path is normalized (``~`` expanded,
  ``..`` folded) but never resolved, so a ref does not depend on the file system.
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Iterator

#: Extension → MIME type, for the event (the served type comes from the file's magic bytes).
EXT_MIME = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif",
    "heic": "image/heic", "mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm",
}
#: Inline image types that get a media event (others keep the text placeholder).
INLINE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
#: Tools whose ``file_path`` input names a file Claude read or wrote.
FILE_TOOLS = frozenset({"Read", "Write", "Edit", "MultiEdit"})
#: Path media events per transcript line, at most.
MAX_PATHS_PER_LINE = 8
MAX_PATH_CHARS = 1024

INLINE_REF_RE = re.compile(r"^(\d{1,9}):(\d{1,4})\Z")
PATH_REF_RE = re.compile(r"^p:[0-9a-f]{16}\Z")

_EXT = r"(?:png|jpe?g|webp|gif|heic|mp4|mov|webm)"
# Absolute or ~/ path with no spaces. Not preceded by a path or URL character (``https://x/a.png``
# is not a local path), not followed by more name characters (``a.png.bak`` is not an image).
_BARE = re.compile(rf"(?<![\w.~/:\\-])(~?/[^\s'\"`<>|;,()\[\]{{}}*?=\\]*?\.{_EXT})(?![\w.-])", re.IGNORECASE)
# Quoted path, spaces allowed.
_QUOTED = re.compile(rf"([\"'])(~?/[^\"'\n]*?\.{_EXT})\1", re.IGNORECASE)


def is_ref(ref: Any) -> bool:
    return isinstance(ref, str) and bool(INLINE_REF_RE.match(ref) or PATH_REF_RE.match(ref))


def inline_ref(seq: int, index: int) -> str:
    return f"{seq}:{index}"


def normalize_path(path: str) -> str | None:
    """``~`` expanded, ``.``/``..`` folded, one leading slash. None for anything that is not absolute."""
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS or "\x00" in path:
        return None
    p = os.path.expanduser(path) if path.startswith("~/") else path
    if not p.startswith("/"):
        return None
    p = "/" + os.path.normpath(p).lstrip("/")
    return p if ext_mime(p) else None


def path_ref(normalized: str) -> str:
    return "p:" + hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:16]


def ext_mime(path: str) -> str | None:
    _, dot, ext = path.rpartition(".")
    return EXT_MIME.get(ext.lower()) if dot else None


def family_of(mime: str) -> str:
    return mime.split("/", 1)[0]


def find_paths(text: Any) -> list[str]:
    """Normalized media paths in ``text``, in order of appearance, without repeats."""
    if not isinstance(text, str) or "/" not in text:
        return []
    found: list[tuple[int, str]] = []
    taken: list[tuple[int, int]] = []
    for m in _QUOTED.finditer(text):
        found.append((m.start(2), m.group(2)))
        taken.append((m.start(2), m.end(2)))
    for m in _BARE.finditer(text):
        if any(s <= m.start(1) < e for s, e in taken):
            continue
        found.append((m.start(1), m.group(1)))
    out: list[str] = []
    for _, raw in sorted(found):
        p = normalize_path(raw)
        if p and p not in out:
            out.append(p)
    return out


def _image_ok(b: dict[str, Any]) -> bool:
    src = b.get("source")
    return (isinstance(src, dict) and src.get("type") == "base64" and isinstance(src.get("data"), str)
            and src.get("media_type") in INLINE_MIMES)


def iter_images(content: Any) -> Iterator[dict[str, Any]]:
    """Base64 image blocks of a message ``content``, depth first (tool_result content too)."""
    if not isinstance(content, list):
        return
    for b in content:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "image":
            if _image_ok(b):
                yield b
        elif isinstance(b.get("content"), list):
            yield from iter_images(b["content"])


def line_content(obj: Any) -> Any:
    msg = obj.get("message") if isinstance(obj, dict) else None
    return msg.get("content") if isinstance(msg, dict) else None


def inline_image(obj: Any, index: int) -> tuple[str, str] | None:
    """``(media_type, base64 data)`` of image ``index`` of a parsed line, or None."""
    for i, b in enumerate(iter_images(line_content(obj))):
        if i == index:
            return b["source"]["media_type"], b["source"]["data"]
    return None
