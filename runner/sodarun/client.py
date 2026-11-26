"""The runner loop: one outbound WebSocket to the RunnerHub Durable Object.

Viewing: the hub asks for a session's transcript. Remote control: a fixed set of
write commands (``control.py``) and permission answers (``hookserver.py``), each
checked here against ``roots`` and ``remote.disabled`` and written to the audit log.
There is no command that runs arbitrary shell text.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import VERSION
from .backoff import backoff_delay, next_attempt
from .attachments import Attachments
from .config import DEFAULT_CONFIG_PATH, ConfigError, RunnerConfig, apply_cmux_password, load_config
from .control import RemoteControl, run as run_argv
from .history import history_page
from .hookserver import HookServer, PermissionBroker
from .media import MediaIndex, MediaServer
from .projects import scan_projects
from .protocol import (
    MAX_FRAME_BYTES, PING, catalog_frame, command_result, hello, history_frames, parse_hub_message, projects_frame,
    sessions_frame, status_frame,
    transcript_frames, unavailable, workspaces_frame,
)
from . import workspaces as sidebar
from .remote import AuditLog, remote_disabled
from .sessions import SessionItem, join_titles, list_sessions, list_workspaces, resolve_cmux
from .tail import TranscriptTail
from .tasks import TaskTracker
from .subagents import split_stream_id, subagent_transcript
from .transcript import find_transcript, map_raw_line

log = logging.getLogger("soda-runner")

SESSIONS_POLL_SECONDS = 5.0
TAIL_POLL_SECONDS = 1.0
PING_SECONDS = 30.0
PONG_TIMEOUT_SECONDS = 75.0
OPEN_TIMEOUT_SECONDS = 20.0
PROJECTS_POLL_SECONDS = 30.0
#: Ref maps kept for sessions nobody watches any more (a fetch can still come after unsubscribe).
MAX_MEDIA_INDEXES = 16
#: Subscribed sessions get their `/` menu again this often (the hub may have lost it).
CATALOG_RESEND_SECONDS = 60.0
#: The tasks snapshot is state, not history: re-sent this often while it shows anything.
TASKS_RESEND_SECONDS = 30.0


def map_lines(lines: list[tuple[int, bytes]], sidechain: bool = False) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for seq, raw in lines:
        events.extend(map_raw_line(seq, raw, sidechain=sidechain))
    return events


def is_sub(stream_id: str) -> bool:
    """A subagent sub-session (``<sessionId>.agent.<agentId>``): view-only, sidechain lines."""
    parts = split_stream_id(stream_id)
    return parts is not None and parts[1] is not None


def map_sidechain_lines(lines: list[tuple[int, bytes]]) -> list[dict[str, Any]]:
    return map_lines(lines, sidechain=True)


@dataclass
class Subscription:
    session_id: str
    since: int | None
    tail: TranscriptTail | None = None
    told_missing: bool = False
    #: Background tasks over the whole file (the backlog only carries the last lines).
    tasks: TaskTracker = field(default_factory=TaskTracker)
    tasks_sent: int = -1  # tracker version of the last `tasks` event sent
    tasks_at: float = float("-inf")  # monotonic time of that event
    tasks_shown: bool = False  # it had items

    def due_tasks(self, cursor: int, now: float, *, force: bool = False,
                  wall: float | None = None) -> dict[str, Any] | None:
        """The ``tasks`` event to send now, or ``None``.

        Sent on ``force`` (every subscribe answer, a reset), when the set changed, and every
        :data:`TASKS_RESEND_SECONDS` while the last one had items (elapsed time, stale and
        finished-30-s states move with the clock; a viewer that missed one catches up).
        """
        changed = self.tasks.version != self.tasks_sent
        if not (force or changed or now - self.tasks_at >= TASKS_RESEND_SECONDS):
            return None
        event = self.tasks.event(cursor, wall)
        if not (force or changed or self.tasks_shown or event["items"]):
            self.tasks_at = now
            return None
        self.tasks_sent, self.tasks_at, self.tasks_shown = self.tasks.version, now, bool(event["items"])
        return event


@dataclass
class Runner:
    config: RunnerConfig
    projects_dir: Path | None = None
    sessions: list[SessionItem] | None = None
    workspaces: dict[str, Any] | None = None  # last good `cmux workspace list` (titles only)
    subs: dict[str, Subscription] = field(default_factory=dict)
    ws: Any = None
    last_pong: float = 0.0
    cmux_bin: str | None = None
    projects: list[Any] | None = None
    sidebar_items: list[Any] | None = None
    #: Seconds the last sidebar snapshot took (sidebar-state × workspaces + notifications).
    sidebar_seconds: float = 0.0
    disabled: bool | None = None
    control: RemoteControl | None = None
    broker: PermissionBroker | None = None
    attachments: Attachments | None = None
    media: MediaServer | None = None
    media_indexes: dict[str, MediaIndex] = field(default_factory=dict)
    _projects_wakeup: asyncio.Event | None = None

    def __post_init__(self) -> None:
        audit = AuditLog(self.config.audit_log)
        self.control = RemoteControl(
            config=self.config, audit=audit, cmux=lambda: self.cmux_bin, sessions=lambda: list(self.sessions or []),
        )
        self.attachments = Attachments.with_tools(
            roots=lambda: list(self.config.roots), sessions=lambda: list(self.sessions or []),
            disable_file=self.config.disable_file, audit=audit,
            state_file=self.config.state_dir / "uploads.json", run=run_argv,
        )
        self.media = MediaServer.with_tools(
            send=self.send, index_for=self.media_index, session_cwd=self.session_cwd,
            roots=lambda: list(self.config.roots), disable_file=self.config.disable_file, audit=audit, run=run_argv,
        )
        self.broker = PermissionBroker(
            send=self.send_strict, connected=lambda: self.ws is not None, disable_file=self.config.disable_file,
            audit=audit, title_of=self.control.title_of,
        )

    def remote_state(self) -> dict[str, Any]:
        return {"disabled": remote_disabled(self.config.disable_file), "roots": list(self.config.roots)}

    def sessions_for_hub(self) -> list[Any]:
        items = list(self.sessions or [])
        assert self.control is not None
        return items + self.control.starting_items({it["id"] for it in items})

    # ---- local state, independent of the connection ------------------------

    async def poll_sessions_forever(self) -> None:
        cmux: str | None = None
        while True:
            cmux = cmux or resolve_cmux()
            self.cmux_bin = cmux
            if self.attachments:
                self.attachments.sweep()  # partial uploads with no chunk for 2 min
            disabled = remote_disabled(self.config.disable_file)
            if disabled != self.disabled:
                self.disabled = disabled
                log.info("remote control %s", "OFF (remote.disabled)" if disabled else "on")
                await self.send(status_frame(self.remote_state()))
            if cmux is None:
                log.warning("cmux not found (set CMUX_BIN); retrying")
            else:
                items = await list_sessions(cmux)
                if items is not None:
                    workspaces = await list_workspaces(cmux)
                    if workspaces is not None:
                        self.workspaces = workspaces
                    items = join_titles(items, self.workspaces)
                started_before = len(self.control.started) if self.control else 0
                if self.control and self.control.started:
                    await self.control.check_trust()
                if items is not None and items != self.sessions:
                    self.sessions = items
                    log.info("sessions changed: %d", len(items))
                    await self.send(sessions_frame(self.sessions_for_hub()))
                elif self.control and (self.control.started or started_before):
                    await self.send(sessions_frame(self.sessions_for_hub()))
                if items is not None and self.workspaces is not None:
                    await self.refresh_sidebar(cmux)
            await asyncio.sleep(SESSIONS_POLL_SECONDS)

    # ---- connection --------------------------------------------------------

    async def run_forever(self) -> None:
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus

        if self.attachments and (n := self.attachments.cleanup_stale()):
            log.info("removed %d partial uploads from a previous run", n)
        poller = asyncio.create_task(self.poll_sessions_forever())
        projects = asyncio.create_task(self.poll_projects_forever())
        assert self.broker is not None
        hooks = HookServer(self.config.socket, self.broker)
        try:
            await hooks.start()
        except Exception as e:  # remote approvals are off, viewing still works
            log.error("hook socket failed: %s", e)
        loop = asyncio.get_running_loop()
        attempt = 0
        try:
            while True:
                opened_at: float | None = None
                try:
                    async with connect(
                        self.config.url,
                        additional_headers={"Authorization": f"Bearer {self.config.token}"},
                        user_agent_header=f"soda-runner/{VERSION}",
                        open_timeout=OPEN_TIMEOUT_SECONDS,
                        ping_interval=None,  # app-level ping: the hub answers it while hibernating
                        max_size=MAX_FRAME_BYTES,
                    ) as ws:
                        opened_at = loop.time()
                        log.info("connected")
                        await self.serve(ws)
                except InvalidStatus as e:
                    status = e.response.status_code
                    log.warning("hub refused the connection: HTTP %s%s", status,
                                " (check RUNNER_TOKEN)" if status == 401 else "")
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # network errors, closed connections, timeouts
                    log.warning("connection lost: %s", type(e).__name__)
                connected = None if opened_at is None else loop.time() - opened_at
                attempt = next_attempt(attempt, connected)
                delay = backoff_delay(max(attempt - 1, 0))
                log.info("reconnecting in %.1fs", delay)
                await asyncio.sleep(delay)
        finally:
            poller.cancel()
            projects.cancel()
            await hooks.close()

    async def serve(self, ws: Any) -> None:
        """One open connection: hello, sessions, then read/ping/tail until it drops."""
        self.ws = ws
        self.last_pong = asyncio.get_running_loop().time()
        try:
            await ws.send(hello(VERSION, self.remote_state()))
            if self.sessions is not None:
                await ws.send(sessions_frame(self.sessions_for_hub()))
            if self.projects is not None:
                await ws.send(projects_frame(self.projects))
            if self.sidebar_items is not None:
                await ws.send(workspaces_frame(self.sidebar_items))
            tasks = [asyncio.create_task(c) for c in (self.read(ws), self.ping(ws), self.tail_forever(),
                                                              self.catalog_forever())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    if t.exception():
                        raise t.exception()  # type: ignore[misc]
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self.ws = None
            self.subs.clear()  # the hub subscribes again after the next hello
            if self.media:
                self.media.cancel_all()  # nobody can ack chunks now
            if self.broker:
                self.broker.hub_lost()  # nobody can answer open asks now: deny them

    async def refresh_sidebar(self, cmux: str) -> None:
        trust = [st.workspace_ref for st in (self.control.started.values() if self.control else []) if st.needs_trust]
        try:
            items, took = await sidebar.snapshot(cmux, dict(self.workspaces or {}), self.sessions_for_hub(), trust)
        except Exception as e:  # noqa: BLE001 - the sidebar is a nicety; never stop the loop
            log.warning("sidebar snapshot failed: %s", type(e).__name__)
            return
        self.sidebar_seconds = took
        if items != self.sidebar_items:
            self.sidebar_items = items
            log.debug("workspaces changed: %d (%.2fs)", len(items), took)
            await self.send(workspaces_frame(items))

    async def send_strict(self, text: str) -> None:
        """Like send, but raises when there is no connection (permission asks fail closed)."""
        if self.ws is None:
            raise ConnectionError("hub not connected")
        await self.send(text)

    async def send(self, text: str) -> None:
        ws = self.ws
        if ws is None:
            return
        if len(text.encode("utf-8")) > MAX_FRAME_BYTES:
            log.error("dropping an oversized frame (%d bytes)", len(text))
            return
        await ws.send(text)

    async def read(self, ws: Any) -> None:
        loop = asyncio.get_running_loop()
        async for raw in ws:
            msg = parse_hub_message(raw)
            if msg is None:
                log.debug("ignoring an unexpected message")
                continue
            self.last_pong = loop.time()  # any message proves the link is alive
            if msg["type"] == "subscribe":
                await self.subscribe(msg["sessionId"], msg.get("since"))
            elif msg["type"] == "unsubscribe":
                if self.subs.pop(msg["sessionId"], None):
                    log.info("unsubscribed %s", msg["sessionId"])
            elif msg["type"] == "permission_decision":
                assert self.broker is not None
                found = self.broker.decide(msg["askId"], msg["allow"])
                await self.send(command_result(msg["reqId"], found, error=None if found else "ask_closed"))
            elif msg["type"] == "list_projects":
                if self._projects_wakeup:
                    self._projects_wakeup.set()
                await self.send(command_result(msg["reqId"], True))
            elif msg["type"] in ("send_message", "send_slash", "read_screen", "send_key", "create_project", "create_session", "trust_folder", "close_session"):
                asyncio.create_task(self.run_command(msg))
            elif msg["type"] == "history":
                asyncio.create_task(self.history(msg))
            elif msg["type"] == "catalog":
                if self.known(msg["sessionId"]):
                    asyncio.create_task(self.send_catalog(msg["sessionId"], fresh=True))
            elif msg["type"] == "attach_chunk":
                await self.run_attach(msg)  # in order, one at a time
            elif msg["type"] in ("attach_begin", "attach_end", "attach_abort"):
                asyncio.create_task(self.run_attach(msg))
            elif self.media and msg["type"] in ("fetch_media", "fetch_file"):
                self.media.start(msg)
            elif self.media and msg["type"] == "media_ack":
                self.media.ack(msg["reqId"], msg["index"])
            elif self.media and msg["type"] == "media_cancel":
                self.media.cancel(msg["reqId"])

    async def run_command(self, msg: dict[str, Any]) -> None:
        assert self.control is not None
        log.info("command %s", msg["type"])
        ok, data, error = await self.control.execute(msg)
        await self.send(command_result(msg["reqId"], ok, error=error, data=data))
        if ok and msg["type"] in ("create_project", "create_session", "trust_folder", "close_session"):
            await self.send(sessions_frame(self.sessions_for_hub()))
            if self._projects_wakeup:
                self._projects_wakeup.set()

    async def history(self, msg: dict[str, Any]) -> None:
        """An older page of a session's transcript, for the console that asked (never live frames)."""
        sid, req, before = msg["sessionId"], msg["reqId"], msg["beforeSeq"]
        started = time.monotonic()
        path = await asyncio.to_thread(self.transcript_of, sid) if self.known(sid) else None
        if path is None:
            log.info("history %s before=%d: no transcript", sid, before)
            frames = history_frames(sid, req, [], from_seq=1, to_seq=0, has_more=False, error="no_transcript")
        else:
            try:
                mapper = map_sidechain_lines if is_sub(sid) else map_lines
                page = await asyncio.to_thread(history_page, path, before, msg["limit"], mapper)
                frames = history_frames(sid, req, page.events, from_seq=page.from_seq, to_seq=page.to_seq,
                                        has_more=page.has_more)
                log.info("history %s before=%d → lines %d-%d, %d events, %d frames, %d bytes, more=%s, %.0f ms",
                         sid, before, page.from_seq, page.to_seq, len(page.events), len(frames),
                         sum(len(f) for f in frames), page.has_more, (time.monotonic() - started) * 1000)
            except Exception as e:  # noqa: BLE001 - the console must always get an answer
                log.warning("history %s before=%d failed: %s", sid, before, type(e).__name__)
                frames = history_frames(sid, req, [], from_seq=1, to_seq=0, has_more=True, error="read_failed")
        if self.ws is None:
            log.info("history %s before=%d: hub gone before the answer", sid, before)
        for frame in frames:
            await self.send(frame)

    async def run_attach(self, msg: dict[str, Any]) -> None:
        assert self.attachments is not None
        ok, data, error = await self.attachments.execute(msg)
        await self.send(command_result(msg["reqId"], ok, error=error, data=data))

    async def poll_projects_forever(self) -> None:
        self._projects_wakeup = asyncio.Event()
        while True:
            try:
                items = await scan_projects(self.config.roots, self.sessions_for_hub())
                if items != self.projects:
                    self.projects = list(items)
                    log.info("projects changed: %d", len(items))
                    await self.send(projects_frame(self.projects))
            except Exception as e:  # noqa: BLE001
                log.warning("project scan failed: %s", type(e).__name__)
            self._projects_wakeup.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._projects_wakeup.wait(), PROJECTS_POLL_SECONDS)

    async def ping(self, ws: Any) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(PING_SECONDS)
            if loop.time() - self.last_pong > PONG_TIMEOUT_SECONDS:
                log.warning("no pong for %.0fs; reconnecting", loop.time() - self.last_pong)
                await ws.close(code=4001, reason="pong timeout")
                return
            await ws.send(PING)

    # ---- transcripts -------------------------------------------------------

    def session_cwd(self, session_id: str) -> str | None:
        """The cwd cmux reports for a known session ("" when it has none), None when unknown."""
        for it in self.sessions_for_hub():
            if it.get("id") == session_id:
                return str(it.get("cwd") or "")
        return None

    def keep_index(self, session_id: str, index: MediaIndex) -> None:
        self.media_indexes.pop(session_id, None)
        self.media_indexes[session_id] = index
        for sid in list(self.media_indexes):
            if len(self.media_indexes) <= MAX_MEDIA_INDEXES:
                break
            if sid not in self.subs:
                del self.media_indexes[sid]

    async def media_index(self, session_id: str) -> MediaIndex | None:
        """The session's ref map; built from the whole transcript when there is none yet."""
        index = self.media_indexes.get(session_id)
        if index is not None:
            return index
        path = await asyncio.to_thread(find_transcript, session_id, self.projects_dir)
        if path is None:
            return None
        index = MediaIndex(path)
        await asyncio.to_thread(index.build)
        self.keep_index(session_id, index)
        return index

    def known(self, session_id: str) -> bool:
        """A listed session, or a sub-session (``<id>.agent.<agentId>``) of one."""
        parts = split_stream_id(session_id)
        return parts is not None and any(it.get("id") == parts[0] for it in self.sessions_for_hub())

    def transcript_of(self, session_id: str) -> Path | None:
        """The JSONL of a session, or of a subagent inside its parent's ``subagents/`` folder."""
        parts = split_stream_id(session_id)
        if parts is None:
            return None
        parent = find_transcript(parts[0], self.projects_dir)
        if parent is None or parts[1] is None:
            return parent
        return subagent_transcript(parent, parts[1])

    def starting(self, session_id: str) -> bool:
        return bool(self.control and session_id in self.control.started)

    async def subscribe(self, session_id: str, since: int | None) -> None:
        if not self.known(session_id):
            await self.send(unavailable(session_id, "unknown_session"))
            return
        sub = Subscription(session_id, since)
        self.subs[session_id] = sub  # a repeated subscribe restarts with the new since
        log.info("subscribed %s since=%s", session_id, since)
        if not is_sub(session_id):  # a sub-session is view-only: no slash menu
            await self.send_catalog(session_id)
        await self.start(sub)

    async def send_catalog(self, session_id: str, *, fresh: bool = False) -> None:
        """The session's slash commands and skills (cached per cwd for 60 s unless ``fresh``)."""
        assert self.control is not None
        cwd = self.control.session_cwd(session_id)
        try:
            items = await asyncio.to_thread(lambda: self.control.catalog.get(cwd, fresh=fresh))  # type: ignore[union-attr]
        except Exception as e:  # noqa: BLE001 - the menu is a nicety; the transcript matters
            log.warning("catalog scan failed: %s", type(e).__name__)
            return
        await self.send(catalog_frame(session_id, items))

    async def start(self, sub: Subscription) -> None:
        path = await asyncio.to_thread(self.transcript_of, sub.session_id)
        if path is None:
            if not sub.told_missing:
                sub.told_missing = True
                reason = "starting" if self.starting(sub.session_id) else "no_transcript"
                await self.send(unavailable(sub.session_id, reason))
            return
        tail = TranscriptTail(path, observer=sub.tasks)
        index = MediaIndex(path)

        def read() -> tuple[bool, list[dict[str, Any]], int]:
            reset, lines = tail.backlog(sub.since)
            # The backlog is only the last lines; the media ref map covers the whole file.
            index.build()
            # Every subscribe gets the current task snapshot, whatever window the backlog covers.
            events = map_lines(lines, is_sub(sub.session_id)) + [sub.due_tasks(tail.lines, time.monotonic(), force=True)]
            return reset, events, tail.lines

        reset, events, cursor = await asyncio.to_thread(read)
        if self.subs.get(sub.session_id) is not sub:
            return  # unsubscribed or replaced meanwhile
        sub.tail = tail
        self.keep_index(sub.session_id, index)
        for frame in transcript_frames(sub.session_id, events, cursor, reset=reset, backlog=True):
            await self.send(frame)

    async def catalog_forever(self) -> None:
        """Every CATALOG_RESEND_SECONDS: the catalog of each subscribed session again. (After a
        reconnect the hub subscribes again, and every subscribe sends one at once.)"""
        while True:
            await asyncio.sleep(CATALOG_RESEND_SECONDS)
            for sid in list(self.subs):
                if not is_sub(sid):
                    await self.send_catalog(sid)

    async def tail_forever(self) -> None:
        while True:
            await asyncio.sleep(TAIL_POLL_SECONDS)
            for sub in list(self.subs.values()):
                if sub.tail is None:
                    await self.start(sub)
                    continue
                tail = sub.tail

                def poll(tail: TranscriptTail = tail, sub: Subscription = sub) -> tuple[str, list[dict[str, Any]], int]:
                    status, lines = tail.poll()
                    events = map_lines(lines, is_sub(sub.session_id))
                    if status != "missing" and (snap := sub.due_tasks(tail.lines, time.monotonic(),
                                                                       force=status == "reset")):
                        events.append(snap)
                    return status, events, tail.lines

                status, events, cursor = await asyncio.to_thread(poll)
                if self.subs.get(sub.session_id) is not sub:
                    continue
                if status == "missing":
                    sub.tail, sub.since = None, cursor
                    continue
                if events or status == "reset":
                    for frame in transcript_frames(sub.session_id, events, cursor, reset=status == "reset"):
                        await self.send(frame)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="soda-runner", description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        config = load_config(args.config)
    except ConfigError as e:
        log.error("%s", e)
        return 78  # EX_CONFIG
    apply_cmux_password(config)
    log.info("soda-runner %s → %s (cmux password: %s)", VERSION, config.url,
             "set" if config.cmux_password else "not set")

    async def run() -> None:
        task = asyncio.create_task(Runner(config).run_forever())
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, task.cancel)
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(run())
    log.info("stopped")
    return 0
