"""Media: refs in the mapper, the ref map, fetch checks, downscale argv, chunk framing and the sha.

Every transcript here is synthetic (shaped like Claude Code lines); no real content.
"""

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path

import pytest

from sodarun import media as media_mod
from sodarun.media import (
    CHUNK_BYTES, DOWNSCALE_SIDE, WINDOW, MediaIndex, MediaRefused, MediaServer, Payload, Transfer,
    ffmpeg_poster_argv, image_size, needs_downscale, open_media_file, preview_dirs, sips_downscale_argv, sniff_media,
)
from sodarun.mediarefs import find_paths, normalize_path, path_ref
from sodarun.protocol import parse_hub_message
from sodarun.remote import AuditLog
from sodarun.transcript import map_line, media_targets

TS = "2026-11-26T09:00:00.000Z"
SID = "30e0516d-b86d-4f49-b045-35a9a3405911"
PNG_1x1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
MP4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2mp41" + b"\x00" * 64


def user(content, **extra):
    return {"type": "user", "timestamp": TS, "message": {"role": "user", "content": content}, **extra}


def assistant(*blocks):
    return {"type": "assistant", "timestamp": TS, "message": {"role": "assistant", "content": list(blocks)}}


def img(data: bytes = PNG_1x1, mime="image/png"):
    return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(data).decode()}}


def media(events):
    return [e for e in events if e["kind"] == "media"]


# ---- mapper --------------------------------------------------------------------------------

def test_inline_image_in_tool_result_follows_the_result():
    line = user([{"type": "tool_result", "tool_use_id": "toolu_1", "content": [img()]}],
                toolUseResult={"type": "image", "file": {"base64": "…", "type": "image/png"}})
    ev = map_line(7, line)
    assert [e["kind"] for e in ev] == ["tool_result", "media"]
    assert ev[0]["text"] == "[이미지]"
    assert ev[1] == {"kind": "media", "ref": "7:0", "mime": "image/png", "source": "inline", "role": "assistant",
                     "toolId": "toolu_1", "seq": 7, "sub": 1, "ts": TS}
    assert "data" not in json.dumps(ev)  # never bytes


def test_nested_tool_result_content_counts_depth_first():
    nested = {"type": "tool_result", "tool_use_id": "toolu_2", "content": [
        {"type": "text", "text": "two shots"},
        {"type": "tool_result", "content": [img(), {"type": "text", "text": "x"}]},
        img(mime="image/jpeg"),
    ]}
    line = user([img(), nested])
    refs = [(e["ref"], e["mime"], e["role"]) for e in media(map_line(3, line))]
    assert refs == [("3:0", "image/png", "user"), ("3:1", "image/png", "assistant"), ("3:2", "image/jpeg", "assistant")]
    assert [r for r, _ in media_targets(3, line)] == ["3:0", "3:1", "3:2"]


def test_paths_in_read_input_bash_command_bash_output_and_text():
    read = assistant({"type": "tool_use", "id": "toolu_r", "name": "Read", "input": {"file_path": "/Users/me/shots/a b.png"}})
    ev = map_line(1, read)
    assert [e["kind"] for e in ev] == ["tool_call", "media"]
    assert ev[1]["ref"] == path_ref("/Users/me/shots/a b.png")
    assert ev[1] | {} == {**ev[1], "mime": "image/png", "source": "file", "name": "a b.png", "toolId": "toolu_r"}

    bash = assistant({"type": "tool_use", "id": "toolu_b", "name": "Bash",
                      "input": {"command": "ffmpeg -i /tmp/in.mov -vf scale=640:-1 ~/Movies/out.mp4"}})
    names = [(e["name"], e["mime"]) for e in media(map_line(2, bash))]
    assert names == [("in.mov", "video/quicktime"), ("out.mp4", "video/mp4")]

    out = user([{"type": "tool_result", "tool_use_id": "toolu_b", "content": "saved /private/tmp/shot-1.webm\n"}],
               toolUseResult={"stdout": "saved /private/tmp/shot-1.webm\n", "stderr": ""})
    assert [e["name"] for e in media(map_line(3, out))] == ["shot-1.webm"]
    # A Read of a text file that lists image names is not media (no `stdout` in toolUseResult).
    text_read = user([{"type": "tool_result", "tool_use_id": "toolu_r", "content": "![x](/Users/me/a.png)"}],
                     toolUseResult={"type": "text", "file": {"filePath": "/Users/me/README.md"}})
    assert media(map_line(4, text_read)) == []

    say = assistant({"type": "text", "text": "스크린샷: `/Users/me/shots/dark.PNG` 과 \"/Users/me/My Clips/demo.mov\""})
    ev = map_line(5, say)
    assert [e["kind"] for e in ev] == ["message", "media", "media"]
    assert [e["name"] for e in ev[1:]] == ["dark.PNG", "demo.mov"]


def test_path_finder_edges():
    home = os.path.expanduser("~")
    assert find_paths("see ~/Desktop/x.jpg") == [f"{home}/Desktop/x.jpg"]
    assert find_paths("https://example.com/a.png file:///x/b.png") == []
    assert find_paths("/a/b.png.bak /a/c.pngs relative/d.png") == []
    assert find_paths("/a/../b/./c.gif, /b/c.gif") == ["/b/c.gif"]
    assert find_paths("'/x/space name.heic'") == ["/x/space name.heic"]
    assert find_paths("파일: `~/Movies/Reel/새 쇼츠 1/Exports/얼음 성질.mp4` 입니다") == [
        f"{home}/Movies/Reel/새 쇼츠 1/Exports/얼음 성질.mp4"]
    assert find_paths("폴더 `~/Movies/Reel/Exports/` 와 `코드 a.png`") == []
    assert normalize_path("//double/x.png") == "/double/x.png"
    assert normalize_path("x.png") is None and normalize_path("/x.txt") is None


def test_dedup_once_per_path_per_line_and_cap():
    line = assistant({"type": "text", "text": "/a/x.png and again /a/x.png"},
                     {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "open /a/x.png"}})
    assert len(media(map_line(1, line))) == 1
    many = assistant({"type": "text", "text": " ".join(f"/a/{i}.png" for i in range(20))})
    assert len(media(map_line(1, many))) == 8


def test_refs_stay_stable_across_replay(tmp_path):
    lines = [
        user("이거 봐"),
        assistant({"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"file_path": "/tmp/s.png"}}),
        user([{"type": "tool_result", "tool_use_id": "toolu_1", "content": [img()]}]),
        assistant({"type": "text", "text": "녹화: /tmp/rec.mp4"}),
    ]
    first = [e["ref"] for i, ln in enumerate(lines, 1) for e in media(map_line(i, ln))]
    again = [e["ref"] for i, ln in enumerate(json.loads(json.dumps(lines)), 1) for e in media(map_line(i, ln))]
    assert first == again == [path_ref("/tmp/s.png"), "3:0", path_ref("/tmp/rec.mp4")]
    f = tmp_path / "t.jsonl"
    f.write_text("".join(json.dumps(ln) + "\n" for ln in lines))
    index = MediaIndex(f)
    index.build()
    assert sorted(index.targets) == sorted(first)
    index.build()  # a rebuild (re-subscribe) gives the same map
    assert sorted(index.targets) == sorted(first)


# ---- the ref map ---------------------------------------------------------------------------

def test_index_tops_up_and_reads_inline_bytes_again(tmp_path):
    f = tmp_path / "t.jsonl"
    f.write_text(json.dumps(user("hi")) + "\n")
    index = MediaIndex(f)
    index.build()
    assert index.targets == {}
    with open(f, "a") as fh:
        fh.write(json.dumps(user([{"type": "tool_result", "tool_use_id": "t", "content": [img()]}])) + "\n")
        fh.write('{"type":"user","message":{"content":[')  # partial line: not yet
    t = index.lookup("2:0")
    assert t is not None and t.kind == "inline" and index.inline_bytes(2, 0) == PNG_1x1
    assert index.lookup("3:0") is None
    f.write_text(json.dumps(user("replaced")) + "\n")  # truncated: scanned again, the image is gone
    os.utime(f)
    assert index.lookup("2:0") is None or index.inline_bytes(2, 0) is None


# ---- fetch checks --------------------------------------------------------------------------

class Harness:
    def __init__(self, tmp_path: Path, *, cwd: Path, roots: list[str], lines: list[dict], run=None,
                 sips=None, ffmpeg=None, disabled=False):
        self.frames: list[dict] = []
        self.transcript = tmp_path / "t.jsonl"
        self.transcript.write_text("".join(json.dumps(ln) + "\n" for ln in lines))
        self.index = MediaIndex(self.transcript)
        self.index.build()
        self.audit = tmp_path / "audit.jsonl"
        disable = tmp_path / "remote.disabled"
        if disabled:
            disable.write_text("")

        async def send(text: str) -> None:
            msg = json.loads(text)
            self.frames.append(msg)
            if msg["type"] == "media_chunk":  # the console acks each chunk
                self.server.ack(msg["reqId"], msg["index"])

        async def index_for(_sid):
            return self.index

        async def no_run(argv, timeout=0):
            raise AssertionError(f"unexpected tool run: {argv}")

        self.server = MediaServer(send=send, index_for=index_for, session_cwd=lambda s: str(cwd) if s == SID else None,
                                  roots=lambda: roots, disable_file=disable, audit=AuditLog(self.audit),
                                  run=run or no_run, sips=sips, ffmpeg=ffmpeg, preview_extra=())

    def fetch(self, ref: str, variant: str | None = None) -> list[dict]:
        self.frames.clear()
        msg = {"type": "fetch_media", "reqId": "r" * 12, "sessionId": SID, "ref": ref}
        if variant:
            msg["variant"] = variant
        asyncio.run(self.server.fetch(msg))
        return list(self.frames)

    def error(self, ref: str) -> str | None:
        frames = self.fetch(ref)
        return frames[-1].get("reason") if frames[-1]["type"] == "media_error" else None


def assemble(frames: list[dict]) -> bytes:
    begin, *chunks, end = frames
    assert begin["type"] == "media_begin" and end["type"] == "media_end"
    assert [c["index"] for c in chunks] == list(range(len(chunks)))
    data = b"".join(base64.b64decode(c["data"]) for c in chunks)
    assert len(data) == begin["size"] and hashlib.sha256(data).hexdigest() == end["sha256"]
    return data


def mention(*paths: str) -> dict:
    return assistant({"type": "text", "text": " ".join(paths)})


@pytest.fixture
def place(tmp_path):
    root = tmp_path / "git"
    (root / "proj").mkdir(parents=True)
    return root


def test_a_referenced_file_and_an_inline_image_are_served(tmp_path, place):
    shot = place / "proj" / "shot.png"
    shot.write_bytes(PNG_1x1)
    lines = [mention(str(shot)), user([{"type": "tool_result", "tool_use_id": "t", "content": [img()]}])]
    h = Harness(tmp_path, cwd=place / "proj", roots=[str(place)], lines=lines)
    assert assemble(h.fetch(path_ref(str(shot)))) == PNG_1x1
    assert assemble(h.fetch("2:0")) == PNG_1x1
    audit = [json.loads(x) for x in h.audit.read_text().splitlines()]
    assert [(a["target"], a["result"]) for a in audit] == [(path_ref(str(shot)), "ok"), ("2:0", "ok")]
    assert "mime=image/png size=" in audit[0]["detail"] and str(shot) not in h.audit.read_text()


def test_every_refusal(tmp_path, place):
    proj = place / "proj"
    real = proj / "real.png"
    real.write_bytes(PNG_1x1)
    unreferenced = proj / "unreferenced.png"
    unreferenced.write_bytes(PNG_1x1)
    link = proj / "link.png"
    link.symlink_to(real)
    outside = tmp_path / "elsewhere" / "o.png"
    outside.parent.mkdir()
    outside.write_bytes(PNG_1x1)
    fake = proj / "fake.png"
    fake.write_bytes(b"#!/bin/sh\necho not an image\n")
    video_named_png = proj / "v.png"
    video_named_png.write_bytes(MP4)
    big = proj / "big.png"
    with open(big, "wb") as f:  # sparse: 21 MB, PNG magic
        f.write(PNG_1x1)
        f.truncate(21 * 1024 * 1024)
    ssh = proj / ".ssh" / "id.png"  # inside the cwd, still refused
    ssh.parent.mkdir()
    ssh.write_bytes(PNG_1x1)
    folder = proj / "dir.png"
    folder.mkdir()
    paths = [real, link, outside, fake, video_named_png, big, ssh, folder, proj / "missing.png"]
    h = Harness(tmp_path, cwd=proj, roots=[str(place)], lines=[mention(*map(str, paths[:5])), mention(*map(str, paths[5:]))])
    assert h.error(path_ref(str(unreferenced))) == "unknown_ref"  # a real, allowed file: not in the map
    assert h.error("9:0") == "unknown_ref"
    assert h.error(path_ref(str(link))) == "symlink"
    assert h.error(path_ref(str(outside))) == "outside_roots"
    assert h.error(path_ref(str(fake))) == "bad_type"
    assert h.error(path_ref(str(video_named_png))) == "bad_type"
    assert h.error(path_ref(str(big))) == "too_large"
    assert h.error(path_ref(str(ssh))) == "sensitive"
    assert h.error(path_ref(str(folder))) == "not_regular"
    assert h.error(path_ref(str(proj / "missing.png"))) == "not_found"
    assert assemble(h.fetch(path_ref(str(real)))) == PNG_1x1
    results = [json.loads(x)["result"] for x in h.audit.read_text().splitlines()]
    assert results.count("refused") == 10 and results[-1] == "ok"


def test_unknown_session_and_remote_disabled(tmp_path, place):
    shot = place / "proj" / "s.png"
    shot.write_bytes(PNG_1x1)
    lines = [mention(str(shot)), user([img()])]
    h = Harness(tmp_path, cwd=place / "proj", roots=[str(place)], lines=lines, disabled=True)
    assert h.error(path_ref(str(shot))) == "remote_disabled"  # files stay on the Mac
    assert assemble(h.fetch("2:0")) == PNG_1x1  # the transcript's own image is still viewable
    frames = []

    async def send(t):
        frames.append(json.loads(t))
    h.server.send = send
    asyncio.run(h.server.fetch({"type": "fetch_media", "reqId": "q" * 12, "sessionId": "other-session-x", "ref": "2:0"}))
    assert frames[-1] == {"type": "media_error", "reqId": "q" * 12, "reason": "unknown_session"}


def test_open_media_file_checks_on_its_own(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "a.webm").write_bytes(b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x84webm" + b"\x00" * 32)
    f = open_media_file(str(d / "a.webm"), preview_dirs([str(d)], None, extras=()))
    assert f.sniffed.mime == "video/webm"
    f.close()
    with pytest.raises(MediaRefused) as e:
        open_media_file(str(d / "a.webm"), preview_dirs([str(tmp_path / "other")], None, extras=()))
    assert e.value.code == "outside_roots"
    with pytest.raises(MediaRefused):
        open_media_file(str(d), preview_dirs([str(d)], None, extras=()))  # the root itself, and no media extension


# ---- downscale and poster ------------------------------------------------------------------

def png_header(w: int, h: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + w.to_bytes(4, "big") + h.to_bytes(4, "big") + b"\x08\x06\x00\x00\x00"


def test_sizes_and_when_to_downscale():
    assert image_size(png_header(3000, 1000)) == (3000, 1000)
    assert image_size(b"GIF89a" + (640).to_bytes(2, "little") + (480).to_bytes(2, "little")) == (640, 480)
    jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xc0\x00\x11\x08" \
           + (900).to_bytes(2, "big") + (1200).to_bytes(2, "big") + b"\x03"
    assert image_size(jpeg) == (1200, 900)
    assert not needs_downscale(500_000, "image/png", (2048, 100))
    assert needs_downscale(500_000, "image/png", (2049, 100))
    assert needs_downscale(1_600_000, "image/jpeg", (800, 600))
    assert needs_downscale(10, "image/heic", None)


def test_downscale_and_poster_argv():
    assert sips_downscale_argv("/usr/bin/sips", Path("/t/in.png"), Path("/t/out.jpg"), resize=True) == [
        "/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "80", "-Z", str(DOWNSCALE_SIDE),
        "/t/in.png", "--out", "/t/out.jpg"]
    assert "-Z" not in sips_downscale_argv("/usr/bin/sips", Path("/t/in.heic"), Path("/t/o.jpg"), resize=False)
    argv = ffmpeg_poster_argv("/opt/homebrew/bin/ffmpeg", Path("/x/v.mp4"), Path("/t/p.jpg"))
    assert argv[0] == "/opt/homebrew/bin/ffmpeg" and argv[argv.index("-i") + 1] == "/x/v.mp4"
    assert argv[-1] == "/t/p.jpg" and "-frames:v" in argv and all(isinstance(a, str) for a in argv)


def test_a_big_image_goes_through_sips_into_a_temp_file(tmp_path, place):
    shot = place / "proj" / "huge.png"
    shot.write_bytes(png_header(4000, 3000) + b"\x00" * 64)
    calls = []

    async def fake_run(argv, timeout=0):
        calls.append((argv, timeout))
        Path(argv[-1]).write_bytes(b"\xff\xd8\xff\xe0small-jpeg")
        return 0, "", ""

    h = Harness(tmp_path, cwd=place / "proj", roots=[str(place)], lines=[mention(str(shot))], run=fake_run,
                sips="/usr/bin/sips")
    frames = h.fetch(path_ref(str(shot)))
    assert frames[0]["mime"] == "image/jpeg" and assemble(frames) == b"\xff\xd8\xff\xe0small-jpeg"
    (argv, timeout), = calls
    assert argv[:8] == ["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "80", "-Z"]
    assert timeout > 0 and str(shot) not in argv  # sips reads a private copy, never the original path
    assert not Path(argv[-1]).parent.exists()  # temp dir removed


def test_poster_without_ffmpeg_degrades(tmp_path, place):
    clip = place / "proj" / "c.mp4"
    clip.write_bytes(MP4)
    h = Harness(tmp_path, cwd=place / "proj", roots=[str(place)], lines=[mention(str(clip))])
    frames = h.fetch(path_ref(str(clip)), "poster")
    assert frames == [{"type": "media_error", "reqId": "r" * 12, "reason": "no_poster"}]
    assert assemble(h.fetch(path_ref(str(clip)))) == MP4  # the video itself still streams


# ---- chunk framing -------------------------------------------------------------------------

def test_chunks_are_512k_with_a_window_and_a_sha():
    data = os.urandom(CHUNK_BYTES * 6 + 123)
    frames: list[dict] = []
    in_flight: list[int] = []

    async def scenario():
        server = MediaServer(send=None, index_for=None, session_cwd=None, roots=list, disable_file=Path("/nope"),
                             audit=AuditLog(Path("/dev/null")), run=None)
        t = Transfer("req-123456")
        server.transfers[t.req] = t

        async def send(text):
            msg = json.loads(text)
            frames.append(msg)
            if msg["type"] == "media_chunk":
                in_flight.append(msg["index"] - t.acked)
                asyncio.get_running_loop().call_later(0.001, server.ack, t.req, msg["index"])
        server.send = send
        await server.stream(t, "p:" + "0" * 16, Payload(mime="video/mp4", size=len(data), data=data))

    asyncio.run(scenario())
    assert assemble(frames) == data
    chunks = [f for f in frames if f["type"] == "media_chunk"]
    assert len(chunks) == 7 and all(len(base64.b64decode(c["data"])) <= CHUNK_BYTES for c in chunks)
    assert all(len(json.dumps(c)) < 1024 * 1024 for c in chunks)
    assert max(in_flight) <= WINDOW


def test_no_acks_times_out(tmp_path):
    async def scenario():
        frames = []

        async def send(text):
            frames.append(json.loads(text))
        server = MediaServer(send=send, index_for=None, session_cwd=None, roots=list, disable_file=Path("/nope"),
                             audit=AuditLog(tmp_path / "a.jsonl"), run=None, ack_timeout=0.05)
        with pytest.raises(MediaRefused) as e:
            await server.stream(Transfer("req-123456"), "1:0", Payload("image/png", CHUNK_BYTES * 10, data=b"\x00" * CHUNK_BYTES * 10))
        return frames, e.value.code

    frames, code = asyncio.run(scenario())
    assert code == "timeout" and len([f for f in frames if f["type"] == "media_chunk"]) == WINDOW


def test_cancel_stops_a_transfer(tmp_path, place):
    clip = place / "proj" / "big.mp4"
    clip.write_bytes(MP4 + os.urandom(CHUNK_BYTES * 8))
    h = Harness(tmp_path, cwd=place / "proj", roots=[str(place)], lines=[mention(str(clip))])
    sent = []

    async def send(text):  # never acks
        sent.append(json.loads(text))

    async def scenario():
        h.server.send = send
        h.server.start({"type": "fetch_media", "reqId": "c" * 12, "sessionId": SID, "ref": path_ref(str(clip))})
        for _ in range(100):
            await asyncio.sleep(0.01)
            if len(sent) >= WINDOW + 1:
                break
        h.server.cancel("c" * 12)
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert h.server.transfers == {}
    assert json.loads(h.audit.read_text().splitlines()[-1])["result"] == "cancelled"


def test_protocol_parses_media_messages():
    ok = parse_hub_message(json.dumps({"type": "fetch_media", "reqId": "abcdef123456", "sessionId": SID, "ref": "12:0"}))
    assert ok == {"type": "fetch_media", "reqId": "abcdef123456", "sessionId": SID, "ref": "12:0"}
    poster = parse_hub_message(json.dumps({"type": "fetch_media", "reqId": "abcdef123456", "sessionId": SID,
                                           "ref": "p:0123456789abcdef", "variant": "poster"}))
    assert poster["variant"] == "poster"
    for bad in ({"ref": "/etc/passwd"}, {"ref": "p:xyz"}, {"variant": "raw"}, {"sessionId": "../x"}):
        msg = {"type": "fetch_media", "reqId": "abcdef123456", "sessionId": SID, "ref": "1:0", **bad}
        assert parse_hub_message(json.dumps(msg)) is None
    assert parse_hub_message('{"type":"media_ack","reqId":"abcdef123456","index":3}')["index"] == 3
    assert parse_hub_message('{"type":"media_ack","reqId":"abcdef123456","index":-1}') is None
    assert parse_hub_message('{"type":"media_cancel","reqId":"abcdef123456"}') == {"type": "media_cancel",
                                                                                   "reqId": "abcdef123456"}


def test_sniff_media_adds_webm():
    assert sniff_media(b"\x1a\x45\xdf\xa3\x01\x00\x00\x00\x00\x00\x00\x1f\x42\x82\x84webm").mime == "video/webm"
    assert sniff_media(b"\x1a\x45\xdf\xa3\x01\x00\x00\x00\x42\x82\x88matroska") is None
    assert media_mod.sniff_media(PNG_1x1).family == "image"


def test_index_finds_a_name_with_spaces(tmp_path):
    """The chat shows ``/x/새 폴더/눈 오는 날.mp4``; the index must know its ref too (was unknown_ref)."""
    from sodarun.media import MediaIndex
    t = tmp_path / "t.jsonl"
    line = assistant({"type": "text", "text": '저장: "/x/새 폴더/눈 오는 날.mp4"'})
    t.write_text(json.dumps(line, ensure_ascii=False) + "\n")
    index = MediaIndex(t)
    index.build()
    hit = index.lookup(path_ref("/x/새 폴더/눈 오는 날.mp4"))
    assert hit is not None and hit.path == "/x/새 폴더/눈 오는 날.mp4"
