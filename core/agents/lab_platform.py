"""The lab platform: it runs what the human approved, and reports back.

Until now a stand-in node asked the human to play the platform. What the service
can run it now runs; the rest the human still answers for, so nothing the agent
builds loses its outcome channel:

1. a run already being followed (``platform_refs``) → poll it;
2. else, what the adapter takes from the approved artifacts → submit, then poll;
3. else → ask the human, as the stand-in did (a process file has no automated
   route here: the orchestrator's own default is that an added process is
   started by hand).

The node names no service. Which one is behind it, and what a job is, is
``core/platform/active.py``.

Whatever happens, the agent gets one ``PlatformEvent`` (``platform_event.py``):
``finished`` ends the run (``run_active`` false), ``error`` leaves it paused at
the failed step (``run_active`` stays true), so a fix without a file change
comes back here. Submitting clears ``approved_artifacts``, so re-entering the
node can never send the same job twice.

Polling blocks the turn. After ``POLL_DEADLINE`` the human decides whether to
keep waiting: a run can outlive any budget we pick, and the service has no
endpoint to cancel one.
"""

from __future__ import annotations

import time
from typing import Any, Iterable, Optional

from core.agents.human_approve import ask_human
from core.agents.platform_event import ERROR, FINISHED, NOT_GIVEN, PlatformEvent, to_message
from core.platform.active import adapter

POLL_INTERVAL = 5.0   # seconds between two status requests
POLL_DEADLINE = 900.0  # seconds before the human is asked whether to keep waiting


def lab_platform_node(state: dict) -> dict[str, Any]:
    """Submit and follow the approved run, or let the human stand in for the platform."""
    refs = list(state.get("platform_refs") or [])
    approved = state.get("approved_artifacts") or []
    if not refs and not approved:
        # `run_active` outlives an error event on purpose (the run is paused at
        # the step, not over), so the agent's next `done` comes back here. By
        # then the human may have answered the error and the turn may have been
        # an analysis: nothing is in flight and nothing is waiting. Asking what
        # happened to "the approved files" would name files that do not exist.
        return {"human_decision": "end", "run_active": False}
    jobs = [] if refs else adapter.jobs_from(approved)
    if not refs and not jobs:
        return _ask_the_human(state)

    problems: list[str] = []
    if jobs:
        refs, problems = adapter.submit(jobs)
    if not refs:
        return _done(ERROR, _event(
            status=ERROR,
            process=_labels(jobs),
            device_response=_lines(problems) or NOT_GIVEN,
        ))
    return _follow(refs, problems, submitted=len(jobs) or len(refs))


# ---------------------------------------------------------------------------- #
# Following the run
# ---------------------------------------------------------------------------- #
def _follow(refs: list[dict], problems: list[str], submitted: int) -> dict[str, Any]:
    deadline = time.monotonic() + POLL_DEADLINE
    while True:
        results = adapter.poll(refs)
        if not any(result["state"] == adapter.PENDING for result in results):
            return _report(refs, results, problems, submitted)
        if time.monotonic() >= deadline:
            choice, _ = ask_human({
                "type": "platform_wait",
                "question": f"{adapter.NAME}: {_lines(_result_lines(results))}",
                "options": [
                    {"key": "wait", "label": "Keep waiting"},
                    {"key": "end", "label": "Stop following the run"},
                ],
            })
            if choice != "wait":
                return {"human_decision": "end", "run_active": False,
                        "platform_refs": [], "approved_artifacts": []}
            deadline = time.monotonic() + POLL_DEADLINE
        time.sleep(POLL_INTERVAL)


def _report(refs: list[dict], results: list[dict], problems: list[str],
            submitted: Optional[int] = None) -> dict[str, Any]:
    """One event for the batch: an error if any run failed, else finished.

    ``submitted`` is how many the platform was asked to run, which is not
    ``len(refs)`` when it would not take them all.
    """
    failed = [r for r in results if r["state"] == adapter.FAILED]
    finished = [r for r in results if r["state"] == adapter.FINISHED]
    status = ERROR if failed else FINISHED
    return _done(status, _event(
        status=status,
        runs=_split(submitted if submitted is not None else len(refs), finished, failed),
        process=_labels(refs),
        device_response=_lines(_result_lines(failed)),
        results=_lines(_result_lines(finished)),
        note=_lines(problems),
    ))


def _split(submitted: int, finished: list[dict], failed: list[dict]) -> Optional[str]:
    """How a batch of more than one came out, counted against what was sent.

    The event carries one status. For a part-failed batch that status is
    ``error``, which reads as "go and fix something" while the runs that did
    finish hold the data the round was for; for a batch the platform would not
    take whole it is ``finished``, which is true of the run that went through
    and false of the round. Either way the count has to be against what was
    submitted, or two thirds of a round can go missing behind one word.
    """
    if submitted < 2:
        return None
    parts = [f"{len(finished)} of {submitted} finished"]
    if failed:
        parts.append(f"{len(failed)} failed")
    missing = submitted - len(finished) - len(failed)
    if missing > 0:
        parts.append(f"{missing} never started")
    return ", ".join(parts)


def _done(status: str, event: PlatformEvent) -> dict[str, Any]:
    """An error leaves the run active: it is paused at the step, not over."""
    return {
        "human_decision": status,
        "run_active": status == ERROR,
        "platform_refs": [],
        "approved_artifacts": [],
        "platform_event": event.to_dict(),
        "messages": [to_message(event)],
    }


def _event(**fields: Optional[str]) -> PlatformEvent:
    return PlatformEvent(**{k: v for k, v in fields.items() if v})


def _result_lines(results: Iterable[dict]) -> list[str]:
    return [f"{r['label']} ({r['id']}): {r['detail']}" for r in results]


def _labels(items: Iterable[dict]) -> str:
    return ", ".join(str(item["label"]) for item in items)


def _lines(lines: Iterable[str]) -> str:
    return "\n".join(line for line in lines if line)


# ---------------------------------------------------------------------------- #
# Nothing for the service: the human stands in
# ---------------------------------------------------------------------------- #
def _ask_the_human(state: dict) -> dict[str, Any]:
    """The platform prompt of the two-agent system, unchanged.

    It covers a process file (no automated route: it is started by hand in the
    orchestrator's GUI), a run paused at a failed step, and anything the service
    does not take.
    """
    process = state.get("approved_process") or None
    shown = process or "the approved files"
    choice, message = ask_human({
        "type": "platform",
        "question": f"Lab platform: what happened to {shown}?",
        "process": process,
        "options": [
            {"key": FINISHED, "label": "Run finished (optionally: where the results are)",
             "message": True},
            {"key": ERROR, "label": "Step error (the device's response)", "message": True},
            {"key": "end", "label": "End"},
        ],
    })
    if choice not in (FINISHED, ERROR):
        return {"human_decision": "end", "run_active": False}
    event = PlatformEvent(
        status=choice,
        process=process,
        results=(message or NOT_GIVEN) if choice == FINISHED else None,
        device_response=(message or NOT_GIVEN) if choice == ERROR else None,
    )
    return {
        "human_decision": choice,
        "run_active": choice == ERROR,
        "platform_event": event.to_dict(),
        "messages": [to_message(event)],
    }
