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

The roots are resolved once per sprint or session (:class:`SandboxRoots`),
never per command: a command that replaces a root with a symbolic link must
not redirect the next command's writes. Each root itself is not writable
(it cannot be removed or replaced), and the shell checks before every
command that each root is still the same directory, failing closed if not.

Reads and process execution stay allowed (``allow default``): tools must
find interpreters, libraries and caches. A command can still read files
outside the workspace, but cannot send them anywhere or change them.

Known breakage: anything that writes to ``~`` outside the skill's
``sandbox_writes`` caches (e.g. ``~/.gradle/native``,
``~/.cargo/.package-cache``), to a fixed temp path instead of ``$TMPDIR``
(e.g. tools that use the Darwin per-user temp dir, like macOS ``mktemp``
without a template), or needs a socket, including git commands that write
to the main repo's ``.git`` (``git add``/``commit`` in a linked worktree).
Skills list data-only caches in ``sandbox_writes`` (see
core/skill_manifest.py). The harness commits outside the sandbox.

Without ``/usr/bin/sandbox-exec`` (not macOS) commands run unsandboxed and a
warning is logged once.
"""
from __future__ import annotations

import logging
import os
import stat
import threading
from collections.abc import Iterable
from dataclasses import dataclass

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


class SandboxRootChanged(RuntimeError):
    """A write root is no longer the directory resolved at the start."""


@dataclass(frozen=True)
class WriteRoot:
    path: str  # real absolute path, resolved once
    dev: int
    ino: int


@dataclass(frozen=True)
class SandboxRoots:
    """The write roots of one sprint or session, resolved exactly once.

    A sandboxed command can remove a root and put a symbolic link in its
    place. Resolving the roots again for the next command would then follow
    that link. So the roots are resolved when the sprint or session starts,
    every profile is built from these stored strings, and :meth:`check`
    (run before every command) fails closed when a root path is no longer
    the same directory (device and inode) or has become a link.
    """

    roots: tuple[WriteRoot, ...]

    @classmethod
    def resolve(cls, workdir: str | os.PathLike[str],
                extra_writes: Iterable[str | os.PathLike[str]] = ()) -> SandboxRoots:
        """Resolve ``workdir`` and ``extra_writes``. Each must be an existing
        directory (``ValueError`` otherwise). Duplicates are dropped."""
        out: list[WriteRoot] = []
        for raw in (workdir, *extra_writes):
            text = os.fspath(raw)
            if not os.path.isabs(text):
                raise ValueError(f"sandbox write root is not absolute: {text!r}")
            real = os.path.realpath(text)
            sbpl_string(real)  # refuse control characters early
            try:
                st = os.lstat(real)
            except OSError as e:
                raise ValueError(f"sandbox write root does not exist: {text!r} ({e.strerror})") from None
            if not stat.S_ISDIR(st.st_mode):
                raise ValueError(f"sandbox write root is not a directory: {text!r}")
            if all(r.path != real for r in out):
                out.append(WriteRoot(real, st.st_dev, st.st_ino))
        return cls(tuple(out))

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(r.path for r in self.roots)

    def check(self) -> None:
        """Raise :class:`SandboxRootChanged` when a root was removed, renamed,
        replaced or turned into a link (here or in any parent)."""
        for r in self.roots:
            try:
                st = os.lstat(r.path)
            except OSError as e:
                raise SandboxRootChanged(f"sandbox write root {r.path} changed: {e.strerror}") from None
            if (not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != (r.dev, r.ino)
                    or os.path.realpath(r.path) != r.path):
                raise SandboxRootChanged(f"sandbox write root {r.path} changed since the start")


def build_profile(roots: SandboxRoots) -> str:
    """The Seatbelt profile text for ``roots`` (resolved once, never again here).

    Shape::

        (version 1)
        (allow default)
        (deny network*)
        (deny file-write*)
        (allow file-write* (subpath ROOT)... /dev literals and /dev/fd)
        (deny file-write* (literal ROOT))...

    Later rules win, so writes below each root are allowed, but the root
    itself cannot be removed, renamed, replaced or changed (mode, times).
    """
    if not isinstance(roots, SandboxRoots):
        raise TypeError("build_profile needs SandboxRoots (resolve once, at the start)")
    quoted = [sbpl_string(p) for p in roots.paths]
    rules = [f"(subpath {q})" for q in quoted]
    rules += [f"(literal {sbpl_string(p)})" for p in DEV_LITERALS]
    rules += [f"(subpath {sbpl_string(p)})" for p in DEV_SUBPATHS]
    allow = "(allow file-write*\n    " + "\n    ".join(rules) + ")"
    keep = [f"(deny file-write* (literal {q}))" for q in quoted]
    return "\n".join([
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-write*)",
        allow,
        *keep,
    ]) + "\n"


def _warn_once() -> None:
    global _warned
    with _warn_lock:
        if _warned:
            return
        _warned = True
    logger.warning("%s not found: shell commands run WITHOUT the OS sandbox "
                   "(only the permission gate applies)", SANDBOX_EXEC)


def wrap_argv(argv: list[str], roots: SandboxRoots) -> list[str]:
    """``argv`` run under the sandbox profile, or ``argv`` unchanged (with a
    one-time warning) when ``sandbox-exec`` is missing.

    ``sandbox-exec`` execs the command in place, so the pid and the process
    group stay the same and the shell tool's group kill still works.
    """
    if not sandbox_available():
        _warn_once()
        return list(argv)
    return [SANDBOX_EXEC, "-p", build_profile(roots), *argv]
