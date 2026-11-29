"""Folder trust: screen parsing (synthetic dumps), key commands, and the trust/close commands."""

import asyncio
import json
import os

import pytest

from sodarun.control import parse_message_result
from sodarun.remote import RemoteError
from sodarun.trust import (
    close_workspace_argv, list_surfaces_argv, parse_single_terminal_surface, parse_trust_screen, path_matches,
    read_screen_argv, send_key_argv,
)
from test_runner_remote import make_control, root, run  # noqa: F401  (root is a fixture)

SURFACE = "DD44CAD8-8719-4BA1-9E27-712F7C13B645"
WS = "workspace:77"


def dialog(path: str, pointer: str = "no", *, shell_prefix: bool = True, wrap: int | None = None) -> str:
    """A screen dump shaped like the dialog seen in the smoke test (Claude Code 2.1.332)."""
    no, yes = ("❯ No, exit", "  Yes, I trust this folder") if pointer == "no" else ("  No, exit", "❯ Yes, I trust this folder")
    shown = path if wrap is None else f"{path[:wrap]}\n {path[wrap:]}"
    head = " leekijung  ~/Documents/git/x   main  /tmp/state/launch/x/run.sh\n\n" if shell_prefix else ""
    return (
        f"{head}{'─' * 80}\n Accessing workspace:\n\n {shown}\n\n"
        " Quick safety check: Is this a project you created or one you trust? (Like your own code, a well-known open "
        "source project, or work from your team). If not, take a moment to review what's in this folder first.\n\n"
        " Claude Code'll be able to read, edit, and execute files here.\n\n Security guide\n\n"
        f" {no}\n {yes}\n\n Enter to confirm · Esc to cancel\n"
    )


# ---- screen parsing -------------------------------------------------------------------

def test_parses_the_dialog_as_seen():
    s = parse_trust_screen(dialog("/Users/me/Documents/git/soda-smoke-0c6213"))
    assert s.showing and s.path == "/Users/me/Documents/git/soda-smoke-0c6213"
    assert s.highlighted == "no" and s.yes_below_no
    assert parse_trust_screen(dialog("/a/b", "yes")).highlighted == "yes"


def test_wrapped_path_is_joined():
    long = "/Users/me/Documents/git/" + "a-very-long-project-name-" * 6
    assert parse_trust_screen(dialog(long, wrap=60)).path == long


@pytest.mark.parametrize("screen", [
    "",
    "❯ pong\n\n> ",                                          # Claude already running: gone
    " leekijung  ~/x  claude\nzsh: command not found\n",    # shell only
    dialog("/a").replace("Yes, I trust this folder", "Yes"),  # option text changed: not this dialog
    dialog("/a").replace("Enter to confirm · Esc to cancel", ""),
    dialog("/a").replace(" Quick safety check", " Something else"),
])
def test_not_the_dialog(screen):
    assert not parse_trust_screen(screen).showing


def test_two_pointers_or_none_is_unclear():
    s = dialog("/a").replace("  Yes, I trust", "❯ Yes, I trust")
    assert parse_trust_screen(s).highlighted is None
    s = dialog("/a").replace("❯ No, exit", "  No, exit")
    assert parse_trust_screen(s).highlighted is None


def test_the_last_dialog_on_screen_counts():
    s = dialog("/old/path") + "\n\n" + dialog("/new/path", "yes", shell_prefix=False)
    assert parse_trust_screen(s).path == "/new/path"


def test_path_matching():
    assert path_matches("/Users/me/git/a", "/Users/me/git/a", home="/Users/me")
    assert path_matches("~/git/a", "/Users/me/git/a", home="/Users/me")
    for shown in ("/Users/me/git/a/b", "/Users/me/git", "/Users/me/git/ab", "", "~/git/b"):
        assert not path_matches(shown, "/Users/me/git/a", home="/Users/me")


# ---- command building (argv only) ----------------------------------------------------------

def test_key_and_screen_argv_name_one_surface():
    assert send_key_argv("/c", WS, SURFACE, "enter") == ["/c", "send-key", "--workspace", WS, "--surface", SURFACE, "--", "enter"]
    assert send_key_argv("/c", WS, SURFACE, "down")[-1] == "down"
    for bad in ("y", "ctrl+c", "enter; rm", "\n"):
        with pytest.raises(ValueError):
            send_key_argv("/c", WS, SURFACE, bad)
    for bad_surface in ("", "-x", "$(id)", "a b"):
        with pytest.raises(RemoteError):
            send_key_argv("/c", WS, bad_surface, "enter")
    for bad_ws in ("", "workspace:x", "1; rm", "-w"):
        with pytest.raises(RemoteError):
            read_screen_argv("/c", bad_ws, SURFACE)
    assert read_screen_argv("/c", WS, SURFACE)[1:] == ["read-screen", "--workspace", WS, "--surface", SURFACE, "--lines", "60"]
    assert close_workspace_argv("/c", "093203B7-9489-4A66-B072-D711C778D835")[-1] == "--force"
    assert list_surfaces_argv("/c", WS)[-1] == "--json"


def test_single_terminal_surface():
    one = json.dumps({"surfaces": [{"id": SURFACE, "type": "terminal"}]})
    assert parse_single_terminal_surface(one) == SURFACE
    for bad in ({"surfaces": []}, {"surfaces": [{"id": SURFACE, "type": "terminal"}, {"id": "B", "type": "terminal"}]},
                {"surfaces": [{"id": SURFACE, "type": "browser"}]}):
        with pytest.raises(RemoteError):
            parse_single_terminal_surface(json.dumps(bad))


def test_message_result_from_cmux_json():
    mid = "6cfcbbe0-dced-4e3a-9ab3-486f5d77e20e"
    # Shape of `cmux agent message --json`: the stored message plus recipient fields.
    out = json.dumps({"id": mid, "state": "queued", "body": "secret text", "sender_name": "SODA 콘솔",
                      "recipient_workspace_title": "w", "recipient_surface_ref": "surface:4", "recipient_has_agent": True})
    assert parse_message_result(out) == {"messageId": mid, "state": "queued"}
    assert parse_message_result(json.dumps({"message": {"id": "msg-1", "state": "delivered"}})) == {
        "messageId": "msg-1", "state": "delivered"}
    # Odd values are dropped, not passed on.
    assert parse_message_result(json.dumps({"id": "../x y", "state": "weird"})) == {}
    assert parse_message_result(json.dumps({"id": 5, "state": ["queued"]})) == {}
    assert parse_message_result("[1, 2]") == {}


def test_message_result_fallback_without_json():
    mid = "f6225366-48d0-4b5c-b62f-489041191c1b"
    assert parse_message_result(f"Queued message {mid} for w (surface:4).\n") == {"messageId": mid}
    assert parse_message_result("OK") == {}
    assert parse_message_result("") == {}


# ---- trust_folder / close_session -----------------------------------------------------------

def new_session(tmp_path, root, screens, *, enter_ok=True):
    surfaces = (0, json.dumps({"surfaces": [{"id": SURFACE, "type": "terminal"}]}), "")
    ctl, fake, cfg = make_control(tmp_path, root, results={
        "list-pane-surfaces": surfaces, "read-screen": screens, "send-key": (0 if enter_ok else 1, "OK", ""),
    })

    async def no_sleep(_s):
        return None

    ctl.sleep = no_sleep
    ok, data, _ = run(ctl.execute({"type": "create_session", "reqId": "r" * 8, "projectPath": str(root / "alpha"), "prompt": "p"}))
    assert ok
    sid = data["sessionId"]
    ctl.started[sid].needs_trust = True
    return ctl, fake, cfg, sid


def keys(fake):
    return [c["argv"][-1] for c in fake.calls if c["argv"][1] == "send-key"]


def trust(ctl, sid):
    return run(ctl.execute({"type": "trust_folder", "reqId": "r" * 8, "sessionId": sid}))


def test_trust_moves_to_yes_then_one_enter(tmp_path, root):
    cwd = os.path.realpath(root / "alpha")
    gone = (0, "❯ \n  ? for shortcuts\n", "")
    ctl, fake, cfg, sid = new_session(tmp_path, root, [(0, dialog(cwd), ""), (0, dialog(cwd, "yes"), ""), (0, dialog(cwd, "yes"), ""), gone])
    ok, data, err = trust(ctl, sid)
    assert (ok, err) == (True, None) and data == {"sessionId": sid, "trusted": True}
    assert keys(fake) == ["down", "enter"]
    for c in fake.calls:
        if c["argv"][1] in ("send-key", "read-screen"):
            assert c["argv"][c["argv"].index("--surface") + 1] == SURFACE  # never the focused surface
    assert not ctl.started[sid].needs_trust
    audit = [json.loads(line) for line in cfg.audit_log.read_text().splitlines()]
    assert audit[-1]["command"] == "trust_folder" and audit[-1]["result"] == "ok"


def test_trust_with_yes_already_selected_sends_only_enter(tmp_path, root):
    cwd = os.path.realpath(root / "alpha")
    ctl, fake, _, sid = new_session(tmp_path, root, [(0, dialog(cwd, "yes"), ""), (0, "> ready", "")])
    assert trust(ctl, sid)[0] and keys(fake) == ["enter"]


@pytest.mark.parametrize("screens, code", [
    ([(0, dialog("/somewhere/else"), "")], "trust_path_mismatch"),
    ([(0, "❯ \n  ? for shortcuts\n", "")], "trust_prompt_gone"),
    ([(0, dialog("{cwd}").replace("❯ No, exit", "  No, exit"), "")], "trust_option_unclear"),
    ([(0, dialog("{cwd}"), ""), (0, dialog("/other"), "")], "trust_prompt_changed"),
    ([(1, "", "boom")], "cmux_failed"),
])
def test_trust_refuses_without_pressing(tmp_path, root, screens, code):
    cwd = os.path.realpath(root / "alpha")
    screens = [(c, out.replace("{cwd}", cwd), e) for c, out, e in screens]
    ctl, fake, _, sid = new_session(tmp_path, root, screens)
    ok, _data, err = trust(ctl, sid)
    assert not ok and err == code
    assert "enter" not in keys(fake)


def test_trust_reports_a_prompt_that_stays(tmp_path, root):
    cwd = os.path.realpath(root / "alpha")
    ctl, fake, _, sid = new_session(tmp_path, root, [(0, dialog(cwd, "yes"), "")])
    assert trust(ctl, sid)[2] == "trust_still_showing"
    assert keys(fake) == ["enter"]  # exactly one Enter, no retry


def test_trust_and_close_only_for_runner_sessions(tmp_path, root):
    cwd = os.path.realpath(root / "alpha")
    ctl, fake, cfg, sid = new_session(tmp_path, root, [(0, dialog(cwd), "")])
    other = "30e0516d-b86d-4f49-b045-35a9a3405911"  # a session the user started by hand
    assert trust(ctl, other)[2] == "not_runner_session"
    assert run(ctl.execute({"type": "close_session", "reqId": "r" * 8, "sessionId": other}))[2] == "not_runner_session"
    ctl.started[sid].needs_trust = False
    assert trust(ctl, sid)[2] == "not_trust_pending"
    cfg.disable_file.write_text("")
    assert run(ctl.execute({"type": "close_session", "reqId": "r" * 8, "sessionId": sid}))[2] == "remote_disabled"
    cfg.disable_file.unlink()
    ok, data, _ = run(ctl.execute({"type": "close_session", "reqId": "r" * 8, "sessionId": sid}))
    assert ok and data == {"sessionId": sid, "closed": True}
    assert fake.calls[-1]["argv"][1:] == ["close-workspace", "--workspace", "workspace:77", "--force"]
    assert keys(fake) == []
    assert run(ctl.execute({"type": "close_session", "reqId": "r" * 8, "sessionId": sid}))[2] == "not_runner_session"


def test_created_sessions_survive_a_restart(tmp_path, root):
    cwd = os.path.realpath(root / "alpha")
    ctl, _fake, cfg, sid = new_session(tmp_path, root, [(0, dialog(cwd), "")])
    ctl2, fake2, _ = make_control(tmp_path, root)
    assert ctl2.is_created(sid)
    assert oct(os.stat(cfg.state_dir / "created.json").st_mode & 0o777) == "0o600"
    assert run(ctl2.execute({"type": "close_session", "reqId": "r" * 8, "sessionId": sid}))[0]


# ---- automatic trust for a project the runner just created ------------------------------------

def new_project(tmp_path, root, screens):
    surfaces = (0, json.dumps({"surfaces": [{"id": SURFACE, "type": "terminal"}]}), "")
    ctl, fake, cfg = make_control(tmp_path, root, results={
        "list-pane-surfaces": surfaces, "read-screen": screens, "send-key": (0, "OK", ""),
    })

    async def no_sleep(_s):
        return None

    ctl.sleep = no_sleep
    ok, data, _ = run(ctl.execute({"type": "create_project", "reqId": "r" * 8, "name": "fresh", "initPrompt": "go"}))
    assert ok
    return ctl, fake, cfg, data["session"]["sessionId"]


def test_new_project_session_answers_its_own_trust_prompt(tmp_path, root):
    cwd = os.path.realpath(root / "fresh")
    gone = (0, "❯ \n  ? for shortcuts\n", "")
    ctl, fake, cfg, sid = new_project(tmp_path, root, [(0, dialog(cwd), ""), (0, dialog(cwd), ""),
                                                       (0, dialog(cwd, "yes"), ""), gone])
    st = ctl.started[sid]
    assert run(ctl.check_trust(now=st.created + 10)) is True
    assert keys(fake) == ["down", "enter"] and not st.needs_trust and not st.auto_trust
    audit = [json.loads(line) for line in cfg.audit_log.read_text().splitlines()]
    assert audit[-1]["command"] == "trust_folder" and audit[-1]["result"] == "ok" and "auto" in audit[-1]["detail"]


def test_auto_trust_tries_once_and_never_for_another_folder(tmp_path, root):
    ctl, fake, cfg, sid = new_project(tmp_path, root, [(0, dialog("/Users/someone"), "")])
    st = ctl.started[sid]
    run(ctl.check_trust(now=st.created + 10))
    assert keys(fake) == [] and st.needs_trust and not st.auto_trust  # left for the console button
    run(ctl.check_trust(now=st.created + 20))
    assert keys(fake) == []
    audit = [json.loads(line) for line in cfg.audit_log.read_text().splitlines()]
    assert audit[-1]["result"] == "refused" and "trust_path_mismatch" in audit[-1]["detail"]


def test_auto_trust_waits_while_remote_control_is_off(tmp_path, root):
    cwd = os.path.realpath(root / "fresh")
    ctl, fake, cfg, sid = new_project(tmp_path, root, [(0, dialog(cwd), "")])
    cfg.disable_file.write_text("")
    st = ctl.started[sid]
    run(ctl.check_trust(now=st.created + 10))
    assert keys(fake) == [] and st.needs_trust and not st.auto_trust  # "off" also drops the queued answer
    cfg.disable_file.unlink()
    run(ctl.check_trust(now=st.created + 20))
    assert keys(fake) == []


def test_turning_remote_off_mid_answer_stops_the_keys(tmp_path, root):
    cwd = os.path.realpath(root / "fresh")
    ctl, fake, cfg, sid = new_project(tmp_path, root, [(0, dialog(cwd), "")])
    real_key = ctl._key

    async def key_then_off(cmux, st, key):
        await real_key(cmux, st, key)
        cfg.disable_file.write_text("")
    ctl._key = key_then_off
    run(ctl.check_trust(now=ctl.started[sid].created + 10))
    assert keys(fake) == ["down"]  # no Enter after remote went off


def test_button_and_automatic_answer_never_overlap(tmp_path, root):
    cwd = os.path.realpath(root / "fresh")
    ctl, fake, _cfg, sid = new_project(tmp_path, root, [(0, dialog(cwd), "")])
    ctl.started[sid].needs_trust = True
    ctl._trusting.add(sid)
    assert trust(ctl, sid)[2] == "trust_busy" and keys(fake) == []


def test_an_unexpected_error_in_automatic_trust_keeps_the_poller_alive(tmp_path, root):
    cwd = os.path.realpath(root / "fresh")
    ctl, _fake, cfg, sid = new_project(tmp_path, root, [(0, dialog(cwd), "")])

    async def boom(_sid):
        raise OSError("cmux moved")
    ctl.trust_folder = boom
    assert run(ctl.check_trust(now=ctl.started[sid].created + 10)) is True
    assert json.loads(cfg.audit_log.read_text().splitlines()[-1])["result"] == "error"
