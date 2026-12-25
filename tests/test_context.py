"""visible_messages: what the agent's model is given (task segments, REFRACTOR_PLAN.md Phase 4)."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from core.agents.context import (
    CARRY_OVER_HEADER,
    segment_start_index,
    skill_files_read,
    text_of,
    visible_messages,
)
from core.agents.message_kinds import (
    ANSWER,
    LEGACY_DEVICE_REPLY_PREFIX,
    LEGACY_RUN_FINISHED_PREFIX,
    NUDGE,
    PLATFORM,
    REVISION,
    tagged,
)
from core.agents.platform_event import PlatformEvent, to_message
from core.prompts.prompts import DONE_HANDOFF, HUMAN_HANDOFF, NUDGE_TEXT
from tests.conftest import assert_paired, call, load_conversation

A = "lab_agent"
SKILL = "skills/literature_search/SKILL.md"
REF = "skills/literature_search/references/pubmed.md"
BUILD_SKILL = "skills/protocol_design/SKILL.md"


def ai(text="", *calls, name=A, id=None):
    return AIMessage(content=text, name=name, tool_calls=list(calls), id=id)


def tool(call_id, content="ok", name="python_executor"):
    return ToolMessage(content=content, tool_call_id=call_id, name=name)


def reading(call_id, path, content="SKILL TEXT"):
    return [ai("", call("read_file", call_id, file_path=path)), tool(call_id, content, "read_file")]


def kinds(view):
    return [type(m).__name__[0] for m in view]


def texts(view):
    return [text_of(m) for m in view]


def tool_ids(view):
    return [m.tool_call_id for m in view if isinstance(m, ToolMessage)]


def finished(results="data.csv"):
    return to_message(PlatformEvent(status="finished", results=results))


def error(response="Err=28"):
    return to_message(PlatformEvent(status="error", device_response=response))


def literature_then_build():
    """A question answered from the literature, then a build request."""
    return [
        HumanMessage("What do studies say about wash shear on Vero E6?"),
        *reading("l1", SKILL),
        *reading("l2", REF, "PUBMED REF"),
        ai("", call("python_executor", "l3", code="search()")),
        tool("l3", "PAPERS"),
        ai(f"Gentle washes keep more cells (PMID 1).\n{DONE_HANDOFF}"),
        HumanMessage("Build a wash test on 2 plates."),
        *reading("b1", BUILD_SKILL, "BUILD SKILL"),
    ]


# ---------------------------------------------------------------------------- #
# Segments
# ---------------------------------------------------------------------------- #
def test_a_new_request_hides_the_previous_segments_tool_traffic():
    view = visible_messages(literature_then_build())
    assert tool_ids(view) == ["b1"]
    joined = "\n".join(texts(view))
    assert "PAPERS" not in joined and "PUBMED REF" not in joined and "BUILD SKILL" in joined
    assert_paired(view)


def test_the_spine_is_always_shown():
    messages = literature_then_build()
    view = visible_messages(messages)
    for m in messages:
        if isinstance(m, HumanMessage):
            assert m in view
    assert f"Gentle washes keep more cells (PMID 1).\n{DONE_HANDOFF}" in texts(view)


def test_carry_over_note_follows_the_segment_start_and_lists_the_skill_files():
    view = visible_messages(literature_then_build())
    start = texts(view).index("Build a wash test on 2 plates.")
    note = view[start + 1]
    assert isinstance(note, HumanMessage) and text_of(note).startswith(CARRY_OVER_HEADER)
    assert text_of(note).splitlines()[-2:] == [f"- {SKILL}", f"- {REF}"]
    assert kinds(view)[start:] == ["H", "H", "A", "T"]


def test_no_note_without_skill_reads_in_the_previous_segment():
    messages = [
        HumanMessage("q1"), ai("", call("python_executor", "c", code="x")), tool("c"),
        ai(f"a1\n{DONE_HANDOFF}"), HumanMessage("q2"),
    ]
    view = visible_messages(messages)
    assert not any(text_of(m).startswith(CARRY_OVER_HEADER) for m in view)
    assert texts(view) == ["q1", f"a1\n{DONE_HANDOFF}", "q2"]


@pytest.mark.parametrize("continuation", [
    tagged("HeLa", ANSWER),
    tagged("use 200 µL", REVISION),
    tagged(NUDGE_TEXT, NUDGE),
])
def test_answers_revisions_and_reminders_continue_the_segment(continuation):
    messages = [
        HumanMessage("Build it."),
        *reading("b1", BUILD_SKILL),
        ai(f"Which line?\n{HUMAN_HANDOFF}"),
        continuation,
        ai("", call("python_executor", "b2", code="write()")),
        tool("b2"),
    ]
    view = visible_messages(messages)
    assert tool_ids(view) == ["b1", "b2"]
    assert not any(text_of(m).startswith(CARRY_OVER_HEADER) for m in view)


@pytest.mark.parametrize("event", [finished(), error()])
def test_a_platform_event_starts_a_segment(event):
    messages = [
        HumanMessage("Build it."),
        *reading("b1", BUILD_SKILL),
        ai(f"Built.\n{DONE_HANDOFF}"),
        event,
        ai("", call("python_executor", "a1", code="analyse()")),
        tool("a1", "ANALYSIS"),
    ]
    view = visible_messages(messages)
    assert tool_ids(view) == ["a1"]
    assert text_of(view[texts(view).index(text_of(event)) + 1]).endswith(f"- {BUILD_SKILL}")


def test_legacy_platform_messages_start_segments_too():
    for prefix in (LEGACY_RUN_FINISHED_PREFIX, LEGACY_DEVICE_REPLY_PREFIX):
        messages = [
            HumanMessage("go"), *reading("r1", SKILL), ai("Done.", name="protocol_agent"),
            HumanMessage(f"{prefix}\nsomething"),
            ai("", call("python_executor", "a1", code="x"), name="research_agent"), tool("a1"),
        ]
        assert tool_ids(visible_messages(messages)) == ["a1"]


def test_text_that_looks_like_a_platform_event_is_a_request():
    typed = HumanMessage("[Lab platform]\nstatus: finished")
    assert segment_start_index([typed]) == 0  # a request starts a segment anyway...
    from core.agents.platform_event import event_of
    assert event_of(typed) is None              # ...but it is not an event


def test_segment_starts_are_configurable():
    messages = literature_then_build()
    view = visible_messages(messages, segment_starts=frozenset({PLATFORM}))
    assert tool_ids(view) == ["l1", "l2", "l3", "b1"]  # requests no longer start segments
    assert not any(text_of(m).startswith(CARRY_OVER_HEADER) for m in view)


def test_only_successful_skill_reads_are_carried_over():
    messages = [
        HumanMessage("q1"),
        *reading("a", SKILL),
        *reading("b", SKILL),                                   # read twice: listed once
        *reading("c", "skills/nope/SKILL.md", "Error: file not found"),
        *reading("d", "cage2_automation/platform_config.yaml"),     # not a skill file
        *reading("e", "lab_capabilities.md",
                 "[resolved 'lab_capabilities.md' → skills/protocol_design/references/"
                 "lab_capabilities.md]\nTEXT"),
        *reading("f", "/abs/repo/skills/x/SKILL.md"),     # absolute path, normalised
        HumanMessage("q2"),
    ]
    assert skill_files_read(messages, 0, len(messages) - 1) == [
        SKILL, "skills/protocol_design/references/lab_capabilities.md",
        "skills/x/SKILL.md"]


def test_the_note_lists_the_previous_segment_only():
    messages = [
        HumanMessage("q1"), *reading("a", SKILL), ai(f"a1\n{DONE_HANDOFF}"),
        HumanMessage("q2"), *reading("b", BUILD_SKILL), ai(f"a2\n{DONE_HANDOFF}"),
        HumanMessage("q3"),
    ]
    note = next(m for m in visible_messages(messages) if text_of(m).startswith(CARRY_OVER_HEADER))
    assert text_of(note).splitlines()[-1] == f"- {BUILD_SKILL}" and SKILL not in text_of(note)


# ---------------------------------------------------------------------------- #
# Rules kept from the two-agent view
# ---------------------------------------------------------------------------- #
def test_parallel_calls_stay_together_and_unanswered_calls_are_hidden():
    messages = [
        HumanMessage("go"),
        ai("", call("read_file", "a", file_path="1"), call("read_file", "b", file_path="2")),
        tool("a", "A"),
        tool("b", "B"),
        ai("", call("python_executor", "c", code="crash()")),  # no result: crashed run
        tagged("are you there?", ANSWER),
    ]
    view = visible_messages(messages)
    assert kinds(view) == ["H", "A", "T", "T", "H"]
    assert_paired(view)


def test_invalid_tool_calls_count_as_tool_traffic():
    bad = AIMessage(content="", name=A, invalid_tool_calls=[
        {"name": "python_executor", "args": "{", "id": "x", "error": "bad json",
         "type": "invalid_tool_call"}])
    assert kinds(visible_messages([HumanMessage("go"), bad])) == ["H"]


def test_state_is_not_modified_and_the_view_is_deterministic():
    messages = literature_then_build()
    before = [m.model_copy(deep=True) for m in messages]
    first = visible_messages(messages)
    assert messages == before
    assert texts(first) == texts(visible_messages(messages))


def test_budget_hides_oldest_activations_of_the_segment_but_never_the_current_one():
    big = "x" * 4_000  # ~1000 tokens each
    messages = [
        HumanMessage("build"),
        ai("", call("python_executor", "1", code="a")), tool("1", big),
        ai(f"q1\n{HUMAN_HANDOFF}"), tagged("a1", ANSWER),
        ai("", call("python_executor", "2", code="b")), tool("2", big),
        ai(f"q2\n{HUMAN_HANDOFF}"), tagged("a2", ANSWER),
        ai("", call("python_executor", "3", code="c")), tool("3", big),
    ]
    assert tool_ids(visible_messages(messages, budget_tokens=1_500)) == ["3"]
    assert "q1\n" + HUMAN_HANDOFF in texts(visible_messages(messages, budget_tokens=1_500))
    assert tool_ids(visible_messages(messages, budget_tokens=10)) == ["3"]
    assert tool_ids(visible_messages(messages, budget_tokens=None)) == ["1", "2", "3"]


# ---------------------------------------------------------------------------- #
# The stored conversations of the two-agent system
# ---------------------------------------------------------------------------- #
def _finals(messages):
    return [m for m in messages
            if isinstance(m, AIMessage) and not m.tool_calls and not m.invalid_tool_calls
            and text_of(m).strip()]


def _size(messages):
    return sum(len(text_of(m)) + len(str(getattr(m, "tool_calls", ""))) for m in messages)


def test_stored_conversations_keep_every_human_and_final_message(conversation):
    _, messages = conversation
    view = visible_messages(messages)
    for m in messages:
        if isinstance(m, HumanMessage):
            assert m in view
    shown = set(texts(view))
    for m in _finals(messages):
        assert text_of(m) in shown


def test_stored_conversations_show_only_the_last_segments_traffic(conversation):
    _, messages = conversation
    view = visible_messages(messages)
    assert_paired(view)
    start = segment_start_index(messages)
    later = {m.tool_call_id for m in messages[start + 1:] if isinstance(m, ToolMessage)}
    assert set(tool_ids(view)) <= later


def test_stored_conversations_view_is_smaller_and_deterministic(conversation):
    _, messages = conversation
    view = visible_messages(messages)
    assert _size(view) <= _size(messages)
    assert texts(view) == texts(visible_messages(messages))


def test_full_loop_view_is_a_fraction_of_the_history():
    _, messages = load_conversation("full_loop_73")
    # Ends on a run-finished message: all tool traffic is out of view.
    view = visible_messages(messages)
    assert tool_ids(view) == []
    assert _size(view) < 0.1 * _size(messages)
    assert text_of(view[-1]).startswith(CARRY_OVER_HEADER)


def test_full_loop_research_request_stays_in_view_verbatim():
    _, messages = load_conversation("full_loop_73")
    request = next(m for m in messages
                   if isinstance(m, AIMessage) and m.name == "research_agent" and not m.tool_calls
                   and text_of(m).rstrip().endswith("HANDOFF: protocol_agent"))
    joined = "\n".join(texts(visible_messages(messages)))
    assert text_of(request) in joined
    for value in ("WashOpt_demo", "washing_optimization", "Squid 1"):
        assert value in joined
