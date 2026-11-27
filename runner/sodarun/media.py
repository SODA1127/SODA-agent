"""Media fetches: the bytes of an image or video a transcript refers to, sent in chunks.

The mapper puts only a ``ref`` into chat events (``mediarefs.py``). For each session the runner
keeps a :class:`MediaIndex`: ``ref → (line, image index) | path``, built from the whole transcript
on subscribe and topped up as the file grows. That map is the **only** set of things the console
can fetch: a ref that is not in it is refused, even when it names a real file.

Hub → runner::

    {"type": "fetch_media", "reqId", "sessionId", "ref", "variant"?: "poster"}
    {"type": "media_ack", "reqId", "index"}      # the console has chunk ``index``
    {"type": "media_cancel", "reqId"}
    {"type": "fetch_file", "reqId", "sessionId", "ref", "stepUp": true}   # a download

Runner → hub::

    {"type": "media_begin", "reqId", "ref", "mime", "size"}
    {"type": "media_chunk", "reqId", "index", "data"}    # base64 of ≤ 512 KiB
    {"type": "media_end", "reqId", "sha256"}             # of all bytes sent
    {"type": "media_error", "reqId", "reason"}

At most :data:`WINDOW` chunks are ahead of the last ack, and an ack is capped at the last chunk
sent, so a console cannot make the runner (or the hub) buffer a whole video.

Where files may come from (an allowlist; security review 2026-11-26):

* downloads (``fetch_file``): the configured ``roots`` only. ``/``, the home folder and its
  ancestors never count, whatever ``runner.json`` or the session cwd say;
* previews (``fetch_media``): the same roots, plus Claude's scratch ``/private/tmp/claude-<uid>``,
  ``~/Desktop``, ``~/Pictures/Screenshots`` and ``~/Movies``, images and videos only (magic bytes);
* a download of a video preview's original: when the file is outside the roots but is a real video
  (magic bytes, the 100 MB preview cap) in a preview place, the same bytes the preview streams.
  Images there are not: their preview is a downscaled copy, the original carries more.

Inside those places a name denylist (``mediarefs.is_sensitive``) is a second layer. The file is
opened with ``O_NOFOLLOW_ANY`` (no symlink in any component), then every check runs again on the
fd: its kernel path (``F_GETPATH``), a regular file, ``st_nlink == 1`` (a hardlink may be a secret
from elsewhere), the size cap. ffmpeg reads the checked fd as ``/dev/fd/N``; tool stderr is never
logged (it names paths). Inline images come from the transcript line itself. Big images (> 1.5 MB
or > 2048 px) and HEIC become JPEG with a 1600 px longest side (``sips``, argv list, timeout, temp
files). Videos go as they are; a poster frame comes from ``ffmpeg`` (``variant: "poster"``), and
without ffmpeg the answer is ``no_poster``. Each fetch writes one audit line: ref, mime, size,
result. Never the content.

Downloads (``fetch_file``) send the file as it is, up to 100 MB. The hub sets ``stepUp: true``
only after the console passed the TOTP step-up for that ref; without it the answer is
``stepup_required``. ``remote.disabled`` refuses every download. They also count toward 500 MB
per hour (``quota_exceeded``). Audit: ref, ext, size, sha256 prefix, result.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import errno
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from .attachments import FFMPEG_CANDIDATES, SIPS, Sniffed, find_tool, sniff
from .mediarefs import INLINE_REF_RE, ext_mime, family_of, file_ext, inline_image, is_ref, is_sensitive
from .remote import AuditLog, real_roots, remote_disabled
from .transcript import media_targets

log = logging.getLogger(__name__)

CHUNK_BYTES = 512 * 1024
#: Chunks that may be in flight before the console acks.
WINDOW = 4
ACK_TIMEOUT_SECONDS = 30.0
#: Fetches running at once, over all consoles.
MAX_ACTIVE = 6
IMAGE_MAX_BYTES = 20 * 1024 * 1024
VIDEO_MAX_BYTES = 100 * 1024 * 1024
#: Any download (``fetch_file``).
FILE_MAX_BYTES = 100 * 1024 * 1024
#: Downloads per rolling hour, over all consoles.
DOWNLOAD_BUDGET_BYTES = 500 * 1024 * 1024
DOWNLOAD_WINDOW_SECONDS = 3600.0
DOWNSCALE_OVER_BYTES = 1536 * 1024
DOWNSCALE_OVER_SIDE = 2048
DOWNSCALE_SIDE = 1600
POSTER_SIDE = 640
SIPS_TIMEOUT_SECONDS = 20.0  # below the hub idle limit (25 s): an answer always comes
FFMPEG_TIMEOUT_SECONDS = 20.0
#: No symlink in any component (macOS), so a directory swapped after the check cannot redirect the open.
O_NOFOLLOW_ANY = getattr(os, "O_NOFOLLOW_ANY", 0x20000000 if sys.platform == "darwin" else 0)
VARIANTS = ("poster",)
_HEAD_BYTES = 256 * 1024
# Lines that may hold a ref: an image block, a file_path input, or a path with an extension.
#: Lines worth parsing: any slash (a path), an inline image or a tool's file_path. Not narrower: a
#: name with spaces (``/Exports/눈 오는 날.mp4``) has no ``/word.ext`` in it, and the chat still shows it.
#: Nearly every line passes now; a full build of a 100 MB transcript measured the same (~0.25 s).
_MAYBE_MEDIA = re.compile(rb'"image"|"file_path"|/')

Runner = Callable[..., Awaitable[tuple[int, str, str]]]


class MediaRefused(Exception):
    """A fetch that is refused or failed. ``code`` goes to the console as is."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---- bytes -------------------------------------------------------------------------------

def sniff_media(head: bytes) -> Sniffed | None:
    """Image or video type from the first bytes (``attachments.sniff`` plus WebM)."""
    s = sniff(head)
    if s is not None:
        return s
    if head.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in head[:64]:
        return Sniffed("video", "video/webm", "webm")
    return None


def image_size(head: bytes) -> tuple[int, int] | None:
    """``(width, height)`` from a PNG, GIF, WebP or JPEG header, or None."""
    try:
        if head.startswith(b"\x89PNG\r\n\x1a\n") and head[12:16] == b"IHDR":
            return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        if head[:6] in (b"GIF87a", b"GIF89a"):
            return int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            kind = head[12:16]
            if kind == b"VP8X":
                return 1 + int.from_bytes(head[24:27], "little"), 1 + int.from_bytes(head[27:30], "little")
            if kind == b"VP8 ":
                return int.from_bytes(head[26:28], "little") & 0x3FFF, int.from_bytes(head[28:30], "little") & 0x3FFF
            if kind == b"VP8L":
                b = head[21:25]
                return 1 + (((b[1] & 0x3F) << 8) | b[0]), 1 + (((b[3] & 0x0F) << 10) | (b[2] << 2) | ((b[1] & 0xC0) >> 6))
            return None
        if head.startswith(b"\xff\xd8"):
            i = 2
            while i + 9 < len(head):
                if head[i] != 0xFF:
                    i += 1
                    continue
                marker = head[i + 1]
                if marker == 0xFF:
                    i += 1
                    continue
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    return int.from_bytes(head[i + 7:i + 9], "big"), int.from_bytes(head[i + 5:i + 7], "big")
                i += 2 + int.from_bytes(head[i + 2:i + 4], "big")
    except (IndexError, ValueError):
        return None
    return None


def needs_downscale(size: int, mime: str, dims: tuple[int, int] | None) -> bool:
    return mime == "image/heic" or size > DOWNSCALE_OVER_BYTES or (dims is not None and max(dims) > DOWNSCALE_OVER_SIDE)


# ---- tool argv ---------------------------------------------------------------------------

def sips_size_argv(sips: str, src: Path) -> list[str]:
    return [sips, "-g", "pixelWidth", "-g", "pixelHeight", str(src)]


def sips_downscale_argv(sips: str, src: Path, out: Path, *, resize: bool) -> list[str]:
    """JPEG at quality 80; ``-Z`` only when the image is bigger than 1600 px (sips also enlarges)."""
    return [sips, "-s", "format", "jpeg", "-s", "formatOptions", "80",
            *(["-Z", str(DOWNSCALE_SIDE)] if resize else []), str(src), "--out", str(out)]


def ffmpeg_poster_argv(ffmpeg: str, src: Path, out: Path) -> list[str]:
    scale = (f"thumbnail=30,scale=w='min({POSTER_SIDE},iw)':h='min({POSTER_SIDE},ih)'"
             ":force_original_aspect_ratio=decrease")
    return [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(src),
            "-vf", scale, "-frames:v", "1", "-q:v", "4", "-y", str(out)]


def parse_sips_size(text: str) -> tuple[int, int] | None:
    w = re.search(r"pixelWidth:\s*(\d+)", text)
    h = re.search(r"pixelHeight:\s*(\d+)", text)
    return (int(w.group(1)), int(h.group(1))) if w and h else None


# ---- the ref map -------------------------------------------------------------------------

@dataclass(frozen=True)
class Target:
    kind: str  # inline | file
    seq: int
    index: int = 0
    path: str = ""


class MediaIndex:
    """``ref → Target`` for one transcript, plus the byte offset of every line with an inline image."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.identity: tuple[int, int] | None = None
        self.offset = 0
        self.lines = 0
        self.targets: dict[str, Target] = {}
        self.offsets: dict[int, int] = {}
        self._lock = threading.Lock()

    def build(self) -> None:
        """Forget everything and scan the whole file."""
        with self._lock:
            self._reset()
            self._scan()

    def refresh(self) -> None:
        """Read lines appended since the last scan. A replaced or truncated file is scanned again."""
        with self._lock:
            try:
                st = os.stat(self.path)
            except FileNotFoundError:
                return
            if self.identity != (st.st_dev, st.st_ino) or st.st_size < self.offset:
                self._reset()
            self._scan()

    def lookup(self, ref: str) -> Target | None:
        t = self.targets.get(ref)
        if t is None:
            self.refresh()
            t = self.targets.get(ref)
        return t

    def inline_bytes(self, seq: int, index: int) -> bytes | None:
        """Decoded image ``index`` of line ``seq``, read again from the file."""
        with self._lock:
            off = self.offsets.get(seq)
            if off is None:
                return None
            try:
                with open(self.path, "rb") as f:
                    st = os.fstat(f.fileno())
                    if (st.st_dev, st.st_ino) != self.identity:
                        return None
                    f.seek(off)
                    raw = f.readline()
            except OSError:
                return None
        try:
            found = inline_image(json.loads(raw), index)
        except ValueError:
            return None
        if found is None:
            return None
        try:
            return base64.b64decode(found[1], validate=True)
        except (binascii.Error, ValueError):
            return None

    def _reset(self) -> None:
        self.identity, self.offset, self.lines = None, 0, 0
        self.targets.clear()
        self.offsets.clear()

    def _scan(self) -> None:
        try:
            f = open(self.path, "rb")
        except OSError:
            return
        with f:
            st = os.fstat(f.fileno())
            self.identity = (st.st_dev, st.st_ino)
            f.seek(self.offset)
            for raw in f:
                if not raw.endswith(b"\n"):
                    break  # partial last line: next time
                self.lines += 1
                start = self.offset
                self.offset += len(raw)
                if not _MAYBE_MEDIA.search(raw):
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                for ref, (kind, value) in media_targets(self.lines, obj):
                    if kind == "inline":
                        self.targets[ref] = Target("inline", self.lines, index=value)
                        self.offsets[self.lines] = start
                    else:
                        self.targets[ref] = Target("file", self.lines, path=value)


# ---- file checks -------------------------------------------------------------------------

def claude_scratch() -> str:
    """Claude Code's own scratch area for this user (screenshots and recordings land there)."""
    return f"/private/tmp/claude-{os.getuid()}"


def _home(home: Path | str | None) -> Path:
    return Path(os.path.realpath(home if home is not None else Path.home()))


def _too_wide(p: Path, home: Path) -> bool:
    """``/``, the home folder or one of its ancestors: never a place files may come from."""
    return p == Path("/") or p == home or home.is_relative_to(p)


def download_dirs(roots: list[str], cwd: str | None = None, *, home: Path | str | None = None) -> list[Path]:
    """Downloads: the configured runner roots only (``runner.json`` ``roots``).

    The session cwd adds nothing: it counts only when it lies inside a root, which the root covers.
    A root that is ``/``, the home folder or an ancestor of it is dropped.
    """
    h = _home(home)
    return [r for r in real_roots(roots) if not _too_wide(r, h)]


def preview_dirs(roots: list[str], cwd: str | None = None, *, home: Path | str | None = None,
                 scratch: str | None = None, extras: tuple[str, ...] | list[str] | None = None) -> list[Path]:
    """Previews (images and videos, magic bytes checked): the roots, plus Claude's scratch area,
    ``~/Desktop``, ``~/Pictures/Screenshots`` and ``~/Movies`` (``extras`` replaces those in tests)."""
    h = _home(home)
    out = download_dirs(roots, cwd, home=h)
    places = extras if extras is not None else (scratch or claude_scratch(), str(h / "Desktop"),
                                                str(h / "Pictures" / "Screenshots"), str(h / "Movies"))
    for d in places:
        p = Path(os.path.realpath(os.path.expanduser(d)))
        if not _too_wide(p, h) and p not in out:
            out.append(p)
    return out


@dataclass
class OpenedFile:
    fd: int
    real: Path
    size: int
    sniffed: Sniffed
    head: bytes
    ident: tuple[int, int]

    def close(self) -> None:
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1


def check_location(real: Path, allowed: list[Path], original: str | None = None) -> None:
    """Inside an allowed place (strictly), and no component on the denylist."""
    if not any(real != d and real.is_relative_to(d) for d in allowed):
        raise MediaRefused("outside_roots")
    if is_sensitive(str(real)) or (original is not None and is_sensitive(original)):
        raise MediaRefused("sensitive")


def check_path(path: str, allowed: list[Path]) -> Path:
    """No symlink, inside an allowed place, not on the denylist. Nothing is opened. Returns the realpath."""
    if not isinstance(path, str) or not os.path.isabs(path) or "\x00" in path:
        raise MediaRefused("bad_path")
    if os.path.islink(path):
        raise MediaRefused("symlink")
    real = Path(os.path.realpath(path))
    check_location(real, allowed, path)
    return real


def fd_path(fd: int) -> str:
    """The path the kernel has for an open fd (macOS ``F_GETPATH``; ``/proc`` elsewhere)."""
    if hasattr(fcntl, "F_GETPATH"):
        return fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024).split(b"\0", 1)[0].decode("utf-8", "surrogateescape")
    return os.readlink(f"/proc/self/fd/{fd}")


@dataclass
class Handle:
    fd: int
    st: os.stat_result
    real: Path

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass


def open_checked(real: Path, original: str, allowed: list[Path]) -> Handle:
    """Opens ``real`` with no symlink in any component, then runs every check again on the fd:
    its kernel path (allowlist and denylist), a regular file, one link only."""
    try:
        # O_NOFOLLOW_ANY covers the last component too; macOS refuses it together with O_NOFOLLOW.
        nofollow = O_NOFOLLOW_ANY or getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(real, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        raise MediaRefused("not_found") from None
    except OSError as e:
        raise MediaRefused("symlink" if e.errno == errno.ELOOP else "not_found") from None
    try:
        actual = Path(fd_path(fd))
        check_location(actual, allowed, original)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise MediaRefused("not_regular")
        if st.st_nlink > 1:
            raise MediaRefused("hardlink")  # the same bytes may also live somewhere we would refuse
        return Handle(fd, st, actual)
    except BaseException:
        os.close(fd)
        raise


def open_download(path: str, allowed: list[Path]) -> OpenedFile:
    """A file to download: every check of :func:`check_path` and :func:`open_checked`, at most 100 MB."""
    h = open_checked(check_path(path, allowed), path, allowed)
    if h.st.st_size > FILE_MAX_BYTES:
        h.close()
        raise MediaRefused("too_large")
    mime = ext_mime(str(h.real)) or "application/octet-stream"
    return OpenedFile(h.fd, h.real, h.st.st_size, Sniffed("file", mime, file_ext(str(h.real)) or ""), b"",
                      (h.st.st_dev, h.st.st_ino))


def open_media_file(path: str, allowed: list[Path]) -> OpenedFile:
    """Every file check. Raises MediaRefused; on success the caller owns ``fd``."""
    real = check_path(path, allowed)
    claimed = ext_mime(str(real)) or ext_mime(path)
    if claimed is None:
        raise MediaRefused("bad_type")
    h = open_checked(real, path, allowed)
    fd, st, real = h.fd, h.st, h.real
    try:
        head = os.pread(fd, _HEAD_BYTES, 0)
        sniffed = sniff_media(head[:4096])
        if sniffed is None or sniffed.family != family_of(claimed):
            raise MediaRefused("bad_type")
        cap = VIDEO_MAX_BYTES if sniffed.family == "video" else IMAGE_MAX_BYTES
        if st.st_size > cap:
            raise MediaRefused("too_large")
        return OpenedFile(fd, real, st.st_size, sniffed, head, (st.st_dev, st.st_ino))
    except BaseException:
        os.close(fd)
        raise


# ---- payloads ----------------------------------------------------------------------------

@dataclass
class Payload:
    mime: str
    size: int
    data: bytes | None = None
    file: OpenedFile | None = None

    def read(self, offset: int, n: int) -> bytes:
        if self.data is not None:
            return self.data[offset:offset + n]
        assert self.file is not None
        return os.pread(self.file.fd, n, offset)

    def close(self) -> None:
        if self.file:
            self.file.close()


@dataclass
class Transfer:
    req: str
    acked: int = -1
    #: Chunks sent so far; an ack is never taken beyond the last one.
    sent: int = 0
    #: Chunks that may be in flight: the hub's credit for this transfer (1..WINDOW).
    window: int = WINDOW
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[Any] | None = None


async def run_with_fd(argv: list[str], fd: int, timeout: float) -> int:
    """Runs ``argv`` with ``fd`` inherited (as /dev/fd/<fd>); output is discarded. Returns the exit code."""
    proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                                                stderr=asyncio.subprocess.DEVNULL, pass_fds=(fd,))
    try:
        return await asyncio.wait_for(proc.wait(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124


def media_frame(kind: str, req: str, **fields: Any) -> str:
    return json.dumps({"type": kind, "reqId": req, **fields}, separators=(",", ":"))


@dataclass
class MediaServer:
    """Runner side of ``fetch_media`` / ``media_ack`` / ``media_cancel``."""

    send: Callable[[str], Awaitable[None]]
    #: The session's MediaIndex (built on first use), or None when it has no transcript.
    index_for: Callable[[str], Awaitable[MediaIndex | None]]
    #: The session's cwd as cmux reports it; None for an unknown session.
    session_cwd: Callable[[str], str | None]
    roots: Callable[[], list[str]]
    disable_file: Path
    audit: AuditLog
    run: Runner
    sips: str | None = None
    ffmpeg: str | None = None
    #: Home folder (tests use a fake one); None: the real one.
    home: Path | None = None
    #: Preview places besides the roots; None: Claude's scratch, ~/Desktop, ~/Pictures/Screenshots.
    preview_extra: tuple[str, ...] | None = None
    #: Runs a tool with one inherited fd (ffmpeg reads the checked file as /dev/fd/N).
    run_fd: Callable[[list[str], int, float], Awaitable[int]] | None = None
    ack_timeout: float = ACK_TIMEOUT_SECONDS
    transfers: dict[str, Transfer] = field(default_factory=dict)
    #: (monotonic time, bytes) of recent downloads, for the hourly budget.
    downloads: list[tuple[float, int]] = field(default_factory=list)
    clock: Callable[[], float] = time.monotonic

    @classmethod
    def with_tools(cls, **kw: Any) -> "MediaServer":
        m = cls(**kw)
        m.sips = SIPS if os.access(SIPS, os.X_OK) else None
        m.ffmpeg = find_tool(FFMPEG_CANDIDATES, "ffmpeg")
        return m

    # ---- messages ------------------------------------------------------------------------

    def start(self, msg: dict[str, Any]) -> None:
        """Runs a fetch in its own task (the reader keeps going for acks)."""
        req = msg["reqId"]
        if req in self.transfers:
            return
        w = msg.get("window")
        t = Transfer(req, window=w if isinstance(w, int) and 1 <= w <= WINDOW else WINDOW)
        self.transfers[req] = t
        t.task = asyncio.create_task(self.fetch(msg, t))

    def ack(self, req: str, index: int) -> None:
        t = self.transfers.get(req)
        if not t:
            return
        index = min(index, t.sent - 1)  # a console cannot ack what was never sent
        if index > t.acked:
            t.acked = index
            t.wake.set()

    def cancel(self, req: str) -> None:
        t = self.transfers.get(req)
        if t and t.task:
            t.task.cancel()

    def cancel_all(self) -> None:
        for t in list(self.transfers.values()):
            if t.task:
                t.task.cancel()

    def reserve_download(self, size: int) -> None:
        now = self.clock()
        self.downloads = [(t, n) for t, n in self.downloads if now - t < DOWNLOAD_WINDOW_SECONDS]
        if sum(n for _, n in self.downloads) + size > DOWNLOAD_BUDGET_BYTES:
            raise MediaRefused("quota_exceeded")
        self.downloads.append((now, size))

    async def fetch(self, msg: dict[str, Any], t: Transfer | None = None) -> None:
        if msg.get("type") == "fetch_file":
            return await self.fetch_file(msg, t)
        req, sid, ref = msg["reqId"], msg["sessionId"], msg["ref"]
        variant = msg.get("variant")
        if t is None:
            t = self.transfers.setdefault(req, Transfer(req))
        payload: Payload | None = None
        source = "inline" if INLINE_REF_RE.match(ref) else "file"
        detail = f"source={source}" + (f" variant={variant}" if variant else "")
        try:
            if len(self.transfers) > MAX_ACTIVE:
                raise MediaRefused("busy")
            payload = await self.payload(sid, ref, variant)
            await self.stream(t, ref, payload)
            self.audit.write("fetch_media", ref, "ok", detail=f"{detail} mime={payload.mime} size={payload.size}")
        except MediaRefused as e:
            await self.send(media_frame("media_error", req, reason=e.code))
            self.audit.write("fetch_media", ref, "refused", detail=f"{detail} code={e.code}")
        except asyncio.CancelledError:
            self.audit.write("fetch_media", ref, "cancelled", detail=detail)
        except Exception as e:  # noqa: BLE001
            log.error("fetch_media failed: %s", type(e).__name__)  # never the message or traceback: they name paths
            await self.send(media_frame("media_error", req, reason="runner_error"))
            self.audit.write("fetch_media", ref, "error", detail=f"{detail} {type(e).__name__}")
        finally:
            if payload:
                payload.close()
            self.transfers.pop(req, None)

    async def fetch_file(self, msg: dict[str, Any], t: Transfer | None = None) -> None:
        """A download: the file as it is, after step-up (marked by the hub, never by the console)."""
        req, sid, ref = msg["reqId"], msg["sessionId"], msg["ref"]
        if t is None:
            t = self.transfers.setdefault(req, Transfer(req))
        payload: Payload | None = None
        detail = "download"
        try:
            if msg.get("stepUp") is not True:
                raise MediaRefused("stepup_required")
            if remote_disabled(self.disable_file):
                raise MediaRefused("remote_disabled")  # nothing leaves the Mac while remote control is off
            if len(self.transfers) > MAX_ACTIVE:
                raise MediaRefused("busy")
            payload, ext, via = await self.file_payload(sid, ref)
            detail = f"download via={via} ext={ext or '-'} size={payload.size}"
            self.reserve_download(payload.size)
            sha = await self.stream(t, ref, payload)
            self.audit.write("fetch_file", ref, "ok", detail=f"{detail} sha256={sha[:12]}")
        except MediaRefused as e:
            await self.send(media_frame("media_error", req, reason=e.code))
            self.audit.write("fetch_file", ref, "refused", detail=f"{detail} code={e.code}")
        except asyncio.CancelledError:
            self.audit.write("fetch_file", ref, "cancelled", detail=detail)
        except Exception as e:  # noqa: BLE001
            log.error("fetch_file failed: %s", type(e).__name__)
            await self.send(media_frame("media_error", req, reason="runner_error"))
            self.audit.write("fetch_file", ref, "error", detail=f"{detail} {type(e).__name__}")
        finally:
            if payload:
                payload.close()
            self.transfers.pop(req, None)

    async def file_payload(self, sid: str, ref: str) -> tuple[Payload, str, str]:
        if not is_ref(ref):
            raise MediaRefused("bad_request")
        cwd = self.session_cwd(sid)
        if cwd is None:
            raise MediaRefused("unknown_session")
        index = await self.index_for(sid)
        if index is None:
            raise MediaRefused("no_transcript")
        target = await asyncio.to_thread(index.lookup, ref)
        if target is None:
            raise MediaRefused("unknown_ref")
        if target.kind == "inline":  # the original image of a chat preview
            raw = await asyncio.to_thread(index.inline_bytes, target.seq, target.index)
            if raw is None:
                raise MediaRefused("gone")
            sniffed = sniff_media(raw[:4096])
            if sniffed is None:
                raise MediaRefused("bad_type")
            return Payload(mime=sniffed.mime, size=len(raw), data=raw), sniffed.ext, "inline"
        via = "roots"
        try:
            f = await asyncio.to_thread(open_download, target.path, download_dirs(self.roots(), cwd, home=self.home))
        except MediaRefused as e:
            if e.code != "outside_roots":
                raise
            f = await asyncio.to_thread(self.open_preview_original, target.path, cwd)
            via = "preview"
        return Payload(mime=f.sniffed.mime, size=f.size, file=f), f.sniffed.ext, via

    def open_preview_original(self, path: str, cwd: str | None) -> OpenedFile:
        """The original of a video preview outside the roots: only a real video in a preview place
        (every :func:`open_media_file` check), the very bytes the preview streams. Anything else
        there (images included: their preview is a downscaled copy) is ``outside_roots``, as before."""
        claimed = ext_mime(path)
        if claimed is None or family_of(claimed) != "video":
            raise MediaRefused("outside_roots")  # images: the preview is a smaller re-encode, not the original
        try:
            f = open_media_file(path, preview_dirs(self.roots(), cwd, home=self.home, extras=self.preview_extra))
        except MediaRefused as e:
            if e.code == "bad_type":
                raise MediaRefused("outside_roots") from None
            raise
        if f.sniffed.family != "video":
            f.close()
            raise MediaRefused("outside_roots")
        return f

    # ---- resolving -----------------------------------------------------------------------

    async def payload(self, sid: str, ref: str, variant: Any) -> Payload:
        if not is_ref(ref) or (variant is not None and variant not in VARIANTS):
            raise MediaRefused("bad_request")
        cwd = self.session_cwd(sid)
        if cwd is None:
            raise MediaRefused("unknown_session")
        index = await self.index_for(sid)
        if index is None:
            raise MediaRefused("no_transcript")
        target = await asyncio.to_thread(index.lookup, ref)
        if target is None:
            raise MediaRefused("unknown_ref")
        if target.kind == "inline":
            if variant:
                raise MediaRefused("bad_request")
            raw = await asyncio.to_thread(index.inline_bytes, target.seq, target.index)
            if raw is None:
                raise MediaRefused("gone")
            sniffed = sniff_media(raw[:4096])
            if sniffed is None or sniffed.family != "image":
                raise MediaRefused("bad_type")
            if len(raw) > IMAGE_MAX_BYTES:
                raise MediaRefused("too_large")
            return await self.image_payload(raw, sniffed)
        if remote_disabled(self.disable_file):
            raise MediaRefused("remote_disabled")  # files stay on the Mac while remote control is off
        f = await asyncio.to_thread(open_media_file, target.path,
                                    preview_dirs(self.roots(), cwd, home=self.home, extras=self.preview_extra))
        try:
            if variant == "poster":
                if f.sniffed.family != "video":
                    raise MediaRefused("bad_request")
                return await self.poster_payload(f)
            if f.sniffed.family == "image":
                raw = await asyncio.to_thread(os.pread, f.fd, f.size + 1, 0)
                if len(raw) != f.size:
                    raise MediaRefused("changed")
                return await self.image_payload(raw, f.sniffed)
        except BaseException:
            f.close()
            raise
        # A video: the payload owns the fd from here and closes it.
        return Payload(mime=f.sniffed.mime, size=f.size, file=f)

    async def image_payload(self, raw: bytes, sniffed: Sniffed) -> Payload:
        dims = image_size(raw[:_HEAD_BYTES])
        if not needs_downscale(len(raw), sniffed.mime, dims):
            return Payload(mime=sniffed.mime, size=len(raw), data=raw)
        if not self.sips:
            if sniffed.mime == "image/heic":
                raise MediaRefused("convert_failed")
            return Payload(mime=sniffed.mime, size=len(raw), data=raw)  # no sips: send it as it is
        tmp = Path(tempfile.mkdtemp(prefix="soda-media-"))
        try:
            src = tmp / f"in.{sniffed.ext}"
            out = tmp / "out.jpg"
            src.write_bytes(raw)
            if dims is None:
                code, text, _ = await self.run(sips_size_argv(self.sips, src), timeout=SIPS_TIMEOUT_SECONDS)
                dims = parse_sips_size(text) if code == 0 else None
            resize = dims is None or max(dims) > DOWNSCALE_SIDE
            code, _o, _err = await self.run(sips_downscale_argv(self.sips, src, out, resize=resize),
                                           timeout=SIPS_TIMEOUT_SECONDS)
            if code != 0 or not out.is_file() or out.is_symlink():
                log.warning("sips exited %s", code)  # never stderr: it names paths
                raise MediaRefused("convert_failed")
            data = out.read_bytes()
            return Payload(mime="image/jpeg", size=len(data), data=data)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    async def poster_payload(self, f: OpenedFile) -> Payload:
        if not self.ffmpeg:
            raise MediaRefused("no_poster")
        tmp = Path(tempfile.mkdtemp(prefix="soda-media-"))
        try:
            out = tmp / "poster.jpg"
            # ffmpeg reads the fd that passed the checks (/dev/fd/N), never the path again.
            run_fd = self.run_fd or run_with_fd
            code = await run_fd(ffmpeg_poster_argv(self.ffmpeg, Path(f"/dev/fd/{f.fd}"), out), f.fd, FFMPEG_TIMEOUT_SECONDS)
            if code != 0 or not out.is_file() or out.is_symlink():
                log.warning("ffmpeg poster exited %s", code)  # never stderr: it names paths
                raise MediaRefused("poster_failed")
            data = out.read_bytes()
            return Payload(mime="image/jpeg", size=len(data), data=data)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            f.close()

    # ---- sending -------------------------------------------------------------------------

    async def stream(self, t: Transfer, ref: str, p: Payload) -> str:
        await self.send(media_frame("media_begin", t.req, ref=ref, mime=p.mime, size=p.size))
        sha = hashlib.sha256()
        sent = index = 0
        t.sent = 0
        while sent < p.size:
            while index > t.acked + t.window:
                t.wake.clear()
                try:
                    await asyncio.wait_for(t.wake.wait(), self.ack_timeout)
                except TimeoutError:
                    raise MediaRefused("timeout") from None
            n = min(CHUNK_BYTES, p.size - sent)
            chunk = await asyncio.to_thread(p.read, sent, n) if p.file else p.read(sent, n)
            if len(chunk) != n:
                raise MediaRefused("changed")
            sha.update(chunk)
            await self.send(media_frame("media_chunk", t.req, index=index, data=base64.b64encode(chunk).decode()))
            sent += n
            index += 1
            t.sent = index
        await self.send(media_frame("media_end", t.req, sha256=sha.hexdigest()))
        return sha.hexdigest()
