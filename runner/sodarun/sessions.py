"""``cmux sessions list`` → session items for the console.

Prefers ``--json`` (cmux 0.64+). Falls back to the text form, one line per
session: ``<agent> <session-id>  key=value  key=value …``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any, TypedDict

from .redact import redact_secrets

log = logging.getLogger(__name__)

CMUX_APP_BIN = "/Applications/cmux.app/Contents/Resources/bin/cmux"
MAX_ITEMS = 200
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{7,63}\Z")
# Only Claude Code sessions have ~/.claude/projects transcripts.
AGENTS = frozenset({"claude"})


class SessionItem(TypedDict, total=False):
    id: str
    agent: str
    cwd: str
    workspace: str
    surface: str
    activeWorkspace: bool
    activeSurface: bool
    updated: str
    pidExists: bool
    status: str
    title: str
    workspaceRef: str


def resolve_cmux() -> str | None:
    """``$CMUX_BIN``, then the app bundle, then ``PATH`` (launchd has a short PATH)."""
    env = os.environ.get("CMUX_BIN")
    for cand in (env, CMUX_APP_BIN):
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    return shutil.which("cmux")


def _yes(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("yes", "true", "1")


def _clean(item: SessionItem) -> SessionItem | None:
    sid = item.get("id", "")
    if not SESSION_ID_RE.match(sid) or item.get("agent") not in AGENTS:
        return None
    if "cwd" in item:
        item["cwd"] = redact_secrets(item["cwd"])[:1024]
    return item


def parse_sessions_json(text: str) -> list[SessionItem]:
    data = json.loads(text)
    rows = data.get("sessions", []) if isinstance(data, dict) else data
    out: list[SessionItem] = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        item: SessionItem = {
            "id": str(r.get("session_id") or ""),
            "agent": str(r.get("agent") or ""),
            "cwd": str(r.get("cwd") or r.get("launch_working_directory") or ""),
            "workspace": str(r.get("workspace_id") or ""),
            "surface": str(r.get("surface_id") or ""),
            "activeWorkspace": _yes(r.get("active_for_workspace", False)),
            "activeSurface": _yes(r.get("active_for_surface", False)),
            "updated": str(r.get("updated_at") or r.get("started_at") or ""),
            "pidExists": _yes(r.get("stored_pid_exists", r.get("pid_exists", False))),
        }
        if isinstance(r.get("runtime_status"), str):
            item["status"] = r["runtime_status"]
        cleaned = _clean(item)
        if cleaned:
            out.append(cleaned)
    return _finish(out)


_KV_SPLIT = re.compile(r"\s+(?=[a-z_]+=)")


def parse_sessions_text(text: str) -> list[SessionItem]:
    """Parse the text form. Values may contain spaces (cwd); keys are ``[a-z_]+=``."""
    out: list[SessionItem] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        head = line.split(None, 2)
        if len(head) < 2 or "=" in head[0] or "=" in head[1]:
            continue  # not a session row (header, warning…)
        agent, sid = head[0], head[1]
        rest = head[2] if len(head) > 2 else ""
        kv: dict[str, str] = {}
        for part in _KV_SPLIT.split(rest.strip()) if rest.strip() else []:
            k, sep, v = part.partition("=")
            if sep:
                kv[k] = v.strip()
        cwd = kv.get("cwd", "")
        item: SessionItem = {
            "id": sid,
            "agent": agent,
            "cwd": "" if cwd == "-" else cwd,
            "workspace": kv.get("workspace", ""),
            "surface": kv.get("surface", ""),
            "activeWorkspace": _yes(kv.get("active_ws", "no")),
            "activeSurface": _yes(kv.get("active_surface", "no")),
            "updated": kv.get("updated", ""),
            "pidExists": _yes(kv.get("pid_exists", "no")),
        }
        cleaned = _clean(item)
        if cleaned:
            out.append(cleaned)
    return _finish(out)


def _finish(items: list[SessionItem]) -> list[SessionItem]:
    seen: set[str] = set()
    uniq = []
    for it in items:
        if it["id"] in seen:
            continue
        seen.add(it["id"])
        uniq.append(it)
    uniq.sort(key=lambda it: it.get("updated", ""), reverse=True)
    return uniq[:MAX_ITEMS]


def parse_sessions(text: str) -> list[SessionItem]:
    """JSON when it looks like JSON, otherwise the text form."""
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        try:
            return parse_sessions_json(stripped)
        except ValueError:
            log.warning("cmux sessions JSON did not parse; trying the text form")
    return parse_sessions_text(text)


# ---- workspace titles --------------------------------------------------------

MAX_TITLE_CHARS = 200
_WS_REF_RE = re.compile(r"^workspace:[0-9]{1,20}\Z")


class WorkspaceInfo(TypedDict, total=False):
    title: str
    ref: str
    #: Sidebar order (window order × 10 000 + index in the window).
    index: int
    selected: bool
    pinned: bool
    cwd: str


def parse_workspaces_json(text: str, window_order: int = 0) -> dict[str, WorkspaceInfo]:
    """``cmux workspace list --json`` → ``{workspace id: {title, ref, index, selected, pinned, cwd}}``.

    Only these fields are kept. ``description``,
    ``latest_conversation_message`` and ``latest_submitted_message`` are private
    and large: they never leave this function.
    """
    data = json.loads(text)
    rows = data.get("workspaces", []) if isinstance(data, dict) else data
    out: dict[str, WorkspaceInfo] = {}
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        wid = r.get("id")
        if not isinstance(wid, str) or not wid or len(wid) > 64:
            continue
        custom = r.get("custom_title")
        if r.get("has_custom_title") is True and isinstance(custom, str) and custom.strip():
            title = custom
        else:
            title = r.get("title") if isinstance(r.get("title"), str) else ""
        title = " ".join(redact_secrets(title).split())[:MAX_TITLE_CHARS]
        ref = r.get("ref") if isinstance(r.get("ref"), str) and _WS_REF_RE.match(r["ref"]) else ""
        idx = r.get("index")
        idx = idx if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < 10_000 else 9_999
        cwd = r.get("current_directory")
        out[wid] = {
            "title": title,
            "ref": ref,
            "index": window_order * 10_000 + idx,
            "selected": r.get("selected") is True,
            "pinned": r.get("pinned") is True,
            "cwd": redact_secrets(cwd)[:1024] if isinstance(cwd, str) else "",
        }
    return out


def parse_window_ids(text: str) -> list[str]:
    """``cmux list-windows --json`` → window ids."""
    data = json.loads(text)
    rows = data.get("windows", []) if isinstance(data, dict) else data
    ids = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and isinstance(r.get("id"), str) and 0 < len(r["id"]) <= 64:
            ids.append(r["id"])
    return ids


def cwd_basename(cwd: str) -> str:
    parts = [p for p in cwd.split("/") if p]
    return parts[-1] if parts else (cwd or "")


def join_titles(items: list[SessionItem], workspaces: dict[str, WorkspaceInfo] | None) -> list[SessionItem]:
    """Adds ``title`` (workspace title, else cwd basename) and ``workspaceRef`` to each item.

    Returns new dicts; the input list is not changed.
    """
    out: list[SessionItem] = []
    for it in items:
        item: SessionItem = dict(it)  # type: ignore[assignment]
        ws = (workspaces or {}).get(it.get("workspace", ""))
        title = ws["title"] if ws and ws["title"] else cwd_basename(it.get("cwd", ""))
        item["title"] = title[:MAX_TITLE_CHARS]
        if ws and ws["ref"]:
            item["workspaceRef"] = ws["ref"]
        out.append(item)
    return out


async def _run_json(cmux: str, args: tuple[str, ...], timeout: float) -> str | None:
    env = {**os.environ, "CMUX_QUIET": "1"}
    try:
        proc = await asyncio.create_subprocess_exec(
            cmux, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env,
        )
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return None
    return out.decode("utf-8", errors="replace") if proc.returncode == 0 else None


async def list_workspaces(cmux: str, timeout: float = 10.0) -> dict[str, WorkspaceInfo] | None:
    """Workspaces of every window (``workspace list`` is per window). ``None`` when cmux fails."""
    windows: list[str] = []
    text = await _run_json(cmux, ("list-windows", "--json"), timeout)
    if text is not None:
        try:
            windows = parse_window_ids(text)
        except ValueError:
            windows = []
    targets: list[tuple[str, ...]] = (
        [("workspace", "list", "--window", w, "--json") for w in windows] or [("workspace", "list", "--json")]
    )
    merged: dict[str, WorkspaceInfo] = {}
    ok = False
    for order, args in enumerate(targets):
        text = await _run_json(cmux, args, timeout)
        if text is None:
            continue
        try:
            merged.update(parse_workspaces_json(text, order))
            ok = True
        except ValueError:
            log.debug("cmux workspace list JSON did not parse")
    return merged if ok else None


async def list_sessions(cmux: str, timeout: float = 10.0) -> list[SessionItem] | None:
    """Run cmux. ``None`` when it fails (the caller keeps the last good list)."""
    for args in (("sessions", "list", "--json"), ("sessions", "list")):
        try:
            proc = await asyncio.create_subprocess_exec(
                cmux, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, _err = await asyncio.wait_for(proc.communicate(), timeout)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                log.warning("cmux %s timed out", " ".join(args))
                continue
        except OSError as e:
            log.warning("cannot run cmux: %s", e)
            return None
        if proc.returncode == 0:
            try:
                return parse_sessions(out.decode("utf-8", errors="replace"))
            except ValueError:
                continue
        log.debug("cmux %s exited %s", " ".join(args), proc.returncode)
    return None
