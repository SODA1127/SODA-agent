"""Media and file references in transcript lines: inline images, image/video paths, other file paths.

Pure helpers shared by the mapper (``transcript.py``) and the media server (``media.py``).
No bytes ever go into chat events: an event only carries a ``ref``.

* Inline image: ``"<line>:<index>"``. ``index`` counts the base64 image blocks of the line's
  ``message.content`` depth first (tool_result content included), so the same line always gives
  the same refs.
* Any other file path (``kind: "file"``, a download chip) uses the same ``p:`` ref.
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
# Quoted path (also Markdown code: `...`), spaces allowed.
_QUOTED = re.compile(rf"([\"'`])(~?/[^\"'`\n]*?\.{_EXT})\1", re.IGNORECASE)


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


# ---- other files (download chips) ----------------------------------------------------------

#: Last path component with an extension that has a letter (``report.pdf``, ``a.tar.gz``; not ``python3.11``).
_FILE_EXT = re.compile(r"\.([A-Za-z0-9]{0,11}[A-Za-z][A-Za-z0-9]{0,11})\Z")
_BARE_ANY = re.compile(r"(?<![\w.~/:\\-])(~?/[^\s'\"`<>|;,()\[\]{}*?=\\]+)")
_QUOTED_ANY = re.compile(r"([\"'`])(~?/[^\"'`\n]+)\1")


def file_ext(path: str) -> str | None:
    """Lower-case extension of the base name when it looks like a file, else None."""
    m = _FILE_EXT.search(path.rsplit("/", 1)[-1])
    return m.group(1).lower() if m else None


def normalize_file_path(path: Any, *, need_ext: bool = True) -> str | None:
    """Like :func:`normalize_path` for any file. ``need_ext``: only paths that look like files."""
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS or "\x00" in path or path.endswith("/"):
        return None
    p = os.path.expanduser(path) if path.startswith("~/") else path
    if not p.startswith("/"):
        return None
    p = "/" + os.path.normpath(p).lstrip("/")
    if p == "/" or (need_ext and not file_ext(p)):
        return None
    return p


def find_file_paths(text: Any) -> list[str]:
    """Normalized paths of files (with an extension) that are not images or videos."""
    if not isinstance(text, str) or "/" not in text:
        return []
    found: list[tuple[int, str]] = []
    taken: list[tuple[int, int]] = []
    for m in _QUOTED_ANY.finditer(text):
        found.append((m.start(2), m.group(2)))
        taken.append((m.start(2), m.end(2)))
    for m in _BARE_ANY.finditer(text):
        if any(s <= m.start(1) < e for s, e in taken):
            continue
        found.append((m.start(1), m.group(1).rstrip(".:")))
    out: list[str] = []
    for _, raw in sorted(found):
        p = normalize_file_path(raw)
        if p and not ext_mime(p) and p not in out:
            out.append(p)
    return out


# ---- what never leaves the Mac -------------------------------------------------------------

# A second layer: the first is the allowlist of places (media.download_dirs / preview_dirs), which
# already keeps ~/Library and the top-level ~/.* folders out.

#: Matched (fnmatch, lower case) against every path component, the base name included.
SENSITIVE_NAMES = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "*.jks",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", "*.ppk",
    ".netrc", ".npmrc", ".pypirc", "*cred*", "*secret*", "*token*", ".claude.json",
    "*_history", ".git-credentials", ".pgpass", "auth.json", "oauth*", "cookies*", "login data",
    "*.db", "*.sqlite*", "*.keychain*",
    # re-review N1: project and tool config that carries keys or passwords
    ".dev.vars", ".envrc", "local.properties", "keystore.properties", "gradle.properties", "*.tfvars", "*.tfstate*",
    "google-services.json", "googleservice-info.plist", ".mcp.json", "service-account*.json", ".htpasswd", ".s3cfg",
    ".boto", "*.kdbx", "*.asc", "secring.gpg", "*.mobileprovision", "pip.conf", ".yarnrc.yml", "kubeconfig*",
    "*.p8", "*.cer", "*.der", "*.crt",
)
#: A component equal to one of these: everything below it.
SENSITIVE_DIRS = frozenset({
    ".git", ".ssh", ".aws", ".gnupg", ".config", ".codex", ".gemini", ".m2", ".kube", ".docker", ".azure",
    ".gcloud", ".password-store",
})
#: Two components in a row: everything below them.
SENSITIVE_PAIRS = frozenset({("library", "keychains"), (".claude", "projects"), (".claude", "settings.local.json")})


def is_sensitive(path: str) -> bool:
    """True when any component of ``path`` matches the denylist (case-insensitive)."""
    from fnmatch import fnmatchcase

    parts = [p.lower() for p in path.split("/") if p]
    for i, part in enumerate(parts):
        if part in SENSITIVE_DIRS or any(fnmatchcase(part, pat) for pat in SENSITIVE_NAMES):
            return True
        if i and (parts[i - 1], part) in SENSITIVE_PAIRS:
            return True
    return False
