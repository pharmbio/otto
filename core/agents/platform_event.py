"""The lab platform's report on a run: one event type, rendered the same way every time.

The agent needs one fact from the platform: did the process reach its last step?
``laborchestrator`` already has the vocabulary, so the event uses it:

- ``finished``: the process reached ``ProcessExecutionState.FINISHED`` (every step
  ``FINISHED``). The data exist; whether the science worked is for analysis to decide.
- ``error``: a step reached ``StepStatus.ERROR``. The orchestrator does not abort
  the run (``engine/worker_observer.py``): the failed plate waits and the operator
  retries or skips the step (``reset_error_state``). So an error does not end the run.

Fields and where a real adapter would take them from:

==================  =========================================================
``status``          ``finished`` / ``error`` (above)
``runs``            how a batch came out ("2 of 3 finished, 1 failed"), when the
                    platform ran more than one thing. One status cannot say it,
                    and a part-failed batch still holds the data of the parts
                    that worked
``process``         the approved process file (``approved_process`` in state)
``step``            the failed ``ProcessStep``'s name and device (error only)
``device_response`` that step's ``result``: the device's own response (error only)
``results``         where the data are; the orchestrator does not return them,
                    images stay at each plate's Squid ``output_path`` (finished only)
``note``            the operator's free text
==================  =========================================================

``lab_platform`` builds the event from the service's answer; where no service
takes the files, the human picks the status and types the free text. The message
the agent gets is the same either way.

The event travels in the message's metadata (``message_kinds``), so code reads the
status from there and never from the text: a human typing ``[Lab platform]`` into
the chat is a request, not an event.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any, Literal, Optional

from langchain_core.messages import HumanMessage

from core.agents.message_kinds import (
    PLATFORM,
    legacy_platform_status,
    message_kind,
    meta_of,
    tagged,
    text_of,
)

FINISHED = "finished"
ERROR = "error"
STATUSES = (FINISHED, ERROR)

HEADER = "[Lab platform]"

# Written when the operator gives no text, so the agent never gets an empty field.
NOT_GIVEN = "not given"


@dataclass(frozen=True)
class PlatformEvent:
    status: Literal["finished", "error"]
    runs: Optional[str] = None
    process: Optional[str] = None
    step: Optional[str] = None
    device_response: Optional[str] = None
    results: Optional[str] = None
    note: Optional[str] = None

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}, got {self.status!r}")

    def to_dict(self) -> dict[str, str]:
        """The non-empty fields, for state and message metadata."""
        return {k: v for k, v in asdict(self).items() if v not in (None, "")}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlatformEvent":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


# Field order in the rendered message (status first, free text last).
FIELD_ORDER = ("status", "runs", "process", "step", "device_response", "results", "note")


def _field_line(name: str, value: str) -> str:
    """``name: value``; continuation lines are indented so every field stays one block."""
    lines = str(value).strip().splitlines() or [""]
    return "\n".join([f"{name}: {lines[0]}", *(f"  {line}" for line in lines[1:])])


def render(event: PlatformEvent) -> str:
    """The message text: the header, then the non-empty fields in ``FIELD_ORDER``."""
    data = event.to_dict()
    body = [_field_line(name, data[name]) for name in FIELD_ORDER if name in data]
    return "\n".join([HEADER, *body])


def to_message(event: PlatformEvent) -> HumanMessage:
    """The message ``lab_platform`` adds to the conversation."""
    return tagged(render(event), PLATFORM, event=event.to_dict())


def event_of(message: Any) -> Optional[PlatformEvent]:
    """The event a message carries, or ``None`` when it is not a platform message.

    Messages of the two-agent system carry no metadata; their prefix decides
    (``[Lab platform: run finished]`` → finished, ``[Lab platform reply]`` → error),
    and the rest of their text becomes the ``note``.
    """
    if not isinstance(message, HumanMessage) or message_kind(message) != PLATFORM:
        return None
    data = meta_of(message).get("event")
    if isinstance(data, dict) and data.get("status") in STATUSES:
        return PlatformEvent.from_dict(data)
    status = legacy_platform_status(message)
    if status is None:
        return None
    rest = text_of(message).lstrip().split("\n", 1)
    return PlatformEvent(status=status, note=rest[1].strip() if len(rest) > 1 else None)
