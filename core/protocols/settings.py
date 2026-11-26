"""Environment settings shared by soda-mcp and soda-acp, and stdio setup."""
from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import BinaryIO

from core.tools.permission import DEFAULT_AUDIT_PATH, PROFILES

DEFAULT_PROFILE = "workspace-write"
FALSE_WORDS = ("0", "false", "off", "no")


def settings_from_env(env: Mapping[str, str]) -> tuple[str, bool]:
    """``(profile, sandbox)`` from ``SODA_PROFILE`` (default workspace-write)
    and ``SODA_SANDBOX`` (default on). Turning the sandbox off needs ``full``.
    Raises ``ValueError`` on a bad value."""
    profile = env.get("SODA_PROFILE") or DEFAULT_PROFILE
    if profile not in PROFILES:
        raise ValueError(f"SODA_PROFILE={profile!r} is not one of {', '.join(PROFILES)}")
    sandbox = (env.get("SODA_SANDBOX") or "1").strip().lower() not in FALSE_WORDS
    if not sandbox and profile != "full":
        raise ValueError("SODA_SANDBOX=0 is allowed only with SODA_PROFILE=full")
    return profile, sandbox


def audit_path_from_env(env: Mapping[str, str]) -> Path:
    """``SODA_AUDIT_LOG`` or the gate's default ``logs/permissions.jsonl``."""
    value = env.get("SODA_AUDIT_LOG")
    return Path(value) if value else DEFAULT_AUDIT_PATH


def setup_stdio_server(env: Mapping[str, str] | None = None) -> tuple[BinaryIO, BinaryIO]:
    """Logs to stderr; ``sys.stdout`` is pointed at stderr so a stray print
    cannot corrupt the protocol stream. Returns the raw ``(stdin, stdout)``
    byte streams the protocol owns."""
    env = os.environ if env is None else env
    level = getattr(logging, str(env.get("SODA_LOG_LEVEL", "WARNING")).upper(), logging.WARNING)
    logging.basicConfig(stream=sys.stderr, level=level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
    rfile, wfile = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr
    return rfile, wfile
