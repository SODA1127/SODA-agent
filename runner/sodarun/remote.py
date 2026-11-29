"""Remote control rules, kept pure where possible so they can be tested without cmux.

Everything here runs on the Mac and does not trust the Worker:

* paths must resolve (``realpath``) strictly inside one of the configured roots,
  so ``..`` and symbolic links cannot escape;
* project names match :data:`PROJECT_NAME_RE`;
* user text never becomes part of a shell string: cmux gets an argv list, and the
  only shell text (``--command``) is the quoted path of a launcher script that the
  runner writes and that reads the prompt from a file;
* ``remote.disabled`` turns every write command off (viewing stays on);
* each command lands in an append-only JSONL audit log, redacted.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .redact import redact_secrets

log = logging.getLogger(__name__)

PROJECT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")
SESSION_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
SURFACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:-]{0,63}\Z")
MAX_MESSAGE_BYTES = 16 * 1024
MAX_PROMPT_BYTES = 16 * 1024
MAX_NAME_CHARS = 64
MAX_DESCRIPTION_CHARS = 2000
MESSAGE_FROM = "SODA 콘솔"
#: Seconds the phone has to answer a permission ask; the hook gives up a little later.
ASK_TIMEOUT_SECONDS = 120
#: Claude Code hook timeout: above the ask timeout, so the runner (not Claude Code) decides.
HOOK_TIMEOUT_SECONDS = 135

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class RemoteError(Exception):
    """A refused or failed remote command. ``code`` goes to the console as is."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


# ---- switch ------------------------------------------------------------------

def remote_disabled(disable_file: Path) -> bool:
    """``~/.config/soda-console/remote.disabled`` exists (any kind of entry, even a broken link)."""
    return os.path.lexists(disable_file)


def require_enabled(disable_file: Path) -> None:
    if remote_disabled(disable_file):
        raise RemoteError("remote_disabled", f"remote control is off ({disable_file} exists)")


# ---- paths -------------------------------------------------------------------

def real_roots(roots: Iterable[str]) -> list[Path]:
    """Expanded, symlink-free roots. Roots that do not exist are kept (they match nothing)."""
    out: list[Path] = []
    for r in roots:
        p = Path(os.path.realpath(os.path.expanduser(r)))
        if p not in out:
            out.append(p)
    return out


def resolve_in_roots(path: Any, roots: Iterable[str]) -> Path:
    """The realpath of ``path`` if it lies strictly inside a root (never the root itself)."""
    if not isinstance(path, str) or not path or len(path) > 4096 or "\x00" in path:
        raise RemoteError("bad_path", "path must be a non-empty string")
    expanded = os.path.expanduser(path)
    if not os.path.isabs(expanded):
        raise RemoteError("bad_path", "path must be absolute")
    real = Path(os.path.realpath(expanded))
    for root in real_roots(roots):
        if real != root and real.is_relative_to(root):
            return real
    raise RemoteError("outside_roots", "path is not inside an allowed root")


def project_dir(path: Any, roots: Iterable[str]) -> Path:
    """``resolve_in_roots`` plus: it must be an existing directory."""
    real = resolve_in_roots(path, roots)
    if not real.is_dir():
        raise RemoteError("not_found", "project directory does not exist")
    return real


def new_project_path(name: Any, roots: list[str]) -> Path:
    """``<first root>/<name>`` for a new project. The name is checked; the path must not exist."""
    if not isinstance(name, str) or not PROJECT_NAME_RE.match(name):
        raise RemoteError("bad_name", "name must match ^[a-z0-9][a-z0-9._-]{0,63}$")
    if not roots:
        raise RemoteError("no_roots", "no roots configured")
    root = real_roots(roots[:1])[0]
    if not root.is_dir():
        raise RemoteError("not_found", "the first root does not exist")
    target = root / name
    if os.path.lexists(target):
        raise RemoteError("exists", "a file or directory with that name already exists")
    return target


# ---- user input --------------------------------------------------------------

def check_text(text: Any, max_bytes: int, field: str = "text") -> str:
    if not isinstance(text, str) or not text.strip():
        raise RemoteError("bad_input", f"{field} is required")
    if "\x00" in text:
        raise RemoteError("bad_input", f"{field} contains a NUL byte")
    if len(text.encode("utf-8")) > max_bytes:
        raise RemoteError("too_large", f"{field} is larger than {max_bytes} bytes")
    return text


def check_session_name(name: Any) -> str | None:
    """Optional display name: one line, no control characters, not starting with ``-``."""
    if name is None or (isinstance(name, str) and not name.strip()):
        return None
    if not isinstance(name, str):
        raise RemoteError("bad_input", "name must be a string")
    name = " ".join(name.split())
    if len(name) > MAX_NAME_CHARS or _CONTROL.search(name) or name.startswith("-"):
        raise RemoteError("bad_input", f"name must be one line of at most {MAX_NAME_CHARS} characters")
    return name


def check_description(text: Any) -> str:
    if text is None:
        return ""
    if not isinstance(text, str) or "\x00" in text or len(text) > MAX_DESCRIPTION_CHARS:
        raise RemoteError("bad_input", f"description must be text of at most {MAX_DESCRIPTION_CHARS} characters")
    return text.strip()


def check_surface(surface: Any) -> str:
    if not isinstance(surface, str) or not SURFACE_RE.match(surface):
        raise RemoteError("no_surface", "the session has no cmux surface")
    return surface


# ---- commands ----------------------------------------------------------------

def message_argv(cmux: str, surface: str) -> list[str]:
    """``cmux agent message <surface> --from … -- -``; the text goes on stdin."""
    return [cmux, "agent", "message", check_surface(surface), "--from", MESSAGE_FROM, "--json", "--", "-"]


def new_workspace_argv(cmux: str, *, title: str, cwd: Path, script: Path) -> list[str]:
    """``cmux new-workspace``. ``--command`` is typed into the new shell, so it holds only the
    quoted path of the launcher; ``title`` is a separate argv element (never shell text)."""
    return [
        cmux, "new-workspace",
        "--name", title,
        "--cwd", str(cwd),
        "--command", shlex.quote(str(script)),
        "--focus", "false",
    ]


#: A Claude Code ``--model`` value: an alias (``opus``) or a model id (``claude-opus-5-5``, ``sonnet[1m]``).
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\[\]-]{0,63}\Z")
DEFAULT_MODEL = "opus"


def launcher_script(*, launch_dir: Path, session_id: str, settings: Path, model: str | None = DEFAULT_MODEL) -> str:
    """Bash launcher. Reads the prompt (and name) from files, deletes them, then execs claude.

    The only values written into the script are the runner's own: the session UUID and two
    paths. ``claude`` is looked up on PATH so the cmux shim wraps it (hooks, session tracking).
    """
    if not SESSION_UUID_RE.match(session_id):
        raise ValueError("session id must be a lowercase UUID")
    if model is not None and not MODEL_RE.match(model):
        raise ValueError("model must be a Claude Code model alias or id")
    q = shlex.quote
    model_args = f" --model {q(model)}" if model else ""
    return "\n".join([
        "#!/bin/bash",
        "# Generated by soda-runner for one remote session. Holds no user text.",
        "set -u",
        f"d={q(str(launch_dir))}",
        'prompt="$(cat -- "$d/prompt.txt")"',
        'name=""',
        '[[ -f "$d/name.txt" ]] && name="$(cat -- "$d/name.txt")"',
        'rm -rf -- "$d"',
        f"args=(--session-id {q(session_id)} --settings {q(str(settings))}{model_args})",
        '[[ -n "$name" ]] && args+=(-n "$name")',
        'exec claude "${args[@]}" -- "$prompt"',
        "",
    ])


def remote_settings(hook_command: str, hook_args: list[str]) -> dict[str, Any]:
    """``--settings`` file of remote sessions: one PermissionRequest hook, exec form (no shell).

    ``onFailure: block`` makes Claude Code deny when the hook crashes or times out
    (it is also fail-closed itself). Claude Code merges this with the user's settings
    and cmux merges its own hooks in; ``~/.claude/settings.json`` is never touched.
    """
    return {
        "hooks": {
            "PermissionRequest": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": hook_command,
                            "args": hook_args,
                            "timeout": HOOK_TIMEOUT_SECONDS,
                            "onFailure": "block",
                        }
                    ]
                }
            ]
        }
    }


# ---- files -------------------------------------------------------------------

def private_dir(path: Path) -> Path:
    """Create (if needed) a 700 directory owned by us. Refuses a symlink."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise RemoteError("unsafe_path", f"{path} is not a plain directory")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise RemoteError("unsafe_path", f"{path} is not owned by the current user")
    os.chmod(path, 0o700)
    return path


def write_new_file(path: Path, text: str, mode: int = 0o600) -> None:
    """Create ``path`` (it must not exist, no symlinks followed) with ``mode``."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)


def replace_file(path: Path, text: str, mode: int = 0o600) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    if os.path.lexists(tmp):
        os.unlink(tmp)
    write_new_file(tmp, text, mode)
    os.replace(tmp, path)


@dataclass(frozen=True)
class Launch:
    session_id: str
    dir: Path
    script: Path


#: A launcher that never ran (the workspace failed to start its shell) is removed after this long.
STALE_LAUNCH_SECONDS = 3600


def sweep_launches(base: Path, now: float | None = None) -> int:
    """Deletes launch folders older than STALE_LAUNCH_SECONDS (their prompt was never read)."""
    now = time.time() if now is None else now
    removed = 0
    for d in base.iterdir() if base.is_dir() else []:
        try:
            st = os.lstat(d)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode) and SESSION_UUID_RE.match(d.name) and now - st.st_mtime > STALE_LAUNCH_SECONDS:
            for f in d.iterdir():
                f.unlink(missing_ok=True)
            d.rmdir()
            removed += 1
    return removed


def prepare_launch(state_dir: Path, session_id: str, prompt: str, name: str | None, settings: Path,
                   model: str | None = DEFAULT_MODEL) -> Launch:
    """``<state>/launch/<uuid>/`` with prompt.txt (600), name.txt (600) and run.sh (700)."""
    base = private_dir(private_dir(state_dir) / "launch")
    sweep_launches(base)
    d = base / session_id
    d.mkdir(mode=0o700)
    write_new_file(d / "prompt.txt", prompt)
    if name:
        write_new_file(d / "name.txt", name)
    script = d / "run.sh"
    write_new_file(script, launcher_script(launch_dir=d, session_id=session_id, settings=settings, model=model), 0o700)
    return Launch(session_id, d, script)


def ensure_settings(state_dir: Path, hook_command: str, hook_args: list[str]) -> Path:
    path = private_dir(state_dir) / "claude-settings.json"
    replace_file(path, json.dumps(remote_settings(hook_command, hook_args), indent=2) + "\n")
    return path


# ---- audit -------------------------------------------------------------------

MAX_AUDIT_FIELD = 300


def audit_record(command: str, target: str, result: str, *, detail: str = "", now: float | None = None) -> dict[str, str]:
    """One redacted audit line. Long fields are cut."""
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))
    rec = {
        "ts": ts,
        "command": command[:64],
        "target": redact_secrets(target)[:MAX_AUDIT_FIELD],
        "result": result[:64],
    }
    if detail:
        rec["detail"] = redact_secrets(" ".join(detail.split()))[:MAX_AUDIT_FIELD]
    return rec


class AuditLog:
    """Append-only JSONL, mode 600. Never raises: a failed write is logged and skipped."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def write(self, command: str, target: str, result: str, *, detail: str = "", now: float | None = None) -> None:
        line = json.dumps(audit_record(command, target, result, detail=detail, now=now), ensure_ascii=False)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, (line + "\n").encode("utf-8"))
            finally:
                os.close(fd)
        except OSError as e:
            log.warning("audit log write failed: %s", type(e).__name__)
