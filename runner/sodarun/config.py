"""Runner config: ``~/.config/soda-console/runner.json`` with ``{url, token}``, mode 600."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "soda-console" / "runner.json"
MIN_TOKEN_CHARS = 32


class ConfigError(Exception):
    """The config file is missing, unsafe or invalid. The message never contains the token."""


@dataclass(frozen=True)
class RunnerConfig:
    url: str
    token: str

    def __repr__(self) -> str:  # keep the token out of logs and tracebacks
        return f"RunnerConfig(url={self.url!r}, token=<{len(self.token)} chars>)"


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
    return RunnerConfig(url=url, token=token)
