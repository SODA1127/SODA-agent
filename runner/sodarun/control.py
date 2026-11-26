"""Write commands from the hub: send_message, create_project, create_session.

Each returns ``(ok, data, error)`` for ``command_result``. Rules live in :mod:`remote`.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import RunnerConfig
from .remote import (
    MAX_MESSAGE_BYTES, MAX_PROMPT_BYTES, AuditLog, RemoteError, check_description, check_session_name,
    check_text, ensure_settings, message_argv, new_project_path, new_workspace_argv, prepare_launch,
    project_dir, require_enabled,
)

log = logging.getLogger(__name__)

CMUX_TIMEOUT_SECONDS = 20.0
GIT_TIMEOUT_SECONDS = 20.0
#: A created session is listed as "starting" until cmux reports it, at most this long.
STARTING_TTL_SECONDS = 180
HOOK_SCRIPT = Path(__file__).resolve().parent.parent / "soda-hook"
_WS_REF = re.compile(r"\bworkspace:[0-9]{1,20}\b")
_UUID = re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b")


@dataclass
class Started:
    """A session created from the console that cmux may not list yet."""
    id: str
    cwd: str
    title: str
    created: float
    workspace: str = ""
    workspace_ref: str = ""
    #: Claude Code shows its folder trust prompt; only someone at the Mac can answer it.
    needs_trust: bool = False

    def item(self) -> dict[str, Any]:
        it: dict[str, Any] = {
            "id": self.id, "agent": "claude", "cwd": self.cwd, "title": self.title,
            "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.created)),
            "pidExists": True, "status": "needs_trust" if self.needs_trust else "starting",
        }
        if self.workspace_ref:
            it["workspaceRef"] = self.workspace_ref
        return it


_TRUST_MARKERS = ("trust this folder", "quick safety check")
TRUST_CHECK_AFTER_SECONDS = 4


def screen_needs_trust(text: str) -> bool:
    """Claude Code's workspace trust dialog is on screen (it blocks a new session until answered)."""
    low = text.lower()
    return any(m in low for m in _TRUST_MARKERS)


def parse_new_workspace_output(text: str) -> tuple[str, str]:
    """Best effort: (workspace ref, workspace uuid) from ``cmux new-workspace`` output."""
    ref = _WS_REF.search(text)
    uid = _UUID.search(text)
    return (ref.group(0) if ref else "", uid.group(0) if uid else "")


async def run(argv: list[str], *, stdin: bytes | None = None, cwd: Path | None = None,
              timeout: float = CMUX_TIMEOUT_SECONDS, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=str(cwd) if cwd else None,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "CMUX_QUIET": "1", **(env or {})},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", "timeout"
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


@dataclass
class RemoteControl:
    config: RunnerConfig
    audit: AuditLog
    cmux: Callable[[], str | None]
    sessions: Callable[[], list[dict[str, Any]]]
    runner: Callable[..., Any] = run
    started: dict[str, Started] = field(default_factory=dict)
    hook_command: str = sys.executable
    hook_script: Path = HOOK_SCRIPT

    # ---- helpers ---------------------------------------------------------------

    def _cmux(self) -> str:
        c = self.cmux()
        if not c:
            raise RemoteError("cmux_missing", "cmux not found")
        return c

    def starting_items(self, listed_ids: set[str], now: float | None = None) -> list[dict[str, Any]]:
        now = time.time() if now is None else now
        for sid, st in list(self.started.items()):
            if sid in listed_ids or now - st.created > STARTING_TTL_SECONDS:
                self.started.pop(sid, None)
        return [st.item() for st in self.started.values()]

    async def check_trust(self, now: float | None = None) -> bool:
        """Reads the screen of sessions that are still starting. True when a flag changed."""
        now = time.time() if now is None else now
        cmux = self.cmux()
        changed = False
        for st in list(self.started.values()):
            if not cmux or not st.workspace_ref or now - st.created < TRUST_CHECK_AFTER_SECONDS:
                continue
            code, out, _err = await self.runner([cmux, "read-screen", "--workspace", st.workspace_ref, "--lines", "40"])
            flag = code == 0 and screen_needs_trust(out)
            if flag != st.needs_trust:
                st.needs_trust = flag
                changed = True
        return changed

    def title_of(self, session_id: str) -> str | None:
        for s in self.sessions():
            if s.get("id") == session_id and s.get("title"):
                return str(s["title"])
        st = self.started.get(session_id)
        return st.title if st else None

    async def execute(self, msg: dict[str, Any]) -> tuple[bool, dict[str, Any] | None, str | None]:
        t = msg["type"]
        target = {
            "send_message": lambda: msg.get("sessionId", ""),
            "create_project": lambda: msg.get("name", ""),
            "create_session": lambda: msg.get("projectPath", ""),
        }[t]()
        try:
            require_enabled(self.config.disable_file)
            if t == "send_message":
                data = await self.send_message(msg["sessionId"], msg.get("text"))
            elif t == "create_project":
                data = await self.create_project(msg.get("name"), msg.get("description"), msg.get("initPrompt"))
            else:
                data = await self.create_session(msg.get("projectPath"), msg.get("prompt"), msg.get("name"))
        except RemoteError as e:
            self.audit.write(t, str(target), "refused", detail=f"{e.code}: {e}")
            return False, None, e.code
        except Exception as e:  # noqa: BLE001
            log.exception("command %s failed", t)
            self.audit.write(t, str(target), "error", detail=type(e).__name__)
            return False, None, "runner_error"
        self.audit.write(t, str(target), "ok", detail=_summary(msg))
        return True, data, None

    # ---- commands ----------------------------------------------------------------

    async def send_message(self, session_id: str, text: Any) -> dict[str, Any]:
        text = check_text(text, MAX_MESSAGE_BYTES)
        session = next((s for s in self.sessions() if s.get("id") == session_id), None)
        if session is None:
            raise RemoteError("unknown_session", "cmux does not list this session")
        if not session.get("pidExists"):
            raise RemoteError("session_ended", "the session is not running")
        argv = message_argv(self._cmux(), str(session.get("surface") or ""))
        code, _out, err = await self.runner(argv, stdin=text.encode("utf-8"))
        if code != 0:
            log.warning("cmux agent message exited %s: %s", code, err.strip()[:200])
            raise RemoteError("cmux_failed", "cmux could not deliver the message")
        return {"sessionId": session_id}

    async def create_project(self, name: Any, description: Any, init_prompt: Any) -> dict[str, Any]:
        desc = check_description(description)
        prompt = None if init_prompt is None or (isinstance(init_prompt, str) and not init_prompt.strip()) \
            else check_text(init_prompt, MAX_PROMPT_BYTES, "initPrompt")
        target = new_project_path(name, list(self.config.roots))
        os.mkdir(target, 0o755)  # fails if it appeared meanwhile
        try:
            readme = f"# {name}\n" + (f"\n{desc}\n" if desc else "")
            (target / "README.md").write_text(readme, encoding="utf-8")
            for argv in (["git", "init", "-q", "-b", "main"], ["git", "add", "README.md"],
                         ["git", "commit", "-q", "-m", "Initial commit"]):
                code, _o, err = await self.runner(argv, cwd=target, timeout=GIT_TIMEOUT_SECONDS)
                if code != 0:
                    log.warning("%s exited %s: %s", " ".join(argv[:2]), code, err.strip()[:200])
                    raise RemoteError("git_failed", f"{argv[1]} failed")
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)  # only the directory this call created
            raise
        data: dict[str, Any] = {"name": name, "path": str(target)}
        if prompt:
            try:
                data["session"] = await self.create_session(str(target), prompt, name)
            except RemoteError as e:  # the project stays; tell the console the session did not start
                data["sessionError"] = e.code
        return data

    async def create_session(self, project_path: Any, prompt: Any, name: Any) -> dict[str, Any]:
        cwd = project_dir(project_path, self.config.roots)
        prompt = check_text(prompt, MAX_PROMPT_BYTES, "prompt")
        title = check_session_name(name) or cwd.name
        cmux = self._cmux()
        settings = ensure_settings(self.config.state_dir, self.hook_command,
                                   [str(self.hook_script), "--socket", str(self.config.socket)])
        session_id = str(uuid.uuid4())
        launch = prepare_launch(self.config.state_dir, session_id, prompt, title, settings)
        code, out, err = await self.runner(new_workspace_argv(cmux, title=title, cwd=cwd, script=launch.script))
        if code != 0:
            shutil.rmtree(launch.dir, ignore_errors=True)
            log.warning("cmux new-workspace exited %s: %s", code, err.strip()[:200])
            raise RemoteError("cmux_failed", "cmux could not open a workspace")
        ref, ws = parse_new_workspace_output(out)
        self.started[session_id] = Started(session_id, str(cwd), title, time.time(), ws, ref)
        return {"sessionId": session_id, "cwd": str(cwd), "title": title, **({"workspaceRef": ref} if ref else {})}


def _summary(msg: dict[str, Any]) -> str:
    t = msg["type"]
    if t == "send_message":
        return f"{len(str(msg.get('text', '')).encode())} bytes"
    if t == "create_project":
        return f"initPrompt={'yes' if msg.get('initPrompt') else 'no'}"
    return f"name={msg.get('name') or ''} prompt={len(str(msg.get('prompt', '')).encode())} bytes"
