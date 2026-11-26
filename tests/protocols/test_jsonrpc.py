"""JSON-RPC 2.0 framing and the Peer (request correlation, writer thread)."""
from __future__ import annotations

import io
import json
import os
import threading
import time

import pytest

from core.protocols.jsonrpc import (
    DEFER,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    ConnectionClosed,
    FrameTooLarge,
    JsonRpcError,
    Peer,
    RequestCancelled,
    RequestTimeout,
    encode,
    read_frame,
)


def test_read_frame_lines_and_eof():
    buf = io.BytesIO(b'{"a":1}\n{"b":2}\n')
    assert read_frame(buf, 100) == b'{"a":1}\n'
    assert read_frame(buf, 100) == b'{"b":2}\n'
    assert read_frame(buf, 100) is None


def test_read_frame_too_large():
    buf = io.BytesIO(b"x" * 50 + b"\n")
    with pytest.raises(FrameTooLarge):
        read_frame(buf, 20)


def test_read_frame_exactly_at_cap_is_ok():
    buf = io.BytesIO(b"x" * 19 + b"\n")
    assert read_frame(buf, 20) == b"x" * 19 + b"\n"


def test_encode_is_one_line():
    data = encode({"jsonrpc": "2.0", "method": "m", "params": {"t": "a\nb"}})
    assert data.endswith(b"\n") and data.count(b"\n") == 1
    assert json.loads(data)["params"]["t"] == "a\nb"


class Pipe:
    """A one-direction byte pipe with file objects for both ends."""

    def __init__(self) -> None:
        r, w = os.pipe()
        self.r = os.fdopen(r, "rb", buffering=0)
        self.w = os.fdopen(w, "wb", buffering=0)


def _pair(on_request_a=None, on_request_b=None, on_notification_b=None, **kw):
    ab, ba = Pipe(), Pipe()
    a = Peer(ba.r, ab.w, on_request=on_request_a, name="a", **kw)
    b = Peer(ab.r, ba.w, on_request=on_request_b, on_notification=on_notification_b, name="b", **kw)
    a.start()
    b.start()
    return a, b, (ab, ba)


def _close(*peers):
    for p in peers:
        p.close()


def test_request_response_roundtrip():
    a, b, _ = _pair(on_request_b=lambda req: {"echo": req.params, "method": req.method})
    try:
        assert a.request("ping", {"x": 1}, timeout=2) == {"echo": {"x": 1}, "method": "ping"}
    finally:
        _close(a, b)


def test_error_response_and_method_not_found():
    def handler(req):
        if req.method == "boom":
            raise JsonRpcError(-32001, "custom", {"k": 1})
        raise JsonRpcError(METHOD_NOT_FOUND, f"method not found: {req.method}")

    a, b, _ = _pair(on_request_b=handler)
    try:
        with pytest.raises(JsonRpcError) as e:
            a.request("boom", {}, timeout=2)
        assert e.value.code == -32001 and e.value.data == {"k": 1}
        with pytest.raises(JsonRpcError) as e:
            a.request("nope", {}, timeout=2)
        assert e.value.code == METHOD_NOT_FOUND
    finally:
        _close(a, b)


def test_handler_exception_is_internal_error():
    def handler(req):
        raise RuntimeError("bug")

    a, b, _ = _pair(on_request_b=handler)
    try:
        with pytest.raises(JsonRpcError) as e:
            a.request("x", {}, timeout=2)
        assert e.value.code == -32603
    finally:
        _close(a, b)


def test_deferred_response():
    held = {}

    def handler(req):
        held["req"] = req
        return DEFER

    a, b, _ = _pair(on_request_b=handler)
    try:
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", a.request("slow", {}, timeout=3)))
        t.start()
        deadline = time.monotonic() + 2
        while "req" not in held and time.monotonic() < deadline:
            time.sleep(0.01)
        b.respond(held["req"].id, {"done": True})
        t.join(3)
        assert out["r"] == {"done": True}
    finally:
        _close(a, b)


def test_request_timeout_and_late_reply_ignored():
    held = {}

    def handler(req):
        held["req"] = req
        return DEFER

    a, b, _ = _pair(on_request_b=handler)
    try:
        with pytest.raises(RequestTimeout):
            a.request("slow", {}, timeout=0.2)
        b.respond(held["req"].id, {"late": True})  # unknown id now: ignored
        assert a.request_count_pending() == 0
        b2 = {}
        # the connection still works
        held.clear()
        t = threading.Thread(target=lambda: b2.setdefault("r", a.request("again", {}, timeout=3)))
        t.start()
        deadline = time.monotonic() + 2
        while "req" not in held and time.monotonic() < deadline:
            time.sleep(0.01)
        b.respond(held["req"].id, 7)
        t.join(3)
        assert b2["r"] == 7
    finally:
        _close(a, b)


def test_request_cancel_event():
    a, b, _ = _pair(on_request_b=lambda req: DEFER)
    try:
        cancel = threading.Event()
        threading.Timer(0.1, cancel.set).start()
        with pytest.raises(RequestCancelled):
            a.request("slow", {}, timeout=5, cancel=cancel)
    finally:
        _close(a, b)


def test_notifications_delivered():
    got = []
    a, b, _ = _pair(on_notification_b=lambda method, params: got.append((method, params)))
    try:
        a.notify("note", {"n": 1})
        deadline = time.monotonic() + 2
        while not got and time.monotonic() < deadline:
            time.sleep(0.01)
        assert got == [("note", {"n": 1})]
    finally:
        _close(a, b)


def test_parse_error_gets_error_reply():
    ab, ba = Pipe(), Pipe()
    b = Peer(ab.r, ba.w, on_request=lambda req: 1, name="b")
    b.start()
    try:
        ab.w.write(b"{not json\n")
        line = ba.r.readline()
        msg = json.loads(line)
        assert msg["error"]["code"] == PARSE_ERROR and msg["id"] is None
    finally:
        b.close()


def test_oversized_frame_closes_peer():
    closed = threading.Event()
    ab, ba = Pipe(), Pipe()
    b = Peer(ab.r, ba.w, on_request=lambda req: 1, name="b", max_frame_bytes=64,
             on_close=lambda reason: closed.set())
    b.start()
    try:
        ab.w.write(b'{"jsonrpc":"2.0","id":1,"method":"x","params":"' + b"y" * 200 + b'"}\n')
        assert closed.wait(2)
        assert b.closed
        assert "too large" in b.close_reason
    finally:
        b.close()


def test_peer_close_fails_pending_requests():
    a, b, (ab, ba) = _pair(on_request_b=lambda req: DEFER)
    try:
        out = {}

        def call():
            try:
                a.request("x", {}, timeout=5)
            except ConnectionClosed as e:
                out["err"] = e

        t = threading.Thread(target=call)
        t.start()
        time.sleep(0.1)
        b.close()
        ba.w.close()  # EOF on a's input
        t.join(3)
        assert isinstance(out.get("err"), ConnectionClosed)
    finally:
        _close(a, b)


# ── C3: a frame that breaks the parser must not kill the reader ──────────

def _readline(f, timeout: float = 3.0) -> bytes:
    import select

    ready, _, _ = select.select([f], [], [], timeout)
    assert ready, "no answer: the reader thread is dead"
    return f.readline()


def test_deep_nesting_is_a_parse_error_and_the_reader_lives():
    ab, ba = Pipe(), Pipe()
    closed = []
    b = Peer(ab.r, ba.w, on_request=lambda req: {"ok": 1}, name="b", on_close=closed.append)
    b.start()
    try:
        ab.w.write(b"[" * 200_000 + b"\n")
        msg = json.loads(_readline(ba.r))
        assert msg["error"]["code"] == PARSE_ERROR and msg["id"] is None
        ab.w.write(b'{"jsonrpc":"2.0","id":5,"method":"ping"}\n')
        assert json.loads(_readline(ba.r)) == {"jsonrpc": "2.0", "id": 5, "result": {"ok": 1}}
        ab.w.close()
        assert b.wait_closed(2) and closed == ["eof"]
    finally:
        b.close()


class _BrokenStream:
    def readline(self, size: int = -1) -> bytes:
        raise RuntimeError("boom")


def test_unexpected_reader_error_still_closes():
    closed = threading.Event()
    out = Pipe()
    b = Peer(_BrokenStream(), out.w, name="b", on_close=lambda reason: closed.set())
    b.start()
    assert closed.wait(2)
    assert b.closed and "boom" in b.close_reason


def test_bool_id_does_not_match_a_pending_request():
    ab, ba = Pipe(), Pipe()
    a = Peer(ba.r, ab.w, name="a")
    a.start()
    try:
        out = {}

        def call():
            try:
                out["result"] = a.request("x", timeout=1)
            except RequestTimeout as e:
                out["err"] = e

        t = threading.Thread(target=call)
        t.start()
        json.loads(ab.r.readline())  # the request, id 1
        ba.w.write(b'{"jsonrpc":"2.0","id":true,"result":"forged"}\n')
        t.join(3)
        assert "result" not in out and isinstance(out.get("err"), RequestTimeout)
    finally:
        a.close()


class _StuckWriter:
    """A sink whose write blocks until released: the other side stopped reading."""

    def __init__(self) -> None:
        self.release = threading.Event()

    def write(self, data: bytes) -> int:
        self.release.wait(10)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


def test_outbound_queue_is_capped():
    from core.protocols.jsonrpc import MAX_OUTBOUND_FRAMES

    assert MAX_OUTBOUND_FRAMES == 1000
    src = Pipe()
    sink = _StuckWriter()
    closed = threading.Event()
    p = Peer(src.r, sink, name="p", on_close=lambda reason: closed.set())
    p.start()
    try:
        sent = 0
        for _ in range(MAX_OUTBOUND_FRAMES + 50):
            if not p.notify("n", {"x": 1}):
                break
            sent += 1
        assert closed.wait(2)
        assert p.closed and "queue" in p.close_reason
        assert sent <= MAX_OUTBOUND_FRAMES + 1
        assert not p.notify("n")
    finally:
        sink.release.set()
        src.w.close()
        p.close()
