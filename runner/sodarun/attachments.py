"""Image and video attachments from the console, stored in the session's working directory.

The console uploads a file in chunks through the hub (``attach_begin`` → ``attach_chunk`` × N →
``attach_end``, or ``attach_abort``). Each chunk is written straight to a temp file in
``<session cwd>/.soda-attachments/``; nothing is kept in memory. On ``attach_end`` the size and
SHA-256 are checked and the temp file is renamed to a name the runner makes up
(``<yyyymmdd-hhmmss>-<rand>.<ext>``). The user's file name is never part of a path or the audit log.

The file type comes from its first bytes (magic), not from the claimed MIME type: only PNG, JPEG,
WebP, GIF, HEIC/HEIF, MP4 and QuickTime pass. HEIC/HEIF becomes JPEG (``sips``); a video keeps
its original and gets up to 8 JPEG frames (``ffprobe`` + ``ffmpeg``), so Claude Code can read them.

The directory is the session's cwd as cmux reports it (never a path from the console). It must
be inside an allowed root or be that known cwd, must not be a symlink, and
``.soda-attachments/`` is added to the repo's ``.git/info/exclude``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from .remote import AuditLog, RemoteError, real_roots, require_enabled

log = logging.getLogger(__name__)

ATTACH_DIR = ".soda-attachments"
CHUNK_MAX_BYTES = 512 * 1024
IMAGE_MAX_BYTES = 20 * 1024 * 1024
VIDEO_MAX_BYTES = 200 * 1024 * 1024
#: A partial upload with no chunk for this long is deleted.
IDLE_TIMEOUT_SECONDS = 120.0
MAX_OPEN_UPLOADS = 8
MAX_FRAMES = 8
FRAME_MAX_SIDE = 1280
SIPS_TIMEOUT_SECONDS = 60.0
FFPROBE_TIMEOUT_SECONDS = 30.0
FFMPEG_TIMEOUT_SECONDS = 60.0
GIT_TIMEOUT_SECONDS = 10.0

UPLOAD_ID_RE = re.compile(r"^[a-f0-9]{32}\Z")
SHA256_RE = re.compile(r"^[a-f0-9]{64}\Z")

SIPS = "/usr/bin/sips"
FFPROBE_CANDIDATES = ("/opt/homebrew/bin/ffprobe", "/usr/local/bin/ffprobe")
FFMPEG_CANDIDATES = ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg")

#: Allowed MIME types and their family. The claimed type must be one of these and of the same
#: family as the sniffed type; the sniffed type decides the extension.
MIME_FAMILY = {
    "image/png": "image", "image/jpeg": "image", "image/jpg": "image", "image/webp": "image", "image/gif": "image",
    "image/heic": "image", "image/heif": "image", "image/heic-sequence": "image", "image/heif-sequence": "image",
    "video/mp4": "video", "video/quicktime": "video",
}
_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1", b"heif", b"avci"}
_MP4_BRANDS = {b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"M4V ", b"M4VP", b"dash",
               b"mmp4", b"f4v ", b"MSNV", b"XAVC"}
_QT_ATOMS = {b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"}


@dataclass(frozen=True)
class Sniffed:
    family: str  # image | video
    mime: str
    ext: str


def sniff(head: bytes) -> Sniffed | None:
    """The file type from its first bytes, or None when it is not an allowed image or video."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return Sniffed("image", "image/png", "png")
    if head.startswith(b"\xff\xd8\xff"):
        return Sniffed("image", "image/jpeg", "jpg")
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return Sniffed("image", "image/gif", "gif")
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return Sniffed("image", "image/webp", "webp")
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in _HEIF_BRANDS:
            return Sniffed("image", "image/heic", "heic")
        if brand == b"qt  ":
            return Sniffed("video", "video/quicktime", "mov")
        if brand in _MP4_BRANDS:
            return Sniffed("video", "video/mp4", "mp4")
        return None
    if len(head) >= 8 and head[4:8] in _QT_ATOMS:  # old QuickTime without an ftyp box
        return Sniffed("video", "video/quicktime", "mov")
    return None


def max_bytes(family: str) -> int:
    return VIDEO_MAX_BYTES if family == "video" else IMAGE_MAX_BYTES


# ---- paths -------------------------------------------------------------------------------

def attachment_dir(cwd: str, roots: list[str], known_cwd: str | None = None) -> tuple[Path, Path]:
    """``(base, attachments dir)`` for a session cwd. Creates the dir (mode 700) when missing.

    ``cwd`` must be absolute, an existing directory, not a symlink, and either inside an allowed
    root or the session's own cwd as cmux reports it. ``.soda-attachments`` must not be a symlink.
    """
    if not isinstance(cwd, str) or not cwd or "\x00" in cwd or not os.path.isabs(cwd):
        raise RemoteError("bad_path", "the session has no usable cwd")
    if os.path.islink(cwd):
        raise RemoteError("bad_path", "the session cwd is a symlink")
    base = Path(os.path.realpath(cwd))
    if not base.is_dir():
        raise RemoteError("not_found", "the session cwd does not exist")
    in_roots = any(base != r and base.is_relative_to(r) for r in real_roots(roots))
    known = known_cwd is not None and not os.path.islink(known_cwd) and Path(os.path.realpath(known_cwd)) == base
    if not (in_roots or known):
        raise RemoteError("outside_roots", "the session cwd is not an allowed place")
    if base == Path("/"):
        raise RemoteError("outside_roots", "refusing the file system root")
    d = base / ATTACH_DIR
    if os.path.lexists(d):
        if os.path.islink(d) or not d.is_dir():
            raise RemoteError("bad_path", f"{ATTACH_DIR} is not a plain directory")
    else:
        os.mkdir(d, 0o700)
    if Path(os.path.realpath(d)) != d:
        raise RemoteError("bad_path", f"{ATTACH_DIR} resolves elsewhere")
    return base, d


def new_name(ext: str, now: float | None = None) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now))
    return f"{stamp}-{secrets.token_hex(3)}.{ext}"


def _open_new(path: Path) -> int:
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)


# ---- tool argv ---------------------------------------------------------------------------

def sips_argv(sips: str, src: Path, out: Path) -> list[str]:
    return [sips, "-s", "format", "jpeg", str(src), "--out", str(out)]


def ffprobe_argv(ffprobe: str, src: Path) -> list[str]:
    return [ffprobe, "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(src)]


def frame_times(duration: float | None, n: int = MAX_FRAMES) -> list[float]:
    """Evenly spaced times (centre of n equal slices). Unknown or tiny duration: just the start."""
    if not duration or duration <= 0:
        return [0.0]
    count = max(1, min(n, int(duration * 2) or 1))  # at most 2 frames per second of video
    return [round(duration * (i + 0.5) / count, 3) for i in range(count)]


def ffmpeg_frame_argv(ffmpeg: str, src: Path, at: float, out: Path) -> list[str]:
    scale = (f"scale=w='min({FRAME_MAX_SIDE},iw)':h='min({FRAME_MAX_SIDE},ih)'"
             ":force_original_aspect_ratio=decrease")
    return [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{at:.3f}", "-i", str(src),
            "-frames:v", "1", "-vf", scale, "-q:v", "3", "-y", str(out)]


def find_tool(candidates: tuple[str, ...], name: str) -> str | None:
    for c in candidates:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return shutil.which(name)


# ---- git exclude -------------------------------------------------------------------------

async def ensure_git_exclude(base: Path, run: Callable[..., Awaitable[tuple[int, str, str]]]) -> bool:
    """Adds ``.soda-attachments/`` to the repo's info/exclude when ``base`` is in a git work tree."""
    code, out, _err = await run(["git", "-C", str(base), "rev-parse", "--git-path", "info/exclude"],
                                timeout=GIT_TIMEOUT_SECONDS)
    if code != 0 or not out.strip():
        return False
    p = Path(out.strip())
    if not p.is_absolute():
        p = base / p
    line = f"{ATTACH_DIR}/"
    try:
        if os.path.islink(p):
            return False
        p.parent.mkdir(parents=True, exist_ok=True)
        existing = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
        if line in existing.splitlines():
            return True
        fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o644)
        try:
            os.write(fd, (("" if not existing or existing.endswith("\n") else "\n") + line + "\n").encode())
        finally:
            os.close(fd)
        return True
    except OSError as e:
        log.warning("could not update git exclude: %s", type(e).__name__)
        return False


# ---- uploads -----------------------------------------------------------------------------

@dataclass
class Upload:
    upload_id: str
    session_id: str
    base: Path
    dir: Path
    tmp: Path
    fd: int
    size: int
    sha256: str
    claimed_mime: str
    family: str
    last: float
    received: int = 0
    next_index: int = 0
    sniffed: Sniffed | None = None
    hasher: Any = field(default_factory=hashlib.sha256)


Runner = Callable[..., Awaitable[tuple[int, str, str]]]


@dataclass
class Attachments:
    """Runner side of ``attach_*``. Every method raises RemoteError with a short code on refusal."""

    roots: Callable[[], list[str]]
    sessions: Callable[[], list[dict[str, Any]]]
    disable_file: Path
    audit: AuditLog
    state_file: Path
    run: Runner
    now: Callable[[], float] = time.monotonic
    sips: str | None = None
    ffprobe: str | None = None
    ffmpeg: str | None = None
    uploads: dict[str, Upload] = field(default_factory=dict)

    @classmethod
    def with_tools(cls, **kw: Any) -> "Attachments":
        """Resolves sips/ffprobe/ffmpeg once. A missing tool degrades (no HEIC, no frames), never fails."""
        a = cls(**kw)
        a.sips = SIPS if os.access(SIPS, os.X_OK) else None
        a.ffprobe = find_tool(FFPROBE_CANDIDATES, "ffprobe")
        a.ffmpeg = find_tool(FFMPEG_CANDIDATES, "ffmpeg")
        log.info("attachments: sips=%s ffprobe=%s ffmpeg=%s", bool(a.sips), bool(a.ffprobe), bool(a.ffmpeg))
        return a

    # ---- dispatch ----------------------------------------------------------------------

    async def execute(self, msg: dict[str, Any]) -> tuple[bool, dict[str, Any] | None, str | None]:
        t = msg["type"]
        uid = str(msg.get("uploadId", ""))
        self.sweep()
        try:
            require_enabled(self.disable_file)
            if t == "attach_begin":
                data = self.begin(msg)
            elif t == "attach_chunk":
                data = self.chunk(uid, msg.get("index"), msg.get("data"))
            elif t == "attach_end":
                data = await self.end(uid)
            else:
                data = self.abort(uid, "aborted")
        except RemoteError as e:
            if uid in self.uploads and t != "attach_abort":
                self._drop(self.uploads[uid], "failed", detail=e.code)
            elif t != "attach_chunk":
                self.audit.write(t, uid, "refused", detail=e.code)
            return False, None, e.code
        except Exception as e:  # noqa: BLE001
            log.error("%s failed: %s", t, type(e).__name__)  # never the message or traceback: they name paths
            if uid in self.uploads:
                self._drop(self.uploads[uid], "error", detail=type(e).__name__)
            return False, None, "runner_error"
        return True, data, None

    # ---- steps ---------------------------------------------------------------------------

    def begin(self, msg: dict[str, Any]) -> dict[str, Any]:
        uid, sid = msg.get("uploadId"), msg.get("sessionId")
        mime, size, sha = msg.get("mime"), msg.get("size"), msg.get("sha256")
        if not isinstance(uid, str) or not UPLOAD_ID_RE.match(uid):
            raise RemoteError("bad_input", "bad upload id")
        if uid in self.uploads:
            raise RemoteError("exists", "upload id in use")
        if not isinstance(mime, str) or mime.lower() not in MIME_FAMILY:
            raise RemoteError("bad_type", "only png, jpeg, webp, gif, heic, mp4 and mov")
        family = MIME_FAMILY[mime.lower()]
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise RemoteError("bad_input", "bad size")
        if size > max_bytes(family):
            raise RemoteError("too_large", "file too large")
        if not isinstance(sha, str) or not SHA256_RE.match(sha):
            raise RemoteError("bad_input", "bad sha256")
        if len(self.uploads) >= MAX_OPEN_UPLOADS:
            raise RemoteError("busy", "too many uploads at once")
        session = next((s for s in self.sessions() if s.get("id") == sid), None)
        if session is None:
            raise RemoteError("unknown_session", "cmux does not list this session")
        cwd = str(session.get("cwd") or "")
        base, d = attachment_dir(cwd, self.roots(), known_cwd=cwd)
        tmp = d / f".upload-{uid}.part"
        fd = _open_new(tmp)
        up = Upload(upload_id=uid, session_id=str(sid), base=base, dir=d, tmp=tmp, fd=fd, size=size, sha256=sha,
                    claimed_mime=mime.lower(), family=family, last=self.now())
        self.uploads[uid] = up
        self._save()
        self.audit.write("attach_begin", uid, "ok", detail=f"mime={mime.lower()} size={size} sha256={sha[:12]}")
        return {"uploadId": uid, "chunkBytes": CHUNK_MAX_BYTES}

    def chunk(self, uid: str, index: Any, data: Any) -> dict[str, Any]:
        up = self.uploads.get(uid)
        if up is None:
            raise RemoteError("unknown_upload", "no such upload (finished, aborted or timed out)")
        if not isinstance(index, int) or isinstance(index, bool) or index < 0 or not isinstance(data, str):
            raise RemoteError("bad_input", "bad chunk")
        if index < up.next_index:  # a resent chunk: already written
            return {"uploadId": uid, "received": up.received, "duplicate": True}
        if index > up.next_index:
            raise RemoteError("out_of_order", f"expected chunk {up.next_index}")
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise RemoteError("bad_input", "chunk is not base64") from None
        if not raw or len(raw) > CHUNK_MAX_BYTES:
            raise RemoteError("bad_input", "bad chunk size")
        if up.received + len(raw) > up.size:
            raise RemoteError("size_mismatch", "more bytes than announced")
        if index == 0:
            up.sniffed = sniff(raw[:64])
            if up.sniffed is None:
                raise RemoteError("bad_type", "not an allowed image or video")
            if up.sniffed.family != up.family:
                raise RemoteError("bad_type", "the file content does not match its type")
            if up.size > max_bytes(up.sniffed.family):
                raise RemoteError("too_large", "file too large")
        os.write(up.fd, raw)
        up.hasher.update(raw)
        up.received += len(raw)
        up.next_index += 1
        up.last = self.now()
        return {"uploadId": uid, "received": up.received}

    async def end(self, uid: str) -> dict[str, Any]:
        up = self.uploads.get(uid)
        if up is None:
            raise RemoteError("unknown_upload", "no such upload")
        if up.received != up.size:
            raise RemoteError("size_mismatch", "fewer bytes than announced")
        if up.hasher.hexdigest() != up.sha256:
            raise RemoteError("sha_mismatch", "sha256 does not match")
        if up.sniffed is None:
            raise RemoteError("bad_type", "not an allowed image or video")
        os.close(up.fd)
        up.fd = -1
        final = up.dir / new_name(up.sniffed.ext)
        if os.path.lexists(final):
            raise RemoteError("exists", "name clash, try again")
        os.rename(up.tmp, final)
        del self.uploads[uid]
        self._save()
        try:
            result = await self._process(up, final)
        except RemoteError:
            _unlink(final)
            raise
        rel = lambda p: str(p.relative_to(up.base))  # noqa: E731
        data: dict[str, Any] = {"uploadId": uid, "kind": up.sniffed.family, "files": [rel(p) for p in result["files"]]}
        if result.get("original"):
            data["original"] = rel(result["original"])
        if await ensure_git_exclude(up.base, self.run):
            data["gitExcluded"] = True
        shown = data.get("original") or data["files"][0]
        self.audit.write("attach_end", uid, "ok", detail=(
            f"mime={up.sniffed.mime} size={up.size} sha256={up.sha256[:12]} path={shown} frames={len(data['files']) if up.sniffed.family == 'video' else 0}"))
        return data

    def abort(self, uid: str, why: str) -> dict[str, Any]:
        up = self.uploads.get(uid)
        if up is None:
            return {"uploadId": uid}  # already gone: aborting twice is fine
        self._drop(up, why)
        return {"uploadId": uid}

    # ---- processing ----------------------------------------------------------------------

    async def _process(self, up: Upload, final: Path) -> dict[str, Any]:
        assert up.sniffed is not None
        if up.sniffed.mime == "image/heic":
            if not self.sips:
                raise RemoteError("convert_failed", "sips is missing: cannot convert HEIC")
            jpg = final.with_suffix(".jpg")
            code, _o, _err = await self.run(sips_argv(self.sips, final, jpg), timeout=SIPS_TIMEOUT_SECONDS)
            if code != 0 or not jpg.is_file():
                log.warning("sips exited %s", code)  # never stderr: it names paths
                _unlink(jpg)
                raise RemoteError("convert_failed", "HEIC to JPEG failed")
            _unlink(final)
            return {"files": [jpg]}
        if up.sniffed.family == "image":
            return {"files": [final]}
        return {"files": await self.frames(final), "original": final}

    async def frames(self, video: Path) -> list[Path]:
        """Up to 8 evenly spaced JPEG frames next to the video. Missing tools: no frames."""
        if not self.ffmpeg:
            return []
        duration: float | None = None
        if self.ffprobe:
            code, out, _err = await self.run(ffprobe_argv(self.ffprobe, video), timeout=FFPROBE_TIMEOUT_SECONDS)
            try:
                duration = float(out.strip().splitlines()[0]) if code == 0 and out.strip() else None
            except ValueError:
                duration = None
        out_paths: list[Path] = []
        for i, at in enumerate(frame_times(duration), start=1):
            out = video.with_name(f"{video.stem}-f{i}.jpg")
            code, _o, _err = await self.run(ffmpeg_frame_argv(self.ffmpeg, video, at, out), timeout=FFMPEG_TIMEOUT_SECONDS)
            if code == 0 and out.is_file() and not out.is_symlink():
                out_paths.append(out)
            else:
                log.warning("ffmpeg frame %d exited %s", i, code)
                _unlink(out)
        return out_paths

    # ---- cleanup -------------------------------------------------------------------------

    def sweep(self) -> None:
        """Drops uploads with no chunk for IDLE_TIMEOUT_SECONDS."""
        now = self.now()
        for up in [u for u in self.uploads.values() if now - u.last > IDLE_TIMEOUT_SECONDS]:
            self._drop(up, "timeout")

    def cleanup_stale(self) -> int:
        """At start: partial files a previous runner left behind (listed in the state file)."""
        removed = 0
        try:
            listed = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return 0
        for p in listed if isinstance(listed, list) else []:
            if isinstance(p, str) and Path(p).name.startswith(".upload-") and p.endswith(".part") \
                    and Path(p).parent.name == ATTACH_DIR and not os.path.islink(p) and os.path.isfile(p):
                _unlink(Path(p))
                removed += 1
        self.uploads.clear()
        self._save()
        return removed

    def _drop(self, up: Upload, result: str, detail: str = "") -> None:
        if up.fd >= 0:
            try:
                os.close(up.fd)
            except OSError:
                pass
            up.fd = -1
        _unlink(up.tmp)
        self.uploads.pop(up.upload_id, None)
        self._save()
        self.audit.write("attach_end" if result != "aborted" else "attach_abort", up.upload_id, result,
                         detail=f"mime={up.claimed_mime} size={up.size} sha256={up.sha256[:12]}" + (f" {detail}" if detail else ""))

    def _save(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps([str(u.tmp) for u in self.uploads.values()]))
            os.replace(tmp, self.state_file)
        except OSError as e:
            log.warning("upload state not saved: %s", type(e).__name__)


def _unlink(p: Path) -> None:
    try:
        if os.path.lexists(p):
            os.unlink(p)
    except OSError:
        pass
