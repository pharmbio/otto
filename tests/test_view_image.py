"""view_image: the tool, the picture attachment, and the agent end to end (offline)."""

from __future__ import annotations

import numpy as np
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from PIL import Image

from core.agents.lab_agent import build_lab_agent
from core.tools.view_image import MARKER_RE, attach_view_images, view_image
from tests.conftest import ScriptedChatModel, call


def make_png(path, size=(300, 200)):
    rng = np.random.default_rng(0)
    Image.fromarray((rng.random((size[1], size[0], 3)) * 255).astype("uint8")).save(path)
    return str(path)


def image_blocks(message):
    return [b for b in message.content if isinstance(b, dict) and b["type"] == "image_url"]


def test_tool_writes_a_jpeg_and_returns_the_marker(output_root, tmp_path):
    png = make_png(tmp_path / "a.png")
    text = view_image.invoke({"file_path": png, "max_side": 128})
    marker = MARKER_RE.search(text)
    assert marker and "300x200" in text and "128x85" in text
    assert (output_root / "test-conv" / "views").is_dir()
    with Image.open(marker.group("path")) as shown:
        assert max(shown.size) == 128


def test_tool_crop_channel_and_errors(output_root, tmp_path):
    png = make_png(tmp_path / "a.png")
    assert "region [10, 20, 110, 120]" in view_image.invoke({"file_path": png, "crop": [10, 20, 110, 120]})
    assert not view_image.invoke({"file_path": png, "channel": 1}).startswith("Error")
    assert view_image.invoke({"file_path": png, "channel": 5}).startswith("Error: channel 5")
    assert view_image.invoke({"file_path": png, "crop": [1, 2, 3]}).startswith("Error: crop")
    assert view_image.invoke({"file_path": png, "crop": [400, 400, 500, 500]}).startswith("Error: crop is empty")
    assert view_image.invoke({"file_path": str(tmp_path / "no.png")}).startswith("Error: no such file")
    (tmp_path / "bad.png").write_text("not an image")
    assert view_image.invoke({"file_path": str(tmp_path / "bad.png")}).startswith("Error: could not show")


def test_tool_handles_16_bit_multichannel_tiff(output_root, tmp_path):
    import tifffile

    path = tmp_path / "c.tif"
    tifffile.imwrite(path, (np.random.default_rng(1).random((3, 60, 80)) * 4000).astype("uint16"))
    text = view_image.invoke({"file_path": str(path)})
    assert "80x60" in text and "stretched" in text and MARKER_RE.search(text)


def test_same_request_same_file(output_root, tmp_path):
    png = make_png(tmp_path / "a.png")
    assert view_image.invoke({"file_path": png}) == view_image.invoke({"file_path": png})


def test_pictures_go_after_the_whole_run_of_tool_results(output_root, tmp_path):
    shown = view_image.invoke({"file_path": make_png(tmp_path / "a.png")})
    messages = [
        HumanMessage(content="look"),
        AIMessage(content="", tool_calls=[call("view_image", "a", file_path="x"),
                                          call("read_file", "b", file_path="y")]),
        ToolMessage(content=shown, tool_call_id="a", name="view_image"),
        ToolMessage(content="text", tool_call_id="b", name="read_file"),
        AIMessage(content="seen"),
    ]
    out = attach_view_images(messages)
    assert [type(m).__name__ for m in out] == [
        "HumanMessage", "AIMessage", "ToolMessage", "ToolMessage", "HumanMessage", "AIMessage"]
    assert len(image_blocks(out[4])) == 1
    assert len(messages) == 5  # input untouched


def test_only_the_newest_pictures_are_attached(output_root, tmp_path):
    messages = []
    for i in range(6):
        shown = view_image.invoke({"file_path": make_png(tmp_path / f"{i}.png", (100 + i, 100))})
        messages += [AIMessage(content="", tool_calls=[call("view_image", f"c{i}", file_path="x")]),
                     ToolMessage(content=shown, tool_call_id=f"c{i}", name="view_image")]
    out = attach_view_images(messages, limit=4)
    assert sum(len(image_blocks(m)) for m in out if isinstance(m, HumanMessage)) == 4
    assert attach_view_images(messages, limit=0) == messages


def test_no_marker_or_missing_jpeg_changes_nothing_harmful(output_root, tmp_path):
    plain = [HumanMessage(content="x"), AIMessage(content="y")]
    assert attach_view_images(plain) is plain
    gone = [AIMessage(content="", tool_calls=[call("view_image", "a", file_path="x")]),
            ToolMessage(content="ok\n[view_image: /nonexistent/x.jpg]", tool_call_id="a")]
    assert attach_view_images(gone) == gone


def test_lab_agent_sees_the_picture_but_state_does_not_keep_it(output_root, tmp_path):
    png = make_png(tmp_path / "a.png")
    model = ScriptedChatModel(responses=[
        AIMessage(content="", tool_calls=[call("view_image", "v1", file_path=png)]),
        AIMessage(content="It is noise."),
    ])
    agent = build_lab_agent(model)
    result = agent.invoke({"messages": [HumanMessage(content="Look at this image.")]})
    assert len(model.calls) == 2
    assert not any(isinstance(m, HumanMessage) and image_blocks(m) for m in model.calls[0])
    assert any(isinstance(m, HumanMessage) and image_blocks(m) for m in model.calls[1])
    # the stored messages hold only the small text
    assert not any(isinstance(m.content, list) for m in result["messages"])
    assert max(len(str(m.content)) for m in result["messages"]) < 1000
