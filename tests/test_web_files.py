"""The file manager's boundary and its previews.

The GUI hands a browser a path and a root key; everything the browser may ever
see has to come from inside one of ``config.roots()``. These tests pin that
boundary, the read-only root, and one preview per file type the system actually
produces.
"""

from __future__ import annotations

import json

import pytest

from web import config, files


@pytest.fixture
def outputs(output_root):
    """``output_root`` (conftest) seen through the file manager's roots."""
    root = output_root / "run-1"
    root.mkdir(parents=True)
    return root


# ---------------------------------------------------------------------------- #
# The boundary
# ---------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "path", ["../secrets", "../../etc/passwd", "/etc/passwd", "a/../../.."],
)
def test_paths_outside_a_root_are_refused(outputs, path):
    with pytest.raises(files.FileAccessError):
        files.resolve("outputs", path)


def test_a_tilde_is_a_folder_name_not_the_home_directory(outputs):
    """``~`` is never expanded, so it addresses a folder inside the root."""
    _, target = files.resolve("outputs", "~/.ssh/id_rsa")
    assert target.is_relative_to(config.root_for("outputs").path.resolve())


def test_unknown_root_is_refused(outputs):
    with pytest.raises(files.FileAccessError):
        files.resolve("anything", "")


def test_a_symlink_pointing_out_is_refused(outputs, tmp_path):
    secret = tmp_path / "outside.txt"
    secret.write_text("not for the browser")
    (outputs / "link.txt").symlink_to(secret)
    with pytest.raises(files.FileAccessError):
        files.preview("outputs", "run-1/link.txt")


def test_the_skills_root_is_read_only():
    root = config.root_for("skills")
    assert root is not None and not root.writable
    for call in (
        lambda: files.delete("skills", "literature_search/SKILL.md"),
        lambda: files.rename("skills", "literature_search/SKILL.md", "x.md"),
        lambda: files.save_upload("skills", "", "x.md", b"x"),
    ):
        with pytest.raises(files.FileAccessError):
            call()


def test_a_root_itself_cannot_be_deleted(outputs):
    with pytest.raises(files.FileAccessError):
        files.delete("outputs", "")


# ---------------------------------------------------------------------------- #
# Listing
# ---------------------------------------------------------------------------- #
def test_listing_hides_dotfiles_and_caches_and_sorts_folders_first(outputs):
    (outputs / "b.md").write_text("# b")
    (outputs / ".DS_Store").write_text("junk")
    (outputs / "__pycache__").mkdir()
    (outputs / "figures").mkdir()

    listing = files.list_dir("outputs", "run-1")
    assert [d["name"] for d in listing["dirs"]] == ["figures"]
    assert [f["name"] for f in listing["files"]] == ["b.md"]
    assert listing["breadcrumbs"][0]["rel"] == ""
    assert listing["writable"] is True


def test_badges_name_the_type(outputs):
    (outputs / "p.prog").write_text("wait 1")
    (outputs / "n.ipynb").write_text("{}")
    entries = {f["name"]: f["badge"] for f in files.list_dir("outputs", "run-1")["files"]}
    assert entries == {"p.prog": "PROG", "n.ipynb": "NB"}


# ---------------------------------------------------------------------------- #
# Previews
# ---------------------------------------------------------------------------- #
def test_markdown_preview_renders_and_keeps_the_source(outputs):
    (outputs / "brief.md").write_text("# Plan\n\nWash at **800 rpm**.\n")
    view = files.preview("outputs", "run-1/brief.md")
    assert view["kind"] == "markdown"
    assert "<h1>Plan</h1>" in view["html"]
    assert "**800 rpm**" in view["source"]


def test_markdown_never_lets_model_written_html_through(outputs):
    (outputs / "x.md").write_text("<script>alert(1)</script>\n")
    view = files.preview("outputs", "run-1/x.md")
    assert "<script>" not in view["html"]
    assert "&lt;script&gt;" in view["html"]


def test_a_program_preview_carries_the_linter_verdict(outputs):
    (outputs / "w.prog").write_text(
        "# washer-run: n_washes=1 coverage_checks=\n"
        "setsuctionrotor\nsuctionpumpon\nrackhome\nrackwaitready\ndoorclose\n"
        "rotormoveendless 800 400 400 600 1\nwait 8000\nstopcentrifugation\n"
    )
    view = files.preview("outputs", "run-1/w.prog")
    assert view["kind"] == "code"
    assert view["lint"]["status"] in ("PASS", "PROVISIONAL", "FAIL")
    assert 'class="k"' in view["html"]          # commands are highlighted
    assert 'class="cp"' in view["html"]         # ...and the washer-run header apart


def test_table_preview_counts_every_row_but_sends_a_window(outputs):
    rows = "\n".join(f"{i},{i * 2}" for i in range(files.render.CSV_ROW_LIMIT + 20))
    (outputs / "d.csv").write_text(f"a,b\n{rows}\n")
    view = files.preview("outputs", "run-1/d.csv")
    assert view["kind"] == "table"
    assert view["table"]["header"] == ["a", "b"]
    assert view["table"]["total_rows"] == files.render.CSV_ROW_LIMIT + 20
    assert len(view["table"]["rows"]) == files.render.CSV_ROW_LIMIT
    assert view["table"]["truncated"] is True


def test_notebook_preview_is_cells(outputs):
    notebook = {
        "cells": [
            {"cell_type": "markdown", "source": "## Step 1"},
            {"cell_type": "code", "source": "print(1)",
             "outputs": [{"output_type": "stream", "text": "1\n"}]},
        ],
        "metadata": {}, "nbformat": 4, "nbformat_minor": 5,
    }
    (outputs / "work_log.ipynb").write_text(json.dumps(notebook))
    view = files.preview("outputs", "run-1/work_log.ipynb")
    assert view["kind"] == "notebook"
    assert [cell["type"] for cell in view["cells"]] == ["markdown", "code"]
    assert "<h2>Step 1</h2>" in view["cells"][0]["html"]
    assert view["cells"][1]["output"] == "1"


def test_jsonl_preview_is_one_record_per_entry(outputs):
    (outputs / "washer_submissions.jsonl").write_text(
        '{"submission_id": "a", "state": "in_flight"}\n'
        '{"submission_id": "a", "state": "accepted"}\n'
    )
    view = files.preview("outputs", "run-1/washer_submissions.jsonl")
    assert view["kind"] == "records"
    assert len(view["records"]) == 2
    assert '"state": "accepted"' in view["records"][1]


def test_an_unsupported_type_says_so_instead_of_showing_nothing(outputs):
    (outputs / "scan.dat").write_bytes(b"\x00\x01\x02binary")
    view = files.preview("outputs", "run-1/scan.dat")
    assert view["kind"] == "unsupported"
    assert ".dat" in view["message"]
    assert "Download" in view["message"] or "download" in view["message"]


def test_a_long_text_file_is_cut_and_says_it_was(outputs, monkeypatch):
    monkeypatch.setattr(files, "TEXT_LIMIT", 200)
    (outputs / "big.txt").write_text("x" * 5000)
    view = files.preview("outputs", "run-1/big.txt")
    assert view["truncated"] is True


def test_image_previews_name_the_conversion(outputs):
    (outputs / "plate.tif").write_bytes(b"II*\x00fake")
    (outputs / "plot.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    assert files.preview("outputs", "run-1/plate.tif")["converted"] is True
    assert files.preview("outputs", "run-1/plot.png")["converted"] is False


# ---------------------------------------------------------------------------- #
# Writing
# ---------------------------------------------------------------------------- #
def test_upload_keeps_what_is_already_there(outputs):
    first = files.save_upload("outputs", "run-1", "plate.png", b"one")
    second = files.save_upload("outputs", "run-1", "plate.png", b"two")
    assert first["name"] == "plate.png"
    assert second["name"] == "plate-2.png"
    assert (outputs / "plate.png").read_bytes() == b"one"


def test_upload_creates_a_run_folder_that_has_no_files_yet(output_root):
    files.save_upload("outputs", "fresh-run", "image.png", b"x")
    assert (output_root / "fresh-run" / "image.png").exists()


@pytest.mark.parametrize(
    "name, stored", [("../escape.md", "escape.md"), ("a/b.md", "b.md"), ("", "upload")],
)
def test_an_uploaded_name_that_is_a_path_lands_as_a_plain_name(outputs, name, stored):
    """A browser sends the name; only the last part of it is ever used."""
    entry = files.save_upload("outputs", "run-1", name, b"x")
    assert entry["name"] == stored
    assert (outputs / stored).exists()


@pytest.mark.parametrize("name", [".", "..", ".hidden"])
def test_upload_refuses_a_name_that_is_not_a_file_name(outputs, name):
    with pytest.raises(files.FileAccessError):
        files.save_upload("outputs", "run-1", name, b"x")


def test_rename_stays_in_the_folder(outputs):
    (outputs / "a.md").write_text("a")
    with pytest.raises(files.FileAccessError):
        files.rename("outputs", "run-1/a.md", "../a.md")
    result = files.rename("outputs", "run-1/a.md", "b.md")
    assert result["rel"] == "run-1/b.md"
    assert (outputs / "b.md").exists()


def test_delete_removes_a_folder_and_counts_it_first(outputs):
    (outputs / "figures").mkdir()
    (outputs / "figures" / "one.png").write_bytes(b"x")
    (outputs / "figures" / "two.png").write_bytes(b"x")
    assert files.count_contents("outputs", "run-1/figures") == 2
    files.delete("outputs", "run-1/figures")
    assert not (outputs / "figures").exists()


# ---------------------------------------------------------------------------- #
# Editing a file in place
# ---------------------------------------------------------------------------- #
def test_editing_writes_the_text_back(outputs):
    target = outputs / "process.py"
    target.write_text("old\n")
    files.write_text("outputs", "run-1/process.py", "new\nlines\n")
    assert target.read_text() == "new\nlines\n"


def test_a_textarea_crlf_is_stored_as_lf(outputs):
    """The validator and the orchestrator read these files; they want LF."""
    target = outputs / "process.py"
    target.write_text("x\n")
    files.write_text("outputs", "run-1/process.py", "a\r\nb\rc\n")
    assert target.read_bytes() == b"a\nb\nc\n"


def test_the_read_only_root_refuses_an_edit():
    with pytest.raises(files.FileAccessError):
        files.write_text("skills", "protocol_design/SKILL.md", "rewritten")


@pytest.mark.parametrize("path", ["../escape.py", "/etc/passwd", "a/../../../x"])
def test_editing_cannot_climb_out_of_a_root(outputs, path):
    with pytest.raises(files.FileAccessError):
        files.write_text("outputs", path, "anything")


def test_editing_refuses_a_file_that_is_not_there(outputs):
    """An edit changes a file; it is not a way to create one by mistyping."""
    with pytest.raises(files.FileAccessError):
        files.write_text("outputs", "run-1/never-written.py", "text")


def test_editing_refuses_a_folder(outputs):
    (outputs / "processes").mkdir()
    with pytest.raises(files.FileAccessError):
        files.write_text("outputs", "run-1/processes", "text")


def test_editing_refuses_a_binary_file(outputs):
    target = outputs / "plate.png"
    target.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    with pytest.raises(files.FileAccessError):
        files.write_text("outputs", "run-1/plate.png", "not a picture")
    assert target.read_bytes().startswith(b"\x89PNG")


def test_a_file_changed_underneath_is_not_overwritten(outputs):
    """The agent writes into these folders while someone has one open."""
    target = outputs / "process.py"
    target.write_text("what the editor opened\n")
    opened_at = files.source("outputs", "run-1/process.py")["modified"]

    import os
    target.write_text("what the agent wrote\n")
    os.utime(target, (opened_at + 5, opened_at + 5))

    with pytest.raises(files.FileAccessError, match="changed on disk"):
        files.write_text("outputs", "run-1/process.py", "the edit", opened_at)
    assert target.read_text() == "what the agent wrote\n"


def test_an_unchanged_file_saves_against_its_own_mtime(outputs):
    target = outputs / "process.py"
    target.write_text("first\n")
    opened_at = files.source("outputs", "run-1/process.py")["modified"]
    files.write_text("outputs", "run-1/process.py", "second\n", opened_at)
    assert target.read_text() == "second\n"


def test_a_file_too_big_to_have_been_read_whole_is_not_saved_over(outputs, monkeypatch):
    """The editor only ever held the first TEXT_LIMIT bytes of it."""
    monkeypatch.setattr(files, "TEXT_LIMIT", 10)
    target = outputs / "long.csv"
    target.write_text("a" * 50)
    with pytest.raises(files.FileAccessError, match="too big"):
        files.write_text("outputs", "run-1/long.csv", "short")
    assert len(target.read_text()) == 50


def test_source_gives_the_text_and_refuses_binary(outputs):
    (outputs / "brief.md").write_text("# Title\n")
    assert files.source("outputs", "run-1/brief.md")["text"] == "# Title\n"
    (outputs / "plate.png").write_bytes(b"\x00\x01\x02")
    with pytest.raises(files.FileAccessError):
        files.source("outputs", "run-1/plate.png")


def test_a_failed_write_leaves_no_rubbish_behind(outputs, monkeypatch):
    """The temp file goes in the same folder, so it must not survive a failure."""
    target = outputs / "process.py"
    target.write_text("original\n")

    def explode(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(files.os, "replace", explode)
    with pytest.raises(OSError):
        files.write_text("outputs", "run-1/process.py", "new text")
    assert target.read_text() == "original\n"
    assert [p.name for p in outputs.iterdir()] == ["process.py"]
