"""Chat models, all of them from the Open LLM service.

Every chat model Otto builds comes from here, so the endpoint it talks to and the
arguments each call carries are decided in one place. The model *id* a role runs on
still lives with that role (``agent_system.LAB_MODEL``); this module decides how a
model is called, not which one.

The service is SciLifeLab's (https://openllm.scilifelab.se): an OpenAI-*compatible*
Chat Completions endpoint in front of open-weight models. ``langchain-openai`` is
still the client, and ``openai`` is still a dependency, because that is the protocol
the endpoint speaks — there is no OpenAI account behind Otto any more and no
``OPENAI_API_KEY``. Two things that compatibility does not carry:

* **No ``/responses`` route** — a request there is answered ``405 Method Not
  Allowed``, so Otto is on Chat Completions and ``AIMessage.content`` is a plain
  string. Conversations checkpointed under the OpenAI backend are still in
  ``persistence/agent_checkpoints.sqlite`` and still hold list content with
  ``reasoning`` blocks; ``handoff.py`` and ``context.py`` already read either shape,
  so do not simplify them on the grounds that nothing produces blocks any more.
* **Reasoning is a request parameter, not a model id.** Qwen3's thinking is *on*
  at the service unless a request says otherwise, and the server parses it out of
  the answer: it arrives in ``reasoning_content``, which langchain-openai discards
  (it keeps only official OpenAI fields). So no ``<think>`` block reaches the
  transcript, the work log, or the exit line that ``handoff.handoff_marker`` reads
  off the last line of a final message. What thinking does reach is the bill and
  the wait, and nothing can be shown of it to anyone — hence off by default.

The key is the one thing that cannot be written down here, so it is the only thing
``.env`` must carry. The base URL, the model id and the temperature are constants
below rather than ``os.environ.get`` with a default, because a default that ``.env``
also sets is two sources of truth and the file silently wins. The reasoning switches
are the deliberate exception: they are what an operator flips between runs, they hold
no secret, and ``reasoning_params`` is the one place that reads them.

Reasoning, all optional and all in ``.env``
-------------------------------------------
``OPENLLM_THINKING``         ``on`` / ``off``. Default ``off``.
``OPENLLM_REASONING_EFFORT`` ``low`` / ``medium`` / ``xhigh`` / ``none``, sent as the
                             Chat Completions ``reasoning_effort`` field, and only
                             while thinking is on. **Not** ``high``: this service
                             answers 400, "Unexpected reasoning effort high.
                             Supported types are xhigh (default), medium, and low" —
                             and ``high`` is exactly what the OpenAI value set, and
                             langchain-openai's own docstring, invite you to type.
``OPENLLM_THINKING_BUDGET``  whole tokens; caps the thinking of one call (vLLM's
                             ``thinking_token_budget``). Only while thinking is on.
``OPENLLM_EXTRA_BODY``       the raw escape hatch, as before: valid JSON here replaces
                             the whole computed body, for a model that refuses it
                             (Mistral-Large needs ``{}``, and no effort set).

``.env`` is where the setting lives between runs; it is what Otto starts with. A front
end may override it for the running process with ``choose_reasoning`` (the GUI's status
bar, the TUI's ``/thinking``), and then the person at the keyboard wins over all four
variables, the escape hatch included — they can see what they picked, and the file
cannot answer back. ``choose_reasoning(None)`` hands the setting back to ``.env``, and
so does a restart: nothing about a choice is written down.

Two measurements on this service (vLLM 0.24 behind LiteLLM) decide the shape of
``reasoning_params``. ``enable_thinking: false`` in ``chat_template_kwargs`` beats a
``reasoning_effort`` sent beside it — the call then does not think at all — so a level
goes *without* ``enable_thinking`` and lets the server infer it. And a level is a
ceiling the model need not reach, not a floor: ``xhigh`` ran shorter than ``low`` on
an easy question and spent 3.5k thinking tokens on a hard one.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Optional

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

# Also loaded by agent_runner and agent_system; load_dotenv is idempotent and does not
# overwrite a variable already in the environment. Repeating it here is what lets a
# skill script import this module on its own (see skills/data_visualization).
load_dotenv()

# ---- service ------------------------------------------------------------- #

OPENLLM_BASE_URL = "https://openllm.scilifelab.se/api"

# The id every role falls back to. Ids served at the time of writing:
#   Qwen/Qwen3.8-27B   262k context, tool calls, structured output, multimodal —
#                      the last of which view_image needs.
#   Qwen3-235B-A22B    tool calls and structured output, slower, *not* multimodal
#                      despite what the service's own metadata claims.
#   Mistral-Large-3-675B-Instruct-2512-NVFP4
#                      tool calls, but only with OPENLLM_EXTRA_BODY={} (see below).
#   gemma3-27b         multimodal, but emits no tool calls at all: it answers chat and
#                      so looks healthy, while the lab agent can use none of its tools.
#   bge-m3             embeddings, 1024 dimensions. Not a chat model.
OPENLLM_MODEL = "Qwen/Qwen3.8-27B"

# The OpenAI reasoning models rejected a temperature; this one takes it, and **not 0**.
# At 0 a repeated tool call is an absorbing state: a deterministic tool (read_file on
# the same skill page) returns what it returned last time, the additions to the prompt
# carry no new information, the argmax does not move, and the agent re-sends the
# identical call. CallLimitMiddleware and RECURSION_LIMIT bound that, but the turn is
# spent. 1.0 is what the sister project measured this service on.
OPENLLM_TEMPERATURE = 1.0

# The service answers 503 (nginx, "Service Temporarily Unavailable") while a model is
# being brought up or is at capacity, and an exception reaches LangGraph as a failed
# node: the whole activation is lost, because the agent is one node and nothing inside
# it was checkpointed (a run on 2026-12-22 lost 27 tool calls that way). The openai
# SDK's default of 2 retries covers about a second of that. Six rides out a short blip;
# a longer outage still ends the turn, which is the honest outcome.
OPENLLM_MAX_RETRIES = 6


# ---- reasoning ----------------------------------------------------------- #
# The levels the service takes for this model; its own 400 names them, and it is
# the whole list: "high", the obvious word, is not among them. "none" is how the
# serving stack spells "do not think", so it is folded into the switch below
# rather than kept as a second way of saying off.
REASONING_EFFORTS = ("low", "medium", "xhigh", "none")

# Thinking is off unless .env turns it on (module docstring: it costs tokens and
# latency on every call, and none of it can be shown).
THINKING_DEFAULT = False

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _json_env(name: str) -> Optional[dict]:
    """A dict-valued environment variable; ``None`` when unset, empty or unusable."""
    raw = os.environ.get(name)
    if not raw or not raw.strip():
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _flag_env(name: str, default: bool) -> bool:
    """An on/off environment variable. Raises rather than guess at a third word."""
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise RuntimeError(f"{name}={raw!r} is not on or off (1/0, true/false, yes/no).")


def _int_env(name: str) -> Optional[int]:
    """A positive whole number from the environment, or ``None`` when unset."""
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name}={raw!r} is not a whole number of tokens.") from None
    if value <= 0:
        raise RuntimeError(f"{name}={raw!r} must be above zero; leave it empty for no cap.")
    return value


# What a front end may pick, in the order it should offer them. ``env`` is not a
# setting but the absence of one: follow the file again.
REASONING_CHOICES = ("env", "off", "on", "low", "medium", "xhigh")

# Picked in the interface, for this process only; None means "as .env says".
_chosen: Optional[str] = None


@dataclass(frozen=True)
class Reasoning:
    """How hard one model is asked to think, and who decided it."""

    thinking: bool
    effort: Optional[str] = None   # None while thinking: the model's own level
    budget: Optional[int] = None   # tokens, from OPENLLM_THINKING_BUDGET
    chosen: bool = False           # picked in the interface, not read from .env

    @property
    def choice(self) -> str:
        """These settings as one of ``REASONING_CHOICES``: what an interface shows."""
        if not self.thinking:
            return "off"
        return self.effort or "on"

    def as_dict(self) -> dict[str, Any]:
        """For a front end, which has no business importing this module."""
        return {
            "choice": self.choice,
            "thinking": self.thinking,
            "effort": self.effort,
            "budget": self.budget,
            "chosen": self.chosen,
        }


def reasoning_from_env() -> Reasoning:
    """What ``.env`` asks for.

    Raises:
        RuntimeError: if a switch holds something the service cannot be asked.
            Raised here, once, rather than left to come back as a 400 from every
            model call — ``ModelErrorMiddleware`` would turn each of those into a
            polite end of turn, and the agent would quietly do nothing all day.
    """
    thinking = _flag_env("OPENLLM_THINKING", THINKING_DEFAULT)
    effort = (os.environ.get("OPENLLM_REASONING_EFFORT") or "").strip().lower()
    if effort and effort not in REASONING_EFFORTS:
        raise RuntimeError(
            f"OPENLLM_REASONING_EFFORT={effort!r} is not one of "
            f"{', '.join(REASONING_EFFORTS)}. The service refuses anything else: "
            '"Unexpected reasoning effort high. Supported types are xhigh '
            '(default), medium, and low."'
        )
    if effort == "none":
        thinking = False
    if not thinking:
        # Off is off: a level left behind in .env does not reach the wire, where
        # it would do nothing here and mean a 400 on a model that never took it.
        return Reasoning(thinking=False)
    return Reasoning(True, effort or None, _int_env("OPENLLM_THINKING_BUDGET"))


def choose_reasoning(choice: Optional[str]) -> None:
    """Set the reasoning for this process from a front end.

    A setter, and nothing more: ask ``current_reasoning`` what now holds. Giving
    the setting back to ``.env`` must not depend on ``.env`` being readable —
    that is the state a person uses this to get *out* of.

    Args:
        choice: one of ``REASONING_CHOICES``. ``env`` or ``None`` gives the
            setting back to ``.env``.

    Raises:
        ValueError: for a word that is not a choice. A front end offers a fixed
            list, so this is a bug in the front end, not a misconfiguration.
    """
    global _chosen
    word = (choice or "env").strip().lower()
    if word not in REASONING_CHOICES:
        raise ValueError(
            f"{word!r} is not a reasoning choice: {', '.join(REASONING_CHOICES)}."
        )
    _chosen = None if word == "env" else word


def current_reasoning() -> Reasoning:
    """What the next model built will be asked to do: the choice, else ``.env``."""
    if _chosen is None:
        return reasoning_from_env()
    if _chosen == "off":
        return Reasoning(thinking=False, chosen=True)
    effort = _chosen if _chosen in REASONING_EFFORTS else None
    # The budget stays the file's business: it is a ceiling the lab sets once,
    # not something anyone picks between two turns.
    return Reasoning(True, effort, _int_env("OPENLLM_THINKING_BUDGET"), chosen=True)


def reasoning_params() -> tuple[dict, Optional[str]]:
    """``(extra_body, reasoning_effort)`` for one model, from ``current_reasoning``.

    Read on every build rather than frozen into constants at import, so that a
    choice, a notebook or a test is seen by the next model without a restart.

    Returns:
        The body to pass through to the serving stack (``{}`` for none), and the
        ``reasoning_effort`` field, or ``None`` when no level is asked for.
    """
    settings = current_reasoning()
    body: dict[str, Any] = {}
    if not settings.thinking:
        # Said explicitly, because the default at the service is to think, and
        # this is the one line that stops it.
        body["chat_template_kwargs"] = {"enable_thinking": False}
    else:
        # With a level, the level decides and ``enable_thinking`` is left out:
        # sent together, the chat-template argument wins and nothing thinks.
        if not settings.effort:
            body["chat_template_kwargs"] = {"enable_thinking": True}
        if settings.budget:
            body["thinking_token_budget"] = settings.budget

    if settings.chosen:
        # Someone picked this in the interface while watching: nothing in a file
        # overrules that, not even the escape hatch.
        return body, settings.effort
    # A model that refuses the computed body (Mistral-Large: "chat_template is not
    # supported for Mistral tokenizers") is served by setting OPENLLM_EXTRA_BODY={}.
    override = _json_env("OPENLLM_EXTRA_BODY")
    return (override if override is not None else body), settings.effort


# ---- builder ------------------------------------------------------------- #
def build_chat_model(model_name: str = OPENLLM_MODEL, *, stream: bool = True) -> ChatOpenAI:
    """A chat model on the Open LLM service.

    Args:
        model_name: The served model id. Defaults to ``OPENLLM_MODEL``.
        stream: Whether the model may stream when a caller asks it to. ``False`` is
            for one-shot helpers whose output is JSON and has nothing to show token
            by token (``skills/data_visualization``'s ``figure_check``).

    Returns:
        The configured ``ChatOpenAI``.

    Raises:
        RuntimeError: if ``OPENLLM_API_KEY`` is not set. Raised here rather than
            left to surface as a 401 from several layers inside the first run.
            Also if a reasoning switch holds a value the service refuses
            (``reasoning_params``).
    """
    api_key = os.environ.get("OPENLLM_API_KEY")
    if not api_key:
        raise RuntimeError(
            "OPENLLM_API_KEY is not set; put it in .env at the repo root before "
            "running the agent."
        )
    body, effort = reasoning_params()
    extra: dict[str, Any] = {}
    if body:
        extra["extra_body"] = dict(body)
    if effort:
        extra["reasoning_effort"] = effort
    return ChatOpenAI(
        model=model_name,
        api_key=api_key,
        base_url=OPENLLM_BASE_URL,
        temperature=OPENLLM_TEMPERATURE,
        disable_streaming=not stream,
        max_retries=OPENLLM_MAX_RETRIES,
        **extra,
    )
