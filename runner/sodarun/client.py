"""The runner loop: one outbound WebSocket to the RunnerHub Durable Object.

View-only (phase a): the hub can ask for a session's transcript and nothing
else. There is no command that runs anything on this Mac.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import VERSION
from .backoff import backoff_delay, next_attempt
from .config import DEFAULT_CONFIG_PATH, ConfigError, RunnerConfig, load_config
from .protocol import (
    MAX_FRAME_BYTES, PING, hello, parse_hub_message, sessions_frame, transcript_frames, unavailable,
)
from .sessions import SessionItem, join_titles, list_sessions, list_workspaces, resolve_cmux
from .tail import TranscriptTail
from .transcript import find_transcript, map_raw_line

log = logging.getLogger("soda-runner")

SESSIONS_POLL_SECONDS = 5.0
TAIL_POLL_SECONDS = 1.0
PING_SECONDS = 30.0
PONG_TIMEOUT_SECONDS = 75.0
OPEN_TIMEOUT_SECONDS = 20.0


def map_lines(lines: list[tuple[int, bytes]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for seq, raw in lines:
        events.extend(map_raw_line(seq, raw))
    return events


@dataclass
class Subscription:
    session_id: str
    since: int | None
    tail: TranscriptTail | None = None
    told_missing: bool = False


@dataclass
class Runner:
    config: RunnerConfig
    projects_dir: Path | None = None
    sessions: list[SessionItem] | None = None
    workspaces: dict[str, Any] | None = None  # last good `cmux workspace list` (titles only)
    subs: dict[str, Subscription] = field(default_factory=dict)
    ws: Any = None
    last_pong: float = 0.0

    # ---- local state, independent of the connection ------------------------

    async def poll_sessions_forever(self) -> None:
        cmux: str | None = None
        while True:
            cmux = cmux or resolve_cmux()
            if cmux is None:
                log.warning("cmux not found (set CMUX_BIN); retrying")
            else:
                items = await list_sessions(cmux)
                if items is not None:
                    workspaces = await list_workspaces(cmux)
                    if workspaces is not None:
                        self.workspaces = workspaces
                    items = join_titles(items, self.workspaces)
                if items is not None and items != self.sessions:
                    self.sessions = items
                    log.info("sessions changed: %d", len(items))
                    await self.send(sessions_frame(list(items)))
            await asyncio.sleep(SESSIONS_POLL_SECONDS)

    # ---- connection --------------------------------------------------------

    async def run_forever(self) -> None:
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus

        poller = asyncio.create_task(self.poll_sessions_forever())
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

    async def serve(self, ws: Any) -> None:
        """One open connection: hello, sessions, then read/ping/tail until it drops."""
        self.ws = ws
        self.last_pong = asyncio.get_running_loop().time()
        try:
            await ws.send(hello(VERSION))
            if self.sessions is not None:
                await ws.send(sessions_frame(list(self.sessions)))
            tasks = [asyncio.create_task(c) for c in (self.read(ws), self.ping(ws), self.tail_forever())]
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

    def known(self, session_id: str) -> bool:
        return any(it.get("id") == session_id for it in self.sessions or [])

    async def subscribe(self, session_id: str, since: int | None) -> None:
        if not self.known(session_id):
            await self.send(unavailable(session_id, "unknown_session"))
            return
        sub = Subscription(session_id, since)
        self.subs[session_id] = sub  # a repeated subscribe restarts with the new since
        log.info("subscribed %s since=%s", session_id, since)
        await self.start(sub)

    async def start(self, sub: Subscription) -> None:
        path = await asyncio.to_thread(find_transcript, sub.session_id, self.projects_dir)
        if path is None:
            if not sub.told_missing:
                sub.told_missing = True
                await self.send(unavailable(sub.session_id, "no_transcript"))
            return
        tail = TranscriptTail(path)

        def read() -> tuple[bool, list[dict[str, Any]], int]:
            reset, lines = tail.backlog(sub.since)
            return reset, map_lines(lines), tail.lines

        reset, events, cursor = await asyncio.to_thread(read)
        if self.subs.get(sub.session_id) is not sub:
            return  # unsubscribed or replaced meanwhile
        sub.tail = tail
        for frame in transcript_frames(sub.session_id, events, cursor, reset=reset, backlog=True):
            await self.send(frame)

    async def tail_forever(self) -> None:
        while True:
            await asyncio.sleep(TAIL_POLL_SECONDS)
            for sub in list(self.subs.values()):
                if sub.tail is None:
                    await self.start(sub)
                    continue
                tail = sub.tail

                def poll(tail: TranscriptTail = tail) -> tuple[str, list[dict[str, Any]], int]:
                    status, lines = tail.poll()
                    return status, map_lines(lines), tail.lines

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
    log.info("soda-runner %s → %s", VERSION, config.url)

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
