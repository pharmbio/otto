"""The GUI's turn runner: events, gates and the one-turn-at-a-time rule.

Everything here runs offline. ``agent_runner.stream_events`` is replaced by a
scripted generator, so the tests pin what the web layer does with the events
rather than what the agent says.
"""

from __future__ import annotations

import threading
import time

import pytest

from app import agent_runner
from web import session as websession


def wait_for(predicate, timeout: float = 5.0):
    """Poll until ``predicate`` is true (the turn runs on its own thread)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("timed out waiting for the session")


@pytest.fixture
def live(monkeypatch, tmp_path):
    """A fresh session, with the conversation metadata DB pointed at a temp dir."""
    monkeypatch.setattr(agent_runner, "PERSISTENCE_DIR", tmp_path / "db")
    monkeypatch.setattr(agent_runner, "DB_PATH", tmp_path / "db" / "meta.sqlite")
    monkeypatch.setattr(websession, "history_events", lambda _id: [])
    session = websession.Session("run-under-test")
    yield session
    if websession.RUN_LOCK.locked():       # a failed test must not wedge the lock
        websession.RUN_LOCK.release()


def script(*turns):
    """A stand-in for ``stream_events``: one list of events per call."""
    calls = list(turns)

    def stream(conversation_id, request=None, resume=None):
        yield from (calls.pop(0) if calls else [])

    return stream


# ---------------------------------------------------------------------------- #
# Rendering events for the page
# ---------------------------------------------------------------------------- #
def test_prose_is_rendered_on_the_server():
    event = websession.ui_event({"type": "final", "stage": "lab",
                                 "text": "Done: **4 washes**.", "handoff": "done"})
    assert event["html"] == "<p>Done: <strong>4 washes</strong>.</p>\n"
    assert event["handoff"] == "done"
    assert event["stage_label"] == "Otto"


def test_a_tool_result_carries_a_first_line_and_a_line_count():
    event = websession.ui_event({"type": "tool_result", "name": "read_file",
                                 "content": "line one\nline two\nline three", "id": "c1"})
    assert event["first_line"] == "line one"
    assert event["lines"] == 3
    assert event["declined"] is False


def test_a_declined_call_is_marked_as_declined_not_as_an_error():
    event = websession.ui_event({"type": "tool_result", "name": "python_executor",
                                 "content": "⛔ The user declined to run `python_executor`.",
                                 "id": "c1"})
    assert event["declined"] is True
    assert event["status"] is None


def test_a_huge_tool_result_is_clipped_for_the_page(monkeypatch):
    monkeypatch.setattr(websession, "TOOL_RESULT_LIMIT", 50)
    event = websession.ui_event({"type": "tool_result", "name": "read_file",
                                 "content": "x" * 500, "id": "c1"})
    assert event["clipped"] is True
    assert len(event["text"]) == 50


def test_a_platform_message_becomes_rows():
    text = "[Lab platform]\nstatus: error\nstep: wash on bluewasher\ndevice_response: timeout\n  after 30 s"
    event = websession.ui_event({"type": "user", "kind": "platform", "text": text})
    assert event["type"] == "platform"
    assert event["fields"][0] == {"name": "status", "value": "error"}
    assert event["fields"][-1]["value"] == "timeout\nafter 30 s"


def test_tool_call_arguments_are_summarised_as_the_terminal_does():
    from app.cli import _summarize_args

    args = {"code": "import numpy as np\nprint(1)"}
    event = websession.ui_event({"type": "tool_call", "name": "python_executor",
                                 "args": args, "id": "c1"})
    assert event["summary"] == _summarize_args("python_executor", args)
    assert 'class="hl"' in event["body"]


# ---------------------------------------------------------------------------- #
# What the human is asked
# ---------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "line, verdict",
    [
        ("[PASS] 1-parse: ok", "pass"),
        ("ALL LAYERS PASSED", "pass"),
        ("[FAIL] 3-schedule: INFEASIBLE", "fail"),
        ("[PROVISIONAL] linter", "warn"),
        ("validator crashed: ImportError: no pythonlab", "warn"),
        ("some other note", None),
    ],
)
def test_check_lines_read_the_verdict_off_each_line(line, verdict):
    assert websession.check_lines(line) == [{"verdict": verdict, "text": line}]


def test_an_approval_gate_links_its_files_to_the_file_manager():
    gate = websession.interrupt_gate({
        "type": "human_approval",
        "question": "Approve these files for the lab platform?",
        "files": [{"kind": "process", "path": "cage2_automation/processes/wash.py",
                   "validation": "[PASS] 1-parse: ok"}],
        "platform": "BlueWasher: 1 wash test",
        "options": [{"key": "approve", "label": "Approve"}],
    })
    assert gate["files"][0]["link"] == {"root": "processes", "rel": "wash.py"}
    assert gate["files"][0]["checks"][0]["verdict"] == "pass"
    assert gate["platform"] == "BlueWasher: 1 wash test"
    # a button standing on its own has to say what it approves
    assert gate["options"][0] == {"key": "approve", "label": "Approve these files"}


def test_a_label_the_graph_spells_out_in_full_is_left_alone():
    gate = websession.interrupt_gate({
        "type": "human_approval",
        "options": [{"key": "revise", "label": "Revise, and tell the agent what to change",
                     "message": True}],
    })
    assert gate["options"][0]["label"] == "Revise, and tell the agent what to change"


def test_a_tool_gate_offers_once_always_and_no():
    gate = websession.tool_gate("read_file", {"file_path": "a.md"})
    assert [option["key"] for option in gate["options"]] == ["once", "always", "no"]
    assert gate["options"][2]["message"] is True


# ---------------------------------------------------------------------------- #
# Answering
# ---------------------------------------------------------------------------- #
def test_ask_blocks_until_a_browser_answers(live):
    answers: list = []
    threading.Thread(
        target=lambda: answers.append(live.ask({"kind": "question"}, {"choice": "end"})),
        daemon=True,
    ).start()
    gate = wait_for(lambda: live.gate)
    assert live.state == websession.WAITING
    assert live.answer(gate.id, "answer", "use the defaults") is True
    wait_for(lambda: answers)
    assert answers[0] == {"choice": "answer", "message": "use the defaults"}
    assert live.gate is None


def test_answering_a_question_that_is_gone_is_refused(live):
    assert live.answer("no-such-gate", "approve") is False


def test_stopping_answers_the_open_question_with_its_safe_default(live):
    answers: list = []
    threading.Thread(
        target=lambda: answers.append(live.ask({"kind": "x"}, {"choice": "end", "message": ""})),
        daemon=True,
    ).start()
    wait_for(lambda: live.gate)
    live.stop()
    wait_for(lambda: answers)
    assert answers[0] == {"choice": "end", "message": ""}
    # and every tool call after a stop is declined without asking again
    assert live.approve_tool("read_file", {}) == (False, "The user stopped the run.")


def test_a_tool_the_human_stopped_being_asked_about_runs_without_a_gate(live):
    threading.Thread(target=lambda: live.ask(websession.tool_gate("read_file", {}),
                                             {"choice": "no"}), daemon=True).start()
    gate = wait_for(lambda: live.gate)
    live.answer(gate.id, "always")
    wait_for(lambda: live.gate is None)
    live.always_allow.add("read_file")
    assert live.approve_tool("read_file", {"file_path": "a"}) == (True, "")
    assert live.gate is None


def test_declining_passes_the_humans_instructions_back_to_the_agent(live):
    result: list = []
    threading.Thread(target=lambda: result.append(live.approve_tool("python_executor", {})),
                     daemon=True).start()
    gate = wait_for(lambda: live.gate)
    live.answer(gate.id, "no", "read the brief first")
    wait_for(lambda: result)
    assert result[0] == (False, "read the brief first")


# ---------------------------------------------------------------------------- #
# A turn
# ---------------------------------------------------------------------------- #
def test_a_turn_streams_its_events_and_ends_idle(live, monkeypatch):
    monkeypatch.setattr(agent_runner, "stream_events", script([
        {"type": "narration", "stage": "lab", "text": "Reading the brief."},
        {"type": "tool_call", "stage": "lab", "name": "read_file",
         "args": {"file_path": "a.md"}, "id": "c1"},
        {"type": "tool_result", "stage": "lab", "name": "read_file",
         "content": "ok", "id": "c1"},
        {"type": "final", "stage": "lab", "text": "Done.", "handoff": "done"},
    ]))
    queue = live.subscribe()
    live.start("do the thing")
    wait_for(lambda: live.state == websession.IDLE)

    seen = []
    while not queue.empty():
        seen.append(queue.get_nowait())
    kinds = [event["type"] for event in seen]
    assert kinds[0] == "user"
    assert "narration" in kinds and "tool_call" in kinds and "tool_result" in kinds
    assert "final" in kinds and "turn_end" in kinds
    assert [event["seq"] for event in seen] == sorted(event["seq"] for event in seen)


def test_an_interrupt_is_answered_and_the_turn_continues(live, monkeypatch):
    monkeypatch.setattr(agent_runner, "stream_events", script(
        [{"type": "final", "stage": "lab", "text": "Which plate?", "handoff": "human"},
         {"type": "interrupt", "payload": {"type": "question", "question": "Your answer:",
                                           "options": [{"key": "answer", "label": "Answer",
                                                        "message": True}]}}],
        [{"type": "final", "stage": "lab", "text": "Thanks.", "handoff": "done"}],
    ))
    live.start("start")
    gate = wait_for(lambda: live.gate)
    assert gate.payload["kind"] == "question"
    live.answer(gate.id, "answer", "plate 3")
    wait_for(lambda: live.state == websession.IDLE)
    assert live.turn_events[-1]["html"] == "<p>Thanks.</p>\n"


def test_a_failing_turn_becomes_a_message_a_person_can_act_on(live, monkeypatch):
    def explode(*_args, **_kwargs):
        raise RuntimeError("Error code: 401 - incorrect api key")
        yield  # pragma: no cover - makes this a generator

    monkeypatch.setattr(agent_runner, "stream_events", explode)
    live.start("go")
    wait_for(lambda: live.state == websession.IDLE)
    failure = next(event for event in live.turn_events if event["type"] == "error")
    assert failure["title"] == "API key rejected"
    assert failure["detail"].startswith("RuntimeError")


def test_only_one_turn_runs_at_a_time(live, monkeypatch):
    release = threading.Event()

    def slow(*_args, **_kwargs):
        release.wait(5)
        return iter(())

    monkeypatch.setattr(agent_runner, "stream_events", slow)
    live.start("first")
    wait_for(lambda: websession.RUN_LOCK.locked())
    other = websession.Session("another-run")
    with pytest.raises(RuntimeError, match="another conversation is working"):
        other.start("second")
    with pytest.raises(RuntimeError, match="already working"):
        live.start("again")
    release.set()
    wait_for(lambda: live.state == websession.IDLE)


def test_the_stream_opens_with_a_snapshot(live):
    stream = websession.event_stream(live)
    first = next(stream)
    assert first["type"] == "snapshot"
    assert first["state"] == websession.IDLE
    assert first["gate"] is None
    stream.close()
