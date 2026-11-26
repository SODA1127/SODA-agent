"""OS sandbox for shell commands: macOS ``sandbox-exec``.

The permission gate (``permission.py``) only reads the command text. An
allowed runner (``pytest``, ``make``, ``npm test``) then runs code the agent
wrote, and the gate cannot see what that code does. This layer closes that
gap for writes and network: the command runs under a Seatbelt profile that

- denies all network (``network*``), localhost and unix sockets included;
- denies file writes except under the workspace, the caller's
  ``extra_writes`` (the harness passes the sprint's own ``mkdtemp`` dir, which
  the shell also sets as TMPDIR/TMP/TEMP) and ``/dev/null``, ``/dev/tty``,
  ``/dev/fd/*``. Shared temp dirs (``/private/tmp``, the user's
  ``/private/var/folders`` ``$TMPDIR``) are not writable: other processes
  read from there.

Reads and process execution stay allowed (``allow default``): tools must
find interpreters, libraries and caches. A command can still read files
outside the workspace, but cannot send them anywhere or change them.

Known breakage: anything that writes to ``~`` (``~/.gradle``, ``~/.npm``,
``~/.cargo``), to a fixed temp path instead of ``$TMPDIR`` (e.g. tools that
use the Darwin per-user temp dir, like macOS ``mktemp`` without a template),
or needs a socket, including git commands that write to the
main repo's ``.git`` (``git add``/``commit`` in a linked worktree). Pass
``extra_writes`` for such caches. The harness commits outside the sandbox.

Without ``/usr/bin/sandbox-exec`` (not macOS) commands run unsandboxed and a
warning is logged once.
"""
from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterable
from pathlib import Path

logger = logging.getLogger(__name__)

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
DEV_LITERALS = ("/dev/null", "/dev/tty")
DEV_SUBPATHS = ("/dev/fd",)

_warned = False
_warn_lock = threading.Lock()


def sandbox_available() -> bool:
    return os.path.isfile(SANDBOX_EXEC) and os.access(SANDBOX_EXEC, os.X_OK)


def sbpl_string(text: str) -> str:
    """Quote ``text`` as an SBPL (Scheme) string literal.

    Backslash and double quote are escaped. Control characters are refused:
    a path with a newline or NUL is not worth the parsing risk.
    """
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValueError(f"sandbox path has a control character: {text!r}")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def sbpl_path(path: str | os.PathLike[str]) -> str:
    """Real path as an SBPL string. Seatbelt matches resolved paths, so
    ``/tmp`` must be written as ``/private/tmp``."""
    real = os.path.realpath(os.fspath(path))
    if not os.path.isabs(real):
        raise ValueError(f"sandbox path is not absolute: {path!r}")
    return sbpl_string(real)


def _write_roots(workdir: Path, extra_writes: Iterable[str | os.PathLike[str]]) -> list[str]:
    roots = [os.fspath(workdir), *(os.fspath(p) for p in extra_writes)]
    out: list[str] = []
    for r in roots:
        q = sbpl_path(r)
        if q not in out:
            out.append(q)
    return out


def build_profile(workdir: str | os.PathLike[str],
                  extra_writes: Iterable[str | os.PathLike[str]] = ()) -> str:
    """The Seatbelt profile text for a command that works in ``workdir``."""
    if not os.path.isabs(os.fspath(workdir)):
        raise ValueError(f"sandbox workdir must be absolute: {workdir!r}")
    rules = [f"(subpath {q})" for q in _write_roots(Path(workdir), extra_writes)]
    rules += [f"(literal {sbpl_string(p)})" for p in DEV_LITERALS]
    rules += [f"(subpath {sbpl_string(p)})" for p in DEV_SUBPATHS]
    allow = "(allow file-write*\n    " + "\n    ".join(rules) + ")"
    return "\n".join([
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-write*)",
        allow,
    ]) + "\n"


def _warn_once() -> None:
    global _warned
    with _warn_lock:
        if _warned:
            return
        _warned = True
    logger.warning("%s not found: shell commands run WITHOUT the OS sandbox "
                   "(only the permission gate applies)", SANDBOX_EXEC)


def wrap_argv(argv: list[str], workdir: str | os.PathLike[str],
              extra_writes: Iterable[str | os.PathLike[str]] = ()) -> list[str]:
    """``argv`` run under the sandbox profile, or ``argv`` unchanged (with a
    one-time warning) when ``sandbox-exec`` is missing.

    ``sandbox-exec`` execs the command in place, so the pid and the process
    group stay the same and the shell tool's group kill still works.
    """
    if not sandbox_available():
        _warn_once()
        return list(argv)
    return [SANDBOX_EXEC, "-p", build_profile(workdir, extra_writes), *argv]
