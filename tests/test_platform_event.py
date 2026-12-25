"""PlatformEvent and message kinds: one event type, read from metadata, rendered the same way."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_from_dict, messages_to_dict

from core.agents.message_kinds import (
    ANSWER,
    LEGACY_DEVICE_REPLY_PREFIX,
    LEGACY_RUN_FINISHED_PREFIX,
    META_KEY,
    PLATFORM,
    REQUEST,
    message_kind,
    starts_segment,
    tagged,
)
from core.agents.platform_event import (
    ERROR,
    FINISHED,
    PlatformEvent,
    event_of,
    render,
    to_message,
)


def test_render_orders_fields_and_skips_empty_ones():
    event = PlatformEvent(status=ERROR, note="operator: retried once", process="p.py",
                          step="wash (BlueWasher)", device_response="Err=28", results="")
    assert render(event) == (
        "[Lab platform]\nstatus: error\nprocess: p.py\nstep: wash (BlueWasher)\n"
        "device_response: Err=28\nnote: operator: retried once"
    )


def test_multiline_values_stay_one_field():
    text = render(PlatformEvent(status=ERROR, device_response="Err=28\nrotor jammed"))
    assert text.splitlines()[-2:] == ["device_response: Err=28", "  rotor jammed"]


def test_status_must_be_known():
    with pytest.raises(ValueError):
        PlatformEvent(status="paused")


@pytest.mark.parametrize("event", [
    PlatformEvent(status=FINISHED, process="p.py", results="/data/run1"),
    PlatformEvent(status=ERROR, process="p.py", device_response="Err=33"),
])
def test_round_trip_through_the_message_and_the_checkpoint_format(event):
    message = to_message(event)
    assert message_kind(message) == PLATFORM and starts_segment(message)
    assert event_of(message) == event
    (restored,) = messages_from_dict(messages_to_dict([message]))  # as stored in SQLite
    assert event_of(restored) == event


def test_legacy_messages_are_read_as_events():
    done = event_of(HumanMessage(f"{LEGACY_RUN_FINISHED_PREFIX}\nresults at x.csv"))
    assert done == PlatformEvent(status=FINISHED, note="results at x.csv")
    reply = event_of(HumanMessage(f"{LEGACY_DEVICE_REPLY_PREFIX}\nErr=28"))
    assert reply == PlatformEvent(status=ERROR, note="Err=28")
    assert event_of(HumanMessage(LEGACY_RUN_FINISHED_PREFIX)).note is None


def test_typed_text_is_never_an_event():
    for text in ("[Lab platform]\nstatus: finished", "status: error"):
        typed = HumanMessage(text)
        assert message_kind(typed) == REQUEST and event_of(typed) is None


def test_a_tagged_message_of_another_kind_is_not_read_by_its_prefix():
    answer = tagged(f"{LEGACY_RUN_FINISHED_PREFIX}\n(quoted)", ANSWER)
    assert message_kind(answer) == ANSWER and event_of(answer) is None


def test_message_kinds_of_other_messages():
    assert message_kind(AIMessage("x")) == "agent"
    assert message_kind(AIMessage("x", additional_kwargs={META_KEY: {"kind": "call_limit"}})) == "call_limit"
    assert message_kind(ToolMessage("x", tool_call_id="1")) == "tool"
    assert message_kind(None) is None
    assert not starts_segment(tagged("yes", ANSWER))


def test_tagged_messages_have_ids_and_no_name():
    message = tagged("x", ANSWER)
    assert message.id and message.name is None  # langchain-openai would send a name to the API
