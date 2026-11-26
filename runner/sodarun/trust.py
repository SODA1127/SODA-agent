"""Claude Code's workspace trust dialog, read from a cmux screen dump. Pure functions.

What the dialog looks like (Claude Code 2.1.332, seen in the cmux smoke test)::

     Accessing workspace:

     /Users/me/Documents/git/soda-smoke-0c6213

     Quick safety check: Is this a project you created or one you trust? ...

     Claude Code'll be able to read, edit, and execute files here.

     Security guide

     ❯ No, exit
       Yes, I trust this folder

     Enter to confirm · Esc to cancel

The default highlight is "No, exit". The runner presses keys only after it has checked,
on the screen, that this exact dialog is showing for this session's own folder.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Literal

from .remote import RemoteError, SURFACE_RE

HEADER = "Accessing workspace:"
QUESTION = "Quick safety check"
YES = "Yes, I trust this folder"
NO = "No, exit"
FOOTER = "Enter to confirm"
POINTER = "❯"
#: Keys the runner may send to a surface. Nothing else, ever.
ALLOWED_KEYS = frozenset({"enter", "down"})
_WS_REF = re.compile(r"^(?:workspace:[0-9]{1,20}|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})\Z")

Highlight = Literal["yes", "no"] | None


@dataclass(frozen=True)
class TrustScreen:
    #: The dialog is on screen (header, question, both options and the footer).
    showing: bool
    #: The folder the dialog names, as printed (wrapped lines joined).
    path: str = ""
    #: Which option the ❯ pointer is on.
    highlighted: Highlight = None
    #: The "Yes" option sits directly below "No" (one Down moves to it).
    yes_below_no: bool = False


def _option(line: str) -> tuple[bool, str]:
    s = line.strip()
    pointed = s.startswith(POINTER)
    if pointed:
        s = s[len(POINTER):].strip()
    return pointed, s


def parse_trust_screen(text: str) -> TrustScreen:
    """Finds the trust dialog in a screen dump. Uses the last dialog on screen."""
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.strip() == HEADER]
    if not starts:
        return TrustScreen(False)
    body = lines[starts[-1] + 1:]
    q = next((i for i, ln in enumerate(body) if ln.strip().startswith(QUESTION)), None)
    if q is None:
        return TrustScreen(False)
    path = "".join(ln.strip() for ln in body[:q] if ln.strip())
    rest = body[q:]
    opts = [(i, *_option(ln)) for i, ln in enumerate(rest) if _option(ln)[1] in (YES, NO)]
    footer = any(ln.strip().startswith(FOOTER) for ln in rest)
    texts = [t for _i, _p, t in opts]
    if texts.count(YES) != 1 or texts.count(NO) != 1 or not footer:
        return TrustScreen(False, path)
    pointed = [t for _i, p, t in opts if p]
    highlighted: Highlight = None
    if len(pointed) == 1:
        highlighted = "yes" if pointed[0] == YES else "no"
    idx = {t: i for i, _p, t in opts}
    below = idx[YES] == idx[NO] + 1
    return TrustScreen(True, path, highlighted, below)


def path_matches(shown: str, cwd: str, home: str | None = None) -> bool:
    """The dialog's folder is exactly the session's cwd (full path or with ``~`` for home)."""
    if not shown or not cwd:
        return False
    home = home if home is not None else os.path.expanduser("~")
    candidates = {cwd}
    if home and (cwd == home or cwd.startswith(home + "/")):
        candidates.add("~" + cwd[len(home):])
    return shown in candidates


def check_surface_ref(value: str) -> str:
    if not isinstance(value, str) or not SURFACE_RE.match(value):
        raise RemoteError("no_surface", "no cmux surface for this session")
    return value


def check_workspace_ref(value: str) -> str:
    if not isinstance(value, str) or not _WS_REF.match(value):
        raise RemoteError("no_workspace", "no cmux workspace for this session")
    return value


def read_screen_argv(cmux: str, workspace: str, surface: str, lines: int = 60) -> list[str]:
    return [cmux, "read-screen", "--workspace", check_workspace_ref(workspace),
            "--surface", check_surface_ref(surface), "--lines", str(int(lines))]


def send_key_argv(cmux: str, workspace: str, surface: str, key: str) -> list[str]:
    """One key to one surface, named explicitly (never the focused one)."""
    if key not in ALLOWED_KEYS:
        raise ValueError(f"key {key!r} is not allowed")
    return [cmux, "send-key", "--workspace", check_workspace_ref(workspace),
            "--surface", check_surface_ref(surface), "--", key]


def list_surfaces_argv(cmux: str, workspace: str) -> list[str]:
    return [cmux, "list-pane-surfaces", "--workspace", check_workspace_ref(workspace), "--json"]


def close_workspace_argv(cmux: str, workspace: str) -> list[str]:
    """Close one workspace by its id or ref. ``--force``: Claude is running in it."""
    return [cmux, "close-workspace", "--workspace", check_workspace_ref(workspace), "--force"]


def parse_single_terminal_surface(text: str) -> str:
    """``list-pane-surfaces --json`` of a fresh workspace → its only terminal surface id."""
    import json

    data = json.loads(text)
    surfaces = data.get("surfaces", []) if isinstance(data, dict) else []
    terms = [s for s in surfaces if isinstance(s, dict) and s.get("type") == "terminal" and isinstance(s.get("id"), str)]
    if len(terms) != 1:
        raise RemoteError("no_surface", "expected exactly one terminal in the new workspace")
    return check_surface_ref(terms[0]["id"])
