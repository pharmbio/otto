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
* **No server-side reasoning.** Thinking is turned off instead, in
  ``OPENLLM_EXTRA_BODY``: left on, Qwen3's ``<think>`` block arrives as ordinary
  content and lands in the transcript, in the work log, and in front of the exit
  line that ``handoff.handoff_marker`` reads off the last line of a final message.

The key is the one thing that cannot be written down here, so it is the only thing
``.env`` carries. The base URL, the model id and the temperature are constants below
rather than ``os.environ.get`` with a default, because a default that ``.env`` also
sets is two sources of truth and the file silently wins. ``OPENLLM_EXTRA_BODY`` stays
environment-readable: it is the escape hatch for a model that rejects the default.
"""

from __future__ import annotations

import json
import os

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


def _json_env(name: str, default: dict) -> dict:
    """A dict-valued environment variable, falling back to ``default`` if unusable."""
    raw = os.environ.get(name)
    if not raw or not raw.strip():
        return default
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return default
    return value if isinstance(value, dict) else default


# Passed straight through to the serving stack on every call. The default turns Qwen3's
# thinking mode off (see the module docstring). It is a vLLM chat-template argument and
# not universal — Mistral-Large refuses it outright ("chat_template is not supported for
# Mistral tokenizers"), so that model needs OPENLLM_EXTRA_BODY={}.
OPENLLM_EXTRA_BODY = _json_env(
    "OPENLLM_EXTRA_BODY", {"chat_template_kwargs": {"enable_thinking": False}}
)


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
    """
    api_key = os.environ.get("OPENLLM_API_KEY")
    if not api_key:
        raise RuntimeError(
            "OPENLLM_API_KEY is not set; put it in .env at the repo root before "
            "running the agent."
        )
    extra = {"extra_body": dict(OPENLLM_EXTRA_BODY)} if OPENLLM_EXTRA_BODY else {}
    return ChatOpenAI(
        model=model_name,
        api_key=api_key,
        base_url=OPENLLM_BASE_URL,
        temperature=OPENLLM_TEMPERATURE,
        disable_streaming=not stream,
        max_retries=OPENLLM_MAX_RETRIES,
        **extra,
    )
