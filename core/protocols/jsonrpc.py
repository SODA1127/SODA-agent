"""JSON-RPC 2.0 over newline-delimited stdio: the wire layer of soda-mcp,
the MCP client and soda-acp.

One frame = one JSON value + ``\\n``. ``json.dumps`` escapes newlines inside
strings, so a frame never contains a raw newline.

:class:`Peer` owns one connection:

- one reader thread: parses frames, runs request handlers, delivers
  responses to waiting :meth:`Peer.request` calls (correlated by id; unknown
  or late ids are dropped), passes notifications on;
- one writer thread fed by a queue: the only code that writes to the output
  stream, so frames never interleave;
- an inbound frame cap (default 4 MiB): a longer line closes the connection;
- an outbound queue cap (:data:`MAX_OUTBOUND_FRAMES`): when the other side
  stops reading and the queue fills, the connection is closed;
- a frame that the parser cannot handle (bad JSON, or nesting so deep that
  ``json.loads`` raises ``RecursionError``) gets a ``-32700`` parse error
  with id ``null`` and the connection stays open. Any other reader error
  closes the connection; ``on_close`` always runs.

Request handlers run on the reader thread. A handler that takes long (a
prompt turn) returns :data:`DEFER` and answers later with
:meth:`Peer.respond` from its own thread.
"""
from __future__ import annotations

import itertools
import json
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, BinaryIO

logger = logging.getLogger(__name__)

MAX_FRAME_BYTES = 4 * 1024 * 1024
MAX_OUTBOUND_FRAMES = 1000
CANCEL_POLL_S = 0.05

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class FrameTooLarge(ValueError):
    """An inbound line is longer than the frame cap."""


class JsonRpcError(Exception):
    """A JSON-RPC error: raised by handlers, and by :meth:`Peer.request`
    when the other side answers with an error."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"{message} ({code})")
        self.code = code
        self.message = message
        self.data = data

    def to_dict(self) -> dict:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.data is not None:
            err["data"] = self.data
        return err


class ConnectionClosed(Exception):
    """The connection closed before the answer arrived."""


class RequestTimeout(TimeoutError):
    """No answer before the deadline."""


class RequestCancelled(Exception):
    """The caller's cancel event was set while waiting."""


class _Defer:
    def __repr__(self) -> str:
        return "DEFER"


DEFER: Any = _Defer()
"""Returned by a request handler that will answer later with ``Peer.respond``."""


def _valid_id(value: Any) -> bool:
    """A string or integer id. ``bool`` is refused (``True == 1`` in Python)."""
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def encode(msg: dict) -> bytes:
    return (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def read_frame(stream: BinaryIO, max_bytes: int = MAX_FRAME_BYTES) -> bytes | None:
    """One line (with its ``\\n``), or None at EOF.

    Raises :class:`FrameTooLarge` when the line has more than ``max_bytes``
    bytes. At most ``max_bytes + 1`` bytes are read, so memory stays bounded.
    """
    line = stream.readline(max_bytes + 1)
    if not line:
        return None
    if len(line) > max_bytes:
        raise FrameTooLarge(f"frame too large (> {max_bytes} bytes)")
    return line


@dataclass
class Incoming:
    """An inbound request."""

    id: Any
    method: str
    params: Any


class _Slot:
    __slots__ = ("event", "result", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None


class Peer:
    """One JSON-RPC connection over a pair of byte streams."""

    def __init__(
        self,
        rfile: BinaryIO,
        wfile: BinaryIO,
        *,
        on_request: Callable[[Incoming], Any] | None = None,
        on_notification: Callable[[str, Any], Any] | None = None,
        on_close: Callable[[str], Any] | None = None,
        max_frame_bytes: int = MAX_FRAME_BYTES,
        name: str = "peer",
        close_output: bool = True,
    ) -> None:
        self.rfile = rfile
        self.wfile = wfile
        self.on_request = on_request
        self.on_notification = on_notification
        self.on_close = on_close
        self.max_frame_bytes = max_frame_bytes
        self.name = name
        self.close_output = close_output
        self.closed = False
        self.close_reason = ""
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._pending: dict[Any, _Slot] = {}
        self._out: queue.Queue[bytes | None] = queue.Queue(maxsize=MAX_OUTBOUND_FRAMES)
        self._reader = threading.Thread(target=self._read_loop, name=f"{name}-reader", daemon=True)
        self._writer = threading.Thread(target=self._write_loop, name=f"{name}-writer", daemon=True)
        self._closed_event = threading.Event()

    # ── lifecycle ────────────────────────────────────────────────────────

    def start(self) -> Peer:
        self._writer.start()
        self._reader.start()
        return self

    def close(self, reason: str = "closed") -> None:
        """Stop sending (frames already queued are still written), fail the
        pending requests. The reader thread ends at EOF of its stream."""
        self._shutdown(reason)

    def wait_closed(self, timeout: float | None = None) -> bool:
        return self._closed_event.wait(timeout)

    def join_writer(self, timeout: float | None = None) -> None:
        """Wait until every queued frame is written (after :meth:`close`)."""
        if self._writer.is_alive():
            self._writer.join(timeout)

    def _shutdown(self, reason: str) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            self.close_reason = reason
            pending, self._pending = self._pending, {}
        for slot in pending.values():
            slot.error = ConnectionClosed(reason)
            slot.event.set()
        try:
            self._out.put_nowait(None)
        except queue.Full:  # the other side stopped reading: drop what is queued
            while True:
                try:
                    self._out.get_nowait()
                except queue.Empty:
                    break
            try:
                self._out.put_nowait(None)
            except queue.Full:
                pass
        self._closed_event.set()
        logger.debug("[%s] connection closed: %s", self.name, reason)
        if self.on_close is not None:
            try:
                self.on_close(reason)
            except Exception:  # noqa: BLE001 — a callback bug must not break shutdown
                logger.warning("[%s] on_close failed", self.name, exc_info=True)

    # ── sending ──────────────────────────────────────────────────────────

    def _send(self, msg: dict) -> bool:
        if self.closed:
            return False
        try:
            data = encode(msg)
        except (TypeError, ValueError) as e:
            logger.error("[%s] could not encode %s: %s", self.name, msg.get("method") or "response", e)
            return False
        try:
            self._out.put_nowait(data)
        except queue.Full:
            logger.error("[%s] outbound queue full (%d frames): closing the connection",
                         self.name, MAX_OUTBOUND_FRAMES)
            self._shutdown(f"outbound queue full ({MAX_OUTBOUND_FRAMES} frames)")
            return False
        return True

    def respond(self, req_id: Any, result: Any) -> bool:
        return self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def respond_error(self, req_id: Any, error: JsonRpcError) -> bool:
        return self._send({"jsonrpc": "2.0", "id": req_id, "error": error.to_dict()})

    def notify(self, method: str, params: Any = None) -> bool:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        return self._send(msg)

    def request(self, method: str, params: Any = None, *, timeout: float,
                cancel: threading.Event | None = None) -> Any:
        """Send a request and wait for its answer.

        Raises :class:`JsonRpcError` (error answer), :class:`RequestTimeout`,
        :class:`RequestCancelled` (``cancel`` set) or :class:`ConnectionClosed`.
        A late answer after a timeout or cancel is dropped.
        """
        slot = _Slot()
        with self._lock:
            if self.closed:
                raise ConnectionClosed(self.close_reason)
            req_id = next(self._ids)
            self._pending[req_id] = slot
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        if not self._send(msg):
            self._drop(req_id)
            raise ConnectionClosed(self.close_reason or "could not send")
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                self._drop(req_id)
                if slot.event.is_set():
                    break
                raise RequestTimeout(f"{method}: no answer in {timeout:g}s")
            if slot.event.wait(min(left, CANCEL_POLL_S) if cancel is not None else left):
                break
            if cancel is not None and cancel.is_set():
                self._drop(req_id)
                raise RequestCancelled(method)
        if slot.error is not None:
            raise slot.error
        return slot.result

    def _drop(self, req_id: Any) -> None:
        with self._lock:
            self._pending.pop(req_id, None)

    def request_count_pending(self) -> int:
        with self._lock:
            return len(self._pending)

    # ── threads ──────────────────────────────────────────────────────────

    def _write_loop(self) -> None:
        while True:
            item = self._out.get()
            if item is None:
                break
            try:
                self.wfile.write(item)
                self.wfile.flush()
            except (OSError, ValueError) as e:
                self._shutdown(f"write failed: {e}")
                break
        if self.close_output:
            try:
                self.wfile.close()
            except (OSError, ValueError):
                pass

    def _read_loop(self) -> None:
        reason = "reader stopped"
        try:
            reason = self._read_frames()
        except BaseException as e:  # noqa: BLE001 — never die silently
            logger.exception("[%s] reader failed", self.name)
            reason = f"reader failed: {type(e).__name__}: {e}"
        finally:
            self._shutdown(reason)

    def _read_frames(self) -> str:
        """Read until EOF or a fatal error; returns the close reason."""
        while True:
            try:
                frame = read_frame(self.rfile, self.max_frame_bytes)
            except FrameTooLarge as e:
                logger.error("[%s] %s: closing the connection", self.name, e)
                return str(e)
            except (OSError, ValueError) as e:
                return f"read failed: {e}"
            if frame is None:
                return "eof"
            if not frame.strip():
                continue
            try:
                msg = json.loads(frame)
            except (ValueError, UnicodeDecodeError, RecursionError) as e:
                # RecursionError: nesting deeper than the parser's stack
                detail = "nesting too deep" if isinstance(e, RecursionError) else str(e)[:200]
                self.respond_error(None, JsonRpcError(PARSE_ERROR, f"parse error: {detail}"))
                continue
            except Exception as e:  # noqa: BLE001 — any parser failure is a parse error
                self.respond_error(None, JsonRpcError(PARSE_ERROR, f"parse error: {type(e).__name__}"))
                continue
            try:
                self._dispatch(msg)
            except Exception:  # noqa: BLE001 — one bad frame must not kill the reader
                logger.exception("[%s] dispatch failed", self.name)

    def _dispatch(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            self.respond_error(None, JsonRpcError(INVALID_REQUEST, "expected a JSON object (batches are not supported)"))
            return
        method = msg.get("method")
        if isinstance(method, str):
            if "id" not in msg:
                self._notification(method, msg.get("params"))
                return
            req_id = msg["id"]
            if not (req_id is None or _valid_id(req_id)):
                self.respond_error(None, JsonRpcError(INVALID_REQUEST, "id must be a string or a number"))
                return
            self._request(Incoming(req_id, method, msg.get("params")))
            return
        if "id" in msg and ("result" in msg or "error" in msg):
            self._response(msg)
            return
        self.respond_error(msg.get("id") if _valid_id(msg.get("id")) else None,
                           JsonRpcError(INVALID_REQUEST, "not a request, notification or response"))

    def _request(self, req: Incoming) -> None:
        if self.on_request is None:
            self.respond_error(req.id, JsonRpcError(METHOD_NOT_FOUND, f"method not found: {req.method}"))
            return
        try:
            result = self.on_request(req)
        except JsonRpcError as e:
            self.respond_error(req.id, e)
            return
        except Exception as e:  # noqa: BLE001 — handler bug → internal error, not a dead reader
            logger.exception("[%s] handler for %s failed", self.name, req.method)
            self.respond_error(req.id, JsonRpcError(INTERNAL_ERROR, f"internal error: {type(e).__name__}"))
            return
        if result is not DEFER:
            self.respond(req.id, result)

    def _notification(self, method: str, params: Any) -> None:
        if self.on_notification is None:
            return
        try:
            self.on_notification(method, params)
        except Exception:  # noqa: BLE001
            logger.exception("[%s] notification handler for %s failed", self.name, method)

    def _response(self, msg: dict) -> None:
        req_id = msg["id"]
        with self._lock:
            # bool is an int in Python: id true must not match pending id 1
            slot = self._pending.pop(req_id, None) if _valid_id(req_id) else None
        if slot is None:
            logger.debug("[%s] dropping answer for unknown or late id %r", self.name, req_id)
            return
        if "error" in msg:
            err = msg["error"] if isinstance(msg["error"], dict) else {}
            code = err.get("code") if isinstance(err.get("code"), int) else INTERNAL_ERROR
            slot.error = JsonRpcError(code, str(err.get("message", "error")), err.get("data"))
        else:
            slot.result = msg["result"]
        slot.event.set()
