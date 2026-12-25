"""Turn agent/runtime exceptions into something a user can act on.

The raw exception is never thrown away — the CLI keeps it for ``/debug`` — but
what gets shown first is a plain-language cause plus the concrete next step.
``AuthenticationError: Error code: 401 - {'error': {'message': 'Incorrect API
key provided: sk-***'}}`` tells a lab scientist nothing; "Your OPENLLM_API_KEY
was rejected → check the key in .env" tells them everything.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass
class FriendlyError:
    title: str
    message: str
    hints: list[str] = field(default_factory=list)
    detail: str = ""  # the raw "TypeName: message", always available


def _text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def explain(exc: BaseException) -> FriendlyError:
    """Best-effort translation of ``exc`` into an actionable message."""
    name = type(exc).__name__
    blob = f"{name} {exc}".lower()
    detail = _text(exc)

    # --- configuration -------------------------------------------------- #
    if "openllm_api_key" in blob or "openai_api_key" in blob or (
        "api key" in blob and ("must be set" in blob or "not set" in blob)
    ):
        return FriendlyError(
            "No API key",
            "The agent needs an Open LLM service API key and none was found.",
            [
                "Add OPENLLM_API_KEY=sk-... to the .env file in the repo root.",
                "Get one from https://openllm.scilifelab.se if you have none.",
                "Then restart Otto (the key is read once at startup).",
            ],
            detail,
        )
    if "authenticationerror" in blob or "incorrect api key" in blob or "401" in blob:
        return FriendlyError(
            "API key rejected",
            "The Open LLM service refused the API key that Otto is using.",
            [
                "Check OPENLLM_API_KEY in .env for typos or a revoked key.",
                "Restart Otto after editing .env.",
            ],
            detail,
        )
    if "permissiondenied" in blob or "403" in blob:
        return FriendlyError(
            "Access denied",
            "The API key is valid but is not allowed to use this model.",
            ["Confirm your Open LLM service account may use the configured model."],
            detail,
        )

    # --- model / request ------------------------------------------------ #
    if "notfounderror" in blob or "does not exist" in blob or "unknown model" in blob:
        return FriendlyError(
            "Model unavailable",
            "The Open LLM service does not serve the configured model.",
            [
                "Set LAB_MODEL in core/agents/agent_system.py to an id "
                "the service serves (the list is in backend/chat_models.py).",
            ],
            detail,
        )
    if "ratelimit" in blob or "429" in blob or "quota" in blob:
        return FriendlyError(
            "Rate limited",
            "The Open LLM service is throttling requests, or the account is out of quota.",
            ["Wait a moment and send the request again.",
             "Check your usage limits if this keeps happening."],
            detail,
        )
    if "context_length" in blob or "maximum context" in blob or "too many tokens" in blob:
        return FriendlyError(
            "Conversation too long",
            "This conversation no longer fits in the model's context window.",
            ["Start a fresh conversation with /new and restate the request."],
            detail,
        )

    # --- connectivity ---------------------------------------------------- #
    if any(k in blob for k in ("apiconnection", "connectionerror", "timeout",
                               "temporary failure", "getaddrinfo", "ssl")):
        return FriendlyError(
            "Cannot reach the Open LLM service",
            "The request to openllm.scilifelab.se never got a response.",
            ["Check your network / VPN and try again."],
            detail,
        )

    # --- the langgraph checkpoint version mismatch ----------------------- #
    if "jsonplusserializer" in blob or ("no attribute" in blob and "dumps" in blob):
        return FriendlyError(
            "Conversation store incompatible",
            "The installed langgraph checkpoint packages disagree on their "
            "serializer API, so conversations cannot be saved or loaded.",
            [
                "pip install -U langgraph-checkpoint-sqlite",
                "Otto patches this automatically at startup; seeing it here "
                "means the patch could not be applied.",
            ],
            detail,
        )

    # --- storage ---------------------------------------------------------- #
    if "database is locked" in blob:
        return FriendlyError(
            "Conversation store is busy",
            "Another Otto process is writing to the same conversation database.",
            ["Close the other Otto session (or notebook kernel) and retry."],
            detail,
        )
    if "disk i/o error" in blob or "database disk image is malformed" in blob:
        return FriendlyError(
            "Conversation store damaged",
            "SQLite could not read persistence/agent_checkpoints.sqlite.",
            [
                "Move the file aside to start clean; past conversations are lost "
                "but nothing else is affected.",
            ],
            detail,
        )

    # --- sandboxed python ------------------------------------------------ #
    if name == "InterpreterError":
        return FriendlyError(
            "Sandboxed Python rejected the code",
            str(exc),
            ["Allowed imports are listed in core/tools/python_executor.py."],
            detail,
        )

    return FriendlyError("Agent error", str(exc) or name, [], detail)


def startup_warnings() -> list[str]:
    """Problems worth flagging before the user types their first request."""
    warnings: list[str] = []
    if not os.environ.get("OPENLLM_API_KEY"):
        warnings.append(
            "OPENLLM_API_KEY is not set — browsing past conversations works, but "
            "running the agent will fail. Add it to .env and restart."
        )
    from app.compat import compat_note

    note = compat_note()
    if note:
        warnings.append(note)
    return warnings
