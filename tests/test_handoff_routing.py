"""Exit lines, the router, and the human / reminder / platform nodes, as units.

The full graph runs in ``test_agents.py``; here each piece is checked on its own:
how an exit line is read (including a marker followed by a files list, seen in
conversation 20261127-120549-3f1d91), what ``stop_at_handoff`` does with each
marker, where ``_route_after_*`` sends each state, and what each node writes.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END

from core.agents import human_approve
from core.agents.agent_system import (
    _route_after_approval,
    _route_after_lab,
    _route_after_platform,
    _route_after_question,
)
from core.agents.context import text_of
from core.agents.handoff import (
    NUDGE_LIMIT,
    consecutive_nudges,
    handoff_marker,
    split_handoff,
    stop_at_handoff,
)
from core.agents.human_approve import (
    ASKED,
    NO_ANSWER,
    OUT_OF_CALLS,
    nudge_node,
    question_node,
)
from core.agents.message_kinds import (
    ANSWER,
    CALL_LIMIT,
    META_KEY,
    NUDGE,
    PLATFORM,
    REVISION,
    message_kind,
    tagged,
)
from core.agents import lab_platform
from core.agents.platform_event import event_of
from core.prompts.prompts import DONE_HANDOFF, HUMAN_HANDOFF, NUDGE_TEXT
from tests.conftest import call

# The end of message 18 of 20261127-120549-3f1d91, verbatim except for the marker
# (it handed to the research agent, which no longer exists).
RECORDED_TAIL = (
    "- If any acceptance threshold is intended beyond the human’s stated rule (“must pass "
    "`empty_check`; among those, best is least coverage loss from baseline”), please specify it.\n"
    "\n"
    "{marker}\n"
    "\n"
    "Files written or changed in this activation:\n"
    "None"
)
LEGACY_RESEARCH = "HANDOFF: research_agent"


def ai(text, **kwargs):
    return AIMessage(content=text, name="lab_agent", **kwargs)


def state(*messages, **values):
    return {"messages": list(messages), **values}


# ---------------------------------------------------------------------------- #
# Reading the exit line
# ---------------------------------------------------------------------------- #
@pytest.mark.parametrize("marker,target", [(HUMAN_HANDOFF, "human"), (DONE_HANDOFF, "done")])
@pytest.mark.parametrize("tail", [
    "Files written or changed in this activation:\nNone",
    "Files:\nresearch/WashOpt_demo/plan_round1.md\nresearch/WashOpt_demo/log.md",
    "**Files written:**\n- `protocol_designs/washopt_demo.md`\n- washopt_0.prog (new)",
    "Files: none",
    "Files written: cage2_automation/processes/washopt_demo.py",
])
def test_marker_followed_by_a_files_list_counts(marker, target, tail):
    message = ai(f"Body text.\n\n{marker}\n\n{tail}")
    assert handoff_marker(message) == marker
    body, found = split_handoff(text_of(message))
    assert found == target
    assert marker not in body and body.startswith("Body text.")
    assert tail.splitlines()[-1] in body  # the files list stays in the text


@pytest.mark.parametrize("text", [
    f"I would end with\n{DONE_HANDOFF}\nbut I am still working. Thanks.",  # quoted mid-text
    f"Question\n{HUMAN_HANDOFF}\nFiles:\nI did not write anything this time",
    f"Question\n{HUMAN_HANDOFF}\nfiles are attached below",
    f"Question\n{HUMAN_HANDOFF}\nFiles:\nThanks.",
    "No marker at all.",
])
def test_marker_not_at_the_end_is_no_exit_line(text):
    assert handoff_marker(ai(text)) is None
    assert split_handoff(text) == (text, None)


def test_only_ai_messages_have_exit_lines():
    assert handoff_marker(ai(f"x\n{DONE_HANDOFF}")) == DONE_HANDOFF
    assert handoff_marker(HumanMessage(f"x\n{DONE_HANDOFF}")) is None


def test_old_markers_display_but_do_not_route():
    old = ai(RECORDED_TAIL.format(marker=LEGACY_RESEARCH))
    assert handoff_marker(old) is None              # no longer an exit line
    body, target = split_handoff(text_of(old))      # still shown as a handoff
    assert target == "research" and LEGACY_RESEARCH not in body
    assert split_handoff("Request\nHANDOFF: protocol_agent") == ("Request", "protocol")


# ---------------------------------------------------------------------------- #
# stop_at_handoff, per marker
# ---------------------------------------------------------------------------- #
def test_human_marker_drops_the_tool_calls():
    message = ai(f"Ask\n{HUMAN_HANDOFF}\nFiles:\nNone", id="m",
                 tool_calls=[call("read_file", "x", file_path="a")],
                 additional_kwargs={"tool_calls": [{"id": "x"}], "keep": 1})
    (fixed,) = stop_at_handoff(state(message))["messages"]
    assert fixed.id == "m" and fixed.tool_calls == [] and fixed.invalid_tool_calls == []
    assert fixed.additional_kwargs == {"keep": 1}
    assert text_of(fixed) == f"Ask\nFiles:\nNone\n\n{HUMAN_HANDOFF}"


def test_done_marker_with_tool_calls_drops_the_marker_and_keeps_the_calls():
    calls = [call("python_executor", "x", code="write()")]
    message = ai(f"Writing the file now.\n{DONE_HANDOFF}", id="m", tool_calls=calls,
                 additional_kwargs={"tool_calls": [{"id": "x"}]})
    (fixed,) = stop_at_handoff(state(message))["messages"]
    assert fixed.id == "m" and fixed.tool_calls == message.tool_calls
    assert fixed.additional_kwargs == message.additional_kwargs
    assert text_of(fixed) == "Writing the file now."
    assert handoff_marker(fixed) is None


def test_done_marker_before_a_files_list_is_moved_last():
    message = ai(RECORDED_TAIL.format(marker=DONE_HANDOFF), id="m18")
    (fixed,) = stop_at_handoff(state(message))["messages"]
    text = text_of(fixed)
    assert fixed.id == "m18" and text.splitlines()[-1] == DONE_HANDOFF
    assert text.count(DONE_HANDOFF) == 1
    assert "Files written or changed in this activation:\nNone\n\n" + DONE_HANDOFF in text


def test_stop_at_handoff_leaves_good_messages_alone():
    assert stop_at_handoff(state(ai(f"Ask\n{HUMAN_HANDOFF}"))) == {}
    assert stop_at_handoff(state(ai(f"Answer\n{DONE_HANDOFF}"))) == {}
    assert stop_at_handoff(state(ai("Done.\nFiles:\nx.py"))) == {}
    plain = ai("reading", tool_calls=[call("read_file", "x", file_path="a")])
    assert stop_at_handoff(state(plain)) == {}
    assert stop_at_handoff(state()) == {}


# ---------------------------------------------------------------------------- #
# Reminders
# ---------------------------------------------------------------------------- #
def nudge():
    return tagged(NUDGE_TEXT, NUDGE)


def test_consecutive_nudges_count_back_to_a_marker_or_a_human_message():
    stop = ai("I'll write the file now.")
    assert consecutive_nudges([HumanMessage("go"), stop]) == 0
    assert consecutive_nudges([HumanMessage("go"), stop, nudge(), stop]) == 1
    assert consecutive_nudges([HumanMessage("go"), stop, nudge(), stop, nudge(), stop]) == 2
    # a human message (request, answer) ends the run
    assert consecutive_nudges([stop, nudge(), stop, tagged("yes", ANSWER), stop]) == 0
    # so does an exit line
    assert consecutive_nudges([stop, nudge(), ai(f"x\n{DONE_HANDOFF}"), HumanMessage("q"), stop]) == 0


def test_nudge_node_sends_the_tagged_reminder():
    update = nudge_node(state(HumanMessage("go"), ai("stop")))
    (message,) = update["messages"]
    assert isinstance(message, HumanMessage) and text_of(message) == NUDGE_TEXT
    assert message_kind(message) == NUDGE
    assert message.additional_kwargs[META_KEY]["count"] == 1


def test_nudge_text_says_what_to_do():
    assert "HANDOFF" in NUDGE_TEXT and DONE_HANDOFF in NUDGE_TEXT and HUMAN_HANDOFF in NUDGE_TEXT
    assert "do not repeat the answer" in NUDGE_TEXT


# ---------------------------------------------------------------------------- #
# Routing
# ---------------------------------------------------------------------------- #
@pytest.fixture
def no_changes(monkeypatch):
    from core.agents import agent_system

    monkeypatch.setattr(agent_system, "changed_artifacts", lambda baseline: [])


@pytest.fixture
def changes(monkeypatch):
    from core.agents import agent_system

    monkeypatch.setattr(agent_system, "changed_artifacts", lambda baseline: ["x.py"])


def test_route_after_lab_human(no_changes):
    assert _route_after_lab(state(ai(f"Which cell line?\n{HUMAN_HANDOFF}"))) == "ask_human"


def test_route_after_lab_done(no_changes):
    done = ai(f"The answer.\n{DONE_HANDOFF}")
    assert _route_after_lab(state(done)) == END
    assert _route_after_lab(state(done, run_active=True)) == "lab_platform"


def test_route_after_lab_done_with_changed_artifacts(changes):
    done = ai(f"Built.\n{DONE_HANDOFF}")
    assert _route_after_lab(state(done)) == "human_approval"
    assert _route_after_lab(state(done, run_active=True)) == "human_approval"


def test_route_after_lab_no_exit_line(no_changes):
    stop = ai("I'll write the file now.")
    history = [HumanMessage("go"), stop]
    for _ in range(NUDGE_LIMIT):
        assert _route_after_lab(state(*history)) == "nudge"
        history += [nudge(), stop]
    assert _route_after_lab(state(*history)) == "ask_human"


def test_route_after_lab_out_of_model_calls(no_changes):
    limit = AIMessage(content="I stopped.", additional_kwargs={META_KEY: {"kind": CALL_LIMIT}})
    assert _route_after_lab(state(HumanMessage("go"), limit)) == "ask_human"


def test_route_after_the_human_nodes():
    assert _route_after_question({"human_decision": "answer"}) == "lab"
    assert _route_after_question({"human_decision": "end"}) == END
    assert _route_after_approval({"human_decision": "approve"}) == "lab_platform"
    assert _route_after_approval({"human_decision": "revise"}) == "lab"
    assert _route_after_approval({"human_decision": "end"}) == END
    assert _route_after_platform({"human_decision": "finished"}) == "lab"
    assert _route_after_platform({"human_decision": "error"}) == "lab"
    assert _route_after_platform({"human_decision": "end"}) == END
    assert _route_after_platform({}) == END


# ---------------------------------------------------------------------------- #
# Nodes
# ---------------------------------------------------------------------------- #
@pytest.fixture
def answer(monkeypatch):
    """Answer the next ``interrupt`` with the given value; records the payloads."""
    payloads: list[dict] = []

    def set_answer(value):
        def fake_interrupt(payload):
            payloads.append(payload)
            return value
        monkeypatch.setattr(human_approve, "interrupt", fake_interrupt)
        return payloads

    return set_answer


def test_question_node_answer_is_tagged(answer):
    payloads = answer({"choice": "answer", "message": "  HeLa  "})
    update = question_node(state(ai(f"Which cell line?\n{HUMAN_HANDOFF}")))
    assert payloads[0]["type"] == "question" and payloads[0]["question"] == ASKED
    assert payloads[0]["asker"] == "lab_agent"
    (reply,) = update["messages"]
    assert text_of(reply) == "HeLa" and message_kind(reply) == ANSWER
    assert update["human_decision"] == "answer"


def test_question_node_empty_answer_means_defaults(answer):
    answer({"choice": "answer", "message": ""})
    (reply,) = question_node(state(ai(f"?\n{HUMAN_HANDOFF}")))["messages"]
    assert text_of(reply) == NO_ANSWER


def test_question_node_end(answer):
    answer("end")
    assert question_node(state(ai(f"?\n{HUMAN_HANDOFF}"))) == {"human_decision": "end"}


def test_question_node_explains_why_it_asks(answer):
    payloads = answer("end")
    stop = ai("I'll write the file now.")
    question_node(state(HumanMessage("go"), stop, nudge(), stop, nudge(), stop, nudge(), stop))
    assert payloads[-1]["question"].startswith("The agent stopped 4 times in a row")
    limit = AIMessage(content="I stopped.", additional_kwargs={META_KEY: {"kind": CALL_LIMIT}})
    question_node(state(HumanMessage("go"), limit))
    assert payloads[-1]["question"] == OUT_OF_CALLS


# ---------------------------------------------------------------------------- #
# The lab platform
# ---------------------------------------------------------------------------- #
JOB = {"label": "a.prog", "payload": {"protocol": "p", "n_washes": 4, "coverage_checks": [2]}}
REF = {"label": "a.prog", "id": "run1"}
PROGRAM_ARTIFACT = {"kind": "program", "path": "outputs/c/a.prog", "text": "p"}


def result(state_, detail="", label="a.prog", run_id="run1"):
    return {"label": label, "id": run_id, "state": state_, "detail": detail}


class FakeAdapter:
    """A platform adapter (the contract in ``core/platform/active.py``), no service behind it."""

    NAME = "fake service"
    PENDING, FINISHED, FAILED = "pending", "finished", "failed"

    def __init__(self, jobs=(), refs=(), problems=(), polls=(), deferred=(), rounds=()):
        self._jobs, self._refs, self._problems = list(jobs), list(refs), list(problems)
        self._deferred = list(deferred)
        self._polls = list(polls)
        #: one ``(refs, problems, deferred)`` per ``submit`` call, for a batch
        #: that goes in over several passes. Without it every call answers the
        #: same ``refs`` / ``problems`` / ``deferred``.
        self._rounds = list(rounds)
        self.asked: list[list[dict]] = []
        self.submitted: list[list[dict]] = []
        self.polled: list[list[dict]] = []

    def jobs_from(self, approved):
        self.asked.append(list(approved))
        return list(self._jobs) if approved else []

    def submit(self, jobs):
        self.submitted.append(list(jobs))
        if self._rounds:
            round_ = self._rounds.pop(0) if len(self._rounds) > 1 else self._rounds[0]
            return tuple(list(part) for part in round_)
        return list(self._refs), list(self._problems), list(self._deferred)

    def poll(self, refs):
        self.polled.append(list(refs))
        answer = self._polls.pop(0) if len(self._polls) > 1 else list(self._polls[0])
        ids = {ref["id"] for ref in refs}
        return [r for r in answer if r["id"] in ids]


@pytest.fixture
def platform(monkeypatch):
    """``platform(**kwargs) -> FakeAdapter`` in place of the configured adapter."""
    def use(**kwargs):
        fake = FakeAdapter(**kwargs)
        monkeypatch.setattr(lab_platform, "adapter", fake)
        monkeypatch.setattr(lab_platform, "POLL_INTERVAL", 0)
        return fake
    return use


#: The node is only ever entered after an approval, so something is approved.
#: A test that wants the empty case passes ``approved_artifacts=[]`` itself.
APPROVED_PROCESS = {"kind": "process", "path": "cage2_automation/processes/p.py", "text": "x"}


def run_platform(**values):
    return lab_platform.lab_platform_node(
        {"messages": [], "approved_artifacts": [APPROVED_PROCESS], **values}
    )


# --- with a job: the service runs it ----------------------------------------- #
def test_platform_node_submits_the_approved_job_and_reports_the_result(platform):
    fake = platform(jobs=[JOB], refs=[REF], polls=[[result("finished", "no coverage images")]])
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])

    assert fake.asked == [[PROGRAM_ARTIFACT]] and fake.submitted == [[JOB]]
    (message,) = update["messages"]
    assert message_kind(message) == PLATFORM
    assert text_of(message).startswith("[Lab platform]\nstatus: finished\nprocess: a.prog")
    assert "no coverage images" in text_of(message)
    assert update["human_decision"] == "finished" and update["run_active"] is False
    assert update["platform_event"] == event_of(message).to_dict()


def test_platform_node_waits_until_the_run_ends(platform):
    fake = platform(jobs=[JOB], refs=[REF],
                    polls=[[result("pending")], [result("pending")], [result("finished")]])
    run_platform(approved_artifacts=[PROGRAM_ARTIFACT])
    assert len(fake.submitted) == 1 and len(fake.polled) == 3


def test_platform_node_never_submits_the_same_job_twice(platform, answer):
    """The approved artifacts are cleared with the submission, so re-entering cannot resend them."""
    fake = platform(jobs=[JOB], refs=[REF], polls=[[result("finished")]])
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])
    assert update["approved_artifacts"] == [] and update["platform_refs"] == []

    answer("end")  # re-entering with nothing approved falls back to the human
    run_platform(**{k: v for k, v in update.items() if k in ("approved_artifacts", "platform_refs")})
    assert len(fake.submitted) == 1


def test_platform_node_follows_a_run_it_already_submitted(platform):
    """Re-entered while a run is being tracked: poll it, do not submit again."""
    fake = platform(jobs=[JOB], refs=[REF], polls=[[result("finished")]])
    update = lab_platform.lab_platform_node(
        {"messages": [], "approved_artifacts": [], "platform_refs": [REF]})
    assert fake.submitted == [] and fake.polled == [[REF]]
    assert update["run_active"] is False


def test_platform_node_reports_a_failed_run(platform):
    platform(jobs=[JOB], refs=[REF], polls=[[result("failed", "RuntimeError('Err=28')")]])
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])

    (message,) = update["messages"]
    assert text_of(message).startswith("[Lab platform]\nstatus: error")
    assert "Err=28" in text_of(message)
    assert update["human_decision"] == "error" and update["run_active"] is True


def test_platform_node_reports_a_submission_the_service_refused(platform):
    fake = platform(jobs=[JOB], refs=[], problems=["a.prog: refused (409 no free capacity)"])
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])

    assert fake.polled == []  # nothing was accepted, so there is nothing to follow
    (message,) = update["messages"]
    assert text_of(message).startswith("[Lab platform]\nstatus: error")
    assert "409 no free capacity" in text_of(message)
    assert update["human_decision"] == "error" and update["run_active"] is True
    assert update["approved_artifacts"] == []


def test_platform_node_reports_the_rest_of_a_partial_batch(platform):
    platform(jobs=[JOB, dict(JOB, label="b.prog")], refs=[REF],
             problems=["b.prog: refused (409 no free capacity)"],
             polls=[[result("finished")]])
    (message,) = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])["messages"]
    assert "b.prog" in text_of(message) and "409" in text_of(message)


def test_platform_node_asks_when_the_run_outlasts_the_deadline(platform, answer, monkeypatch):
    """A run can outlive any budget, and the service has no way to cancel one."""
    fake = platform(jobs=[JOB], refs=[REF], polls=[[result("pending", "running")]])
    monkeypatch.setattr(lab_platform, "POLL_DEADLINE", 0)

    payloads = answer("end")
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])
    assert payloads[0]["type"] == "platform_wait"
    assert [o["key"] for o in payloads[0]["options"]] == ["wait", "end"]
    assert "running" in payloads[0]["question"]
    assert update["human_decision"] == "end"            # → END
    assert len(fake.submitted) == 1  # stopping following it does not send it again
    # The run is still going, and the service has no run list: a ref dropped
    # here is a run nobody can ask after again. It stays, and so does the way
    # back to it.
    assert update["platform_refs"] == [REF] and update["run_active"] is True
    assert update["approved_artifacts"] == [] and update["platform_backlog"] == []
    assert "still running" in text_of(update["messages"][0])


def test_platform_node_keeps_waiting_when_the_human_says_so(platform, answer, monkeypatch):
    fake = platform(jobs=[JOB], refs=[REF],
                    polls=[[result("pending", "running")], [result("finished")]])
    monkeypatch.setattr(lab_platform, "POLL_DEADLINE", 0)

    answer("wait")
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])
    assert len(fake.polled) == 2 and update["human_decision"] == "finished"


# --- with no job: the human stands in for the platform, as before ------------- #
def test_platform_node_without_a_job_asks_the_human(platform, answer):
    platform()
    payloads = answer({"choice": "finished", "message": "images at /data/run1"})
    update = run_platform(approved_process="cage2_automation/processes/w.py")

    assert payloads[0]["type"] == "platform"
    assert payloads[0]["process"] == "cage2_automation/processes/w.py"
    assert [o["key"] for o in payloads[0]["options"]] == ["finished", "error", "end"]
    (message,) = update["messages"]
    assert message_kind(message) == PLATFORM
    assert text_of(message) == (
        "[Lab platform]\nstatus: finished\nprocess: cage2_automation/processes/w.py\n"
        "results: images at /data/run1"
    )
    assert update["run_active"] is False and update["human_decision"] == "finished"
    assert update["platform_event"] == event_of(message).to_dict()


def test_platform_node_error_from_the_human_keeps_the_run_active(platform, answer):
    platform()
    answer({"choice": "error", "message": "BlueWasher Err=28"})
    update = run_platform(approved_process="cage2_automation/processes/w.py")
    (message,) = update["messages"]
    assert text_of(message) == (
        "[Lab platform]\nstatus: error\nprocess: cage2_automation/processes/w.py\n"
        "device_response: BlueWasher Err=28"
    )
    assert update["run_active"] is True and update["human_decision"] == "error"


def test_platform_node_empty_text_and_end(platform, answer):
    platform()
    answer({"choice": "finished", "message": ""})
    (message,) = run_platform()["messages"]
    assert text_of(message) == "[Lab platform]\nstatus: finished\nresults: not given"
    answer("end")
    assert run_platform() == {"human_decision": "end", "run_active": False}


def test_revision_message_is_tagged(answer, process_dir, validated, output_root):
    answer({"choice": "revise", "message": "use 200 µL"})
    update = human_approve.human_approval_node({"messages": [], "artifact_snapshot": {}})
    (message,) = update["messages"]
    assert message_kind(message) == REVISION and text_of(message) == "use 200 µL"
    assert "artifact_snapshot" not in update  # a revision keeps the baseline


def test_approval_freezes_what_was_approved(answer, process_dir, validated, output_root):
    """The platform submits these bytes, so a later edit cannot change what runs."""
    from core.tools import workspace

    process = process_dir / "w.py"
    process.write_text("v = 1", encoding="utf-8")
    program = workspace.ensure_output_dir("protocol_designs") / "a.prog"
    program.write_text("rackhome\n", encoding="utf-8")

    answer("approve")
    update = human_approve.human_approval_node({"messages": [], "artifact_snapshot": {}})
    frozen = {entry["kind"]: entry for entry in update["approved_artifacts"]}
    assert frozen["process"]["text"] == "v = 1" and frozen["program"]["text"] == "rackhome\n"
    assert frozen["program"]["path"].endswith("a.prog")

    process.write_text("v = 2", encoding="utf-8")  # changed after the human said yes
    assert frozen["process"]["text"] == "v = 1"


def test_a_revision_freezes_nothing(answer, process_dir, validated, output_root):
    (process_dir / "w.py").write_text("v = 1", encoding="utf-8")
    answer({"choice": "revise", "message": "again"})
    update = human_approve.human_approval_node({"messages": [], "artifact_snapshot": {}})
    assert "approved_artifacts" not in update


# ---------------------------------------------------------------------------- #
# What the approval screen shows
# ---------------------------------------------------------------------------- #
# The human is approving irreversible hardware runs. Until 2026-12-22 the
# screen showed a program as a bare filename: no check, no run parameters, no
# word on whether the platform could take them. A process file had its
# validator output; a program had nothing.

GOOD_PROGRAM = """# washer-run: n_washes=2 coverage_checks=0,1,2
setsuctionrotor
suctionpumpon
rackhome
rackwaitready
doorclose
rotormoveendless 800 1000 600 600 1
wait 5000
stopcentrifugation
dooropen
rackposout
rackwaitready
suctionpumpoff
"""


@pytest.fixture
def approved_program(tmp_path, monkeypatch):
    """One changed program artifact, and the baseline that makes it changed."""
    from core.agents import artifacts

    folder = tmp_path / "progs"
    folder.mkdir()
    path = folder / "wash_a.prog"
    path.write_text(GOOD_PROGRAM, encoding="utf-8")
    monkeypatch.setattr(artifacts, "changed_artifacts",
                        lambda _b: [artifacts.Artifact(kind=artifacts.PROGRAM,
                                                      key=f"program:{path}", path=path)])
    monkeypatch.setattr(human_approve, "changed_artifacts", artifacts.changed_artifacts)
    monkeypatch.setattr(human_approve, "snapshot", dict)
    return path


def _approval_payload(monkeypatch) -> dict:
    captured: dict = {}

    def fake_interrupt(payload):
        captured.update(payload)
        return {"choice": "end", "message": ""}

    monkeypatch.setattr(human_approve, "interrupt", fake_interrupt)
    human_approve.human_approval_node({"messages": [], "artifact_snapshot": {}})
    return captured


def test_a_program_is_shown_with_its_check(approved_program, monkeypatch) -> None:
    entry = _approval_payload(monkeypatch)["files"][0]
    assert "PASS" in entry["validation"]


def test_the_run_parameters_are_shown(approved_program, monkeypatch) -> None:
    """n_washes decides how many times the plate is washed: show it."""
    assert "2 washes" in _approval_payload(monkeypatch)["platform"]


def test_the_screen_says_what_the_platform_would_do(approved_program, monkeypatch) -> None:
    payload = _approval_payload(monkeypatch)
    assert "wash test" in payload["platform"]


def test_the_screen_holds_no_platform_line_without_jobs(monkeypatch, tmp_path) -> None:
    """A file no service can run: the human answers for the platform, so no line."""
    monkeypatch.setattr(human_approve, "changed_artifacts", lambda _b: [])
    monkeypatch.setattr(human_approve, "snapshot", dict)
    assert not _approval_payload(monkeypatch).get("platform")


# ---------------------------------------------------------------------------- #
# A batch that is part finished and part failed
# ---------------------------------------------------------------------------- #
# Three plates go in and two come back washed. The event carries one status,
# and it is `error`, which reads as "go and fix something" -- but two plates
# hold the data the round was for. Both halves have to survive into the
# message, or the agent drops the good plates and analyses nothing.


def _mixed_report():
    from core.agents import lab_platform

    refs = [{"label": "a.prog", "id": "r1"},
            {"label": "b.prog", "id": "r2"},
            {"label": "c.prog", "id": "r3"}]
    results = [
        {**refs[0], "state": "finished", "detail": "finished with 2 coverage image(s): ..."},
        {**refs[1], "state": "finished", "detail": "finished with no coverage images: ..."},
        {**refs[2], "state": "failed", "detail": "RuntimeError('rack jammed')"},
    ]
    return lab_platform._report(refs, results, ["d.prog: refused, no free slot"])


def test_a_mixed_batch_reports_the_runs_that_worked() -> None:
    event = _mixed_report()["messages"][0].content
    assert "a.prog" in event and "b.prog" in event
    assert "coverage image" in event


def test_a_mixed_batch_reports_the_run_that_failed() -> None:
    event = _mixed_report()["messages"][0].content
    assert "rack jammed" in event


def test_a_mixed_batch_keeps_what_never_started() -> None:
    event = _mixed_report()["messages"][0].content
    assert "no free slot" in event


def test_a_mixed_batch_says_how_it_split() -> None:
    """One status cannot say "2 of 3": the message has to."""
    event = _mixed_report()["messages"][0].content
    assert "2 of 3" in event or "2 finished" in event


# ---------------------------------------------------------------------------- #
# Nothing was approved, so there is nothing for the platform to report
# ---------------------------------------------------------------------------- #
# `run_active` survives an error event on purpose: the run is paused at the
# step, not over, so the agent's next `done` goes back to the platform. But
# once the human has answered the error and the agent's next turn is an
# analysis, no files are waiting and no run is in flight. Asking "what
# happened to the approved files?" then names files that do not exist.


def test_the_platform_is_not_asked_when_nothing_was_approved(platform, monkeypatch) -> None:
    from core.agents import lab_platform

    def no_interrupt(_payload):
        raise AssertionError("the human was asked to stand in for a run that is not there")

    monkeypatch.setattr(lab_platform, "ask_human", no_interrupt)
    update = lab_platform.lab_platform_node(
        {"messages": [], "run_active": True, "platform_refs": [], "approved_artifacts": []}
    )
    assert update["run_active"] is False
    assert update.get("human_decision") not in ("finished", "error")   # → END


def test_the_platform_is_still_asked_for_files_it_cannot_run(platform, monkeypatch) -> None:
    """A process file: approved, but this service takes none of them."""
    from core.agents import lab_platform

    asked: dict = {}
    monkeypatch.setattr(lab_platform, "ask_human",
                        lambda payload: (asked.update(payload), ("finished", "done"))[1])
    platform.jobs = []
    lab_platform.lab_platform_node(
        {"messages": [], "run_active": True, "platform_refs": [],
         "approved_artifacts": [{"kind": "process", "path": "p.py", "text": "x"}]}
    )
    assert asked["type"] == "platform"


# ---------------------------------------------------------------------------- #
# A batch the platform would not take whole
# ---------------------------------------------------------------------------- #
# Three arms approved, one slot free: one runs and two come back 409. The one
# that ran did finish, so the event says `finished` -- true of that run and
# false of the round. A real run on 2026-12-22 produced exactly this, and only
# the `note:` lines said that two thirds of the round never happened.


def _short_report():
    from core.agents import lab_platform

    refs = [{"label": "ran.prog", "id": "r3"}]
    results = [{**refs[0], "state": "finished", "detail": "finished with no coverage images"}]
    problems = ["a.prog: refused (409: no free slot)", "b.prog: refused (409: no free slot)"]
    return lab_platform._report(refs, results, problems, submitted=3)


def test_a_batch_that_was_cut_short_says_how_many_started() -> None:
    event = _short_report()["messages"][0].content
    assert "1 of 3" in event


def test_a_batch_that_was_cut_short_still_names_the_refusals() -> None:
    event = _short_report()["messages"][0].content
    assert event.count("refused") == 2


def test_a_whole_batch_that_ran_needs_no_caveat() -> None:
    from core.agents import lab_platform

    refs = [{"label": "a.prog", "id": "r1"}, {"label": "b.prog", "id": "r2"}]
    results = [{**r, "state": "finished", "detail": "finished"} for r in refs]
    event = lab_platform._report(refs, results, [], submitted=2)["messages"][0].content
    assert "2 of 2 finished" in event


# ---------------------------------------------------------------------------- #
# A batch bigger than the platform
# ---------------------------------------------------------------------------- #
# The washer takes three tests at a time and keeps no queue, so a round of
# seven comes back refused four times over. Those four used to be reported as
# problems and dropped: `approved_artifacts` was cleared with the submission and
# the approval gate had already baselined their mtimes, so nothing on disk and
# nothing in the state could bring them back. Seen on 2026-12-26 in
# 20261226-161736-882391, where three programs were approved, never washed, and
# never mentioned again. The node is the queue now.


def jobs(*names):
    return [{"label": f"{n}.prog", "source": f"outputs/c/{n}.prog",
             "payload": {"protocol": n, "n_washes": 2, "coverage_checks": [1]}} for n in names]


def refs_for(*names):
    return [{"label": f"{n}.prog", "id": f"run_{n}"} for n in names]


def finished_for(*names):
    return [{**ref, "state": "finished", "detail": "finished with no coverage images"}
            for ref in refs_for(*names)]


def test_a_batch_bigger_than_the_platform_goes_in_as_slots_free(platform):
    """Seven approved, three slots: the node feeds the rest in and all seven run."""
    seven = jobs("p1", "p2", "p3", "p4", "p5", "p6", "p7")
    fake = platform(
        jobs=seven,
        rounds=[(refs_for("p1", "p2", "p3"), [], seven[3:]),
                (refs_for("p4", "p5", "p6"), [], seven[6:]),
                (refs_for("p7"), [], [])],
        polls=[finished_for("p1", "p2", "p3", "p4", "p5", "p6", "p7")],
    )
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])

    assert [[j["label"] for j in batch] for batch in fake.submitted] == [
        ["p1.prog", "p2.prog", "p3.prog", "p4.prog", "p5.prog", "p6.prog", "p7.prog"],
        ["p4.prog", "p5.prog", "p6.prog", "p7.prog"],
        ["p7.prog"],
    ]
    event = text_of(update["messages"][0])
    assert "7 of 7 finished" in event
    assert update["platform_backlog"] == [] and update["run_active"] is False


def test_the_backlog_is_only_offered_again_when_a_run_ends(platform):
    """A slot opens when a run ends and at no other moment; asking in between is noise."""
    two = jobs("p1", "p2")
    fake = platform(
        jobs=two,
        rounds=[(refs_for("p1"), [], two[1:]), (refs_for("p2"), [], [])],
        polls=[[{**refs_for("p1")[0], "state": "pending", "detail": "running"}],
               finished_for("p1", "p2")],
    )
    run_platform(approved_artifacts=[PROGRAM_ARTIFACT])
    assert len(fake.submitted) == 2 and len(fake.polled) == 3


def test_the_queue_waits_for_a_slot_rather_than_handing_work_back(platform, monkeypatch):
    """A full platform is waited on: the node asks again until a slot appears."""
    two = jobs("p1", "p2")
    waiting = [dict(job, note="no free slot right now") for job in two]
    fake = platform(
        jobs=two,
        # full, full, then room for both
        rounds=[([], [], waiting), ([], [], waiting), (refs_for("p1", "p2"), [], [])],
        polls=[finished_for("p1", "p2")],
    )
    monkeypatch.setattr(lab_platform, "SLOT_DEADLINE", 1e6)   # the human is not needed here
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])

    assert len(fake.submitted) == 3 and fake.polled == [refs_for("p1", "p2")]
    assert "2 of 2 finished" in text_of(update["messages"][0])
    assert update["platform_backlog"] == [] and update["run_active"] is False


def test_a_queue_that_gets_no_slot_goes_to_the_human_and_nothing_is_dropped(platform, answer,
                                                                            monkeypatch):
    """The only way out with work still queued: the human says stop, and it is kept."""
    four = jobs("p1", "p2", "p3", "p4")
    waiting = [dict(job, note="no free slot right now") for job in four]
    platform(jobs=four, rounds=[([], [], waiting)])
    monkeypatch.setattr(lab_platform, "SLOT_DEADLINE", 0)

    payloads = answer("end")
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])

    assert payloads[0]["type"] == "platform_wait"
    assert "4 queued, waiting for a slot" in payloads[0]["question"]
    assert update["platform_backlog"] == waiting
    assert update["approved_artifacts"] == []   # it travels as a job, never as an artifact
    assert update["run_active"] is True         # which is what routes the next `done` back here
    event = text_of(update["messages"][0])
    assert "status: error" in event and "0 of 4 finished, 4 still to submit" in event
    assert "p1.prog, p2.prog, p3.prog, p4.prog" in event
    assert "no free slot right now" in event
    assert "Do not rewrite them" in event


def test_the_human_is_not_asked_about_the_same_slot_twice(platform, answer, monkeypatch):
    """Told to keep waiting, the node waits on the long budget instead of asking again."""
    one = jobs("p1")
    waiting = [dict(job, note="no free slot right now") for job in one]
    fake = platform(jobs=one,
                    rounds=[([], [], waiting), ([], [], waiting), (refs_for("p1"), [], [])],
                    polls=[finished_for("p1")])
    monkeypatch.setattr(lab_platform, "SLOT_DEADLINE", 0)

    payloads = answer("wait")
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])

    assert len(payloads) == 1                       # asked once, not once per pass
    assert len(fake.submitted) == 3
    assert "status: finished" in text_of(update["messages"][0])


def test_re_entering_sends_the_backlog_and_nothing_else(platform):
    """The regression: a job the platform had no room for comes back without a file change.

    The approval gate cannot bring it back — it reads mtimes, and those were
    baselined the moment the human approved. The backlog is the only way home.
    """
    waiting = jobs("p4", "p5")
    fake = platform(rounds=[(refs_for("p4", "p5"), [], [])],
                    polls=[finished_for("p4", "p5")])
    update = lab_platform.lab_platform_node(
        {"messages": [], "approved_artifacts": [], "platform_backlog": waiting})

    assert fake.submitted == [waiting] and fake.asked == [[]]
    assert "2 of 2 finished" in text_of(update["messages"][0])
    assert update["platform_backlog"] == [] and update["run_active"] is False


def test_a_fresh_approval_replaces_the_backlog_entry_for_the_same_file(platform):
    """The human can approve a revised program while the old one still waits."""
    old, new = jobs("p1")[0], dict(jobs("p1")[0], payload={"protocol": "revised"})
    other = jobs("p2")[0]
    assert lab_platform._merge([new], [old, other]) == [new, other]
    assert lab_platform._merge([], [old, other]) == [old, other]


def test_a_job_that_cannot_run_as_it_stands_is_not_kept(platform):
    """A linter failure is the agent's to fix: keeping it would only refuse it again."""
    fake = platform(jobs=jobs("bad"), rounds=[([], ["bad.prog: not submitted, linter says FAIL"], [])])
    update = run_platform(approved_artifacts=[PROGRAM_ARTIFACT])

    assert fake.submitted and update["platform_backlog"] == []
    assert "status: error" in text_of(update["messages"][0])
    assert update["run_active"] is True   # the error routes the agent back to fix it
