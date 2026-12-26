"""The BlueWasher interface service as the lab platform (http://localhost:8100).

The service takes a BlueWasher program and the number of washes, generates its
own pythonLab process and runs it on cage2, then answers with a ``run_id`` and,
while the run lasts, with its status. Otto reaches it over HTTP only — never
its code, its files or its database.

Two halves, kept apart on purpose:

- **read** (``WasherReadClient``): what the agent may do by itself, from the
  ``washer_service`` skill inside ``python_executor``. Every method is a GET on
  a path in ``READ_PATHS``; there is no method that writes and no generic
  request, so the class itself is the allow-list.
- **submit** (``jobs_from`` / ``submit`` / ``poll``): plain code the graph runs
  once the human approved the files (``agents/lab_platform.py``). ``submit``
  refuses to run inside the sandbox (``egress``), so no model output reaches it.

The service runs three tests at a time and keeps no queue: a fourth is answered
409 and simply does not happen. So ``submit`` separates the jobs that failed
from the jobs that merely have to wait, and hands the second kind back
(``deferred``) for the caller to send when a slot frees. A refusal reported and
forgotten is an approved plate that never gets washed, with nothing anywhere
saying so.

What a run needs beyond the program — how often the program is applied, and
after which washes the cells are imaged — the agent writes into the program as a
comment line, which this module takes back out before posting, so the washer
never sees it::

    # washer-run: n_washes=4 coverage_checks=2

A finished run answers with its coverage images, with the numbers the platform
measured itself (``measurements``), or with neither. The second is how the
simulated cage2 reports: it has no squids to take pictures with, and its wash
model already holds what the pictures would be measured for. Those numbers are
reported under the name the service gives their origin, never bare — a coverage
from a model and a coverage from a plate read alike, and that word is the only
thing that tells them apart.

This module goes by what the API answers and nothing else. The service is not
finished and keeps changing, so a belief about how it is built is a belief that
can go quietly false — and what the agent is then told about a plate is wrong.
Report a fact the answer carries; where the answer is silent, say that and hand
it to the human. The one thing taken from the shape of the API itself: it has no
endpoint that lists or cancels runs, so an answer that never came cannot be
reconciled automatically, which is why ``submit`` stops instead of retrying.

The contract this module implements: ``core/platform/active.py``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import requests

from core.agents.artifacts import PROGRAM
from core.platform import egress, sim_readout
from core.tools import workspace
from skills.bluewasher_programming.scripts.prog_lint import lint_prog

logger = logging.getLogger(__name__)

NAME = "BlueWasher interface service"
BASE_URL = os.environ.get("WASHER_SERVICE_URL", "http://localhost:8100").rstrip("/")

# (connect, read). The service answers POST /tests as soon as the run is queued,
# so a read timeout means the answer was lost, not that the run is slow.
TIMEOUT = (5.0, 30.0)

# Run states this adapter reports (the contract in active.py).
PENDING, FINISHED, FAILED = "pending", "finished", "failed"
# A submission with no answer: it may or may not have been accepted.
UNKNOWN = "unknown"

#: What ``poll`` says when the service has no run under an id it accepted —
#: the one answer that is about the service's memory rather than the run.
FORGOTTEN = (
    "the service does not know this run id any more, which is not the same as the "
    "wash failing: it may have run, may have run in part, or may never have "
    "started. The service keeps no other record, so someone has to look at the "
    "washer and the plate before this test is counted or repeated."
)

#: A status the adapter has no rule for: new in the service, or a typo.
UNKNOWN_STATE = (
    "the service reports '{status}', which is not a state this adapter knows "
    "(waiting, running, finished, failed). Treat the run as unfinished and check "
    "the service before acting on it."
)

JOURNAL_NAME = "washer_submissions.jsonl"

#: Why a job was handed back rather than sent. The caller shows it to the human,
#: so it says what is true of the plate: nothing started.
FULL = f"{NAME} has no free slot right now"

_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# The endpoints the agent may reach. Everything else, including POST /tests, is
# not a read endpoint, whatever its method.
READ_PATHS = (
    re.compile(r"^/capacity$"),
    re.compile(r"^/tests/[A-Za-z0-9_-]{1,64}$"),
    re.compile(r"^/tests/[A-Za-z0-9_-]{1,64}/result$"),
)

_HEADER = re.compile(r"^[ \t]*#[ \t]*washer-run[ \t]*:(?P<body>.*)$", re.MULTILINE)
_FIELD = re.compile(r"(\w+)[ \t]*=[ \t]*(\S*)")


def address() -> Optional[tuple[str, int]]:
    """The service's own host and port."""
    parsed = urlsplit(BASE_URL)
    if not parsed.hostname:
        return None
    return parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def addresses() -> list[tuple[str, int]]:
    """Everything ``egress`` keeps the sandbox away from: the service and the simulation's GUI.

    The GUI is on the list because it is not the read-only page it looks like. The endpoint
    ``sim_readout`` reads through runs whichever callback it is asked for, and two of that
    page's callbacks start mock Chris and change the simulation clock. Reading it is plain
    code's business for the same reason submitting is.
    """
    return [found for found in (address(), sim_readout.address()) if found]


# ---------------------------------------------------------------------------- #
# Errors
# ---------------------------------------------------------------------------- #
class WasherError(RuntimeError):
    """The service refused, or could not be read."""


class WasherUnreachable(WasherError):
    """No connection: nothing was sent."""


class WasherNotFound(WasherError):
    """The service has no run under this id (404)."""


class WasherNoCapacity(WasherError):
    """Every slot is busy (409 on POST /tests): nothing was sent, and nothing is wrong.

    The one refusal that time alone undoes. It is kept apart from the rest so
    ``submit`` can hand the job back to the node to send again (``deferred``)
    instead of dropping it, which is how four of a seven-program round used to
    disappear between the approval and the report.
    """


class WasherTimeout(WasherError):
    """Sent, but no answer: it may or may not have been accepted."""


def _detail(response: requests.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    return str(body.get("detail") if isinstance(body, dict) else body)[:200]


# ---------------------------------------------------------------------------- #
# The read path
# ---------------------------------------------------------------------------- #
class WasherReadClient:
    """Read-only view of the service: the agent's only route to it.

    Each method is one GET on one path of ``READ_PATHS``. There is no method
    that writes and no way to pass a path in, so a skill holding this object
    cannot start, change or cancel a run.
    """

    def __init__(self, base_url: Optional[str] = None) -> None:
        self.base_url = (base_url or BASE_URL).rstrip("/")

    def capacity(self) -> dict:
        """``{"max_parallel": int, "active": int, "free": int}`` — slots right now."""
        return self._get("/capacity")

    def run_status(self, run_id: str) -> dict:
        """One run: ``status`` is waiting / running / finished / failed, plus its request."""
        return self._get(f"/tests/{self._checked(run_id)}")

    def run_result(self, run_id: str) -> dict:
        """A finished run's result (409 while it is not).

        ``{"run_id", "images": [...], "measurements": {...} | None}`` — ``images`` are the
        coverage pictures, ``measurements`` the numbers a platform that measured the plate
        itself reports in their place. Either may be empty.
        """
        return self._get(f"/tests/{self._checked(run_id)}/result")

    @staticmethod
    def _checked(run_id: Any) -> str:
        if not _RUN_ID.match(str(run_id)):
            raise WasherError(f"{run_id!r} is not a run id")
        return str(run_id)

    def _get(self, path: str) -> dict:
        if not any(pattern.match(path) for pattern in READ_PATHS):
            raise WasherError(f"{path} is not a read endpoint of the {NAME}")
        url = self.base_url + path
        try:
            with egress.permitted():
                response = requests.get(url, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise WasherUnreachable(f"{NAME} not reachable at {url}: {exc}") from exc
        if response.status_code == 404:
            raise WasherNotFound(f"{NAME} does not know {path}: {_detail(response)}")
        if response.status_code >= 400:
            raise WasherError(f"{NAME} answered {response.status_code} for {path}: {_detail(response)}")
        return response.json()


# ---------------------------------------------------------------------------- #
# What this service can run
# ---------------------------------------------------------------------------- #
def jobs_from(approved: list[dict]) -> list[dict]:
    """The approved artifacts this service can run: programs with a run header.

    A program without the header, an unreadable header, or one the service would
    reject (``models.TestRequest``) is not a job — the human then stands in for
    the platform, as before.
    """
    jobs = []
    for entry in approved or []:
        if not isinstance(entry, dict) or entry.get("kind") != PROGRAM:
            continue
        payload = _payload(str(entry.get("text") or ""))
        if payload is None:
            continue
        path = str(entry.get("path") or "program.prog")
        # ``source`` is the artifact's own path: two programs of the same name in
        # two folders share a label, and a backlog is matched against a new
        # approval by this key, never by the label.
        jobs.append({"label": Path(path).name, "source": path, "payload": payload})
    return jobs


def _payload(text: str) -> Optional[dict]:
    """``{"protocol", "n_washes", "coverage_checks"}`` from the program's run header."""
    header = _HEADER.search(text)
    if header is None:
        return None
    fields = dict(_FIELD.findall(header.group("body")))
    try:
        n_washes = int(fields["n_washes"])
        checks = [int(c) for c in fields.get("coverage_checks", "").split(",") if c.strip()]
    except (KeyError, ValueError):
        return None
    if n_washes < 1 or len(set(checks)) != len(checks) or any(not 0 <= c <= n_washes for c in checks):
        return None
    # The header is how the agent hands us the two numbers; the washer has no
    # use for it. Drop it here rather than trusting the service to drop it:
    # that it strips comments is how it is built today, not what it promises.
    protocol = _HEADER.sub("", text).strip() + "\n"
    return {"protocol": protocol, "n_washes": n_washes, "coverage_checks": checks}


# ---------------------------------------------------------------------------- #
# The submit path
# ---------------------------------------------------------------------------- #
def _free_slots() -> Optional[int]:
    """How many more tests the service takes right now, or None if it cannot say."""
    try:
        return int(WasherReadClient().capacity()["free"])
    except Exception:  # the approval screen must open even with the service down
        logger.debug("could not read the capacity", exc_info=True)
        return None


def describe(jobs: list[dict]) -> str:
    """What submitting these jobs would mean, for the human about to approve them.

    The approval screen is where a human sees that a batch is bigger than the
    platform will take. It no longer means an arm goes missing — the node holds
    what does not fit and sends it as slots free — but it does mean the round
    takes several passes, and the plates at the back wait in the hotel for them.
    """
    if not jobs:
        return ""
    plural = "s" if len(jobs) != 1 else ""
    free = _free_slots()
    head = f"{NAME}: {len(jobs)} wash test{plural}"
    head += f", {free} free now." if free is not None else "."
    lines = [head]
    for job in jobs:
        payload = job.get("payload") or {}
        checks = ",".join(str(c) for c in payload.get("coverage_checks") or []) or "none"
        washes = payload.get("n_washes")
        lines.append(
            f"  {job.get('label')}: {washes} wash{'es' if washes != 1 else ''}, "
            f"coverage checks {checks}"
        )
    if free is not None and len(jobs) > free:
        lines.append(
            f"  {free} start now; the other {len(jobs) - free} go in as those finish. "
            f"The service queues nothing, so Otto holds them and follows the whole batch."
        )
    return "\n".join(lines)


def submit(jobs: list[dict]) -> tuple[list[dict], list[str], list[dict]]:
    """Start each job; return what the service took, what went wrong, and what is left.

    - ``refs``: the runs the service accepted.
    - ``problems``: lines about the jobs that will not run as they are.
    - ``deferred``: the jobs that were **never sent and need no edit** — the
      platform was full, or the batch stopped before them. The caller sends them
      again when a slot frees; each carries a ``note`` saying why it waited.

    What is deliberately *not* deferred: a program the linter fails (its bytes
    have to change, so it belongs back with the agent), a request the service
    refused on its merits, and a submission that timed out — that one may have
    been accepted, and the service has no run list to check against, so sending
    it again could wash a plate twice.

    The payload is the text the human approved, not the file: an edit between the
    approval and here cannot change what runs. Every attempt that goes out is
    written to the journal *before* the request, so an answer that never came
    leaves a record.
    """
    if egress.in_sandbox():
        raise egress.PlatformBlocked(egress.MESSAGE)

    refs: list[dict] = []
    problems: list[str] = []
    deferred: list[dict] = []
    halted = ""
    # How many the service will take, read once before the first job that would
    # go out. The caller offers the backlog again every few seconds while a
    # queue drains, and a POST that can only come back 409 is a journal line and
    # a round trip for nothing. ``None`` means the service would not say, and
    # then the 409 below is what finds out.
    free: Optional[int] = None
    asked = False
    for job in jobs or []:
        label = str(job.get("label") or "program.prog")
        if halted:
            deferred.append(_deferred(job, f"the batch stopped before it: {halted}"))
            continue
        payload = job["payload"]
        report = lint_prog(payload["protocol"])
        if report["status"] != "PASS":
            # PROVISIONAL is not deployable: a `<TODO>` left in the text is sent to the
            # washer as written, which skips the line (Err=15) and washes on regardless.
            items = report["errors"] or report["placeholders"]
            why = "; ".join(_lint_item(item) for item in items[:3])
            problems.append(
                f"{label}: not submitted, the BlueWasher linter says {report['status']} — {why}"
            )
            continue

        if not asked:
            free, asked = _free_slots(), True
        if free is not None and free <= 0:
            deferred.append(_deferred(job, FULL))
            continue

        submission = {
            "submission_id": uuid.uuid4().hex[:12],
            "label": label,
            "sha256": hashlib.sha256(payload["protocol"].encode("utf-8")).hexdigest(),
            "n_washes": payload["n_washes"],
            "coverage_checks": payload["coverage_checks"],
        }
        _journal(submission, state="in_flight")
        try:
            run_id = _post(payload)
        except WasherNoCapacity as exc:
            # Not a problem line: nothing is wrong and nothing is lost, the job
            # simply has to wait. Repeating it on every pass of a long drain
            # would bury the lines that do need reading.
            _journal(submission, state="no_capacity", detail=str(exc))
            deferred.append(_deferred(job, str(exc)))
            free = 0   # one pool for the whole service: full for this job is full for the next
        except WasherTimeout as exc:
            _journal(submission, state=UNKNOWN, detail=str(exc))
            problems.append(
                f"{label}: {UNKNOWN} — the service gave no answer ({exc}). It may have accepted the "
                f"test: check before sending it again (submission {submission['submission_id']})"
            )
            halted = f"{label} got no answer"
        except WasherUnreachable as exc:
            _journal(submission, state="unreachable", detail=str(exc))
            problems.append(f"{label}: not submitted, {exc}")
            deferred.append(_deferred(job, str(exc)))
            halted = str(exc)
        except WasherError as exc:
            _journal(submission, state="rejected", detail=str(exc))
            problems.append(f"{label}: refused ({exc})")
        else:
            _journal(submission, state="accepted", run_id=run_id)
            refs.append({"label": label, "id": run_id})
            if free is not None:
                free -= 1
    return refs, problems, deferred


def _deferred(job: dict, note: str) -> dict:
    """The job as it goes back to the caller, carrying why it waited this time."""
    return {**job, "note": note}


def _lint_item(item: dict) -> str:
    """One linter finding as a line: errors carry a message, placeholders a value."""
    if item.get("message"):
        return str(item["message"])
    return f"{item.get('command')} {item.get('parameter')} = {item.get('placeholder')}"


def _post(payload: dict) -> str:
    url = f"{BASE_URL}/tests"
    try:
        response = requests.post(url, json=payload, timeout=TIMEOUT)
    except requests.ConnectTimeout as exc:
        raise WasherUnreachable(f"{NAME} did not answer the connection at {url}: {exc}") from exc
    except requests.Timeout as exc:
        raise WasherTimeout(f"no answer from {NAME} within {TIMEOUT[1]} s") from exc
    except requests.RequestException as exc:
        raise WasherUnreachable(f"{NAME} not reachable at {url}: {exc}") from exc
    if response.status_code == 409:
        # The only 409 POST /tests gives: every slot is busy. The service has no
        # queue, so the job is not lost here, it is simply not started yet.
        raise WasherNoCapacity(f"{FULL}: {_detail(response)}")
    if response.status_code >= 400:
        raise WasherError(f"{NAME} answered {response.status_code}: {_detail(response)}")
    return str(response.json()["run_id"])


def _journal(submission: dict, **fields: Any) -> None:
    """One line per attempt, in the conversation's outputs; never raises."""
    try:
        path = workspace.output_scope() / JOURNAL_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({**submission, **fields}) + "\n")
    except OSError:  # pragma: no cover - the submission matters more than its record
        logger.warning("could not write the submission journal", exc_info=True)


# ---------------------------------------------------------------------------- #
# Following a run
# ---------------------------------------------------------------------------- #
def poll(refs: list[dict]) -> list[dict]:
    """Where each accepted run stands (read-only).

    The simulation's GUI is asked for its run numbers on the way past, because this is the only
    moment it can answer: it names a run id only while the run is still on its execution chart.
    See ``sim_readout``.
    """
    client = WasherReadClient()
    sim_readout.learn_run_numbers(ref["id"] for ref in refs or [])
    return [{**ref, **_state_of(client, ref["id"])} for ref in refs or []]


def _state_of(client: WasherReadClient, run_id: str) -> dict:
    try:
        info = client.run_status(run_id)
    except WasherUnreachable as exc:
        # The service being down says nothing about the run: keep waiting.
        return {"state": PENDING, "detail": str(exc)}
    except WasherNotFound:
        return {"state": FAILED, "detail": FORGOTTEN}
    except WasherError as exc:
        return {"state": FAILED, "detail": str(exc)}
    status = str(info.get("status") or "")
    if status in ("waiting", "running"):
        return {"state": PENDING, "detail": status}
    if status == "finished":
        return {"state": FINISHED, "detail": _result(client, run_id)}
    if status != "failed":
        return {"state": FAILED, "detail": UNKNOWN_STATE.format(status=status or "nothing")}
    return {"state": FAILED, "detail": _failure(str(info.get("error") or "failed"))}


def _failure(error: str) -> str:
    """The service's own words, plus what any failure means for the plate.

    ``error`` is whatever the service stored, and its wording is not ours to
    rely on. What holds for every one of them is the physical fact: the wash
    stopped part-way, so there is a plate somewhere in an unfinished state.
    """
    return (f"{error} — the wash stopped part-way, so the plate is in an unknown "
            "state: it may be mid-cycle, still wet, or still in the washer. "
            "Someone has to look at it before it is used or washed again.")


def _result(client: WasherReadClient, run_id: str) -> str:
    """What a finished run left: its images, the simulation's own numbers, or nothing."""
    try:
        result = client.run_result(run_id)
    except WasherError as exc:
        return f"finished, but the result could not be read ({exc})"
    parts = [part for part in (_images(result.get("images")), _from_the_gui(run_id)) if part]
    if not parts:
        return (
            "finished, and the result carries no images, so there is nothing here to measure "
            "retention or the empty-well check from. That is the whole of what the platform "
            "returned — do not treat it as a failed wash, and do not guess the numbers. Ask "
            "the human where this run's measurements are."
        )
    return "finished. " + "\n".join(parts)


def _images(images: Any) -> str:
    if not images:
        return ""
    shown = ", ".join(f"after wash {image['after_wash']}: {image['image_url']}" for image in images)
    return f"{len(images)} coverage image(s): {shown}"


def _from_the_gui(run_id: str) -> str:
    """What the simulation drew for this run: the figures, and little else.

    This is read to choose the next program, so it is the numbers and a heading. The heading
    keeps one word of provenance — these are a wash model's output, and a simulated coverage
    and a real one are the same shape, so with the word gone nothing downstream could tell
    them apart. What the platform is and why it has no pictures the agent already knows from
    its skill; repeating it on every run buries the figures.

    No line says what is absent. A mean of the empty checks is exact — the counts are whole
    wells, so a mean of 0 is every wash at 0 — and the washes the GUI singles out are listed
    only when there are any.

    ``compounding`` is the one word here that is not a figure, and it is there because a run
    without it was misread: the agent averaged the percentage-*point* drops between coverage
    checks (2.9, 2.8, 2.3 -> 2.67) and reported the rate as wrong, where the per-wash
    *relative* losses are 2.90, 2.88, 2.44 and compound to exactly the coverage measured.
    Each wash acts on what the one before it left, so the rate is a ratio, not a difference.
    """
    found = sim_readout.readout(run_id)
    if not found:
        return ""
    coverage = found.get("coverage") or []
    crossed = found.get("crossed_out") or []
    lines = [f"Simulated readout, GUI run {found['run_number']}:"]
    if coverage:
        shown = ", ".join(f"wash {wash:g}: {value:.1f} %" for wash, value in coverage)
        lines.append(f"  coverage — {shown}")
        loss = loss_per_wash(coverage)
        if loss is not None:
            lines.append(f"  loss — {loss:.2f} %/wash compounding, over washes "
                         f"{coverage[0][0]:g}→{coverage[-1][0]:g}")
    if "mean_non_empty" in found or crossed:
        parts = []
        if "mean_non_empty" in found:
            parts.append(f"{found['mean_non_empty']:.1f}/wash")
        if crossed:
            parts.append("over %d at %s" % (
                sim_readout.MARKED_ABOVE,
                ", ".join(f"wash {wash:g}: {wells:g}" for wash, wells in crossed)))
        lines.append("  wells not emptied — " + "; ".join(parts))
    return "\n".join(lines)


def loss_per_wash(coverage: list[tuple[float, float]]) -> Optional[float]:
    """Mean relative coverage loss per wash in percent, from the first and the last check.

    The simulation's own GUI plots this number under the same definition
    (``measured_loss_per_wash`` in its ``sim/gui.py``), so what Otto reports and what a human
    reads off that plot are one number rather than two that nearly agree. It is a geometric
    mean: the loss compounds, one wash acting on what the one before it left.
    """
    if len(coverage) < 2:
        return None
    (first_wash, first), (last_wash, last) = coverage[0], coverage[-1]
    if last_wash <= first_wash or first <= 0 or last < 0:
        return None
    return (1 - (last / first) ** (1 / (last_wash - first_wash))) * 100
