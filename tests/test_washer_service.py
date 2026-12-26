"""The washer-service adapter: what the agent may reach, and what only approval may.

Three things are pinned here, against a stub service on an ephemeral port (no
live service is ever contacted):

- **the read path**. ``WasherReadClient`` reaches the service's read endpoints
  and nothing else: every method is a GET on a path from ``READ_PATHS``, and a
  run id that is not one is refused before any request leaves.
- **no route around approval**. ``requests``, ``httpx`` *and* Otto's own packages
  (``core``, ``skills``) are all on the sandbox's import allow-list (``tools/python_executor.py``), so a skill
  could otherwise POST to the service itself, or import ``submit`` and call it.
  While sandbox code runs, ``egress`` refuses every connection to the service
  address except the read client's own, and ``submit`` refuses to run at all.
- **the submit path**. The approved bytes are posted once; the linter, a full
  platform, a rejection and a timeout each end without a second POST.
"""

from __future__ import annotations

import hashlib
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core.platform import egress, sim_readout, washer_service
from core.platform import washer_service as ws
from core.tools import workspace
from core.tools.python_executor import python_executor

# A program the BlueWasher linter passes, with the run header the adapter reads.
PROGRAM = """# washer-run: n_washes=4 coverage_checks=2
setsuctionrotor
suctionpumpon
rackhome
rackwaitready
doorclose
rotormoveendless 1200 1000 600 600 1
wait 5000
stopcentrifugation
rotorwaitforpos
dooropen
rackposout
rackwaitready
suctionpumpoff
"""

# The same program with a rotor speed above the manual's maximum: linter FAIL.
BAD_PROGRAM = PROGRAM.replace("rotormoveendless 1200", "rotormoveendless 99999")

# Valid, but a value the lab has not filled in yet: linter PROVISIONAL.
TODO_PROGRAM = PROGRAM.replace(
    "suctionpumpoff",
    "dispense 100 3 <TODO: input channel for PBS> 0 1 0 0 3 5 500 100 1\nsuctionpumpoff")

#: The commands the service is sent: the approved program with Otto's own
#: `# washer-run:` line taken out (it is metadata for the adapter, not for the
#: washer, and the service makes no promise to ignore it).
SENT_PROGRAM = "\n".join(
    line for line in PROGRAM.splitlines() if "washer-run" not in line
).strip() + "\n"
PAYLOAD = {"protocol": SENT_PROGRAM, "n_washes": 4, "coverage_checks": [2]}


def program(name: str, text: str = PROGRAM, path: str | None = None) -> dict:
    """One entry of ``approved_artifacts`` (frozen at the approval step)."""
    return {"kind": "program", "path": path or f"outputs/test-conv/{name}", "text": text}


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def journal() -> list[dict]:
    path = workspace.output_scope() / washer_service.JOURNAL_NAME
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ---------------------------------------------------------------------------- #
# The stub service
# ---------------------------------------------------------------------------- #
class Stub:
    """What the stub serves, and what it was sent."""

    def __init__(self) -> None:
        self.base_url = ""
        self.calls: list[tuple[str, str, object]] = []  # (method, path, body)
        self.capacity = {"max_parallel": 3, "active": 0, "free": 3}
        self.runs: dict[str, dict] = {}
        self.results: dict[str, dict] = {}
        self.submit_responses: list[tuple[int, dict]] = []  # one per POST; empty = 201
        self.delay = 0.0

    def _next_submit(self, n: int) -> tuple[int, dict]:
        if self.submit_responses:
            return self.submit_responses.pop(0)
        return 201, {"run_id": f"run{n}"}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep the test output clean
        pass

    @property
    def stub(self) -> Stub:
        return self.server.stub  # type: ignore[attr-defined]

    def _send(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self.stub.calls.append(("GET", self.path, None))
        parts = self.path.strip("/").split("/")
        if self.path == "/capacity":
            return self._send(200, self.stub.capacity)
        if len(parts) == 2 and parts[0] == "tests":
            info = self.stub.runs.get(parts[1])
            return self._send(200, info) if info else self._send(404, {"detail": "unknown run_id"})
        if len(parts) == 3 and parts[0] == "tests" and parts[2] == "result":
            info = self.stub.runs.get(parts[1])
            if info is None:
                return self._send(404, {"detail": "unknown run_id"})
            if info["status"] != "finished":
                return self._send(409, {"detail": f"run is {info['status']}, not finished"})
            return self._send(200, self.stub.results.get(parts[1], {"run_id": parts[1], "images": []}))
        self._send(404, {"detail": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        self.stub.calls.append(("POST", self.path, body))
        if self.stub.delay:
            threading.Event().wait(self.stub.delay)
        posts = sum(1 for m, _, _ in self.stub.calls if m == "POST")
        self._send(*self.stub._next_submit(posts))


@pytest.fixture
def service(monkeypatch):
    """A stub service; the adapter is pointed at it."""
    stub = Stub()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.stub = stub  # type: ignore[attr-defined]
    stub.base_url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(washer_service, "BASE_URL", stub.base_url)
    yield stub
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.fixture
def closed_port() -> str:
    """An address with nothing listening on it."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def finished(run_id: str = "run1") -> dict:
    return {"run_id": run_id, "status": "finished", "request": PAYLOAD,
            "submitted_at": "2026-12-22T17:00:00Z", "error": None}


# ---------------------------------------------------------------------------- #
# The read path
# ---------------------------------------------------------------------------- #
def test_read_client_reads_the_service(service):
    service.capacity = {"max_parallel": 3, "active": 1, "free": 2}
    service.runs["run1"] = finished()
    service.results["run1"] = {"run_id": "run1", "images": [{"after_wash": 0, "image_url": "u"}]}
    client = washer_service.WasherReadClient()

    assert client.capacity()["free"] == 2
    assert client.run_status("run1")["status"] == "finished"
    assert client.run_result("run1")["images"][0]["after_wash"] == 0
    assert [m for m, _, _ in service.calls] == ["GET", "GET", "GET"]
    assert [p for _, p, _ in service.calls] == ["/capacity", "/tests/run1", "/tests/run1/result"]


def test_read_client_has_no_write_route(service):
    client = washer_service.WasherReadClient()
    assert not [name for name in dir(client) if name.startswith(("submit", "post", "put", "delete"))]
    with pytest.raises(washer_service.WasherError, match="not a read endpoint"):
        client._get("/tests")
    assert service.calls == []


@pytest.mark.parametrize("run_id", ["", "../capacity", "run 1", "run/1", "x" * 65])
def test_read_client_refuses_a_run_id_that_is_not_one(service, run_id):
    client = washer_service.WasherReadClient()
    with pytest.raises(washer_service.WasherError):
        client.run_status(run_id)
    assert service.calls == []


def test_read_client_turns_every_service_answer_into_one_error_type(service):
    client = washer_service.WasherReadClient()
    service.runs["run1"] = {"run_id": "run1", "status": "running", "request": PAYLOAD,
                            "submitted_at": "2026-12-22T17:00:00Z", "error": None}
    with pytest.raises(washer_service.WasherNotFound, match="does not know"):
        client.run_status("nope")
    with pytest.raises(washer_service.WasherError, match="409"):
        client.run_result("run1")


def test_read_client_says_when_the_service_is_down(monkeypatch, closed_port):
    monkeypatch.setattr(washer_service, "BASE_URL", closed_port)
    with pytest.raises(washer_service.WasherError, match="not reachable"):
        washer_service.WasherReadClient().capacity()


# ---------------------------------------------------------------------------- #
# No route around approval
# ---------------------------------------------------------------------------- #
def run_code(code: str) -> str:
    """``python_executor``'s answer as text (it returns a dict when the code raised)."""
    return str(python_executor.invoke({"code": code}))


def test_the_skill_can_read_the_service_from_the_sandbox(service, output_root):
    service.capacity = {"max_parallel": 3, "active": 1, "free": 2}
    answer = run_code(
        "from core.platform.washer_service import WasherReadClient\n"
        "free = WasherReadClient().capacity()['free']\n"
        "print(f'{free} slots free')"
    )
    assert "2 slots free" in answer
    assert [m for m, _, _ in service.calls] == ["GET"]


@pytest.mark.parametrize("code", [
    "import requests\nrequests.post(URL + '/tests', json={'protocol': 'p', 'n_washes': 1})",
    "import httpx\nhttpx.post(URL + '/tests', json={'protocol': 'p', 'n_washes': 1})",
    "import requests\nrequests.get(URL + '/capacity')",
    "import httpx\nhttpx.get(URL + '/capacity')",
])
def test_the_sandbox_cannot_reach_the_service_itself(service, output_root, code):
    answer = run_code(f"URL = {service.base_url!r}\n{code}")
    assert egress.BLOCKED_HINT in answer
    assert service.calls == []


def test_the_sandbox_cannot_call_submit(service, output_root):
    answer = run_code(
        "from core.platform.washer_service import submit\n"
        f"submit([{{'label': 'a.prog', 'payload': {PAYLOAD!r}}}])"
    )
    assert egress.BLOCKED_HINT in answer
    assert service.calls == []


def test_the_sandbox_still_reaches_everything_else(service, output_root, closed_port):
    """Only the service address is guarded: the other skills keep their HTTP."""
    answer = run_code(f"import requests\nrequests.get({closed_port + '/x'!r}, timeout=2)")
    assert egress.BLOCKED_HINT not in answer
    assert "Connection refused" in answer or "NewConnectionError" in answer


def test_submit_works_outside_the_sandbox(service, output_root):
    refs, problems, deferred = washer_service.submit(
        washer_service.jobs_from([program("a.prog")]))
    assert problems == [] and deferred == [] and [r["id"] for r in refs] == ["run1"]


# ---------------------------------------------------------------------------- #
# Reading the run header
# ---------------------------------------------------------------------------- #
def test_jobs_from_picks_the_programs_that_carry_a_run_header():
    jobs = washer_service.jobs_from([
        program("wash_a.prog"),
        program("no_header.prog", text="rackhome\nrackwaitready\n"),
        {"kind": "process", "path": "cage2_automation/processes/w.py", "text": "x = 1"},
    ])
    assert [job["label"] for job in jobs] == ["wash_a.prog"]
    assert jobs[0]["payload"] == PAYLOAD


@pytest.mark.parametrize("header,expected", [
    ("# washer-run: n_washes=4 coverage_checks=2", (4, [2])),
    ("#washer-run:n_washes=8 coverage_checks=2,4,6", (8, [2, 4, 6])),
    ("# washer-run: n_washes=1 coverage_checks=", (1, [])),
    ("# washer-run: coverage_checks=1,2 n_washes=3", (3, [1, 2])),
])
def test_the_run_header_says_how_many_washes_and_which_checks(header, expected):
    (job,) = washer_service.jobs_from([program("a.prog", PROGRAM.replace(
        "# washer-run: n_washes=4 coverage_checks=2", header))])
    assert (job["payload"]["n_washes"], job["payload"]["coverage_checks"]) == expected


@pytest.mark.parametrize("header", [
    "# washer-run: n_washes=0 coverage_checks=",       # the service needs >= 1
    "# washer-run: n_washes=2 coverage_checks=5",      # outside 0..n_washes
    "# washer-run: n_washes=2 coverage_checks=1,1",    # the service rejects duplicates
    "# washer-run: n_washes=many coverage_checks=",
    "# washer-run: coverage_checks=1",                 # no n_washes
])
def test_a_run_header_the_service_would_reject_is_not_a_job(header):
    assert washer_service.jobs_from([program("a.prog", PROGRAM.replace(
        "# washer-run: n_washes=4 coverage_checks=2", header))]) == []


# ---------------------------------------------------------------------------- #
# The submit path
# ---------------------------------------------------------------------------- #
def test_submit_posts_the_approved_payload_once(service, output_root):
    refs, problems, deferred = washer_service.submit(
        washer_service.jobs_from([program("wash_a.prog")]))

    assert problems == [] and deferred == []
    assert refs == [{"label": "wash_a.prog", "id": "run1"}]
    # The free count is read first: the caller offers a queue again every few
    # seconds, and a POST that can only come back 409 is a round trip for nothing.
    assert service.calls == [("GET", "/capacity", None), ("POST", "/tests", PAYLOAD)]


def test_submit_sends_the_approved_text_even_after_the_file_changed(service, output_root, tmp_path):
    path = tmp_path / "wash_a.prog"
    path.write_text(PROGRAM, encoding="utf-8")
    jobs = washer_service.jobs_from([program("wash_a.prog", path=str(path))])
    path.write_text(BAD_PROGRAM, encoding="utf-8")  # edited between approval and submission

    washer_service.submit(jobs)
    (posted,) = [body for method, _, body in service.calls if method == "POST"]
    assert posted["protocol"] == SENT_PROGRAM      # approved text, not the edit
    assert "99999" not in posted["protocol"]       # BAD_PROGRAM never reached it


def test_submit_refuses_a_program_the_linter_fails(service, output_root):
    jobs = washer_service.jobs_from([program("bad.prog", BAD_PROGRAM)])
    refs, problems, deferred = washer_service.submit(jobs)

    assert refs == [] and service.calls == []
    assert len(problems) == 1 and "bad.prog" in problems[0] and "FAIL" in problems[0]
    # Its bytes have to change, so it goes back to the agent, not into the backlog.
    assert deferred == []


def test_submit_refuses_a_program_with_a_value_the_lab_has_not_filled_in(service, output_root):
    """PROVISIONAL means a <TODO> is still in the text, and the washer would be sent it."""
    jobs = washer_service.jobs_from([program("todo.prog", TODO_PROGRAM)])
    assert jobs, "a provisional program is still a job; it is the submission that stops"

    refs, problems, deferred = washer_service.submit(jobs)
    assert refs == [] and service.calls == []
    assert "todo.prog" in problems[0] and "PROVISIONAL" in problems[0]
    assert "input channel for PBS" in problems[0]
    assert deferred == []


def test_submit_hands_back_what_a_full_platform_would_not_take(service, output_root):
    """A 409 is not a refusal to report and forget: the job comes back to be sent again.

    Four programs of a seven-program round used to end here, counted as problems,
    cleared with ``approved_artifacts``, and baselined as seen by the approval
    gate — approved, never washed, and nothing on screen saying so.
    """
    service.submit_responses = [(201, {"run_id": "run1"}), (409, {"detail": "no free capacity"})]
    jobs = washer_service.jobs_from([program("a.prog"), program("b.prog"), program("c.prog")])

    refs, problems, deferred = washer_service.submit(jobs)
    assert [r["label"] for r in refs] == ["a.prog"]
    assert problems == []                       # nothing is wrong, and nothing is lost
    assert [j["label"] for j in deferred] == ["b.prog", "c.prog"]
    assert all("no free slot" in j["note"] for j in deferred)
    # One pool for the whole service: full for b is full for c, so c is not asked.
    assert len([c for c in service.calls if c[0] == "POST"]) == 2


def test_a_full_platform_is_not_posted_to_at_all(service, output_root):
    """The caller offers a queue every few seconds, so a doomed POST is never sent.

    It also keeps the journal readable: a line there means something went to the
    washer, not that Otto asked whether it could.
    """
    service.capacity = {"max_parallel": 3, "active": 3, "free": 0}
    refs, problems, deferred = washer_service.submit(
        washer_service.jobs_from([program("a.prog"), program("b.prog")]))

    assert refs == [] and problems == []
    assert [j["label"] for j in deferred] == ["a.prog", "b.prog"]
    assert [c[0] for c in service.calls] == ["GET"]      # one capacity read, no POST
    assert journal() == []


def test_the_free_count_is_read_once_for_the_whole_batch(service, output_root):
    service.capacity = {"max_parallel": 3, "active": 1, "free": 2}
    refs, _, deferred = washer_service.submit(
        washer_service.jobs_from([program("a.prog"), program("b.prog"), program("c.prog")]))

    assert [r["label"] for r in refs] == ["a.prog", "b.prog"]
    assert [j["label"] for j in deferred] == ["c.prog"]
    assert [c[0] for c in service.calls] == ["GET", "POST", "POST"]


def test_a_deferred_job_keeps_the_text_that_was_approved(service, output_root):
    service.submit_responses = [(409, {"detail": "no free capacity"})]
    jobs = washer_service.jobs_from([program("a.prog")])

    _, _, deferred = washer_service.submit(jobs)
    assert deferred[0]["payload"] == jobs[0]["payload"]
    assert deferred[0]["source"] == jobs[0]["source"]


def test_submit_does_not_defer_a_request_the_service_refused_on_its_merits(service, output_root):
    """A 422 is about this request, and sending it again changes nothing."""
    service.submit_responses = [(422, {"detail": "n_washes too large"})]
    refs, problems, deferred = washer_service.submit(
        washer_service.jobs_from([program("a.prog")]))

    assert refs == [] and deferred == []
    assert "a.prog" in problems[0] and "422" in problems[0]


def test_submit_stops_at_a_timeout_and_never_retries(service, output_root, monkeypatch):
    """A timeout may still mean the job was accepted, so nothing is sent again."""
    monkeypatch.setattr(washer_service, "TIMEOUT", (2.0, 0.2))
    service.delay = 1.5
    jobs = washer_service.jobs_from([program("a.prog"), program("b.prog")])

    refs, problems, deferred = washer_service.submit(jobs)
    assert refs == []
    assert len([c for c in service.calls if c[0] == "POST"]) == 1  # a once, b not at all
    assert "a.prog" in problems[0] and washer_service.UNKNOWN in problems[0]
    # `a` may already be running, so it is never handed back to be sent again;
    # `b` never left, so it is.
    assert [j["label"] for j in deferred] == ["b.prog"]


def test_submit_journals_the_attempt_before_it_posts(service, output_root, monkeypatch):
    monkeypatch.setattr(washer_service, "TIMEOUT", (2.0, 0.2))
    service.delay = 1.5
    washer_service.submit(washer_service.jobs_from([program("a.prog")]))

    lines = journal()
    assert [line["state"] for line in lines] == ["in_flight", washer_service.UNKNOWN]
    # The journal records what was sent, so a human can match it against what
    # the service stored.
    assert all(line["sha256"] == sha256(SENT_PROGRAM) for line in lines)
    assert lines[0]["label"] == "a.prog" and lines[0]["submission_id"] == lines[1]["submission_id"]


def test_submit_journals_an_accepted_run(service, output_root):
    washer_service.submit(washer_service.jobs_from([program("a.prog")]))
    lines = journal()
    assert [line["state"] for line in lines] == ["in_flight", "accepted"]
    assert lines[1]["run_id"] == "run1"


# ---------------------------------------------------------------------------- #
# Following a run
# ---------------------------------------------------------------------------- #
@pytest.mark.parametrize("status,state", [
    ("waiting", washer_service.PENDING),
    ("running", washer_service.PENDING),
    ("finished", washer_service.FINISHED),
    ("failed", washer_service.FAILED),
])
def test_poll_maps_the_service_status(service, status, state):
    service.runs["run1"] = {"run_id": "run1", "status": status, "request": PAYLOAD,
                            "submitted_at": "2026-12-22T17:00:00Z",
                            "error": "interrupted by service restart" if status == "failed" else None}
    (result,) = washer_service.poll([{"label": "a.prog", "id": "run1"}])
    assert result["state"] == state
    assert result["label"] == "a.prog" and result["id"] == "run1"


def test_poll_reports_what_a_finished_run_left(service):
    service.runs["run1"] = finished()
    service.results["run1"] = {"run_id": "run1", "images": [
        {"after_wash": 0, "image_url": "http://x/0.png"}, {"after_wash": 4, "image_url": "http://x/4.png"}]}
    (result,) = washer_service.poll([{"label": "a.prog", "id": "run1"}])
    assert result["state"] == washer_service.FINISHED and "2 coverage image" in result["detail"]


def test_poll_says_so_when_a_finished_run_left_no_images(service):
    """The live service collects none yet, so the agent must not go looking for them."""
    service.runs["run1"] = finished()
    (result,) = washer_service.poll([{"label": "a.prog", "id": "run1"}])
    assert "no images" in result["detail"]


# ---------------------------------------------------------------------------- #
# The numbers read off the simulation's GUI
# ---------------------------------------------------------------------------- #
# The service answers a simulated run with `images: []`; what the wash model computed is only
# on the Dash GUI. `sim_readout` reads it, which costs two things these tests pin: the run has
# to be matched to a GUI run *number* while it is still on the execution chart, and the page
# must only ever be asked for the two callbacks that read.


def _gantt(run_id: str, number: int) -> dict:
    """An execution chart with one run on it, named as the service names its process."""
    return {"data": [{
        "name": "BlueWasher",
        "y": [f"run {number}", f"run {number}"],
        "hovertext": [f"WashOpt_{run_id}_4", f"WashOpt_{run_id}_9 (planned)"],
    }]}


def _coverage(number: int, crossed: list | None = None) -> dict:
    traces = [{"name": f"run {number}", "mode": "lines+markers+text",
               "x": [0, 1, 2, 3],
               "y": [100.0, 97.57117606388928, 95.33986007641512, 92.84659832827431]}]
    if crossed:
        traces.append({"mode": "markers", "customdata": [c for _, c in crossed],
                       "x": [w for w, _ in crossed],
                       "hovertemplate": f"run {number}<br>wash %{{x}}: %{{customdata}} wells not empty"})
    return {"data": traces}


def _summary(number: int, mean_non_empty: float = 1.5) -> dict:
    return {"data": [
        {"x": [number], "y": [2.44], "hovertemplate": f"run {number}<br>loss per wash: %{{y:.2f}} %"},
        {"x": [number], "y": [mean_non_empty], "yaxis": "y2",
         "hovertemplate": f"run {number}<br>non-empty wells per wash: %{{y:.1f}}"},
    ]}


class _GuiStub(BaseHTTPRequestHandler):
    """Stands in for the Dash page: answers the two read callbacks, records every ask."""

    figures: dict = {}
    asked: list = []

    def log_message(self, *_args) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        type(self).asked.append((self.path, body.get("output")))
        output = body.get("output") or ""
        if "gantt" in output:
            response = {"gantt": {"figure": type(self).figures.get("gantt", {"data": []})}}
        else:
            response = {"coverage": {"figure": type(self).figures.get("coverage", {"data": []})},
                        "summary": {"figure": type(self).figures.get("summary", {"data": []})},
                        "coverage-version": {"data": 1}}
        raw = json.dumps({"response": response, "multi": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def gui(monkeypatch):
    """A stub Dash page, with sim_readout pointed at it and its learned numbers cleared."""
    _GuiStub.figures, _GuiStub.asked = {}, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _GuiStub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(sim_readout, "BASE_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setattr(sim_readout, "_NUMBERS", {})
    monkeypatch.setattr(sim_readout, "_READOUTS", {})
    try:
        yield _GuiStub
    finally:
        server.shutdown()
        server.server_close()


def _followed(service, gui, run_id: str = "run1") -> str:
    """One poll while the run is active (the chart is up), then one once it has finished."""
    service.runs[run_id] = {"run_id": run_id, "status": "running", "request": PAYLOAD,
                            "submitted_at": "2026-12-26T15:00:00Z"}
    washer_service.poll([{"label": "a.prog", "id": run_id}])
    service.runs[run_id] = finished(run_id)
    (result,) = washer_service.poll([{"label": "a.prog", "id": run_id}])
    assert result["state"] == washer_service.FINISHED
    return result["detail"]


def test_the_run_number_is_taken_off_the_chart_while_the_run_is_active(gui):
    """The one window there is: nothing else the GUI draws carries a run id at all."""
    gui.figures["gantt"] = _gantt("abc123", 7)
    sim_readout.learn_run_numbers(["abc123"])
    assert sim_readout._NUMBERS == {"abc123": 7}


def test_a_number_already_known_is_not_asked_for_again(gui):
    gui.figures["gantt"] = _gantt("abc123", 7)
    sim_readout.learn_run_numbers(["abc123"])
    asked = len(gui.asked)
    sim_readout.learn_run_numbers(["abc123"])
    assert len(gui.asked) == asked, "the GUI was asked about a run it had already placed"


def test_the_coverage_curve_is_reported_wash_by_wash(service, gui):
    gui.figures.update(gantt=_gantt("run1", 3), coverage=_coverage(3), summary=_summary(3))
    detail = _followed(service, gui)
    assert "coverage — wash 0: 100.0 %, wash 1: 97.6 %, wash 2: 95.3 %, wash 3: 92.8 %" in detail
    assert "loss — 2.44 %/wash compounding, over washes 0\u21923" in detail
    assert "wells not emptied — 1.5/wash" in detail


def test_the_numbers_are_never_reported_without_saying_where_they_came_from(service, gui):
    """A model's coverage and a plate's coverage are the same shape; only this word parts them."""
    gui.figures.update(gantt=_gantt("run1", 3), coverage=_coverage(3), summary=_summary(3))
    assert "Simulated readout, GUI run 3:" in _followed(service, gui)


def test_a_crossed_out_wash_is_reported_with_its_count(service, gui):
    gui.figures.update(gantt=_gantt("run1", 3), coverage=_coverage(3, crossed=[(2, 41)]),
                       summary=_summary(3))
    assert "wells not emptied — 1.5/wash; over 10 at wash 2: 41" in _followed(service, gui)


def test_the_readout_is_figures_and_nothing_else(service, gui):
    """It is read to pick the next program. Four lines, no line about what is absent."""
    gui.figures.update(gantt=_gantt("run1", 3), coverage=_coverage(3), summary=_summary(3))
    detail = _followed(service, gui)
    assert len(detail.splitlines()) == 4, detail
    for filler in ("not available", "no images", "takes none", "crossed out, so none",
                   "rather than a measurement"):
        assert filler not in detail, f"the readout still explains itself: {filler!r}"


def test_a_run_the_chart_never_showed_goes_to_the_human(service, gui):
    """Guessing which plot belongs to the run would file a wash curve under the wrong program."""
    gui.figures.update(gantt={"data": []}, coverage=_coverage(3), summary=_summary(3))
    assert "Ask the human" in _followed(service, gui)


def test_a_gui_that_is_not_there_degrades_to_the_human(service, monkeypatch, closed_port):
    monkeypatch.setattr(sim_readout, "_NUMBERS", {})
    monkeypatch.setattr(sim_readout, "_READOUTS", {})
    monkeypatch.setattr(sim_readout, "BASE_URL", f"http://127.0.0.1:{closed_port}")
    service.runs["run1"] = finished()
    (result,) = washer_service.poll([{"label": "a.prog", "id": "run1"}])
    assert result["state"] == washer_service.FINISHED and "Ask the human" in result["detail"]


def test_only_the_two_reading_callbacks_are_ever_asked_for(service, gui):
    """The same endpoint runs whichever callback it is given: two of this page's start mock
    Chris and move the clock. The output ids are constants in sim_readout for that reason."""
    gui.figures.update(gantt=_gantt("run1", 3), coverage=_coverage(3), summary=_summary(3))
    _followed(service, gui)
    assert gui.asked, "the GUI was never asked anything"
    for path, output in gui.asked:
        assert path == "/_dash-update-component"
        assert output in (sim_readout._COVERAGE_OUTPUT, sim_readout._EXECUTION_OUTPUT)
        # The two that write: `toggle` starts and stops mock Chris, `change_speed` moves the
        # simulation clock. Neither output may ever be asked for. (`start-stop.children` is a
        # different thing — the button's *label*, which `update_execution` only reads out.)
        assert "start-stop.n_clicks" not in output and "speed.children" not in output


def test_the_gui_is_kept_away_from_the_sandbox_too(gui, output_root):
    """Reading it is plain code's business: that endpoint can also start mock Chris."""
    host, port = sim_readout.address()
    answer = run_code(
        f"import requests\nrequests.post('http://{host}:{port}/_dash-update-component', json={{}})")
    assert egress.BLOCKED_HINT in answer


def test_the_guard_still_covers_the_service_itself(gui):
    assert sim_readout.address() in washer_service.addresses()
    assert washer_service.address() in washer_service.addresses()


def test_every_run_of_a_batch_keeps_its_readout_however_they_finish(service, gui):
    """`_follow` polls all refs together and reports only the last poll's results.

    A run that finishes early therefore has `_result` called on it again on every later poll.
    If the first of those drops what it learned, the run is unmapped by the time the batch is
    reported - and it is off the execution chart by then, so nothing can map it again.
    """
    gui.figures.update(
        gantt={"data": [dict(_gantt("fast", 1)["data"][0]), dict(_gantt("slow", 2)["data"][0])]},
        coverage={"data": _coverage(1)["data"] + _coverage(2)["data"]},
        summary={"data": _summary(1)["data"] + _summary(2)["data"]},
    )
    refs = [{"label": "fast.prog", "id": "fast"}, {"label": "slow.prog", "id": "slow"}]
    service.runs["fast"] = {"run_id": "fast", "status": "running", "request": PAYLOAD,
                            "submitted_at": "2026-12-26T15:00:00Z"}
    service.runs["slow"] = dict(service.runs["fast"], run_id="slow")

    washer_service.poll(refs)                      # both running: numbers learned
    # fast finishes, and the chart drops it ~2 s later: it can never be mapped again
    service.runs["fast"] = finished("fast")
    gui.figures["gantt"] = _gantt("slow", 2)
    washer_service.poll(refs)                      # fast done, slow still going
    service.runs["slow"] = finished("slow")
    gui.figures["gantt"] = {"data": []}
    results = washer_service.poll(refs)            # the poll whose results get reported

    for result in results:
        assert "Simulated readout" in result["detail"], (
            f"{result['label']} lost its readout: {result['detail'][:90]}")


def test_a_run_is_read_off_the_gui_once_and_then_kept(service, gui):
    """Every later poll of the batch re-reports it; none of them should go back to the page."""
    gui.figures.update(gantt=_gantt("run1", 3), coverage=_coverage(3), summary=_summary(3))
    first = _followed(service, gui)
    gui.figures.update(gantt={"data": []}, coverage={"data": []}, summary={"data": []})
    (again,) = washer_service.poll([{"label": "a.prog", "id": "run1"}])
    assert again["detail"] == first


def test_the_loss_is_labelled_as_a_rate_and_not_a_difference(service, gui):
    """Unlabelled, it was read as the mean of the percentage-point drops and called wrong."""
    gui.figures.update(gantt=_gantt("run1", 3), coverage=_coverage(3), summary=_summary(3))
    assert "compounding" in _followed(service, gui)


def test_the_reported_loss_reproduces_the_measured_coverage():
    """The rate has to be the one that gets from the first coverage to the last."""
    first, last, washes = 100.0, 92.0, 3
    rate = ws.loss_per_wash([(0, first), (washes, last)])
    assert first * (1 - rate / 100) ** washes == pytest.approx(last, abs=1e-9)
    # the arithmetic mean of the percentage-point drops does not
    points = (first - last) / washes
    assert first * (1 - points / 100) ** washes != pytest.approx(last, abs=1e-3)


def test_loss_per_wash_is_the_definition_the_guis_own_plot_uses():
    """Geometric mean: each wash acts on what the one before it left, so it compounds.

    The same formula as `measured_loss_per_wash` in the simulation's `sim/gui.py`, so Otto's
    number and the number a human reads off that plot are one number.
    """
    assert ws.loss_per_wash([(0, 100.0), (3, 92.84659832827431)]) == pytest.approx(2.4435, abs=1e-3)
    # four washes at exactly 10 % each
    assert ws.loss_per_wash([(0, 100.0), (4, 65.61)]) == pytest.approx(10.0, abs=1e-6)
    # it is not the arithmetic mean of the total
    assert ws.loss_per_wash([(0, 100.0), (4, 65.61)]) != pytest.approx((100 - 65.61) / 4)


@pytest.mark.parametrize("coverage", [
    [], [(0, 100.0)],                      # one point says nothing about a per-wash rate
    [(2, 100.0), (2, 90.0)],               # no washes between the two checks
    [(0, 0.0), (3, 0.0)],                  # nothing was there to lose
])
def test_loss_per_wash_declines_to_answer_what_it_cannot(coverage):
    assert ws.loss_per_wash(coverage) is None


def test_poll_passes_the_services_error_through(service):
    service.runs["run1"] = {"run_id": "run1", "status": "failed", "request": PAYLOAD,
                            "submitted_at": "2026-12-22T17:00:00Z", "error": "RuntimeError('Err=28')"}
    (result,) = washer_service.poll([{"label": "a.prog", "id": "run1"}])
    assert result["state"] == washer_service.FAILED and "Err=28" in result["detail"]


def test_poll_reports_a_run_the_service_lost(service):
    """Terminal, so the batch stops waiting -- but see the wording test below."""
    (result,) = washer_service.poll([{"label": "a.prog", "id": "gone"}])
    assert result["state"] == washer_service.FAILED


def test_poll_keeps_waiting_when_the_service_is_unreachable(monkeypatch, closed_port):
    """A service that is down has not changed the run; it is still pending."""
    monkeypatch.setattr(washer_service, "BASE_URL", closed_port)
    (result,) = washer_service.poll([{"label": "a.prog", "id": "run1"}])
    assert result["state"] == washer_service.PENDING and "not reachable" in result["detail"]


# ---------------------------------------------------------------------------- #
# describe: what approving these files would mean
# ---------------------------------------------------------------------------- #
# The approval screen is the human's only chance to catch "more programs than
# the platform will take". A real run on 2026-12-22 designed four arms for
# three slots and told the human the fourth "will queue", which this service
# never does: it refuses it.


def _jobs(n: int) -> list[dict]:
    return ws.jobs_from(
        [{"kind": "program", "path": f"p{i}.prog", "text": PROGRAM} for i in range(n)]
    )


def test_describe_counts_the_runs(service) -> None:
    assert "2 wash tests" in ws.describe(_jobs(2))


def test_describe_reports_the_free_slots(service) -> None:
    assert "3 free" in ws.describe(_jobs(2))


def test_describe_says_a_batch_will_take_several_passes(service) -> None:
    """Four jobs, three slots: the service takes three now and Otto holds the fourth.

    The screen used to say the fourth would be refused, which was true of the
    service and used to be true of the round. The node keeps it now, so what the
    human needs to know is that the round comes in passes, not that an arm is lost.
    """
    answer = ws.describe(_jobs(4))
    assert "3 start now" in answer and "other 1 go in as those finish" in answer
    assert "refused" not in answer


def test_describe_is_quiet_when_everything_fits(service) -> None:
    assert "start now" not in ws.describe(_jobs(3))


def test_describe_works_without_the_service(closed_port, monkeypatch) -> None:
    """An unreachable service must not break the approval screen."""
    monkeypatch.setattr(ws, "BASE_URL", closed_port)
    answer = ws.describe(_jobs(2))
    assert "2 wash tests" in answer
    assert "free" not in answer


def test_describe_says_nothing_about_an_empty_batch(service) -> None:
    assert ws.describe([]) == ""


# ---------------------------------------------------------------------------- #
# Reading what the platform says back
# ---------------------------------------------------------------------------- #
# The run states the agent acts on come from `poll`, and the words come from
# `_state_of`. Getting those words wrong sends the agent to the wrong work:
# "the run failed" starts a FIX, and the plate it describes may be clean and
# finished. These pin the cases the service can actually produce (its
# runner.py, app.py and models.py).


def test_a_run_the_service_does_not_know_is_not_a_failed_wash(service) -> None:
    """404 means the service lost the run, not that the washer went wrong.

    Its runs live in one sqlite file; a restart on a fresh one forgets every
    id while the plates stay exactly as the washer left them.
    """
    (state,) = ws.poll([{"label": "a.prog", "id": "gone"}])
    assert state["state"] == ws.FAILED
    detail = state["detail"].lower()
    assert "does not know" in detail or "no longer knows" in detail
    assert "may" in detail            # the wash may or may not have run
    assert "404" not in detail        # an HTTP code is not an answer


def test_a_status_the_adapter_does_not_know_says_so(service) -> None:
    """A new status in the service must not read as a failure."""
    service.runs["r"] = {"run_id": "r", "status": "paused", "error": None}
    (state,) = ws.poll([{"label": "a.prog", "id": "r"}])
    assert "paused" in state["detail"]
    assert "unknown" in state["detail"].lower() or "not a state" in state["detail"].lower()


def test_a_real_failure_still_carries_the_services_own_words(service) -> None:
    service.runs["r"] = {"run_id": "r", "status": "failed",
                         "error": "RuntimeError('SiLA call timed out')"}
    (state,) = ws.poll([{"label": "a.prog", "id": "r"}])
    assert state["state"] == ws.FAILED
    assert "SiLA call timed out" in state["detail"]


def test_a_run_cut_off_by_a_restart_is_flagged_as_a_plate_to_look_at(service) -> None:
    """The washer stopped mid-wash: the plate is in an unknown physical state."""
    service.runs["r"] = {"run_id": "r", "status": "failed",
                         "error": "interrupted by service restart"}
    (state,) = ws.poll([{"label": "a.prog", "id": "r"}])
    assert "interrupted by service restart" in state["detail"]
    assert "plate" in state["detail"].lower()


# ---------------------------------------------------------------------------- #
# Depend on the API, not on how the service is built
# ---------------------------------------------------------------------------- #
# The service is unfinished and still changing. Anything the adapter believes
# that its HTTP answers do not say is a claim that can go quietly false: the
# agent is then told something untrue about a plate. These pin the three
# places where that had happened.


def test_our_own_header_does_not_travel_to_the_washer(service) -> None:
    """The run header is metadata for us; the washer has no use for it.

    It used to ride along inside `protocol`, which was safe only because the
    service happens to drop comment lines before storing the protocol. That is
    its business, not a promise it made.
    """
    ws.submit(ws.jobs_from([{"kind": "program", "path": "a.prog", "text": PROGRAM}]))
    (_, _, body), = [c for c in service.calls if c[0] == "POST"]
    assert "washer-run" not in body["protocol"]
    assert "rotormoveendless" in body["protocol"]      # the program itself is intact


def test_the_run_parameters_still_reach_the_service(service) -> None:
    ws.submit(ws.jobs_from([{"kind": "program", "path": "a.prog", "text": PROGRAM}]))
    (_, _, body), = [c for c in service.calls if c[0] == "POST"]
    assert body["n_washes"] >= 1 and isinstance(body["coverage_checks"], list)


def test_any_failed_run_warns_about_the_plate(service) -> None:
    """Not only the two failures whose wording we happen to know."""
    service.runs["r"] = {"run_id": "r", "status": "failed",
                         "error": "something nobody has written down yet"}
    (state,) = ws.poll([{"label": "a.prog", "id": "r"}])
    assert "something nobody has written down yet" in state["detail"]
    assert "plate" in state["detail"].lower()


def test_an_empty_result_states_the_fact_and_not_the_cause(service) -> None:
    """Why there are no images is the service's business and it may change."""
    service.runs["r"] = {"run_id": "r", "status": "finished", "error": None}
    service.results["r"] = {"run_id": "r", "images": []}
    (state,) = ws.poll([{"label": "a.prog", "id": "r"}])
    detail = state["detail"].lower()
    assert "no" in detail and "image" in detail
    for claim in ("readme", "simulation", "does not collect", "gui"):
        assert claim not in detail, f"the adapter is asserting {claim!r}, which it cannot see"
