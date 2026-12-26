"""The lab platform: it runs what the human approved, and reports back.

Until now a stand-in node asked the human to play the platform. What the service
can run it now runs; the rest the human still answers for, so nothing the agent
builds loses its outcome channel:

1. a run left running, or a job left queued, when the human stopped the wait
   (``platform_refs`` / ``platform_backlog``) → carry on with it;
2. else, what the adapter takes from the approved artifacts → submit, then poll;
3. else → ask the human, as the stand-in did (a process file has no automated
   route here: the orchestrator's own default is that an added process is
   started by hand).

The node names no service. Which one is behind it, and what a job is, is
``core/platform/active.py``.

Whatever happens, the agent gets one ``PlatformEvent`` (``platform_event.py``):
``finished`` ends the run (``run_active`` false), ``error`` leaves it paused at
the failed step (``run_active`` stays true), so a fix without a file change
comes back here.

**A batch is bigger than the platform.** The washer takes three tests at a time
and keeps no queue, so a round of seven is three tests and four refusals. The
node is that queue, and it holds it to the end: it submits what fits, follows
those runs, offers the rest again as slots free, and does not return to the
agent while a job is still owed one. The agent decides what to build and the
human decides what to approve; what happens to an approved batch after that is
this node's and no model call is part of it.

A job the node could not place is kept in ``platform_backlog``, which only
outlives the visit when the human stops the wait. Nothing else would hold it:
the approval gate reads file mtimes, and those were baselined the moment the
human approved, so a job dropped here is a plate that never gets washed and
nothing on screen that says so. Submitting takes a job *out* of the queue, which
is what keeps a second visit from sending it twice.

Polling blocks the turn, so the two waits have different budgets.
``POLL_DEADLINE`` covers a run of ours: it will free its own slot, and a run can
outlive any budget we pick, so the human is only asked after a long silence.
``SLOT_DEADLINE`` covers waiting for room with nothing of ours running — that
room is someone else's to give back, and the turn is blocked meanwhile, so the
human is asked much sooner. Either way the question is the same one, and
answering "keep waiting" settles it for the rest of the batch.
"""

from __future__ import annotations

import time
from typing import Any, Iterable, Optional

from core.agents.human_approve import ask_human
from core.agents.platform_event import ERROR, FINISHED, NOT_GIVEN, PlatformEvent, to_message
from core.platform.active import adapter

POLL_INTERVAL = 5.0    # seconds between two status requests
POLL_DEADLINE = 900.0  # seconds without progress, while our own runs are going
#: Seconds to wait for a slot while **none** of our runs are in flight. A run we are
#: following frees its slot by itself, so the long budget is right for it; a platform busy
#: with someone else's work may stay busy, and the turn is blocked meanwhile, so the human
#: is asked much sooner.
SLOT_DEADLINE = 120.0

#: What the event says about the jobs the platform had no room for. The agent
#: reads this and must not rewrite the files: they are approved as they are, and
#: a rewrite only sends them back through the approval gate.
WAITING = (
    "{count} approved and not submitted yet ({names}): {why}. They are kept as approved — "
    "finish your turn as usual and they go to the platform again, unchanged. Do not rewrite "
    "them, do not submit them by hand, and do not report them as run. If the platform is "
    "still full next time, ask the human."
)

STOPPED = "following stopped by the human; {count} run(s) were still going."


def lab_platform_node(state: dict) -> dict[str, Any]:
    """Submit and follow the approved run, or let the human stand in for the platform."""
    refs = list(state.get("platform_refs") or [])
    backlog = list(state.get("platform_backlog") or [])
    approved = state.get("approved_artifacts") or []
    if not refs and not backlog and not approved:
        # `run_active` outlives an error event on purpose (the run is paused at
        # the step, not over), so the agent's next `done` comes back here. By
        # then the human may have answered the error and the turn may have been
        # an analysis: nothing is in flight and nothing is waiting. Asking what
        # happened to "the approved files" would name files that do not exist.
        return {"human_decision": "end", "run_active": False}

    jobs = _merge(adapter.jobs_from(approved), backlog)
    if not refs and not jobs:
        return _ask_the_human(state)
    return _drain(refs, jobs)


def _merge(fresh: list[dict], backlog: list[dict]) -> list[dict]:
    """The jobs to send: a fresh approval of a file replaces its backlog entry.

    The human can approve a revised program while an older one still waits. The
    approved text is the newer one, so it wins, and the rest of the backlog
    keeps its place behind it.
    """
    keys = {_job_key(job) for job in fresh}
    return fresh + [job for job in backlog if _job_key(job) not in keys]


def _job_key(job: dict) -> str:
    return str(job.get("source") or job.get("label") or "")


# ---------------------------------------------------------------------------- #
# Submitting and following
# ---------------------------------------------------------------------------- #
def _drain(refs: list[dict], jobs: list[dict]) -> dict[str, Any]:
    """Send the batch and follow it to the end, feeding the queue as slots free.

    The node does not come back to the agent with work in hand. It submits what
    fits, follows those runs, and offers the rest again whenever room appears —
    until every job has either run, failed, or been taken out of the queue for a
    reason the agent has to act on. One visit, one event, the whole batch.

    When runs of ours are going, the service is offered the queue only as each
    one ends, because that is the only moment it has room it did not have
    before. When none are, there is nothing to wait on but the service itself,
    so the queue is offered once every ``POLL_INTERVAL`` — one ``GET /capacity``
    per pass, since ``submit`` reads the free count before it posts anything.

    The only way out with work still queued is the human: ``SLOT_DEADLINE``
    without a slot (or ``POLL_DEADLINE`` without progress while runs are going)
    puts the question to them, and what they leave behind is kept.
    """
    submitted = len(refs) + len(jobs)
    backlog = list(jobs)
    problems: list[str] = []
    results: dict[str, dict] = {}     # run id -> its result, kept as each run ends
    deadline = time.monotonic() + POLL_DEADLINE
    offer = True                      # ask the service for room on this pass
    patient = False                   # the human has said to keep waiting for a slot

    while True:
        if backlog and offer:
            accepted, trouble, backlog = adapter.submit(backlog)
            refs += accepted
            problems += trouble
            if accepted:
                deadline = time.monotonic() + POLL_DEADLINE
        offer = False

        in_flight = [ref for ref in refs if ref["id"] not in results]
        if not in_flight and not backlog:
            return _report(refs, list(results.values()), problems, backlog, submitted)

        latest: list[dict] = []
        if in_flight:
            latest = adapter.poll(in_flight)
            for outcome in latest:
                if outcome["state"] != adapter.PENDING:
                    results[outcome["id"]] = outcome
                    offer = True
            if offer:
                deadline = time.monotonic() + POLL_DEADLINE
                continue   # a slot just opened: offer the queue before waiting again
        else:
            # Nothing of ours is running, so only the service can move this on.
            offer = True
            if not patient:
                deadline = min(deadline, time.monotonic() + SLOT_DEADLINE)

        if time.monotonic() >= deadline:
            choice, _ = ask_human({
                "type": "platform_wait",
                "question": f"{adapter.NAME}: {_status(latest, backlog)}",
                "options": [
                    {"key": "wait", "label": "Keep waiting"},
                    {"key": "end", "label": "Stop following the run"},
                ],
            })
            if choice != "wait":
                return _stopped(refs, list(results.values()), problems,
                                backlog, in_flight, submitted)
            patient = True   # asked and answered: do not ask again every two minutes
            deadline = time.monotonic() + POLL_DEADLINE
        time.sleep(POLL_INTERVAL)


def _status(latest: list[dict], backlog: list[dict]) -> str:
    """Where the batch stands, for the human being asked whether to keep waiting."""
    lines = _result_lines(latest)
    if backlog:
        lines.append(f"{len(backlog)} queued, waiting for a slot: "
                     + ", ".join(str(job.get("label")) for job in backlog))
    return _lines(lines) or "nothing to report"


# ---------------------------------------------------------------------------- #
# Reporting
# ---------------------------------------------------------------------------- #
def _report(refs: list[dict], results: list[dict], problems: list[str],
            backlog: Optional[list[dict]] = None,
            submitted: Optional[int] = None) -> dict[str, Any]:
    """One event for the batch: an error if any run failed, else finished.

    ``submitted`` is how many the platform was asked to run, which is not
    ``len(refs)`` when it would not take them all.

    A round where nothing ran at all is an error even with no failure to show:
    "finished" over a batch the platform never started reads as a round that
    happened, and the plates say otherwise.
    """
    backlog = list(backlog or [])
    submitted = len(refs) if submitted is None else submitted
    failed, finished = _outcomes(results)
    status = _status_of(failed, finished, problems, backlog)
    return _done(status, _event(
        status=status,
        runs=_split(submitted, finished, failed, backlog),
        process=_labels(refs),
        device_response=_lines(_result_lines(failed)),
        results=_lines(_result_lines(finished)),
        note=_lines(problems + _waiting(backlog)),
    ), backlog=backlog)


def _stopped(refs: list[dict], results: list[dict], problems: list[str],
             backlog: list[dict], in_flight: list[dict], submitted: int) -> dict[str, Any]:
    """The human stopped waiting: report what is known, and keep the rest.

    The runs still going and the jobs still to send stay in the state. Nothing
    here is thrown away — the service has no run list, so a ref we drop is a run
    nobody can ask after again.
    """
    failed, finished = _outcomes(results)
    event = _event(
        status=_status_of(failed, finished, problems, backlog, running=len(in_flight)),
        runs=_split(submitted, finished, failed, backlog, following=len(in_flight)),
        process=_labels(refs),
        device_response=_lines(_result_lines(failed)),
        results=_lines(_result_lines(finished)),
        note=_lines(problems + [STOPPED.format(count=len(in_flight))] + _waiting(backlog)),
    )
    update = _done("end", event, backlog=backlog, following=in_flight)
    update["run_active"] = True   # there is something left to come back to
    return update


def _status_of(failed: list[dict], finished: list[dict], problems: list[str],
               backlog: list[dict], running: int = 0) -> str:
    """``error`` or ``finished`` for the round, by the one rule both reports use.

    A failure is an error, plainly. So is a round where **nothing** of it ran and
    something is still owed — "finished" over a batch the platform never started
    reads as a round that happened, and the plates say otherwise. A run still
    going counts as something happening: the human stopped watching it, which is
    not the same as it going wrong.
    """
    if failed:
        return ERROR
    if not finished and not running and (problems or backlog):
        return ERROR
    return FINISHED


def _outcomes(results: list[dict]) -> tuple[list[dict], list[dict]]:
    return ([r for r in results if r["state"] == adapter.FAILED],
            [r for r in results if r["state"] == adapter.FINISHED])


def _split(submitted: int, finished: list[dict], failed: list[dict],
           backlog: Optional[list[dict]] = None, following: int = 0) -> Optional[str]:
    """How a batch of more than one came out, counted against what was sent.

    The event carries one status. For a part-failed batch that status is
    ``error``, which reads as "go and fix something" while the runs that did
    finish hold the data the round was for; for a batch the platform would not
    take whole it is ``finished``, which is true of the run that went through
    and false of the round. Either way the count has to be against what was
    submitted, or two thirds of a round can go missing behind one word.
    """
    backlog = list(backlog or [])
    if submitted < 2 and not backlog and not following:
        return None
    parts = [f"{len(finished)} of {submitted} finished"]
    if failed:
        parts.append(f"{len(failed)} failed")
    if following:
        parts.append(f"{following} still running")
    if backlog:
        parts.append(f"{len(backlog)} still to submit")
    missing = submitted - len(finished) - len(failed) - following - len(backlog)
    if missing > 0:
        parts.append(f"{missing} never started")
    return ", ".join(parts)


def _waiting(backlog: list[dict]) -> list[str]:
    """The one line that says a job is still owed a slot, and what not to do about it."""
    if not backlog:
        return []
    why = next((str(job["note"]) for job in backlog if job.get("note")),
               "the platform would not take them")
    return [WAITING.format(count=len(backlog),
                           names=", ".join(str(job.get("label")) for job in backlog),
                           why=why)]


def _done(status: str, event: PlatformEvent, backlog: Optional[list[dict]] = None,
          following: Optional[list[dict]] = None) -> dict[str, Any]:
    """An error leaves the run active: it is paused at the step, not over.

    So does anything left over. ``approved_artifacts`` is always cleared — what
    survives a visit survives as a job in the backlog, never as an artifact to
    submit a second time.
    """
    backlog = list(backlog or [])
    following = list(following or [])
    return {
        "human_decision": status,
        "run_active": status == ERROR or bool(backlog) or bool(following),
        "platform_refs": following,
        "platform_backlog": backlog,
        "approved_artifacts": [],
        "platform_event": event.to_dict(),
        "messages": [to_message(event)],
    }


def _event(**fields: Optional[str]) -> PlatformEvent:
    return PlatformEvent(**{k: v for k, v in fields.items() if v})


def _result_lines(results: Iterable[dict]) -> list[str]:
    return [f"{r['label']} ({r['id']}): {r.get('detail', '')}" for r in results]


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
