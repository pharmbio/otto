"""The simulated cage2's GUI, read for the numbers its API does not answer.

A finished wash test comes back from the interface service as ``images: []``. That is not a
fault: the simulated cage2 has no squids to take pictures with, and what its wash model
computed — the coverage after each wash, the wells a wash left full — is drawn on the Dash GUI
at ``http://localhost:8050`` and crosses no other boundary. Without those numbers a wash test
ends with nothing to choose the next program from, and the loop stops at the human every time.

So this module reads them off the GUI. That is a stopgap, and it is built like one: the service
is expected to answer its own measurements eventually (its ``PlatformBackend`` carries a
``TODO`` for collecting the real images), and when it does, this module goes.

**Why it cannot simply ask for a run.** The GUI knows a run by its *number* — the order
``SimLab`` took it in — and nothing it plots carries a ``run_id``. The one place the two meet is
the execution chart, whose bars are labelled ``run N`` and whose hover text carries the
process name, which the service builds out of the run id. That chart drops a run about two
seconds after it finishes. So the mapping has to be taken while the run is still going, which is
what ``learn_run_numbers`` is for and why ``poll`` calls it on every pass. A run that begins and
ends inside one polling interval is never seen there, and then this module answers ``None``
rather than guessing: a coverage curve filed under the wrong program is worse than no curve.

**Why the output ids are constants.** ``/_dash-update-component`` is how a Dash page asks its
server to run a callback, and it runs whichever one the ``output`` field names. Two of this
GUI's callbacks only read the lab; the others start and stop mock Chris and change the
simulation clock. So the two readable ones are written out here as constants and the output
field is never built from an argument — this module can ask the GUI what it shows and nothing
else.

None of this is a published interface. ``_dash-update-component`` is Dash's own wiring, the
figure layout is whatever ``sim/gui.py`` last built, and both can change without warning. Every
read is therefore best-effort: anything unreadable is dropped, and a missing number is reported
as missing.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

import requests

from core.platform import egress

logger = logging.getLogger(__name__)

NAME = "the simulation's GUI"
BASE_URL = os.environ.get("WASHER_SIM_GUI_URL", "http://localhost:8050").rstrip("/")

# (connect, read). Short: the GUI is on the same machine, and a poll must not stall on it.
TIMEOUT = (2.0, 10.0)

#: Above this many wells left full, ``sim/gui.py`` crosses the wash out on the plot. The GUI
#: draws a marker for those washes only, so they are the only per-wash empty counts to be had.
MARKED_ABOVE = 10

#: The two callbacks that only read. Everything else this GUI can do — starting mock Chris,
#: changing the clock — is a callback too, which is why these are constants and not arguments.
_COVERAGE_OUTPUT = "..coverage.figure...summary.figure...coverage-version.data.."
_EXECUTION_OUTPUT = "..start-stop.children...state.children...mock-chris-error.children...gantt.figure.."

#: "run 7" -> 7, however the trace happens to carry it.
_RUN_LABEL = re.compile(r"\brun\s+(\d+)\b")


def address() -> Optional[tuple[str, int]]:
    """Host and port, for the guard that keeps sandbox code off this page.

    The GUI is not a read-only surface: the same endpoint this module reads through will start
    mock Chris if asked for that callback. So it is kept away from ``python_executor`` exactly
    as the service itself is.
    """
    parsed = urlsplit(BASE_URL)
    if not parsed.hostname:
        return None
    return parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


# ---------------------------------------------------------------------------- #
# Talking to the page
# ---------------------------------------------------------------------------- #
def _callback(output: str, outputs: list[dict], state: list[dict]) -> Optional[dict]:
    """Run one of the two readable callbacks and return its ``response``, or None."""
    payload = {
        "output": output,
        "outputs": outputs,
        "inputs": [{"id": "tick", "property": "n_intervals", "value": 1}],
        "state": state,
        "changedPropIds": ["tick.n_intervals"],
    }
    try:
        with egress.permitted():
            answer = requests.post(f"{BASE_URL}/_dash-update-component", json=payload, timeout=TIMEOUT)
        answer.raise_for_status()
        response = answer.json().get("response")
    except (requests.RequestException, ValueError) as exc:
        logger.debug("%s did not answer %s: %r", NAME, output, exc)
        return None
    return response if isinstance(response, dict) else None


def _figure(response: Optional[dict], key: str) -> list[dict]:
    """The traces of one figure in a callback's answer."""
    figure = (response or {}).get(key, {})
    data = figure.get("figure", {}).get("data") if isinstance(figure, dict) else None
    return [trace for trace in data or [] if isinstance(trace, dict)]


def _execution_traces() -> list[dict]:
    response = _callback(
        _EXECUTION_OUTPUT,
        [{"id": "start-stop", "property": "children"}, {"id": "state", "property": "children"},
         {"id": "mock-chris-error", "property": "children"}, {"id": "gantt", "property": "figure"}],
        [],
    )
    return _figure(response, "gantt")


def _coverage_traces() -> tuple[list[dict], list[dict]]:
    """The coverage plot and the per-run summary plot.

    The callback returns nothing when the GUI already shows the version it is told about, so it
    is told about ``-1``, a version no run can have. That costs a redraw of a page nobody is
    necessarily looking at and guarantees an answer.
    """
    response = _callback(
        _COVERAGE_OUTPUT,
        [{"id": "coverage", "property": "figure"}, {"id": "summary", "property": "figure"},
         {"id": "coverage-version", "property": "data"}],
        [{"id": "coverage-version", "property": "data", "value": -1}],
    )
    return _figure(response, "coverage"), _figure(response, "summary")


def _run_number(trace: dict) -> Optional[int]:
    """Which run a trace belongs to, from its name or, failing that, its hover template."""
    for field in (trace.get("name"), trace.get("hovertemplate")):
        found = _RUN_LABEL.search(str(field or ""))
        if found:
            return int(found.group(1))
    return None


# ---------------------------------------------------------------------------- #
# run id -> run number, while the run is still on the chart
# ---------------------------------------------------------------------------- #
#: Learned mappings, for this process. Keyed by run id, so a number is never reused: the
#: service hands out a fresh id per test, and a restarted simulation that begins numbering
#: again also loses every run this dict has an id for (its store fails them on restart).
_NUMBERS: dict[str, int] = {}


def learn_run_numbers(run_ids: Iterable[str]) -> None:
    """Note the GUI's run number for each id it does not have one for yet.

    Called on every poll because that is the only window: the execution chart carries a run
    while it is active and for about two seconds after, and nothing else the GUI draws names a
    run id at all. Ids already known cost nothing, and when there are none the GUI is not asked.
    """
    wanted = [str(run_id) for run_id in run_ids or [] if str(run_id) not in _NUMBERS]
    if not wanted:
        return
    for trace in _execution_traces():
        labels, hovers = trace.get("y") or [], trace.get("hovertext") or []
        for label, hover in zip(labels, hovers):
            number = _RUN_LABEL.search(str(label))
            if not number:
                continue
            for run_id in wanted:
                # The service names a run's process after the run, so the id is inside the
                # step name. Matched as a substring rather than by rebuilding the name: how
                # that name is spelt is the service's business and it has changed before.
                if run_id in str(hover):
                    _NUMBERS[run_id] = int(number.group(1))


#: Readouts already taken, by run id. A run is read from the GUI once and then kept, for
#: correctness before economy: ``lab_platform`` polls the whole batch until its slowest run
#: ends and reports only that last pass, so a run that finished early is asked about again on
#: every poll in between. Its curve is complete and unchanging by then — and it is off the
#: execution chart, so anything dropped here could not be found a second time.
_READOUTS: dict[str, dict] = {}


def clear() -> None:
    """Forget every run. For tests; a run's entry is two numbers and costs nothing to keep."""
    _NUMBERS.clear()
    _READOUTS.clear()


# ---------------------------------------------------------------------------- #
# The readout
# ---------------------------------------------------------------------------- #
def readout(run_id: str) -> Optional[dict]:
    """What the GUI shows for this run, or None if it cannot be found there.

    ``{"run_number", "coverage": [(wash, percent)], "mean_non_empty", "crossed_out": [(wash,
    wells)]}``. Keys whose numbers the GUI does not draw are absent rather than zero.
    """
    run_id = str(run_id)
    if run_id in _READOUTS:
        return _READOUTS[run_id]
    number = _NUMBERS.get(run_id)
    if number is None:
        return None
    coverage_traces, summary_traces = _coverage_traces()
    found: dict[str, Any] = {"run_number": number}

    for trace in coverage_traces:
        if _run_number(trace) != number:
            continue
        if trace.get("mode") == "markers":
            # The crosses: the washes that left more than MARKED_ABOVE wells full. The GUI
            # draws no marker for the others, so this is not the whole empty-check series.
            crossed = _pairs(trace.get("x"), trace.get("customdata"))
            if crossed:
                found["crossed_out"] = crossed
        else:
            curve = _pairs(trace.get("x"), trace.get("y"))
            if curve:
                found["coverage"] = curve

    for trace in summary_traces:
        if _run_number(trace) != number:
            continue
        values = _numbers(trace.get("y"))
        if values and "non-empty" in str(trace.get("hovertemplate") or ""):
            found["mean_non_empty"] = values[0]

    if len(found) == 1:  # the number, and nothing the GUI could tell us about it
        return None
    _READOUTS[run_id] = found
    return found


def _pairs(xs: Any, ys: Any) -> list[tuple[float, float]]:
    """``[(x, y)]`` of the points carrying both as numbers, in x order."""
    return sorted(zip(_numbers(xs, keep=True), _numbers(ys, keep=True))) if _alignable(xs, ys) else []


def _alignable(xs: Any, ys: Any) -> bool:
    return isinstance(xs, list) and isinstance(ys, list) and len(xs) == len(ys) and bool(xs)


def _numbers(values: Any, keep: bool = False) -> list[float]:
    """The numbers in a list. With ``keep``, a non-number makes the whole list unusable."""
    found = []
    for value in values if isinstance(values, list) else []:
        try:
            found.append(float(value))
        except (TypeError, ValueError):
            if keep:
                return []
            continue
    return found
