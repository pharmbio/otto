"""The HTTP surface: what a browser may ask for, and what it is told when it may not.

Offline: no model is built, and the conversation database is a temp file.
"""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from app import agent_runner
from web import app as webapp
from web import session as websession


@pytest.fixture
def client(output_root, tmp_path, monkeypatch):
    monkeypatch.setattr(agent_runner, "PERSISTENCE_DIR", tmp_path / "db")
    monkeypatch.setattr(agent_runner, "DB_PATH", tmp_path / "db" / "meta.sqlite")
    monkeypatch.setattr(agent_runner, "_read_checkpointer", None)
    (output_root / "run-1").mkdir(parents=True)
    (output_root / "run-1" / "brief.md").write_text("# Wash plan\n\nSpin at **800 rpm**.\n")
    with TestClient(webapp.app) as test_client:
        yield test_client


# ---------------------------------------------------------------------------- #
# The page and the installation
# ---------------------------------------------------------------------------- #
def test_the_page_is_served_at_the_root(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "<title>Otto</title>" in response.text
    assert "/static/app.js" in response.text


def test_static_files_are_revalidated_not_guessed_at(client):
    """A stale module beside a fresh one is a broken page, not an old one.

    Starlette sends an ETag but no Cache-Control, and without one a browser may
    cache a file for a while on its own guess. The page is ES modules that
    import each other, so a cached api.js from before a pull is missing names
    that the new app.js already calls (this is how api.setReasoning went
    undefined). no-cache keeps the file in the cache and only removes the
    guessing: the ETag still answers 304.
    """
    for path in ("/static/app.js", "/static/api.js", "/static/app.css"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-cache", path

    # and revalidating an unchanged file still costs no bytes
    first = client.get("/static/api.js")
    again = client.get("/static/api.js", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.content == b""


def test_the_page_itself_is_revalidated(client):
    assert client.get("/").headers["cache-control"] == "no-cache"


def test_the_page_names_one_version_of_every_file_it_loads(client):
    """One stamp over the lot, so no two of them can come from different builds.

    no-cache only stops the browser *guessing* from now on; a file already in
    its cache from before that header shipped is still reused without asking.
    The stamp is what makes that harmless: the URL is new, so there is nothing
    to reuse, and the page that names it is itself revalidated every load.
    """
    html = client.get("/").text
    stamps = set(re.findall(r"/static/[\w.-]+\?v=([0-9a-f]+)", html))
    assert len(stamps) == 1, stamps

    stamp = stamps.pop()
    assert f'src="/static/app.js?v={stamp}"' in html
    assert f'href="/static/app.css?v={stamp}"' in html


def test_the_import_map_stamps_the_modules_app_js_imports(client):
    """``app.js`` imports its siblings by relative path, inside the file.

    No header reaches those specifiers, so stamping only ``src`` would leave
    every imported module free to come from the cache — which is precisely the
    pairing that broke the thinking selector (a cached ``api.js`` with no
    ``setReasoning``). The import map rewrites them for the loader.
    """
    html = client.get("/").text
    imports = json.loads(re.search(
        r'<script type="importmap">(.*?)</script>', html, re.S).group(1))["imports"]

    source = (webapp.config.STATIC_DIR / "app.js").read_text(encoding="utf-8")
    siblings = set(re.findall(r'from "\./([\w.-]+\.js)"', source))
    assert siblings, "app.js imports nothing — has the page stopped using modules?"
    for name in siblings:
        assert f"/static/{name}" in imports, name
        assert imports[f"/static/{name}"].startswith(f"/static/{name}?v=")

    # the map must be in place before the one module script runs
    assert html.index('type="importmap"') < html.index('type="module"')


def test_a_stamped_url_is_served_and_the_stamp_follows_the_files(client, monkeypatch, tmp_path):
    html = client.get("/").text
    stamp = re.search(r"/static/app\.js\?v=([0-9a-f]+)", html).group(1)
    assert client.get(f"/static/app.js?v={stamp}").status_code == 200

    # a changed file is a changed stamp, which is a URL no cache has an answer for
    folder = tmp_path / "static"
    folder.mkdir()
    (folder / "app.js").write_text("export const x = 1;\n")
    monkeypatch.setattr(webapp.config, "STATIC_DIR", folder)
    first = webapp._asset_stamp()
    (folder / "app.js").write_text("export const x = 2;\n")
    assert webapp._asset_stamp() != first


def test_state_describes_this_installation(client):
    state = client.get("/api/state").json()
    assert state["model"]
    assert {root["key"] for root in state["roots"]} == {"outputs", "processes", "skills"}
    assert state["port"] == 8080
    assert "api_key_set" in state


def test_state_carries_the_reasoning_setting(client):
    reasoning = client.get("/api/state").json()["reasoning"]
    assert reasoning["options"][0] == "env"
    assert reasoning["chosen"] is False


def test_a_choice_in_the_interface_holds_until_it_is_given_back(client):
    picked = client.post("/api/reasoning", json={"choice": "medium"}).json()
    assert (picked["choice"], picked["chosen"], picked["thinking"]) == ("medium", True, True)
    assert client.get("/api/state").json()["reasoning"]["choice"] == "medium"
    # The model is built with the graph, so the cached one has to go.
    assert agent_runner._app is None

    back = client.post("/api/reasoning", json={"choice": "env"}).json()
    assert back["chosen"] is False
    assert back["choice"] == back["env_choice"]


def test_a_choice_the_interface_cannot_offer_is_refused(client):
    response = client.post("/api/reasoning", json={"choice": "high"})
    assert response.status_code == 400
    assert "reasoning choice" in response.json()["detail"]


# ---------------------------------------------------------------------------- #
# Files
# ---------------------------------------------------------------------------- #
def test_a_folder_lists_its_files(client):
    listing = client.get("/api/files", params={"root": "outputs", "path": "run-1"}).json()
    assert [f["name"] for f in listing["files"]] == ["brief.md"]


def test_a_file_can_be_read_edited_and_read_back(client, output_root):
    """The editor's round trip: fetch the source, post it back, see the change."""
    src = client.get("/api/files/source",
                     params={"root": "outputs", "path": "run-1/brief.md"}).json()
    assert src["text"] == (output_root / "run-1" / "brief.md").read_text()

    saved = client.post("/api/files/save", json={
        "root": "outputs", "path": "run-1/brief.md",
        "text": "# Rewritten from the browser\n", "modified": src["modified"]})
    assert saved.status_code == 200
    assert (output_root / "run-1" / "brief.md").read_text() == "# Rewritten from the browser\n"


def test_saving_over_a_file_that_moved_on_is_refused(client):
    stale = client.post("/api/files/save", json={
        "root": "outputs", "path": "run-1/brief.md", "text": "mine", "modified": 1.0})
    assert stale.status_code == 400
    assert "changed on disk" in stale.json()["error"]


def test_the_skills_root_refuses_a_save(client):
    response = client.post("/api/files/save", json={
        "root": "skills", "path": "protocol_design/SKILL.md", "text": "rewritten"})
    assert response.status_code == 400


def test_a_save_outside_the_roots_is_refused(client):
    response = client.post("/api/files/save", json={
        "root": "outputs", "path": "../../etc/passwd", "text": "x"})
    assert response.status_code == 400


def test_a_path_outside_the_roots_is_a_plain_refusal(client):
    response = client.get("/api/files", params={"root": "outputs", "path": "../../etc"})
    assert response.status_code == 400
    assert "must stay inside" in response.json()["error"]


def test_a_preview_comes_back_rendered(client):
    view = client.get("/api/files/preview",
                      params={"root": "outputs", "path": "run-1/brief.md"}).json()
    assert view["kind"] == "markdown"
    assert "<strong>800 rpm</strong>" in view["html"]


def test_a_file_can_be_downloaded(client):
    response = client.get("/api/files/raw",
                          params={"root": "outputs", "path": "run-1/brief.md", "download": 1})
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert response.text.startswith("# Wash plan")


def test_the_read_only_root_refuses_a_delete(client):
    response = client.request("DELETE", "/api/files",
                              params={"root": "skills", "path": "literature_search/SKILL.md"})
    assert response.status_code == 400
    assert "read-only" in response.json()["error"]


def test_a_file_can_be_uploaded_renamed_and_deleted(client, output_root):
    upload = client.post("/api/files/upload", data={"root": "outputs", "path": "run-1"},
                         files={"file": ("plate.png", b"not really a png", "image/png")})
    assert upload.status_code == 200
    assert (output_root / "run-1" / "plate.png").exists()

    renamed = client.post("/api/files/rename", json={"root": "outputs",
                                                     "path": "run-1/plate.png", "name": "p2.png"})
    assert renamed.json()["rel"] == "run-1/p2.png"

    deleted = client.request("DELETE", "/api/files",
                             params={"root": "outputs", "path": "run-1/p2.png"})
    assert deleted.json()["deleted"] == "run-1/p2.png"
    assert not (output_root / "run-1" / "p2.png").exists()


def test_the_validator_only_takes_a_process_file(client):
    response = client.post("/api/validate", json={"root": "outputs", "path": "run-1/brief.md"})
    assert response.status_code == 400
    assert ".py" in response.json()["detail"]


# ---------------------------------------------------------------------------- #
# Conversations
# ---------------------------------------------------------------------------- #
def test_a_new_conversation_is_only_an_id_until_it_is_used(client):
    created = client.post("/api/conversations", json={}).json()
    assert created["id"]
    listed = client.get("/api/conversations").json()
    assert created["id"] not in [c["id"] for c in listed["conversations"]]


def test_a_conversation_comes_back_as_events(client, monkeypatch):
    monkeypatch.setattr(websession, "history_events", lambda _id: [
        {"type": "user", "kind": "request", "text": "hello"},
    ])
    data = client.get("/api/conversations/run-1").json()
    assert data["state"] == "idle"
    assert data["events"][0]["text"] == "hello"
    assert data["scope"] == {"root": "outputs", "rel": "run-1"}


def test_an_empty_request_is_refused(client):
    response = client.post("/api/conversations/run-1/message", json={"text": "   "})
    assert response.status_code == 400


def test_a_second_run_is_refused_while_one_is_working(client, monkeypatch):
    held = websession.RUN_LOCK.acquire(blocking=False)
    assert held
    try:
        response = client.post("/api/conversations/run-1/message", json={"text": "go"})
        assert response.status_code == 409
        assert "working" in response.json()["detail"]
    finally:
        websession.RUN_LOCK.release()


def test_answering_a_question_nobody_asked_is_refused(client):
    response = client.post("/api/conversations/run-1/answer",
                           json={"gate_id": "x", "choice": "approve"})
    assert response.status_code == 409


def test_a_run_that_is_working_cannot_be_deleted(client, monkeypatch):
    monkeypatch.setattr(websession, "busy_with", lambda: "run-1")
    response = client.request("DELETE", "/api/conversations/run-1")
    assert response.status_code == 409


def test_the_event_stream_starts_with_a_snapshot(client, monkeypatch):
    monkeypatch.setattr(websession, "history_events", lambda _id: [])
    with client.stream("GET", "/api/conversations/run-1/stream") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        first = next(response.iter_lines())
        payload = json.loads(first.removeprefix("data: "))
    assert payload["type"] == "snapshot"
    assert payload["state"] == "idle"
