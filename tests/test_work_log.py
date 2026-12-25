"""The work-log notebook: contents, determinism, reading it back (proposal §2.3–2.6).

``small_history`` is a conversation of the two-agent system (its agent names, its
markers and platform prefixes), which the log must still render; ``lab_history``
is one of the lab agent, with tagged messages.
"""

from __future__ import annotations

import json
import re

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from core.agents.message_kinds import (
    ANSWER,
    NUDGE,
    REVISION,
    tagged,
)
from core.agents.message_kinds import (
    LEGACY_DEVICE_REPLY_PREFIX as LAB_PLATFORM_PREFIX,
)
from core.agents.message_kinds import (
    LEGACY_RUN_FINISHED_PREFIX as RUN_FINISHED_PREFIX,
)
from core.agents.platform_event import PlatformEvent, to_message
from core.prompts.prompts import DONE_HANDOFF, HUMAN_HANDOFF, NUDGE_TEXT
from core.tools import work_log
from core.tools.read_file import read_file
from core.tools.work_log import (
    OUTPUT_CAP,
    build_cells,
    build_notebook,
    dumps,
    find_cells,
    render_notebook,
    write_work_log,
)
from tests.conftest import call, load_conversation

R, P = "research_agent", "protocol_agent"
LAB = "lab_agent"
PROTOCOL_HANDOFF = "HANDOFF: protocol_agent"  # a marker of the two-agent system


def meta(cell):
    return cell["metadata"].get("cagent", {})


def source(cell):
    return "".join(cell["source"])


def check_nbformat_v4(notebook):
    """The parts of the nbformat v4 schema the work log uses."""
    assert notebook["nbformat"] == 4 and notebook["nbformat_minor"] == 4
    assert isinstance(notebook["metadata"], dict)
    for cell in notebook["cells"]:
        assert cell["cell_type"] in ("markdown", "code")
        assert isinstance(cell["metadata"], dict)
        assert all(isinstance(line, str) for line in cell["source"])
        if cell["cell_type"] == "code":
            assert cell["execution_count"] is None
            for output in cell["outputs"]:
                assert output["output_type"] == "stream"
                assert output["name"] in ("stdout", "stderr")
                assert all(isinstance(line, str) for line in output["text"])
        else:
            assert "outputs" not in cell


def small_history():
    return [
        HumanMessage("optimise the wash"),
        AIMessage(content="I'll read the skill.", name=R, tool_calls=[
            call("read_file", "r1", file_path="skills/x/SKILL.md"),
            call("read_file", "r2", file_path="big.md", offset=2000),
        ]),
        ToolMessage(content="...", tool_call_id="r1", name="read_file"),
        ToolMessage(content="...", tool_call_id="r2", name="read_file"),
        AIMessage(content="", name=R, tool_calls=[
            call("python_executor", "r3", code="x = 1\nprint(x)"),
        ]),
        ToolMessage(content="1", tool_call_id="r3", name="python_executor"),
        AIMessage(content="", name=R, tool_calls=[
            call("python_executor", "r4", code="1/0"),
        ]),
        ToolMessage(content='{"ok": false, "error_type": "InterpreterError", "error": "ZeroDivision"}',
                    tool_call_id="r4", name="python_executor"),
        AIMessage(content="", name=R, tool_calls=[
            call("python_executor", "r5", code="import os"),
        ]),
        ToolMessage(content="⛔ The user declined to run `python_executor`.",
                    tool_call_id="r5", name="python_executor"),
        AIMessage(content=f"Request ...\n{PROTOCOL_HANDOFF}", name=R),
        AIMessage(content="", name=P, tool_calls=[call("python_executor", "p1", code="'x' * 3")]),
        ToolMessage(content="y" * (OUTPUT_CAP + 50), tool_call_id="p1", name="python_executor"),
        AIMessage(content="Done.", name=P),
        HumanMessage(f"{RUN_FINISHED_PREFIX}\nresults.csv"),
        AIMessage(content="Analysis done.", name=R),
        HumanMessage(f"{LAB_PLATFORM_PREFIX}\nerror"),
        AIMessage(content="Fixed.", name=P),
    ]


# ---------------------------------------------------------------------------- #
# Cells
# ---------------------------------------------------------------------------- #
def test_cells_follow_the_mapping_table():
    cells = build_cells(small_history())
    by_id = {meta(c).get("tool_call_id"): c for c in cells if meta(c).get("tool_call_id")}

    assert source(by_id["r1"]) == "📄 read `skills/x/SKILL.md`"
    assert source(by_id["r2"]) == "📄 read `big.md` from line 2000"

    ok = by_id["r3"]
    assert ok["cell_type"] == "code" and source(ok) == "x = 1\nprint(x)"
    assert ok["outputs"][0]["name"] == "stdout" and "".join(ok["outputs"][0]["text"]) == "1"

    failed = by_id["r4"]
    assert failed["outputs"][0]["name"] == "stderr" and meta(failed)["failed"] is True

    declined = by_id["r5"]
    assert declined["cell_type"] == "markdown" and meta(declined)["kind"] == "declined"
    assert source(declined).startswith("⛔ declined by user: `python_executor`")

    capped = "".join(by_id["p1"]["outputs"][0]["text"])
    assert capped.startswith("y" * OUTPUT_CAP) and "[truncated:" in capped

    narration = next(c for c in cells if meta(c).get("kind") == "narration")
    assert source(narration) == "I'll read the skill."


def test_headings_say_only_what_code_can_see():
    headings = [source(c) for c in build_cells(small_history()) if meta(c).get("kind") == "heading"]
    assert headings == [
        "## R1 · #1 · research_agent · started by: human",
        "## R1 · #2 · protocol_agent · started by: message from research_agent",
        "## R2 · #3 · research_agent · started by: lab platform (finished)",
        "## R2 · #4 · protocol_agent · started by: lab platform (error)",
    ]


def test_finals_and_human_messages_are_in_the_log():
    cells = build_cells(small_history())
    finals = [source(c) for c in cells if meta(c).get("kind") == "final"]
    assert finals[0] == f"**research_agent → protocol_agent**\n\nRequest ...\n{PROTOCOL_HANDOFF}"
    assert finals[1] == "**protocol_agent → (no exit line)**\n\nDone."
    assert [meta(c)["kind"] for c in cells if meta(c).get("kind") in ("human", "platform")] == [
        "human", "platform", "platform",
    ]


def lab_history():
    return [
        HumanMessage("optimise the wash"),
        AIMessage(content="", name=LAB, tool_calls=[call("python_executor", "c1", code="plan()")]),
        ToolMessage(content="ok", tool_call_id="c1", name="python_executor"),
        AIMessage(content=f"Which volume?\n{HUMAN_HANDOFF}", name=LAB),
        tagged("100 µL", ANSWER),
        AIMessage(content="I will write the file.", name=LAB),
        tagged(NUDGE_TEXT, NUDGE),
        AIMessage(content=f"Built.\n{DONE_HANDOFF}", name=LAB),
        tagged("use 200 µL", REVISION),
        AIMessage(content=f"Revised.\n{DONE_HANDOFF}", name=LAB),
        to_message(PlatformEvent(status="error", device_response="Err=28")),
        AIMessage(content=f"Fixed.\n{DONE_HANDOFF}", name=LAB),
        to_message(PlatformEvent(status="finished", results="/data/run1")),
        AIMessage(content=f"Report.\n{DONE_HANDOFF}", name=LAB),
    ]


def test_lab_agent_log_labels_message_kinds_and_counts_rounds_on_finished():
    cells = build_cells(lab_history())
    headings = [source(c) for c in cells if meta(c).get("kind") == "heading"]
    assert headings == [
        "## R1 · #1 · lab_agent · started by: human",
        "## R1 · #2 · lab_agent · started by: human (answer)",
        "## R1 · #3 · lab_agent · started by: reminder",
        "## R1 · #4 · lab_agent · started by: human (revision)",
        "## R1 · #5 · lab_agent · started by: lab platform (error)",
        "## R2 · #6 · lab_agent · started by: lab platform (finished)",
    ]
    finals = [source(c).split("\n")[0] for c in cells if meta(c).get("kind") == "final"]
    assert finals == ["**lab_agent → human (question)**", "**lab_agent → (no exit line)**"] + [
        "**lab_agent → human (done)**"] * 4
    assert [meta(c)["kind"] for c in cells if meta(c).get("kind") in ("human", "nudge", "platform")] == [
        "human", "human", "nudge", "human", "platform", "platform"]
    platform = [source(c).split("\n")[0] for c in cells if meta(c).get("kind") == "platform"]
    assert platform == ["**lab platform · error**", "**lab platform · finished**"]


def test_typed_platform_header_does_not_count_a_round():
    cells = build_cells([HumanMessage("[Lab platform]\nstatus: finished"),
                         AIMessage(content="ok", name=LAB)])
    assert [meta(c)["kind"] for c in cells][0] == "human"
    assert all(meta(c)["round"] == 1 for c in cells)


def test_missing_result_is_marked():
    messages = [HumanMessage("go"),
                AIMessage(content="", name=R, tool_calls=[call("python_executor", "c", code="x")])]
    cell = build_cells(messages)[-1]
    assert meta(cell)["failed"] is True
    assert "".join(cell["outputs"][0]["text"]) == "[no result recorded]"


def test_code_with_backticks_is_fenced_safely_when_declined():
    messages = [
        AIMessage(content="", name=R, tool_calls=[call("python_executor", "c", code="s = '```'")]),
        ToolMessage(content="⛔ declined", tool_call_id="c"),
    ]
    text = source(build_cells(messages)[-1])
    assert "````python\ns = '```'\n````" in text


# ---------------------------------------------------------------------------- #
# The stored conversations
# ---------------------------------------------------------------------------- #
def test_every_tool_call_appears_exactly_once(conversation):
    conversation_id, messages = conversation
    notebook = build_notebook(messages, conversation_id)
    check_nbformat_v4(notebook)
    logged = [meta(c)["tool_call_id"] for c in notebook["cells"] if meta(c).get("tool_call_id")]
    expected = [c["id"] for m in messages if isinstance(m, AIMessage) for c in m.tool_calls]
    assert logged == expected


def test_python_cells_carry_the_exact_code_and_result(conversation):
    _, messages = conversation
    results = {m.tool_call_id: m for m in messages if isinstance(m, ToolMessage)}
    cells = {meta(c).get("tool_call_id"): c for c in build_cells(messages)}
    for m in messages:
        for c in getattr(m, "tool_calls", None) or []:
            if c["name"] != "python_executor":
                continue
            cell = cells[c["id"]]
            assert source(cell) == c["args"]["code"]
            output = "".join(cell["outputs"][0]["text"])
            assert output.startswith(results[c["id"]].content[:OUTPUT_CAP])


def test_rebuild_is_byte_identical(conversation, tmp_path):
    conversation_id, messages = conversation
    a = write_work_log(messages, path=tmp_path / "a.ipynb", conversation_id=conversation_id)
    b = write_work_log(list(messages), path=tmp_path / "b.ipynb", conversation_id=conversation_id)
    assert a.read_bytes() == b.read_bytes()
    assert dumps(build_notebook(messages, conversation_id)) == a.read_text(encoding="utf-8")


def test_rewrite_with_the_same_messages_leaves_the_file_alone(tmp_path):
    conversation_id, messages = load_conversation("research_only_7")
    path = write_work_log(messages, path=tmp_path / "w.ipynb", conversation_id=conversation_id)
    before = path.stat().st_mtime_ns
    write_work_log(messages, path=path, conversation_id=conversation_id)
    assert path.stat().st_mtime_ns == before
    assert not list(tmp_path.glob(".work_log.*"))  # no temp files left behind


def test_failed_run_in_a_stored_conversation_is_marked():
    _, messages = load_conversation("full_loop_73")
    failed = [c for c in build_cells(messages) if meta(c).get("failed")]
    assert failed and all(c["outputs"][0]["name"] == "stderr" for c in failed)


def test_nbformat_validation_if_available(tmp_path):
    nbformat = pytest.importorskip("nbformat")
    conversation_id, messages = load_conversation("full_loop_73")
    path = write_work_log(messages, path=tmp_path / "w.ipynb", conversation_id=conversation_id)
    nbformat.validate(nbformat.read(str(path), as_version=4))


def test_default_location_is_the_conversation_scope(output_root):
    path = write_work_log(small_history())
    assert path == output_root / "test-conv" / "work_log.ipynb"
    assert "workspace.set_conversation('test-conv')" in path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------- #
# Reading it back
# ---------------------------------------------------------------------------- #
def test_render_is_percent_format():
    text = render_notebook(build_notebook(small_history(), "c1"))
    assert "# %% [markdown] cell 0" in text
    assert re.search(r"^# %% cell \d+ · research_agent · r3 · R1\nx = 1\nprint\(x\)\n# ---- output\n# 1$",
                     text, re.MULTILINE)
    assert "# ---- error" in text
    assert '"cell_type"' not in text  # no JSON


def test_read_file_renders_notebooks_and_pages(output_root):
    path = write_work_log(small_history())
    out = read_file.invoke({"file_path": str(path)})
    assert out.startswith("[notebook shown as text")
    assert "# %% cell" in out and '"cell_type"' not in out
    # relative name resolves in the conversation's output folder
    assert "# %% cell" in read_file.invoke({"file_path": "work_log.ipynb"})
    paged = read_file.invoke({"file_path": str(path), "offset": 5})
    assert paged.splitlines()[0].startswith("[notebook shown as text")
    assert paged.count("\n") < out.count("\n")


def test_read_file_falls_back_to_raw_text_for_a_broken_notebook(tmp_path):
    broken = tmp_path / "broken.ipynb"
    broken.write_text("{not json", encoding="utf-8")
    assert read_file.invoke({"file_path": str(broken)}) == "{not json"


def test_find_cells_filters(output_root):
    write_work_log(small_history())
    hit = find_cells(contains="PRINT(X)")
    assert hit.startswith("1 matching cells") and "x = 1" in hit
    assert "No matching cells." == find_cells(contains="print(x)", agent=P)
    assert find_cells(kind="final", agent=P).startswith("2 matching cells")
    assert find_cells(regex=r"x\s*=\s*1", round=1).startswith("1 matching")
    assert find_cells(round=2, kind="final").startswith("2 matching")
    limited = find_cells(kind="heading", limit=1)
    assert limited.startswith("4 matching cells, showing the last 1") and "#4" in limited


def test_find_cells_caps_each_cell(output_root):
    write_work_log(small_history())
    hit = find_cells(contains="yyyy")
    assert len(hit) < work_log.FIND_CELL_CAP + 500 and "[cell truncated;" in hit


def test_find_cells_without_a_log(output_root):
    assert find_cells(contains="x").startswith("No work log at")


def test_find_cells_works_inside_the_sandbox(output_root):
    from core.tools.python_executor import python_executor

    write_work_log(small_history())
    code = ("from core.tools.work_log import find_cells\n"
            "print(find_cells(contains='print(x)'))")
    out = python_executor.invoke({"code": code})
    assert "1 matching cells" in str(out) and "x = 1" in str(out)


def test_rebuild_from_the_database(output_root, monkeypatch):
    from app import agent_runner

    conversation_id, messages = load_conversation("device_reply_36")
    monkeypatch.setattr(agent_runner, "get_history", lambda cid: messages if cid == conversation_id else [])
    path = agent_runner.rebuild_work_log(conversation_id)
    assert path == output_root / conversation_id / "work_log.ipynb"
    assert json.loads(path.read_text(encoding="utf-8"))["cells"]
    assert agent_runner.rebuild_work_log("unknown") is None
