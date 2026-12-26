"""The whole graph with a scripted model: every path of REFRACTOR_PLAN.md Phase 3.

Runs ``create_app`` (real agent, tools, middleware, routing, interrupts) through
``agent_runner.stream_events``. Only the chat model and the validator are
replaced; the checkpointer is in memory, outputs go to a temp dir and process
files to a temp ``cage2_automation/processes`` (conftest ``scripted_app``).
"""

from __future__ import annotations

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END

from app import agent_runner
from core.agents import middleware
from core.agents.context import CARRY_OVER_HEADER, text_of
from core.agents.handoff import NUDGE_LIMIT
from core.agents.message_kinds import (
    ANSWER,
    CALL_LIMIT,
    NUDGE,
    PLATFORM,
    REVISION,
    message_kind,
)
from core.agents.middleware import HandoffMiddleware, WorkLogMiddleware
from core.prompts.prompts import DONE_HANDOFF, HUMAN_HANDOFF, NUDGE_TEXT
from tests.conftest import assert_paired, call

SKILL = "skills/protocol_design/SKILL.md"
CONV = "conv"


# ---------------------------------------------------------------------------- #
# Helpers
# ---------------------------------------------------------------------------- #
def done(text):
    return AIMessage(content=f"{text}\n{DONE_HANDOFF}")


def ask(text):
    return AIMessage(content=f"{text}\n{HUMAN_HANDOFF}")


def py(call_id, code, text=""):
    return AIMessage(content=text, tool_calls=[call("python_executor", call_id, code=code)])


def read(call_id, path=SKILL):
    return AIMessage(content="", tool_calls=[call("read_file", call_id, file_path=path)])


def write_process(call_id, path, body="x = 1"):
    """A python_executor call writing a process file (as protocol_generating does)."""
    return py(call_id, f"from pathlib import Path\nPath({str(path)!r}).write_text({body!r})\nprint('written')")


def run(request=None, resume=None):
    return list(agent_runner.stream_events(CONV, request, resume=resume))


def values(app):
    return app.get_state({"configurable": {"thread_id": CONV}}).values


def pending(app):
    """The node the graph is paused at (``()`` when it ended)."""
    return app.get_state({"configurable": {"thread_id": CONV}}).next


def interrupts(events):
    return [e["payload"] for e in events if e["type"] == "interrupt"]


def finals(events):
    return [(e["text"], e["handoff"]) for e in events if e["type"] == "final"]


def conversation_part(sent):
    assert isinstance(sent[0], SystemMessage)
    return sent[1:]


def tool_ids(sent):
    return [m.tool_call_id for m in sent if isinstance(m, ToolMessage)]


# ---------------------------------------------------------------------------- #
# The paths
# ---------------------------------------------------------------------------- #
def test_question_done_end(scripted_app):
    app, model = scripted_app([done("Mitochondria. (PMID 123)")])
    events = run("What does MitoTracker stain?")
    assert finals(events) == [("Mitochondria. (PMID 123)", "done")]
    assert interrupts(events) == [] and pending(app) == ()
    assert len(model.calls) == 1


def test_question_human_answer_done_end(scripted_app):
    app, model = scripted_app([
        ask("Which cell line? Default: U2OS."),
        done("For HeLa: 5000 cells per well."),
    ])
    events = run("How many cells should I seed?")
    (payload,) = interrupts(events)
    assert payload["type"] == "question" and pending(app) == ("ask_human",)
    events = run(resume={"choice": "answer", "message": "HeLa"})
    assert finals(events) == [("For HeLa: 5000 cells per well.", "done")]
    assert pending(app) == ()
    # the answer is tagged and the agent saw it last
    messages = values(app)["messages"]
    assert message_kind(messages[-2]) == ANSWER
    assert text_of(conversation_part(model.calls[1])[-1]) == "HeLa"


def test_plan_build_approve_finish_analyse(scripted_app, process_dir, validated, output_root):
    process = process_dir / "washopt.py"
    app, model = scripted_app([
        read("r1"),                                                     # PLAN: reads a skill
        py("p1", "p = prepare_output_path('research/WashOpt/plan_round1.md')\n"
                 "p.write_text('plan')\nprint(p.name)"),
        write_process("b1", process),                                   # BUILD
        done("Plan and process file written. Validator passed.\nFiles:\nprocesses/washopt.py"),
        py("a1", "print('ANALYSIS')"),                                  # ANALYSE
        done("Round 1 report: wash B is best."),
    ])
    events = run("Optimise the BlueWasher wash on my plates.")
    (approval,) = interrupts(events)
    assert approval["type"] == "human_approval"
    assert [f["path"] for f in approval["files"]] == [str(process)]
    assert approval["files"][0]["validation"].endswith("ALL LAYERS PASSED")
    assert validated == [str(process)]

    events = run(resume="approve")
    state = values(app)
    assert state["approved_process"] == str(process) and state["run_active"] is True
    (platform,) = interrupts(events)
    assert platform["type"] == "platform" and platform["process"] == str(process)

    events = run(resume={"choice": "finished", "message": "images at /data/run1"})
    assert [e["kind"] for e in events if e["type"] == "user"] == [PLATFORM]
    assert finals(events) == [("Round 1 report: wash B is best.", "done")]
    assert pending(app) == ()
    state = values(app)
    assert state["run_active"] is False
    assert state["platform_event"] == {
        "status": "finished", "process": str(process), "results": "images at /data/run1"}

    # The analysing call saw the event, not the earlier tool traffic, plus a note
    # naming the skill read in the previous segment.
    analysing = conversation_part(model.calls[4])
    texts = [text_of(m) for m in analysing]
    assert tool_ids(analysing) == []
    assert texts[-2].startswith("[Lab platform]\nstatus: finished")
    assert texts[-1].startswith(CARRY_OVER_HEADER) and f"- {SKILL}" in texts[-1]
    assert "Plan and process file written. Validator passed." in "\n".join(texts)
    assert tool_ids(conversation_part(model.calls[5])) == ["a1"]
    # the validator ran once despite the node re-running on resume
    assert validated == [str(process)]


def test_approved_program_reaches_the_platform(scripted_app, output_root, monkeypatch):
    """Approval → submission, through the compiled graph: the service gets the approved text.

    Only the two HTTP calls of the adapter are replaced (``test_washer_service``
    covers those against a stub service); the run header, the freezing at
    approval and the state the node is given are the real ones.
    """
    from core.platform import washer_service

    program = "# washer-run: n_washes=2 coverage_checks=1\nrackhome\n"
    sent: list[list[dict]] = []
    monkeypatch.setattr(washer_service, "submit",
                        lambda jobs: (sent.append(jobs)
                                      or ([{"label": jobs[0]["label"], "id": "run1"}], [], [])))
    monkeypatch.setattr(washer_service, "poll",
                        lambda refs: [{**refs[0], "state": "finished", "detail": "no coverage images"}])

    app, _ = scripted_app([
        py("w1", f"p = prepare_output_path('protocol_designs/wash_a.prog')\np.write_text({program!r})"),
        done("Program written: 2 washes, coverage check after wash 1."),
        done("No image was collected, so there is nothing to analyse yet."),
    ])
    run("Test this wash twice on my plate.")
    events = run(resume="approve")

    # The run header is Otto's own metadata and is stripped before sending.
    (batch,) = sent
    (job,) = batch
    assert job["label"] == "wash_a.prog"
    assert job["source"].endswith("protocol_designs/wash_a.prog")
    assert job["payload"] == {"protocol": "rackhome\n", "n_washes": 2, "coverage_checks": [1]}
    assert [e["kind"] for e in events if e["type"] == "user"] == [PLATFORM]
    state = values(app)
    assert state["run_active"] is False and state["approved_artifacts"] == []
    assert state["platform_event"]["status"] == "finished"
    assert "wash_a.prog (run1)" in state["platform_event"]["results"]
    assert pending(app) == ()


def test_a_program_the_platform_had_no_room_for_goes_again_without_a_rewrite(
        scripted_app, output_root, monkeypatch):
    """The regression, through the compiled graph: two approved, one slot.

    The approval gate reads file mtimes and baselines them the moment the human
    approves, so the program the service would not take cannot come back that
    way — and it used to go nowhere else. Now it waits in ``platform_backlog``
    and the agent's next ``done`` carries it to the platform, with the file
    untouched and nobody approving it twice.
    """
    from core.platform import washer_service

    header = "# washer-run: n_washes=2 coverage_checks=1\n"
    sent: list[list[dict]] = []

    def submit(batch):
        sent.append(batch)
        if len(sent) == 1:   # one slot free: the first goes in, the second waits
            return ([{"label": batch[0]["label"], "id": "run1"}], [],
                    [dict(job, note="no free slot right now") for job in batch[1:]])
        return ([{"label": job["label"], "id": "run2"} for job in batch], [], [])

    monkeypatch.setattr(washer_service, "submit", submit)
    monkeypatch.setattr(washer_service, "poll", lambda refs: [
        {**ref, "state": "finished", "detail": "finished with no coverage images"}
        for ref in refs])

    app, _ = scripted_app([
        py("w1", "\n".join(
            f"prepare_output_path('protocol_designs/{name}.prog')"
            f".write_text({header + 'rackhome'!r})" for name in ("wash_a", "wash_b"))),
        done("Two programs written, one per arm."),
        done("wash_a ran; wash_b is still waiting for a slot."),
        done("Both arms have run."),
    ])
    run("Wash these two plates.")
    mtimes = {p.name: p.stat().st_mtime_ns
              for p in (output_root / CONV / "protocol_designs").glob("*.prog")}
    run(resume="approve")

    # `changed_artifacts` hands them over newest first, so wash_b leads.
    assert [[job["label"] for job in batch] for batch in sent] == [
        ["wash_b.prog", "wash_a.prog"],   # both approved, the platform took one
        ["wash_a.prog"],                  # the next visit sends what was left
    ]
    state = values(app)
    assert state["platform_backlog"] == [] and state["run_active"] is False
    assert state["approved_artifacts"] == []
    # Nothing was rewritten and nothing was approved a second time: one approval
    # pause for the pair, and both files as the human saw them.
    assert pending(app) == ()
    assert mtimes == {p.name: p.stat().st_mtime_ns
                      for p in (output_root / CONV / "protocol_designs").glob("*.prog")}


def test_build_only_goes_to_approval(scripted_app, process_dir):
    app, _ = scripted_app([
        write_process("b1", process_dir / "lidding.py"),
        done("Process file written."),
    ])
    events = run("Move a lidded plate into the incubator and back.")
    assert [p["type"] for p in interrupts(events)] == ["human_approval"]
    assert pending(app) == ("human_approval",)


def test_program_counts_as_an_artifact(scripted_app, output_root):
    app, _ = scripted_app([
        py("w1", "p = prepare_output_path('protocol_designs/washopt_0.prog')\np.write_text('Home')"),
        done("Program written."),
    ])
    (approval,) = interrupts(run("Write a BlueWasher program for a gentle wash."))
    assert [(f["kind"], f["path"].endswith("protocol_designs/washopt_0.prog"))
            for f in approval["files"]] == [("program", True)]
    # A program carries the linter's verdict, as a process file carries the
    # validator's: the human approves a run on hardware, not a filename.
    assert "[FAIL] linter" in approval["files"][0]["validation"]


def test_approval_revise_done_approval(scripted_app, process_dir):
    process = process_dir / "w.py"
    app, model = scripted_app([
        write_process("b1", process, "v = 1"),
        done("Built."),
        write_process("b2", process, "v = 2"),
        done("Revised: 200 µL."),
    ])
    run("Build it.")
    events = run(resume={"choice": "revise", "message": "use 200 µL"})
    assert [p["type"] for p in interrupts(events)] == ["human_approval"]
    messages = values(app)["messages"]
    revision = next(m for m in messages if message_kind(m) == REVISION)
    assert text_of(revision) == "use 200 µL"
    # a revision continues the segment: the agent still sees its first build
    assert tool_ids(conversation_part(model.calls[2])) == ["b1"]


def test_revise_without_a_file_change_comes_back_to_approval(scripted_app, process_dir):
    app, _ = scripted_app([
        write_process("b1", process_dir / "w.py"),
        done("Built."),
        done("No change needed: the volume is already 200 µL."),
    ])
    run("Build it.")
    events = run(resume={"choice": "revise", "message": "is the volume 200 µL?"})
    assert [p["type"] for p in interrupts(events)] == ["human_approval"]


def test_error_fix_done_approval(scripted_app, process_dir):
    process = process_dir / "w.py"
    app, model = scripted_app([
        read("r1"),
        write_process("b1", process, "v = 1"),
        done("Built."),
        write_process("f1", process, "v = 2"),
        done("Fixed the lid step; validator passed."),
    ])
    run("Build it.")
    run(resume="approve")
    events = run(resume={"choice": "error", "message": "Lid missing at Washer"})
    assert [p["type"] for p in interrupts(events)] == ["human_approval"]
    fixing = conversation_part(model.calls[3])
    assert text_of(fixing[-2]).startswith("[Lab platform]\nstatus: error")
    assert "device_response: Lid missing at Washer" in text_of(fixing[-2])
    assert tool_ids(fixing) == []                     # the build is hidden now
    assert f"- {SKILL}" in text_of(fixing[-1])        # but the note names the skill read
    assert values(app)["run_active"] is True


def test_error_with_operator_instructions_goes_back_to_the_platform(scripted_app, process_dir):
    app, _ = scripted_app([
        write_process("b1", process_dir / "w.py"),
        done("Built."),
        done("Err=33: the washer is not initialised. Initialise it, then retry the step."),
    ])
    run("Build it.")
    run(resume="approve")
    events = run(resume={"choice": "error", "message": "BlueWasher Err=33"})
    assert [p["type"] for p in interrupts(events)] == ["platform"]
    assert pending(app) == ("lab_platform",)
    run(resume="end")
    assert pending(app) == () and values(app)["run_active"] is False


def test_approval_end_resets_the_baseline(scripted_app, process_dir):
    app, _ = scripted_app([
        write_process("b1", process_dir / "w.py"),
        done("Built."),
        done("An unrelated answer."),
    ])
    run("Build it.")
    run(resume="end")
    events = run("Unrelated question?")
    assert interrupts(events) == [] and pending(app) == ()


def test_no_marker_nudge_then_marker_only(scripted_app):
    app, model = scripted_app([
        AIMessage(content="The answer is 42."),     # forgot the exit line
        AIMessage(content=DONE_HANDOFF),             # the reminder's reply
    ])
    events = run("What is the answer?")
    assert pending(app) == ()
    nudges = [e for e in events if e["type"] == "user"]
    assert [e["kind"] for e in nudges] == [NUDGE]
    assert finals(events) == [("The answer is 42.", None), ("", "done")]
    reminded = conversation_part(model.calls[1])
    assert text_of(reminded[-1]) == NUDGE_TEXT and message_kind(reminded[-1]) == NUDGE


def test_no_marker_nudge_then_question(scripted_app):
    app, _ = scripted_app([
        AIMessage(content="I need the plate count."),
        ask("How many plates? Default: 2."),
    ])
    events = run("Plan a screen.")
    assert [p["type"] for p in interrupts(events)] == ["question"]


def test_no_marker_up_to_the_limit_asks_the_human(scripted_app):
    app, model = scripted_app([AIMessage(content="I'll write it now.")] * (NUDGE_LIMIT + 1))
    events = run("Build it.")
    (payload,) = interrupts(events)
    assert payload["type"] == "question"
    assert payload["question"].startswith(f"The agent stopped {NUDGE_LIMIT + 1} times")
    assert len(model.calls) == NUDGE_LIMIT + 1
    assert sum(message_kind(m) == NUDGE for m in values(app)["messages"]) == NUDGE_LIMIT


def test_done_with_tool_calls_runs_the_tools(scripted_app, process_dir):
    process = process_dir / "w.py"
    app, model = scripted_app([
        AIMessage(content=f"Writing it.\n{DONE_HANDOFF}",
                  tool_calls=[call("python_executor", "c1",
                                   code=f"from pathlib import Path\nPath({str(process)!r}).write_text('x')")]),
        done("Written."),
    ])
    events = run("Build it.")
    assert process.exists()
    assert [e["id"] for e in events if e["type"] == "tool_result"] == ["c1"]
    assert [p["type"] for p in interrupts(events)] == ["human_approval"]
    first = next(m for m in values(app)["messages"] if isinstance(m, AIMessage))
    assert text_of(first) == "Writing it." and first.tool_calls


def test_question_with_tool_calls_drops_them(scripted_app):
    app, _ = scripted_app([
        AIMessage(content=f"Which line?\n{HUMAN_HANDOFF}",
                  tool_calls=[call("read_file", "x", file_path=SKILL)]),
    ])
    events = run("Seed my plates.")
    assert [p["type"] for p in interrupts(events)] == ["question"]
    assert not [e for e in events if e["type"] in ("tool_call", "tool_result")]
    question = values(app)["messages"][-1]
    assert question.tool_calls == [] and "tool_calls" not in question.additional_kwargs


def test_model_call_limit_asks_the_human(scripted_app):
    app, model = scripted_app([py(f"c{i}", "print(1)") for i in range(5)], model_call_limit=3)
    events = run("Loop for ever.")
    assert len(model.calls) == 3
    (payload,) = interrupts(events)
    assert payload["type"] == "question"
    last = values(app)["messages"][-1]
    assert message_kind(last) == CALL_LIMIT
    assert_paired(values(app)["messages"][1:])


# ---------------------------------------------------------------------------- #
# Context across turns, state, work log, UI events
# ---------------------------------------------------------------------------- #
def test_a_new_request_starts_a_segment_and_an_answer_does_not(scripted_app):
    app, model = scripted_app([
        read("r1"),
        ask("Which cell line?"),
        py("c1", "print(1)"),
        done("Answer one."),
        done("Answer two."),
    ])
    run("Question one?")
    run(resume={"choice": "answer", "message": "HeLa"})
    assert tool_ids(conversation_part(model.calls[2])) == ["r1"]   # answer: same segment
    run("Question two?")
    second = conversation_part(model.calls[4])
    assert tool_ids(second) == []                                   # new request: hidden
    assert text_of(second[-1]).startswith(CARRY_OVER_HEADER)
    assert f"Answer one.\n{DONE_HANDOFF}" in [text_of(m) for m in second]  # exit line kept


def test_view_grows_by_appending_within_a_segment(scripted_app):
    _, model = scripted_app([read("r1"), py("c1", "print(1)"), done("ok")])
    run("Go.")
    for a, b in ((0, 1), (1, 2)):
        earlier, later = model.calls[a], model.calls[b]
        assert [text_of(m) for m in later[: len(earlier)]] == [text_of(m) for m in earlier]


def test_state_keeps_everything(scripted_app, process_dir):
    app, _ = scripted_app([
        read("r1"), write_process("b1", process_dir / "w.py"), done("Built."),
        py("f1", "print('analyse')"), done("Report."),
    ])
    run("Build it.")
    run(resume="approve")
    run(resume={"choice": "finished", "message": ""})
    messages = values(app)["messages"]
    assert tool_ids(messages) == ["r1", "b1", "f1"]
    assert all(m.name == "lab_agent" for m in messages if isinstance(m, AIMessage))
    assert [message_kind(m) for m in messages if isinstance(m, HumanMessage)] == ["request", PLATFORM]


def test_work_log_is_written_when_the_agent_stops(scripted_app, output_root):
    scripted_app([py("c1", "print('LOGGED')"), done("ok")])
    run("Go.")
    cells = json.loads((output_root / CONV / "work_log.ipynb").read_text(encoding="utf-8"))["cells"]
    sources = ["".join(c["source"]) for c in cells]
    assert "print('LOGGED')" in sources
    assert [s for s in sources if s.startswith("## ")] == ["## R1 · #1 · lab_agent · started by: human"]
    assert f"**lab_agent → human (done)**\n\nok\n{DONE_HANDOFF}" in sources


def test_history_replays_like_the_live_view(scripted_app):
    app, _ = scripted_app([AIMessage(content="no line"), AIMessage(content=DONE_HANDOFF)])
    run("Go.")
    replay = list(agent_runner.events_from_messages(values(app)["messages"]))
    assert [(e["type"], e.get("kind")) for e in replay if e["type"] == "user"] == [
        ("user", "request"), ("user", NUDGE)]
    assert [e.get("stage") for e in replay if e["type"] == "final"] == ["lab_agent", "lab_agent"]


def test_live_events_name_the_stage_lab(scripted_app):
    scripted_app([py("c1", "print(1)"), done("ok")])
    events = run("Go.")
    assert {e["stage"] for e in events if e["type"] in ("tool_call", "tool_result", "final")} == {"lab"}


# ---------------------------------------------------------------------------- #
# Middleware units
# ---------------------------------------------------------------------------- #
def test_handoff_middleware():
    plain = AIMessage(content="thinking", tool_calls=[call("read_file", "x", file_path="a")], id="m1")
    assert HandoffMiddleware().after_model({"messages": [plain]}, None) is None
    marked = AIMessage(content=f"ask\n{HUMAN_HANDOFF}", id="m2",
                       tool_calls=[call("read_file", "x", file_path="a")],
                       additional_kwargs={"tool_calls": [{"id": "x"}], "other": 1})
    (replaced,) = HandoffMiddleware().after_model({"messages": [marked]}, None)["messages"]
    assert replaced.id == "m2" and replaced.tool_calls == []
    assert replaced.additional_kwargs == {"other": 1}


def test_work_log_failure_never_breaks_the_agent(monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(middleware, "write_work_log", boom)
    assert WorkLogMiddleware().after_agent({"messages": []}, None) is None


def test_snapshot_middleware_keeps_an_existing_baseline(process_dir):
    snap = middleware.SnapshotMiddleware()
    assert snap.before_agent({"artifact_snapshot": {"process:a.py": 1}}, None) is None
    (process_dir / "a.py").write_text("x")
    taken = snap.before_agent({"messages": []}, None)["artifact_snapshot"]
    assert list(taken) == ["process:a.py"]


def test_graph_ends_where_the_plan_says():
    """The edges of the compiled graph (no model needed to build it)."""
    from core.agents import agent_system

    assert agent_system.END == END
    assert set(agent_system.AgentGraphState.__annotations__) >= {
        "messages", "human_decision", "approved_process", "run_active",
        "artifact_snapshot", "platform_event", "approved_artifacts", "platform_refs",
        "platform_backlog"}
    assert "task_category" not in agent_system.AgentGraphState.__annotations__


@pytest.mark.parametrize("name", ["research_agent", "protocol_agent", "task_clf"])
def test_old_agent_modules_are_gone(name):
    import importlib

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(f"core.agents.{name}")
