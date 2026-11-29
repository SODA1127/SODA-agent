"""Runner config: ``~/.config/soda-console/runner.json``, mode 600.

Keys: ``url``, ``token`` (required) and ``roots`` (optional, default
``["~/Documents/git"]``): the only directories remote control may touch.
Optional for tests and a second local runner: ``socket`` (hook socket path),
``stateDir`` (launch files, remote settings), ``auditLog``.
A file with only ``{url, token}`` (written by an older install.sh) still works.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .remote import DEFAULT_MODEL, MODEL_RE

CONFIG_DIR = Path.home() / ".config" / "soda-console"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "runner.json"
DEFAULT_ROOTS = ("~/Documents/git",)
DEFAULT_SOCKET = CONFIG_DIR / "runner.sock"
DEFAULT_STATE_DIR = CONFIG_DIR / "remote"
DEFAULT_AUDIT_LOG = Path.home() / "Library" / "Logs" / "soda-runner-audit.jsonl"
DISABLE_FILE = CONFIG_DIR / "remote.disabled"
MIN_TOKEN_CHARS = 32
MAX_ROOTS = 16


class ConfigError(Exception):
    """The config file is missing, unsafe or invalid. The message never contains the token."""


@dataclass(frozen=True)
class RunnerConfig:
    url: str
    token: str
    roots: tuple[str, ...] = DEFAULT_ROOTS
    socket: Path = DEFAULT_SOCKET
    state_dir: Path = DEFAULT_STATE_DIR
    audit_log: Path = DEFAULT_AUDIT_LOG
    disable_file: Path = DISABLE_FILE
    # cmux "Password mode" socket password. cmux only lets processes started inside
    # cmux terminals write to its socket unless this is set (launchd is outside cmux).
    cmux_password: str | None = None
    #: ``--model`` of console-created sessions (None: Claude Code's own default).
    model: str | None = DEFAULT_MODEL

    def __repr__(self) -> str:  # keep the token out of logs and tracebacks
        return f"RunnerConfig(url={self.url!r}, token=<{len(self.token)} chars>, roots={self.roots!r})"


def _path(raw: dict, key: str, default: Path, path: Path) -> Path:
    v = raw.get(key)
    if v is None:
        return default
    if not isinstance(v, str) or not v.strip():
        raise ConfigError(f"{path}: {key} must be a non-empty string")
    return Path(os.path.expanduser(v))


def _roots(raw: dict, path: Path) -> tuple[str, ...]:
    v = raw.get("roots")
    if v is None:
        return DEFAULT_ROOTS
    if not isinstance(v, list) or not v or len(v) > MAX_ROOTS or not all(isinstance(r, str) and r.strip() for r in v):
        raise ConfigError(f"{path}: roots must be a list of 1..{MAX_ROOTS} directory paths")
    for r in v:
        if not os.path.isabs(os.path.expanduser(r)):
            raise ConfigError(f"{path}: root {r!r} must be absolute or start with ~/")
    return tuple(v)


MIN_CMUX_PASSWORD_CHARS = 16
MAX_CMUX_PASSWORD_CHARS = 256


def _cmux_password(raw: dict, path: Path) -> str | None:
    v = raw.get("cmuxPassword")
    if v is None:
        return None
    if (
        not isinstance(v, str)
        or not MIN_CMUX_PASSWORD_CHARS <= len(v) <= MAX_CMUX_PASSWORD_CHARS
        or any(c in v for c in "\r\n\0")
    ):
        raise ConfigError(
            f"{path}: cmuxPassword must be a single-line string of "
            f"{MIN_CMUX_PASSWORD_CHARS}..{MAX_CMUX_PASSWORD_CHARS} characters"
        )
    return v


def _model(raw: dict, path: Path) -> str | None:
    if "model" not in raw:
        return DEFAULT_MODEL
    v = raw["model"]
    if v is None:
        return None
    if not isinstance(v, str) or not MODEL_RE.match(v):
        raise ConfigError(f"{path}: model must be a Claude Code model alias or id (e.g. opus)")
    return v


def apply_cmux_password(config: RunnerConfig) -> None:
    """Every cmux call inherits ``os.environ``; cmux reads ``CMUX_SOCKET_PASSWORD``."""
    if config.cmux_password:
        os.environ["CMUX_SOCKET_PASSWORD"] = config.cmux_password


def check_permissions(path: Path) -> None:
    """Refuse a config file that the group or others can read (or write)."""
    st = path.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError(f"{path} is not a regular file")
    if st.st_mode & 0o077:
        raise ConfigError(
            f"{path} has mode {stat.S_IMODE(st.st_mode):03o}; it holds a secret token. Run: chmod 600 {path}"
        )
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise ConfigError(f"{path} is not owned by the current user")


def _check_url(url: str) -> None:
    parts = urlsplit(url)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts.scheme == "wss" or (parts.scheme == "ws" and local):
        if not parts.hostname:
            raise ConfigError("url has no host")
        if parts.username or parts.password:
            raise ConfigError("url must not contain user info; put the secret in token")
        return
    raise ConfigError("url must be wss://… (ws:// only for localhost)")


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> RunnerConfig:
    if not path.exists():
        raise ConfigError(f"{path} not found. Run runner/install.sh or create it with {{url, token}} and mode 600")
    check_permissions(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"{path}: cannot read JSON ({type(e).__name__})") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a JSON object")
    url, token = raw.get("url"), raw.get("token")
    if not isinstance(url, str) or not url:
        raise ConfigError(f"{path}: url is required")
    if not isinstance(token, str) or len(token) < MIN_TOKEN_CHARS:
        raise ConfigError(f"{path}: token must be a string of at least {MIN_TOKEN_CHARS} characters")
    _check_url(url)
    return RunnerConfig(
        url=url,
        token=token,
        roots=_roots(raw, path),
        socket=_path(raw, "socket", DEFAULT_SOCKET, path),
        state_dir=_path(raw, "stateDir", DEFAULT_STATE_DIR, path),
        audit_log=_path(raw, "auditLog", DEFAULT_AUDIT_LOG, path),
        disable_file=_path(raw, "disableFile", DISABLE_FILE, path),
        cmux_password=_cmux_password(raw, path),
        model=_model(raw, path),
    )
