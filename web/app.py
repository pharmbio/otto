"""The HTTP surface: a JSON API, one event stream, and the page itself.

Every route is a thin shell over code the terminal app already uses
(``agent_runner``, ``approvals``, ``workspace``) or over this package's own
``session`` and ``files``. Nothing here decides anything about the agent; it
decides what a browser is allowed to ask for.

Shape of the API:

===========================================  ================================
``GET  /api/state``                          what this installation is
``POST /api/reasoning``                      how hard the model thinks
``GET  /api/conversations``                  the run list
``POST /api/conversations``                  a new run id
``GET  /api/conversations/{id}``             a run, as events
``PATCH|DELETE /api/conversations/{id}``     rename, delete
``POST /api/conversations/{id}/message``     start a turn
``POST /api/conversations/{id}/answer``      answer the open question
``POST /api/conversations/{id}/stop``        stop at the next step
``POST /api/conversations/{id}/worklog``     rebuild work_log.ipynb
``GET  /api/conversations/{id}/stream``      server-sent events
``GET  /api/files…``                         list, preview, raw, image
``POST /api/files/upload|rename``            write (writable roots only)
``DELETE /api/files``                        delete (writable roots only)
``POST /api/validate``                       run the three-layer validator
===========================================  ================================

The answers a page sends and the questions it answers are plain JSON; the only
long-lived connection is the event stream, which is one-way.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import agent_runner
from core.tools import workspace
from web import config, files, session

app = FastAPI(title="Otto", docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(files.FileAccessError)
async def _file_error(_request: Request, exc: files.FileAccessError) -> JSONResponse:
    return JSONResponse({"error": str(exc)}, status_code=400)


# ---------------------------------------------------------------------------- #
# This installation
# ---------------------------------------------------------------------------- #
@app.get("/api/state")
def state() -> dict[str, Any]:
    """What the GUI needs to describe itself: model, key, folders, platform."""
    from core.agents.agent_system import LAB_MODEL

    try:
        from core.platform.active import adapter

        platform = {"name": adapter.NAME, "address": getattr(adapter, "BASE_URL", "")}
    except Exception:
        platform = {"name": "not available", "address": ""}

    return {
        "model": LAB_MODEL,
        "api_key_set": bool(os.environ.get("OPENLLM_API_KEY")),
        "output_root": files.display_path(workspace.output_root()),
        "roots": files.tree_roots(),
        "platform": platform,
        "port": config.port(),
        "busy_with": session.busy_with(),
        "reasoning": agent_runner.reasoning_state(),
    }


class ReasoningChoice(BaseModel):
    choice: str


@app.post("/api/reasoning")
def reasoning(body: ReasoningChoice) -> dict[str, Any]:
    """Pick how hard the model thinks. It holds from the next turn, for everyone.

    One process, one model: this is not a per-conversation setting, and a turn
    already running keeps the model it started with. The choice outranks ``.env``
    until ``env`` is picked again or Otto restarts.
    """
    try:
        return agent_runner.set_reasoning(body.choice)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------------------- #
# Conversations
# ---------------------------------------------------------------------------- #
class NewConversation(BaseModel):
    title: Optional[str] = None


class Rename(BaseModel):
    title: str


class Message(BaseModel):
    text: str


class Answer(BaseModel):
    gate_id: str
    choice: str
    message: str = ""


@app.get("/api/conversations")
def conversations() -> dict[str, Any]:
    return {"conversations": agent_runner.list_conversations(), "busy_with": session.busy_with()}


@app.post("/api/conversations")
def create_conversation(body: NewConversation) -> dict[str, Any]:
    """Mint an id. Nothing is stored until the first message, as in the CLI."""
    conversation_id = agent_runner.new_conversation_id()
    if body.title:
        agent_runner.set_conversation_title(conversation_id, body.title)
    return {"id": conversation_id}


@app.get("/api/conversations/{conversation_id}")
def conversation(conversation_id: str) -> dict[str, Any]:
    known = {c["id"]: c for c in agent_runner.list_conversations()}
    meta = known.get(conversation_id, {"id": conversation_id, "title": None})
    return {
        **session.session_for(conversation_id).snapshot(),
        "title": meta.get("title"),
        "scope": session.output_scope_link(conversation_id),
        "busy_with": session.busy_with(),
    }


@app.patch("/api/conversations/{conversation_id}")
def rename_conversation(conversation_id: str, body: Rename) -> dict[str, Any]:
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="a title cannot be empty")
    agent_runner.set_conversation_title(conversation_id, title)
    return {"id": conversation_id, "title": title}


@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: str) -> dict[str, Any]:
    if session.busy_with() == conversation_id:
        raise HTTPException(status_code=409, detail="this run is working; stop it first")
    agent_runner.delete_conversation(conversation_id)
    session.forget(conversation_id)
    return {"deleted": conversation_id}


@app.post("/api/conversations/{conversation_id}/message")
def send_message(conversation_id: str, body: Message) -> dict[str, Any]:
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="an empty request has nothing to run")
    try:
        session.session_for(conversation_id).start(text)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"started": True}


@app.post("/api/conversations/{conversation_id}/answer")
def answer(conversation_id: str, body: Answer) -> dict[str, Any]:
    accepted = session.session_for(conversation_id).answer(
        body.gate_id, body.choice, body.message
    )
    if not accepted:
        raise HTTPException(status_code=409, detail="that question is no longer open")
    return {"answered": True}


@app.post("/api/conversations/{conversation_id}/stop")
def stop(conversation_id: str) -> dict[str, Any]:
    session.session_for(conversation_id).stop()
    return {"stopping": True}


@app.post("/api/conversations/{conversation_id}/worklog")
def worklog(conversation_id: str) -> dict[str, Any]:
    path = agent_runner.rebuild_work_log(conversation_id)
    if path is None:
        return {"rebuilt": False, "message": "No messages yet, so there is no work log."}
    return {
        "rebuilt": True,
        "path": files.display_path(path),
        "link": {"root": "outputs", "rel": f"{conversation_id}/work_log.ipynb"},
    }


@app.get("/api/conversations/{conversation_id}/stream")
def stream(conversation_id: str) -> StreamingResponse:
    """Server-sent events: a snapshot, then every event as it happens."""
    live = session.session_for(conversation_id)

    def payloads():
        for event in session.event_stream(live):
            yield f"data: {json.dumps(event, default=str)}\n\n"

    return StreamingResponse(
        payloads(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",   # no proxy buffering, if one is ever in front
        },
    )


# ---------------------------------------------------------------------------- #
# Files
# ---------------------------------------------------------------------------- #
@app.get("/api/files")
def list_files(root: str = Query("outputs"), path: str = Query("")) -> dict[str, Any]:
    return files.list_dir(root, path)


@app.get("/api/files/preview")
def preview_file(root: str = Query(...), path: str = Query(...)) -> dict[str, Any]:
    return files.preview(root, path)


@app.get("/api/files/raw")
def raw_file(
    root: str = Query(...), path: str = Query(...), download: int = Query(0)
) -> FileResponse:
    _, target = files.resolve(root, path)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="no such file")
    disposition = "attachment" if download else "inline"
    return FileResponse(
        target,
        filename=target.name,
        content_disposition_type=disposition,
    )


@app.get("/api/files/image")
def file_image(root: str = Query(...), path: str = Query(...)) -> Response:
    """A picture the browser can show — 16-bit TIFFs converted on the way out."""
    try:
        data, media_type = files.image_bytes(root, path)
    except files.FileAccessError:
        raise
    except Exception as exc:
        raise HTTPException(status_code=415, detail=f"cannot show this image: {exc}") from exc
    return Response(content=data, media_type=media_type,
                    headers={"Cache-Control": "no-cache"})


@app.post("/api/files/upload")
def upload(
    root: str = Form(...), path: str = Form(""), file: UploadFile = File(...)
) -> dict[str, Any]:
    return files.save_upload(root, path, file.filename or "upload", file.file.read())


class RenameFile(BaseModel):
    root: str
    path: str
    name: str


@app.post("/api/files/rename")
def rename_file(body: RenameFile) -> dict[str, Any]:
    return files.rename(body.root, body.path, body.name)


@app.get("/api/files/source")
def file_source(root: str = Query(...), path: str = Query(...)) -> dict[str, Any]:
    """The text of a file as it is on disk right now, for the editor."""
    return files.source(root, path)


class SaveFile(BaseModel):
    root: str
    path: str
    text: str
    #: the mtime the editor opened with; the save is refused if disk has moved on
    modified: Optional[float] = None


@app.post("/api/files/save")
def save_file(body: SaveFile) -> dict[str, Any]:
    return files.write_text(body.root, body.path, body.text, body.modified)


@app.delete("/api/files")
def delete_file(root: str = Query(...), path: str = Query(...)) -> dict[str, Any]:
    return files.delete(root, path)


@app.get("/api/files/count")
def count_files(root: str = Query(...), path: str = Query(...)) -> dict[str, Any]:
    return {"files": files.count_contents(root, path)}


# ---------------------------------------------------------------------------- #
# The validator, on demand
# ---------------------------------------------------------------------------- #
class Validate(BaseModel):
    root: str
    path: str


@app.post("/api/validate")
def validate(body: Validate) -> dict[str, Any]:
    """Run the three-layer validator on a process file.

    The same check the approval step runs, available before the agent asks for
    approval. It takes seconds (the scheduler's CP-Solver), which is why it is a
    button and not part of the preview.
    """
    from core.agents.human_approve import validation_summary

    _, target = files.resolve(body.root, body.path)
    if not target.is_file() or target.suffix != ".py":
        raise HTTPException(status_code=400, detail="the validator takes a .py process file")
    summary = validation_summary(str(target))
    return {"path": files.display_path(target), "checks": session.check_lines(summary),
            "summary": summary}


# ---------------------------------------------------------------------------- #
# The page
# ---------------------------------------------------------------------------- #
#: The page's own files: everything that must move from one version to the
#: next together. Pictures are not here — a stale favicon is an old icon, not
#: a broken page.
_VERSIONED = (".js", ".css")


def _asset_stamp() -> str:
    """One short hash over every file the page loads.

    The stamp changes when any of them changes, and goes on all their URLs at
    once, so a browser can never pair a cached file with a fresh one. Computed
    per page load rather than at import, because the lab updates this GUI with
    ``git pull`` beside a running server, and the files are a few tens of kB.
    """
    digest = hashlib.sha256()
    for path in sorted(config.STATIC_DIR.glob("*")):
        if path.is_file() and path.suffix in _VERSIONED:
            digest.update(path.name.encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def _stamped(html: str, stamp: str) -> str:
    """``index.html`` with the stamp on every file it pulls in.

    ``src``/``href`` is only half of it: ``app.js`` imports its siblings by
    relative path, and those specifiers are written in the file, where no
    header can reach them. An import map rewrites them for the loader, so the
    whole module graph comes from one version or none of it does.
    """
    names = sorted(
        path.name for path in config.STATIC_DIR.glob("*")
        if path.is_file() and path.suffix in _VERSIONED
    )
    for name in names:
        html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={stamp}"')
    imports = {f"/static/{name}": f"/static/{name}?v={stamp}"
               for name in names if name.endswith(".js")}
    # An import map must come before the first module is loaded, and the page
    # loads exactly one: the entry script at the end of the body.
    script = '<script type="importmap">%s</script>\n' % json.dumps(
        {"imports": imports}, separators=(",", ":")
    )
    return html.replace('<script type="module"', script + '<script type="module"', 1)


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    """The page, naming one coherent set of files.

    ``no-cache`` on the page itself is what makes the stamp work: the browser
    asks about this document every time, so it always learns the version it
    should be loading, and a reload is enough to leave a half-updated page
    behind (a cached ``api.js`` with no ``setReasoning`` beside an ``app.js``
    that calls it was exactly that, and it made the thinking selector in the
    header snap back without saying why).
    """
    html = (config.STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(
        _stamped(html, _asset_stamp()),
        headers={"Cache-Control": "no-cache"},
    )


class _Revalidated(StaticFiles):
    """Static files the browser always asks about before reusing.

    Starlette sends an ETag and a Last-Modified but no ``Cache-Control``, and
    with no ``Cache-Control`` a browser may apply *heuristic* freshness: it is
    allowed to serve a file from cache for a while without asking us at all.
    The page is a set of ES modules that import each other, so a stale one
    beside a fresh one is not an old page but a broken one — a cached
    ``api.js`` from before a pull has no ``setReasoning`` while the new
    ``app.js`` already calls it, and the status bar throws.

    ``no-cache`` does not mean "do not store": the file stays in the cache and
    the ETag still answers 304, so nothing is downloaded twice unless it
    actually changed. It only removes the guessing, which is what a GUI
    updated by ``git pull`` on a lab machine needs.

    It is not enough on its own, which is what ``_asset_stamp`` is for: a file
    already in the cache from before this header shipped is still reused on
    the browser's own guess, and nothing we send later is consulted. The
    stamped URL is a different URL, so there is nothing to reuse.
    """

    def file_response(self, *args: object, **kwargs: object) -> Response:
        response = super().file_response(*args, **kwargs)  # type: ignore[arg-type]
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


app.mount("/static", _Revalidated(directory=str(config.STATIC_DIR)), name="static")
