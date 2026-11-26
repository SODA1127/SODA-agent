"""cmux sidebar mirror: one item per workspace, in sidebar order, for the console's cmux tab.

Sources (all read-only, ``CMUX_QUIET=1``):

* ``cmux workspace list --window <id> --json`` (via :func:`sessions.list_workspaces`):
  title, ref, index, selected, pinned, current_directory.
* ``cmux sidebar-state --workspace <id>``: ``key=value`` lines. Status entries are indented::

      status_count=2
        program_status=claude-code · Inspecting runner modules… icon=bolt.fill priority=2
        claude_code=Running icon=bolt.fill color=#4C8DFF work=running

  A value may contain spaces; it runs until the first `` icon=``, `` color=``, `` priority=``
  or `` work=``. There is no ``--json`` for this command (cmux 0.65.2).
* ``cmux --json list-notifications`` (JSON list). The text form
  ``N:<id>|<workspace>|<surface>|read|<app>|<title>|<body>|<iso time>|pct:<workspace title>``
  is parsed as a fallback; the body may contain ``|`` so it is split from both ends.

Every text field is redacted before it leaves the Mac. Workspace descriptions and the
latest conversation/submitted messages are never read into the snapshot.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any, Iterable, TypedDict

from .redact import redact_secrets

MAX_STATUSES = 4
MAX_STATUS_CHARS = 160
MAX_BODY_CHARS = 300
MAX_TITLE_CHARS = 200
MAX_WORKSPACES = 200
SIDEBAR_CONCURRENCY = 6
SIDEBAR_TIMEOUT_SECONDS = 3.0
_ATTR_SPLIT = re.compile(r" (?=(?:icon|color|priority|work)=)")
_KEY = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z")
_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}\Z")
_ICON = re.compile(r"^[a-z0-9.]{1,48}\Z")
_ISO = re.compile(r"\|(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z)\|pct:(.*)\Z")


class Status(TypedDict, total=False):
    key: str
    text: str
    icon: str
    color: str
    work: str
    priority: int


class Sidebar(TypedDict, total=False):
    cwd: str
    gitBranch: str
    statuses: list[Status]


class Notification(TypedDict):
    id: str
    workspace: str
    read: bool
    title: str
    body: str
    at: str


def clean(text: str, limit: int) -> str:
    """Redacted, whitespace-folded, capped."""
    return " ".join(redact_secrets(text).split())[:limit]


def parse_status_line(line: str) -> Status | None:
    """``key=value icon=… color=… priority=… work=…`` (value may contain spaces)."""
    s = line.strip()
    key, sep, rest = s.partition("=")
    if not sep or not _KEY.match(key):
        return None
    parts = _ATTR_SPLIT.split(rest)
    st: Status = {"key": key, "text": clean(parts[0], MAX_STATUS_CHARS)}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        v = v.strip()
        if k == "icon" and _ICON.match(v):
            st["icon"] = v
        elif k == "color" and _COLOR.match(v):
            st["color"] = v
        elif k == "work" and _KEY.match(v):
            st["work"] = v
        elif k == "priority" and v.lstrip("-").isdigit():
            st["priority"] = int(v)
    return st


def parse_sidebar_state(text: str) -> Sidebar:
    out: Sidebar = {"statuses": []}
    in_status = False
    for raw in text.splitlines():
        if not raw.strip():
            continue
        indented = raw[:1] in (" ", "\t")
        if indented and in_status:
            st = parse_status_line(raw)
            if st:
                out["statuses"].append(st)
            continue
        in_status = False
        key, _, value = raw.strip().partition("=")
        if key == "status_count":
            in_status = True
        elif key == "cwd" and value:
            out["cwd"] = redact_secrets(value)[:1024]
        elif key == "git_branch" and value and value != "none":
            out["gitBranch"] = clean(value, 200)
    # Highest priority first (cmux shows program status above the agent state).
    out["statuses"].sort(key=lambda s: -s.get("priority", 0))
    out["statuses"] = out["statuses"][:MAX_STATUSES]
    return out


def parse_notifications_json(text: str) -> list[Notification]:
    data = json.loads(text)
    rows = data.get("notifications", []) if isinstance(data, dict) else data
    out: list[Notification] = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or not isinstance(r.get("workspace_id"), str):
            continue
        out.append({
            "id": str(r.get("id") or "")[:64],
            "workspace": r["workspace_id"][:64],
            "read": r.get("is_read") is True,
            "title": clean(str(r.get("title") or ""), MAX_TITLE_CHARS),
            "body": clean(str(r.get("body") or ""), MAX_BODY_CHARS),
            "at": str(r.get("created_at") or "")[:40],
        })
    return out


def parse_notification_line(line: str) -> Notification | None:
    """``N:<id>|<ws>|<surface>|read|<app>|<title>|<body>|<iso>|pct:<ws title>``.

    Five fields from the left, the time and ``pct:`` title from the right (the body and the
    workspace title may contain ``|``); the title is the first field of what is left.
    """
    line = line.rstrip("\n")
    tail = _ISO.search(line)
    if not tail:
        return None
    head = line[: tail.start()].split("|", 5)
    if len(head) < 6:
        return None
    nid, ws, _surface, state, _app, middle = head
    title, _sep, body = middle.partition("|")
    nid = nid.split(":", 1)[1] if ":" in nid else nid
    return {
        "id": nid[:64],
        "workspace": ws[:64],
        "read": state == "read",
        "title": clean(title, MAX_TITLE_CHARS),
        "body": clean(body, MAX_BODY_CHARS),
        "at": tail.group(1),
    }


def parse_notifications(text: str) -> list[Notification]:
    s = text.lstrip()
    if s.startswith(("[", "{")):
        try:
            return parse_notifications_json(s)
        except ValueError:
            pass
    return [n for n in (parse_notification_line(ln) for ln in text.splitlines()) if n]


def short_cwd(path: str, home: str | None = None) -> str:
    home = home if home is not None else os.path.expanduser("~")
    if not path:
        return ""
    if home and path == home:
        return "~"
    if home and path.startswith(home + "/"):
        return "~" + path[len(home):]
    return path


def build_items(
    workspaces: dict[str, dict[str, Any]],
    sidebars: dict[str, Sidebar],
    notifications: Iterable[Notification],
    sessions: Iterable[dict[str, Any]],
    *,
    trust_refs: Iterable[str] = (),
    home: str | None = None,
) -> list[dict[str, Any]]:
    """The ``workspaces{items}`` snapshot, in sidebar order."""
    by_ws: dict[str, list[dict[str, Any]]] = {}
    ref_to_id = {w.get("ref"): wid for wid, w in workspaces.items() if w.get("ref")}
    for s in sessions:
        # Listed sessions carry the workspace UUID; ones still starting only the ref.
        w = s.get("workspace") or ref_to_id.get(s.get("workspaceRef", ""))
        if w:
            by_ws.setdefault(w, []).append(s)
    notes: dict[str, list[Notification]] = {}
    for n in notifications:
        notes.setdefault(n["workspace"], []).append(n)
    trust = set(trust_refs)
    items: list[dict[str, Any]] = []
    for wid, w in workspaces.items():
        side = sidebars.get(wid, {})
        mine = sorted(by_ws.get(wid, []), key=lambda s: s.get("updated", ""), reverse=True)
        mine.sort(key=lambda s: not s.get("pidExists"))  # stable: live first, then newest
        ns = sorted(notes.get(wid, []), key=lambda n: n["at"], reverse=True)
        statuses = list(side.get("statuses", []))
        if w.get("ref") in trust:
            statuses.insert(0, {"key": "soda_trust", "text": "claude-code · trust this folder", "icon": "bell.fill",
                                "color": "#FF9F0A", "work": "needs_trust"})
        item: dict[str, Any] = {
            "id": wid,
            "ref": w.get("ref", ""),
            "title": w.get("title", "")[:MAX_TITLE_CHARS],
            "index": w.get("index", 0),
            "selected": bool(w.get("selected")),
            "pinned": bool(w.get("pinned")),
            "cwd": short_cwd(side.get("cwd") or w.get("cwd") or "", home),
            "statuses": statuses[:MAX_STATUSES],
            "unread": sum(1 for n in ns if not n["read"]),
            "sessions": [{"id": s["id"], "pidExists": bool(s.get("pidExists")), "updated": s.get("updated", "")} for s in mine],
        }
        if side.get("gitBranch"):
            item["gitBranch"] = side["gitBranch"]
        if ns:
            item["latestNotification"] = {"title": ns[0]["title"], "body": ns[0]["body"], "at": ns[0]["at"]}
        if mine:
            item["primarySessionId"] = mine[0]["id"]
        items.append(item)
    items.sort(key=lambda it: it["index"])
    return items[:MAX_WORKSPACES]


async def _run(cmux: str, args: list[str], timeout: float) -> str | None:
    try:
        proc = await asyncio.create_subprocess_exec(
            cmux, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={**os.environ, "CMUX_QUIET": "1"},
        )
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return None
    return out.decode("utf-8", "replace") if proc.returncode == 0 else None


async def read_sidebars(cmux: str, ids: Iterable[str]) -> dict[str, Sidebar]:
    """``sidebar-state`` for every workspace, at most SIDEBAR_CONCURRENCY at once, each capped."""
    sem = asyncio.Semaphore(SIDEBAR_CONCURRENCY)

    async def one(wid: str) -> tuple[str, Sidebar | None]:
        async with sem:
            text = await _run(cmux, ["sidebar-state", "--workspace", wid], SIDEBAR_TIMEOUT_SECONDS)
        return wid, parse_sidebar_state(text) if text is not None else None

    pairs = await asyncio.gather(*(one(w) for w in ids))
    return {w: s for w, s in pairs if s is not None}


async def read_notifications(cmux: str) -> list[Notification]:
    text = await _run(cmux, ["--json", "list-notifications"], SIDEBAR_TIMEOUT_SECONDS)
    if text is None:
        text = await _run(cmux, ["list-notifications"], SIDEBAR_TIMEOUT_SECONDS)
    return parse_notifications(text or "")


async def snapshot(cmux: str, workspaces: dict[str, dict[str, Any]], sessions: list[dict[str, Any]],
                   trust_refs: Iterable[str] = ()) -> tuple[list[dict[str, Any]], float]:
    """(items, seconds it took)."""
    t0 = time.monotonic()
    sidebars, notes = await asyncio.gather(read_sidebars(cmux, list(workspaces)), read_notifications(cmux))
    items = build_items(workspaces, sidebars, notes, sessions, trust_refs=trust_refs)
    return items, time.monotonic() - t0
