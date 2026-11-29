"""Write commands from the hub: send_message, create_project, create_session.

Each returns ``(ok, data, error)`` for ``command_result``. Rules live in :mod:`remote`.
"""

from __future__ import annotations

import asyncio
import json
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

from .catalog import CatalogCache
from .config import RunnerConfig
from .remote import (
    MAX_MESSAGE_BYTES, MAX_PROMPT_BYTES, AuditLog, RemoteError, check_description, check_session_name,
    check_text, ensure_settings, message_argv, new_project_path, new_workspace_argv, prepare_launch,
    project_dir, remote_disabled, replace_file, require_enabled, resolve_in_roots,
)
from .slash import (
    INTERACTIVE_WAIT_SECONDS, KEY_RATE_LIMIT, KEY_RATE_WINDOW_SECONDS, KEY_SETTLE_SECONDS, SESSION_KEYS, SLASH_CONFIRM_SECONDS, SLASH_POLL_SECONDS, SLASH_TYPE_SETTLE_SECONDS,
    check_slash, clean_screen, key_argv, prompt_shows, screen_argv, send_text_argv, sidebar_state_argv, slash_name,
    work_state,
)
from .trust import (
    check_surface_ref, check_workspace_ref, close_workspace_argv, list_surfaces_argv, parse_single_terminal_surface,
    parse_trust_screen, path_matches, read_screen_argv, send_key_argv,
)
from .workspaces import parse_sidebar_state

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
    #: The new workspace's only terminal surface (UUID), so keys never go to the focused one.
    surface: str = ""
    #: A folder the runner itself just created (create_project): its trust prompt is answered
    #: once, automatically, with the same checks as the console button.
    auto_trust: bool = False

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
#: How long the runner waits for the dialog to go away after Enter (polls every TRUST_POLL_SECONDS).
TRUST_CONFIRM_SECONDS = 3.0
TRUST_POLL_SECONDS = 0.5
#: Console-created sessions are remembered this long (close_session works only for them).
CREATED_TTL_SECONDS = 7 * 24 * 3600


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
    sleep: Callable[[float], Any] = asyncio.sleep
    #: Every session this runner created: {id: {cwd, workspaceRef, surface, created}}. Kept in
    #: <stateDir>/created.json so "세션 닫기" still works after a runner restart.
    created: dict[str, dict[str, Any]] | None = None
    #: Slash commands and skills per cwd (the console's `/` menu; send_slash checks names against it).
    catalog: CatalogCache = field(default_factory=CatalogCache)
    #: send_key times per session (rate limit), and the clock it uses.
    key_times: dict[str, list[float]] = field(default_factory=dict)
    clock: Callable[[], float] = time.monotonic
    #: Sessions whose trust prompt is being answered right now (button or automatic).
    _trusting: set[str] = field(default_factory=set)

    def _created(self) -> dict[str, dict[str, Any]]:
        if self.created is None:
            self.created = {}
            path = self.config.state_dir / "created.json"
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    now = time.time()
                    self.created = {k: v for k, v in raw.items()
                                    if isinstance(v, dict) and now - float(v.get("created", 0)) < CREATED_TTL_SECONDS}
            except (OSError, ValueError):
                pass
        return self.created

    def _remember(self, st: Started) -> None:
        reg = self._created()
        reg[st.id] = {"cwd": st.cwd, "workspaceRef": st.workspace_ref, "workspace": st.workspace,
                      "surface": st.surface, "created": st.created}
        self._save_created()

    def _save_created(self) -> None:
        try:
            from .remote import private_dir
            private_dir(self.config.state_dir)
            replace_file(self.config.state_dir / "created.json", json.dumps(self._created()) + "\n")
        except (OSError, RemoteError) as e:
            log.warning("cannot save created sessions: %s", e)

    def is_created(self, session_id: str) -> bool:
        return session_id in self._created()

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
            if not cmux or not st.workspace_ref or not st.surface or now - st.created < TRUST_CHECK_AFTER_SECONDS:
                continue
            code, out, _err = await self.runner(read_screen_argv(cmux, st.workspace_ref, st.surface))
            flag = code == 0 and parse_trust_screen(out).showing
            if flag != st.needs_trust:
                st.needs_trust = flag
                changed = True
            if flag and st.auto_trust:
                st.auto_trust = False  # one try; after that (or while remote is off) the console button
                if remote_disabled(self.config.disable_file):
                    continue
                try:
                    await self.trust_folder(st.id)
                    self.audit.write("trust_folder", st.id, "ok", detail="auto: new project")
                except RemoteError as e:
                    self.audit.write("trust_folder", st.id, "refused", detail=f"auto: {e.code}: {e}")
                except Exception as e:  # noqa: BLE001  (never stop the session poller)
                    log.exception("automatic trust failed")
                    self.audit.write("trust_folder", st.id, "error", detail=f"auto: {type(e).__name__}")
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
            "send_slash": lambda: msg.get("sessionId", ""),
            "read_screen": lambda: msg.get("sessionId", ""),
            "send_key": lambda: msg.get("sessionId", ""),
            "create_project": lambda: msg.get("name", ""),
            "create_session": lambda: msg.get("projectPath", ""),
            "trust_folder": lambda: msg.get("sessionId", ""),
            "close_session": lambda: msg.get("sessionId", ""),
        }[t]()
        try:
            require_enabled(self.config.disable_file)
            if t == "send_message":
                data = await self.send_message(msg["sessionId"], msg.get("text"))
            elif t == "send_slash":
                data = await self.send_slash(msg["sessionId"], msg.get("text"))
            elif t == "read_screen":
                data = await self.read_screen(msg["sessionId"])
            elif t == "send_key":
                data = await self.send_key(msg["sessionId"], msg.get("key"))
            elif t == "trust_folder":
                data = await self.trust_folder(msg["sessionId"])
            elif t == "close_session":
                data = await self.close_session(msg["sessionId"])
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
        self.audit.write(t, str(target), "ok", detail=_summary(msg, data))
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
        code, out, err = await self.runner(argv, stdin=text.encode("utf-8"))
        if code != 0:
            log.warning("cmux agent message exited %s: %s", code, err.strip()[:200])
            raise RemoteError("cmux_failed", "cmux could not deliver the message")
        result = parse_message_result(out)
        if result.get("state") == "failed":
            raise RemoteError("cmux_failed", "cmux could not deliver the message")
        return {"sessionId": session_id, **result}

    def session_cwd(self, session_id: str) -> str | None:
        for s in self.sessions():
            if s.get("id") == session_id:
                return str(s.get("cwd") or "") or None
        st = self.started.get(session_id)
        return st.cwd if st else None

    async def send_slash(self, session_id: str, text: Any) -> dict[str, Any]:
        """Types ``/name args`` into the session's own terminal prompt and presses Enter.

        ``cmux agent message`` would hand the text to Claude as a quoted message, so a slash
        command has to be typed. Like typing in the cmux terminal, this also works while the
        agent runs (Claude Code queues the input). Refused only while the folder-trust dialog is
        open (``needs_trust``); cmux itself refuses to type over a draft or into an open dialog
        (``prompt_busy``). Only into the session's stored surface (never the focused one); argv
        lists only. Afterwards the screen is read for up to SLASH_CONFIRM_SECONDS to see the
        prompt clear.
        """
        session = next((s for s in self.sessions() if s.get("id") == session_id), None)
        if session is None:
            raise RemoteError("unknown_session", "cmux does not list this session")
        cwd = str(session.get("cwd") or "") or None
        names = await asyncio.to_thread(self.catalog.names, cwd)
        text = check_slash(text, names)
        entry = self.catalog.entry(cwd, slash_name(text)) or {}
        _session, workspace, surface = self._live_target(session_id)
        cmux = self._cmux()
        code, out, _err = await self.runner(sidebar_state_argv(cmux, workspace))
        state = work_state(parse_sidebar_state(out).get("statuses", [])) if code == 0 else "unknown"
        started = self.started.get(session_id)
        if state == "needs_trust" or (started is not None and started.needs_trust):
            raise RemoteError("needs_trust", "the folder-trust dialog is open; trust the folder first")
        code, _out, err = await self.runner(send_text_argv(cmux, workspace, surface, text))
        if code != 0:
            # cmux refuses (without --force) to type over a draft or into an open dialog.
            log.warning("cmux send exited %s: %s", code, err.strip()[:200])
            raise RemoteError("prompt_busy", "cmux did not type the command (draft or dialog open)")
        await self.sleep(SLASH_TYPE_SETTLE_SECONDS)
        code, _out, err = await self.runner(send_key_argv(cmux, workspace, surface, "enter"))
        if code != 0:
            log.warning("cmux send-key enter exited %s: %s", code, err.strip()[:200])
            raise RemoteError("cmux_failed", "cmux could not press Enter")
        if entry.get("interactive"):
            # A panel or picker: nothing reaches the transcript, so the console gets the screen.
            await self.sleep(INTERACTIVE_WAIT_SECONDS)
            shot = await self._read(cmux, workspace, surface)
            return {"sessionId": session_id, "command": slash_name(text), "confirmed": not prompt_shows(shot, text),
                    "screen": shot, "screenAt": _now_iso()}
        confirmed = False
        waited = 0.0
        while waited < SLASH_CONFIRM_SECONDS:
            await self.sleep(SLASH_POLL_SECONDS)
            waited += SLASH_POLL_SECONDS
            code, screen, _err = await self.runner(read_screen_argv(cmux, workspace, surface, 40))
            if code != 0:
                break
            if not prompt_shows(screen, text):
                confirmed = True
                break
        return {"sessionId": session_id, "command": slash_name(text), "confirmed": confirmed}

    def _live_target(self, session_id: str) -> tuple[dict[str, Any], str, str]:
        """(session, workspace, surface) of a running listed session; its own surface only."""
        session = next((s for s in self.sessions() if s.get("id") == session_id), None)
        if session is None:
            raise RemoteError("unknown_session", "cmux does not list this session")
        if not session.get("pidExists"):
            raise RemoteError("session_ended", "the session is not running")
        surface = check_surface_ref(str(session.get("surface") or ""))
        workspace = check_workspace_ref(str(session.get("workspace") or ""))
        return session, workspace, surface

    async def _read(self, cmux: str, workspace: str, surface: str) -> str:
        code, out, _err = await self.runner(screen_argv(cmux, workspace, surface))
        if code != 0:
            raise RemoteError("cmux_failed", "cannot read the session screen")
        return clean_screen(out)

    async def read_screen(self, session_id: str) -> dict[str, Any]:
        """The session's visible screen, redacted (≤ 120 lines, ≤ 16 KiB). Read only."""
        _s, workspace, surface = self._live_target(session_id)
        screen = await self._read(self._cmux(), workspace, surface)
        return {"sessionId": session_id, "screen": screen, "screenAt": _now_iso()}

    async def send_key(self, session_id: str, key: Any) -> dict[str, Any]:
        """One allowed key (SESSION_KEYS) to the session's own surface, then the screen again.
        At most KEY_RATE_LIMIT keys per KEY_RATE_WINDOW_SECONDS per session."""
        if not isinstance(key, str) or key not in SESSION_KEYS:
            raise RemoteError("bad_key", "key not allowed")
        _s, workspace, surface = self._live_target(session_id)
        now = self.clock()
        recent = [t for t in self.key_times.get(session_id, []) if now - t < KEY_RATE_WINDOW_SECONDS]
        if len(recent) >= KEY_RATE_LIMIT:
            self.key_times[session_id] = recent
            raise RemoteError("rate_limited", "too many keys; wait a moment")
        self.key_times[session_id] = [*recent, now]
        cmux = self._cmux()
        argv = key_argv(cmux, workspace, surface, key)
        code, _out, err = await self.runner(argv)
        if code != 0:
            log.warning("cmux send-key exited %s: %s", code, err.strip()[:200])
            raise RemoteError("cmux_failed", "cmux could not send the key")
        await self.sleep(KEY_SETTLE_SECONDS)
        screen = await self._read(cmux, workspace, surface)
        return {"sessionId": session_id, "key": key, "screen": screen, "screenAt": _now_iso()}

    # ---- folder trust ------------------------------------------------------------

    def _trust_target(self, session_id: str) -> Started:
        if not self.is_created(session_id):
            raise RemoteError("not_runner_session", "only sessions created from the console")
        st = self.started.get(session_id)
        if st is None or not st.needs_trust:
            raise RemoteError("not_trust_pending", "this session is not waiting for folder trust")
        if not st.surface or not st.workspace_ref:
            raise RemoteError("no_surface", "the session's cmux surface is unknown")
        # The folder must still be one the runner may touch.
        real = resolve_in_roots(st.cwd, self.config.roots)
        if str(real) != st.cwd:
            raise RemoteError("trust_path_mismatch", "the session folder moved")
        return st

    async def _screen(self, cmux: str, st: Started):
        code, out, _err = await self.runner(read_screen_argv(cmux, st.workspace_ref, st.surface))
        if code != 0:
            raise RemoteError("cmux_failed", "cannot read the session screen")
        return parse_trust_screen(out)

    async def trust_folder(self, session_id: str) -> dict[str, Any]:
        """Answers Claude Code's trust dialog with "Yes, I trust this folder", after checking the screen.

        The dialog starts on "No, exit". Each key is sent only after a fresh screen read shows
        this exact dialog for this session's own folder: one Down to move to "Yes" (when the
        pointer is on "No" and "Yes" is right below), then one Enter. Nothing else is ever pressed.
        """
        st = self._trust_target(session_id)
        if session_id in self._trusting:
            raise RemoteError("trust_busy", "the trust prompt is being answered already")
        self._trusting.add(session_id)  # the button and the automatic answer never interleave keys
        try:
            return await self._trust_folder(session_id, st)
        finally:
            self._trusting.discard(session_id)

    async def _trust_folder(self, session_id: str, st: Started) -> dict[str, Any]:
        cmux = self._cmux()
        screen = await self._screen(cmux, st)
        if not screen.showing:
            st.needs_trust = False
            raise RemoteError("trust_prompt_gone", "the trust prompt is no longer showing")
        if not path_matches(screen.path, st.cwd):
            raise RemoteError("trust_path_mismatch", "the prompt names a different folder")
        if screen.highlighted == "no" and screen.yes_below_no:
            await self._key(cmux, st, "down")
            screen = await self._screen(cmux, st)
            if not screen.showing or not path_matches(screen.path, st.cwd):
                raise RemoteError("trust_prompt_changed", "the prompt changed after moving to Yes")
        if screen.highlighted != "yes":
            raise RemoteError("trust_option_unclear", "the trust option is not selected")
        await self._key(cmux, st, "enter")
        waited = 0.0
        while waited < TRUST_CONFIRM_SECONDS:
            await self.sleep(TRUST_POLL_SECONDS)
            waited += TRUST_POLL_SECONDS
            if not (await self._screen(cmux, st)).showing:
                st.needs_trust = False
                return {"sessionId": session_id, "trusted": True}
        raise RemoteError("trust_still_showing", "the prompt is still on screen")

    async def _key(self, cmux: str, st: Started, key: str) -> None:
        require_enabled(self.config.disable_file)  # remote turned off mid-answer: no more keys
        code, _out, err = await self.runner(send_key_argv(cmux, st.workspace_ref, st.surface, key))
        if code != 0:
            log.warning("cmux send-key %s exited %s: %s", key, code, err.strip()[:200])
            raise RemoteError("cmux_failed", "cmux could not send the key")

    async def close_session(self, session_id: str) -> dict[str, Any]:
        """Closes the workspace of a console-created session (that workspace only)."""
        rec = self._created().get(session_id)
        if rec is None:
            raise RemoteError("not_runner_session", "only sessions created from the console")
        target = rec.get("workspace") or rec.get("workspaceRef") or ""
        code, _out, err = await self.runner(close_workspace_argv(self._cmux(), str(target)))
        if code != 0:
            log.warning("cmux close-workspace exited %s: %s", code, err.strip()[:200])
            raise RemoteError("cmux_failed", "cmux could not close the workspace")
        self.started.pop(session_id, None)
        self._created().pop(session_id, None)
        self._save_created()
        return {"sessionId": session_id, "closed": True}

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
                data["session"] = await self.create_session(str(target), prompt, name, new_project=True)
            except RemoteError as e:  # the project stays; tell the console the session did not start
                data["sessionError"] = e.code
        return data

    async def create_session(self, project_path: Any, prompt: Any, name: Any, *, new_project: bool = False) -> dict[str, Any]:
        cwd = project_dir(project_path, self.config.roots)
        prompt = check_text(prompt, MAX_PROMPT_BYTES, "prompt")
        title = check_session_name(name) or cwd.name
        cmux = self._cmux()
        settings = ensure_settings(self.config.state_dir, self.hook_command,
                                   [str(self.hook_script), "--socket", str(self.config.socket)])
        session_id = str(uuid.uuid4())
        launch = prepare_launch(self.config.state_dir, session_id, prompt, title, settings, self.config.model)
        code, out, err = await self.runner(new_workspace_argv(cmux, title=title, cwd=cwd, script=launch.script))
        if code != 0:
            shutil.rmtree(launch.dir, ignore_errors=True)
            log.warning("cmux new-workspace exited %s: %s", code, err.strip()[:200])
            raise RemoteError("cmux_failed", "cmux could not open a workspace")
        ref, ws = parse_new_workspace_output(out)
        surface = ""
        if ref or ws:
            c2, o2, _e2 = await self.runner(list_surfaces_argv(cmux, ref or ws))
            try:
                surface = parse_single_terminal_surface(o2) if c2 == 0 else ""
            except (RemoteError, ValueError):
                surface = ""
        st = Started(session_id, str(cwd), title, time.time(), ws, ref, surface=surface, auto_trust=new_project)
        self.started[session_id] = st
        self._remember(st)
        return {"sessionId": session_id, "cwd": str(cwd), "title": title, **({"workspaceRef": ref} if ref else {})}


_MESSAGE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_MESSAGE_STATES = ("queued", "delivered", "read", "failed")


def parse_message_result(text: str) -> dict[str, str]:
    """``{messageId, state}`` from ``cmux agent message --json`` (the stored message), as far as known.

    The JSON also holds the body; only the id and state are kept. When the output is not JSON
    (an older cmux, a changed format), the first UUID in the plain "Queued message <id> …" line
    is used and the state is left out.
    """
    try:
        v = json.loads(text)
    except ValueError:
        v = None
    out: dict[str, str] = {}
    if isinstance(v, dict):
        msg = v.get("message") if isinstance(v.get("message"), dict) else v
        mid = msg.get("id") if isinstance(msg.get("id"), str) else msg.get("message_id")
        if isinstance(mid, str) and _MESSAGE_ID.match(mid):
            out["messageId"] = mid
        st = msg.get("state")
        if isinstance(st, str) and st in _MESSAGE_STATES:
            out["state"] = st
        return out
    m = _UUID.search(text or "")
    if m:
        out["messageId"] = m.group(0)
    return out


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _summary(msg: dict[str, Any], data: dict[str, Any] | None = None) -> str:
    """Audit detail. Never the message text: its size and cmux message id only."""
    t = msg["type"]
    if t in ("trust_folder", "close_session"):
        return t
    if t == "read_screen":
        return f"{len(str((data or {}).get('screen', '')).encode())} bytes"
    if t == "send_key":
        key = msg.get("key")
        return f"key={key if key in SESSION_KEYS else '?'}"
    if t == "send_slash":  # the command name, never its arguments
        text = str(msg.get("text", ""))
        return f"/{slash_name(text) or '?'} {len(text.encode())} bytes confirmed={(data or {}).get('confirmed')}"
    if t == "send_message":
        mid = (data or {}).get("messageId")
        return f"{len(str(msg.get('text', '')).encode())} bytes" + (f" id={mid}" if mid else "")
    if t == "create_project":
        return f"initPrompt={'yes' if msg.get('initPrompt') else 'no'}"
    return f"name={msg.get('name') or ''} prompt={len(str(msg.get('prompt', '')).encode())} bytes"
