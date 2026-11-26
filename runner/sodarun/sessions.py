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
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{7,63}$")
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
