"""Background task tracking. Lines are synthetic, shaped like Claude Code 2.x transcript lines."""

import json
from datetime import datetime, timedelta, timezone

from sodarun.redact import REDACTED
from sodarun.tail import TranscriptTail
from sodarun.tasks import DESCRIPTION_CHARS, TASKS_SUB, TaskTracker, short_description

T0 = datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)


def at(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def now(minutes: float) -> float:
    return (T0 + timedelta(minutes=minutes)).timestamp()


def launch(tid, name="Agent", minutes=0, **inp):
    return {"type": "assistant", "timestamp": at(minutes), "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": tid, "name": name, "input": inp}]}}


def result(tid, text, minutes=0, error=False, **extra):
    return {"type": "user", "timestamp": at(minutes), "toolUseResult": extra, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": text}], "is_error": error}]}}


def note(task_id, tool_use, status, summary, report="secret report text"):
    return (f"<task-notification>\n<task-id>{task_id}</task-id>\n<tool-use-id>{tool_use}</tool-use-id>\n"
            f"<output-file>/tmp/x.output</output-file>\n<status>{status}</status>\n<summary>{summary}</summary>\n"
            f"<result>{report}</result>\n</task-notification>")


def queued(text, minutes):
    return {"type": "queue-operation", "operation": "enqueue", "timestamp": at(minutes), "content": text}


def delivered(text, minutes):
    return {"type": "attachment", "timestamp": at(minutes), "attachment": {
        "type": "queued_command", "commandMode": "task-notification", "prompt": text,
        "origin": {"kind": "task-notification", "producer": "session-task"}}}


def turn(text, minutes):
    return {"type": "user", "timestamp": at(minutes), "origin": {"kind": "task-notification"},
            "message": {"role": "user", "content": text}}


def bg_agent(tid, agent_id, desc, minutes=0, subagent="general-purpose"):
    return [
        launch(tid, minutes=minutes, description=desc, prompt="PRIVATE PROMPT", subagent_type=subagent,
               run_in_background="true"),
        result(tid, f"Async agent launched successfully.\nagentId: {agent_id} (internal ID)", minutes,
               status="async_launched", agentId=agent_id, isAsync=True, prompt="PRIVATE PROMPT"),
    ]


def feed(tracker, lines):
    return [tracker.feed_raw(json.dumps(o).encode()) for o in lines]


def test_launch_is_running_with_description_and_type():
    t = TaskTracker()
    changed = feed(t, bg_agent("toolu_a1", "a0123456789abcdef", "Implement Phase 1 tool layer"))
    assert changed == [True, True]  # the result names the agent (its transcript)
    assert t.snapshot(now(2)) == [{"id": "toolu_a1", "kind": "agent", "description": "Implement Phase 1 tool layer",
                                   "subagentType": "general-purpose", "startedAt": at(0), "status": "running",
                                   "agentId": "a0123456789abcdef"}]


def test_notification_completes_and_fails():
    t = TaskTracker()
    feed(t, bg_agent("toolu_a1", "a0000000000000001", "First"))
    feed(t, bg_agent("toolu_a2", "a0000000000000002", "Second", minutes=1))
    feed(t, [queued(note("a0000000000000001", "toolu_a1", "completed", 'Agent "First" finished'), 5)])
    feed(t, [turn(note("a0000000000000002", "toolu_a2", "failed", 'Agent "Second" failed'), 6)])
    snap = {i["id"]: i for i in t.snapshot(now(7))}
    assert snap["toolu_a1"]["status"] == "completed" and snap["toolu_a1"]["endedAt"] == at(5)
    assert snap["toolu_a2"]["status"] == "failed" and snap["toolu_a2"]["endedAt"] == at(6)
    # Finished tasks drop out of snapshots after a while; they stay in the tracker.
    assert t.snapshot(now(60)) == [] and len(t.all()) == 2


def test_never_sends_prompt_or_report():
    t = TaskTracker()
    feed(t, bg_agent("toolu_a1", "a0000000000000001", "Desc"))
    feed(t, [delivered(note("a0000000000000001", "toolu_a1", "completed", 'Agent "Desc" finished'), 1)])
    text = json.dumps(t.event(9, now(2)))
    assert "PRIVATE PROMPT" not in text and "secret report" not in text


def test_foreground_agent_has_no_row():
    t = TaskTracker()
    changed = feed(t, [launch("toolu_f1", description="Look around", prompt="p", subagent_type="Explore"),
                       result("toolu_f1", "Here is my report …", 1)])
    assert changed == [False, False] and t.snapshot(now(1)) == []


def test_foreground_agent_moved_to_background_gets_a_row():
    t = TaskTracker()
    feed(t, [launch("toolu_f1", description="Long run", prompt="p"),
             result("toolu_f1", "Async agent launched successfully.\nagentId: a00000000000000ff", 1)])
    assert [(i["id"], i["status"]) for i in t.snapshot(now(1))] == [("toolu_f1", "running")]
    feed(t, [queued(note("a00000000000000ff", "toolu_f1", "completed", 'Agent "Long run" finished'), 3)])
    assert t.snapshot(now(3))[0]["status"] == "completed"


def test_replay_is_idempotent_and_duplicates_apply_once():
    lines = bg_agent("toolu_a1", "a0000000000000001", "One") + [
        queued(note("a0000000000000001", "toolu_a1", "completed", 'Agent "One" finished'), 4),
        delivered(note("a0000000000000001", "toolu_a1", "completed", 'Agent "One" finished'), 5),
        turn(note("a0000000000000001", "toolu_a1", "completed", 'Agent "One" finished'), 6),
    ]
    t = TaskTracker()
    changed = feed(t, lines)
    assert changed == [True, True, True, False, False]
    first = t.snapshot(now(7))
    assert first[0]["endedAt"] == at(4)  # the first sighting wins
    t.reset()
    feed(t, lines)
    assert t.snapshot(now(7)) == first


def test_resumed_agent_runs_again_and_completes_again():
    t = TaskTracker()
    feed(t, bg_agent("toolu_a1", "a0000000000000001", "One"))
    feed(t, [queued(note("a0000000000000001", "toolu_a1", "completed", 'Agent "One" finished'), 2)])
    feed(t, [launch("toolu_s1", "SendMessage", 3, to="a0000000000000001", message="more"),
             result("toolu_s1", '{"success":true,"message":"Resuming agent"}', 3, success=True,
                    resumedAgentId="a0000000000000001")])
    assert [(i["status"], i["startedAt"]) for i in t.snapshot(now(4))] == [("running", at(3))]
    feed(t, [queued(note("a0000000000000001", "toolu_s1", "completed", 'Agent "One" finished'), 8)])
    assert t.snapshot(now(9))[0]["status"] == "completed" and len(t.all()) == 1


def test_background_bash_and_unknown_launch():
    t = TaskTracker()
    feed(t, [launch("toolu_b1", "Bash", command="npm run dev -- --token=abc123", run_in_background=True),
             result("toolu_b1", "Command running in background with ID: bx1y2z3. Output is being written to: /tmp/o",
                    backgroundTaskId="bx1y2z3"),
             launch("toolu_b2", "Bash", command="ls")])  # a foreground shell: no row
    snap = t.snapshot(now(1))
    assert [(i["kind"], i["status"]) for i in snap] == [("bash", "running")]
    assert snap[0]["description"] == f"npm run dev -- --token={REDACTED}"
    feed(t, [queued(note("bx1y2z3", "toolu_b1", "failed", 'Background command "dev" failed with exit code 1'), 2),
             # Launched before this file starts (or by a call we do not follow).
             queued(note("bq9", "toolu_old", "completed",
                         'Background command "Build site &amp;&amp; deploy" completed (exit code 0)'), 2)])
    snap = {i["id"]: i for i in t.snapshot(now(3))}
    assert snap["toolu_b1"]["status"] == "failed"
    assert snap["toolu_old"] == {"id": "toolu_old", "kind": "bash", "description": "Build site && deploy",
                                 "startedAt": at(2),
                                 "status": "completed", "endedAt": at(2)}


def test_workflow_and_stop_hook_feedback():
    t = TaskTracker()
    feed(t, [launch("toolu_w1", "Workflow", description="Nightly review"),
             turn("<task-notification>\n<summary>Stop hook feedback</summary>\n</task-notification>", 1)])
    assert [(i["kind"], i["description"], i["status"]) for i in t.snapshot(now(1))] == [
        ("workflow", "Nightly review", "running")]


def test_missing_notification_goes_stale_after_6h():
    t = TaskTracker()
    feed(t, bg_agent("toolu_a1", "a0000000000000001", "Forgotten"))
    assert t.snapshot(now(5 * 60))[0]["status"] == "running"
    assert t.snapshot(now(6 * 60 + 1)) == []


def test_description_is_redacted_and_capped():
    d = short_description("deploy with sk-ant-abcdefghijklmnop " + "x" * 300)
    assert REDACTED in d and "sk-ant" not in d and len(d) == DESCRIPTION_CHARS and d.endswith("…")
    assert short_description("  two\n lines ") == "two lines"


def test_snapshot_when_the_backlog_is_only_the_tail(tmp_path):
    """The console gets the last 200 lines; the tracker still sees the whole file."""
    p = tmp_path / "s.jsonl"
    early = bg_agent("toolu_a1", "a0000000000000001", "Early agent")
    filler = [{"type": "assistant", "timestamp": at(1), "message": {"role": "assistant", "content": [
        {"type": "text", "text": f"line {i}"}]}} for i in range(400)]
    p.write_text("".join(json.dumps(o) + "\n" for o in early + filler))
    t = TaskTracker()
    tail = TranscriptTail(p, observer=t)
    _, lines = tail.backlog(None)
    assert lines[0][0] == 203  # the launch is far outside the window
    ev = t.event(tail.lines, now(2))
    assert ev["seq"] == 402 and ev["sub"] == TASKS_SUB and ev["kind"] == "tasks"
    assert [i["description"] for i in ev["items"]] == ["Early agent"]
    # Live append: the observer sees new lines once; a second backlog starts over without doubling.
    with open(p, "a") as f:
        f.write(json.dumps(queued(note("a0000000000000001", "toolu_a1", "completed", 'Agent "Early agent" finished'), 3))
                + "\n")
    v = t.version
    assert tail.poll()[0] == "ok" and t.version == v + 1
    assert t.snapshot(now(3))[0]["status"] == "completed"
    tail.backlog(100)
    assert [i["status"] for i in t.snapshot(now(3))] == ["completed"] and len(t.all()) == 1


def test_sidechain_lines_are_ignored():
    t = TaskTracker()
    lines = bg_agent("toolu_a1", "a0000000000000001", "Inner")
    for o in lines:
        o["isSidechain"] = True
    feed(t, lines)
    assert t.snapshot(now(1)) == []


def test_subscription_resends_the_snapshot_every_30_s_while_tasks_show():
    """Snapshots are state: a viewer that missed one (or saw a stale elapsed/stale state) gets it again."""
    from sodarun.client import TASKS_RESEND_SECONDS, Subscription

    sub = Subscription("s", None)
    feed(sub.tasks, bg_agent("toolu_a1", "a0000000000000001", "Long one", minutes=-1))
    wall = now(1)
    assert sub.due_tasks(10, 100.0, force=True, wall=wall)["items"][0]["status"] == "running"
    assert sub.due_tasks(10, 110.0, wall=wall) is None  # nothing changed, not due yet
    again = sub.due_tasks(10, 100.0 + TASKS_RESEND_SECONDS, wall=wall)
    assert again is not None and again["seq"] == 10 and again["items"][0]["id"] == "toolu_a1"
    feed(sub.tasks, [queued(note("a0000000000000001", "toolu_a1", "completed", 'Agent "Long one" finished'), -0.5)])
    assert sub.due_tasks(11, 135.0, wall=wall)["items"][0]["status"] == "completed"  # a change goes out at once


def test_subscription_stays_quiet_with_no_tasks():
    from sodarun.client import TASKS_RESEND_SECONDS, Subscription

    sub = Subscription("s", None)
    assert sub.due_tasks(3, 0.0, force=True) == {"seq": 3, "sub": TASKS_SUB, "kind": "tasks", "items": []}
    assert sub.due_tasks(3, TASKS_RESEND_SECONDS * 3) is None
