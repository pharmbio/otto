"""The reasoning switches: what each ``.env`` setting puts on the wire.

Three things here are worth a test rather than a comment, because each was
measured against the live service and none of them is guessable from the code:

- ``enable_thinking: false`` in ``chat_template_kwargs`` beats a
  ``reasoning_effort`` sent beside it, so a level must go *without* it. Send
  both and the call does not think, silently.
- ``high`` is not a level this service takes (400: "Supported types are xhigh
  (default), medium, and low"), and it is the word the OpenAI value set invites.
  A typo must stop at the build, not come back as a failed call every turn.
- Off is the default, and it has to be said out loud: thinking is *on* at the
  service unless a request turns it off.

Offline: nothing here calls the service, and ``ChatOpenAI`` is only built, which
makes no request.
"""

from __future__ import annotations

import pytest

from backend.chat_models import (
    build_chat_model,
    choose_reasoning,
    current_reasoning,
    reasoning_params,
)

SWITCHES = (
    "OPENLLM_THINKING",
    "OPENLLM_REASONING_EFFORT",
    "OPENLLM_THINKING_BUDGET",
    "OPENLLM_EXTRA_BODY",
)

OFF = {"chat_template_kwargs": {"enable_thinking": False}}
ON = {"chat_template_kwargs": {"enable_thinking": True}}


@pytest.fixture
def env(monkeypatch):
    """A clean environment: ``.env`` is already loaded when this module imports.

    The interface choice is process-wide, so it is cleared here too, and again
    after the test — one left behind would decide the next test's answer.
    """
    for name in SWITCHES:
        monkeypatch.delenv(name, raising=False)
    choose_reasoning(None)
    yield _set_switches(monkeypatch)
    choose_reasoning(None)


def _set_switches(monkeypatch):

    def set_switches(**values: str):
        for name, value in values.items():
            monkeypatch.setenv(name, value)
        return reasoning_params()

    return set_switches


# ---------------------------------------------------------------------------- #
# What .env asks for
# ---------------------------------------------------------------------------- #


def test_thinking_is_off_unless_asked(env) -> None:
    assert env() == (OFF, None)


def test_on_without_a_level_says_so_explicitly(env) -> None:
    assert env(OPENLLM_THINKING="on") == (ON, None)


@pytest.mark.parametrize("word", ["on", "ON", "true", "1", "yes"])
def test_the_switch_takes_the_usual_words(env, word: str) -> None:
    body, _ = env(OPENLLM_THINKING=word)
    assert body == ON


def test_a_level_travels_without_enable_thinking(env) -> None:
    """Sent together, the chat-template argument wins and nothing thinks."""
    body, effort = env(OPENLLM_THINKING="on", OPENLLM_REASONING_EFFORT="medium")
    assert effort == "medium"
    assert "chat_template_kwargs" not in body


def test_off_beats_a_level(env) -> None:
    """The switch is the switch: a level left over from last week does not revive it."""
    assert env(OPENLLM_THINKING="off", OPENLLM_REASONING_EFFORT="low") == (OFF, None)


def test_a_level_of_none_is_off(env) -> None:
    assert env(OPENLLM_THINKING="on", OPENLLM_REASONING_EFFORT="none") == (OFF, None)


def test_a_budget_rides_with_the_body(env) -> None:
    body, effort = env(
        OPENLLM_THINKING="on", OPENLLM_REASONING_EFFORT="low", OPENLLM_THINKING_BUDGET="600"
    )
    assert body == {"thinking_token_budget": 600}
    assert effort == "low"


def test_a_budget_is_ignored_while_thinking_is_off(env) -> None:
    assert env(OPENLLM_THINKING="off", OPENLLM_THINKING_BUDGET="600") == (OFF, None)


def test_the_raw_escape_hatch_replaces_the_computed_body(env) -> None:
    """What Mistral-Large needs: no chat-template argument at all."""
    body, _ = env(OPENLLM_THINKING="on", OPENLLM_EXTRA_BODY="{}")
    assert body == {}


@pytest.mark.parametrize("bad", ["high", "minimal", "maximum", "2"])
def test_a_level_the_service_refuses_stops_here(env, bad: str) -> None:
    with pytest.raises(RuntimeError, match="xhigh"):
        env(OPENLLM_THINKING="on", OPENLLM_REASONING_EFFORT=bad)


def test_a_switch_that_is_neither_on_nor_off_stops_here(env) -> None:
    with pytest.raises(RuntimeError, match="OPENLLM_THINKING"):
        env(OPENLLM_THINKING="sometimes")


def test_a_budget_that_is_not_a_number_stops_here(env) -> None:
    with pytest.raises(RuntimeError, match="OPENLLM_THINKING_BUDGET"):
        env(OPENLLM_THINKING="on", OPENLLM_THINKING_BUDGET="lots")


def test_the_model_is_built_with_what_the_switches_say(env, monkeypatch) -> None:
    monkeypatch.setenv("OPENLLM_API_KEY", "test-key")
    env(OPENLLM_THINKING="on", OPENLLM_REASONING_EFFORT="xhigh", OPENLLM_THINKING_BUDGET="64")
    model = build_chat_model()
    assert model.reasoning_effort == "xhigh"
    assert model.extra_body == {"thinking_token_budget": 64}


def test_the_model_is_built_quiet_by_default(env, monkeypatch) -> None:
    monkeypatch.setenv("OPENLLM_API_KEY", "test-key")
    model = build_chat_model()
    assert model.reasoning_effort is None
    assert model.extra_body == OFF


# ---------------------------------------------------------------------------- #
# What the person at the keyboard asks for
# ---------------------------------------------------------------------------- #
def test_a_choice_outranks_the_file(env) -> None:
    env(OPENLLM_THINKING="off")
    choose_reasoning("medium")
    body, effort = reasoning_params()
    assert (body, effort) == ({}, "medium")
    assert current_reasoning().chosen is True


def test_a_choice_of_off_outranks_a_file_that_thinks(env) -> None:
    env(OPENLLM_THINKING="on", OPENLLM_REASONING_EFFORT="xhigh")
    choose_reasoning("off")
    assert reasoning_params() == (OFF, None)


def test_env_hands_the_setting_back(env) -> None:
    env(OPENLLM_THINKING="on")
    choose_reasoning("low")
    choose_reasoning("env")
    assert current_reasoning().chosen is False
    assert reasoning_params() == (ON, None)


def test_a_choice_outranks_even_the_escape_hatch(env) -> None:
    """Nothing in a file overrules the person who is watching the run."""
    env(OPENLLM_THINKING="off", OPENLLM_EXTRA_BODY='{"chat_template_kwargs": {"x": 1}}')
    choose_reasoning("xhigh")
    assert reasoning_params() == ({}, "xhigh")


def test_a_choice_still_respects_the_budget_in_the_file(env) -> None:
    """A ceiling is the lab's business, not a thing to pick between two turns."""
    env(OPENLLM_THINKING="off", OPENLLM_THINKING_BUDGET="500")
    choose_reasoning("on")
    body, _ = reasoning_params()
    assert body == {"chat_template_kwargs": {"enable_thinking": True}, "thinking_token_budget": 500}


def test_a_word_that_is_not_a_choice_is_refused(env) -> None:
    with pytest.raises(ValueError, match="xhigh"):
        choose_reasoning("high")


def test_a_choice_survives_a_file_that_would_not_parse(env) -> None:
    """A bad switch in .env stops the agent; a choice is a way back out of it."""
    with pytest.raises(RuntimeError):
        env(OPENLLM_REASONING_EFFORT="high")  # the switch is set; reading it raises
    choose_reasoning("low")
    assert reasoning_params() == ({}, "low")
