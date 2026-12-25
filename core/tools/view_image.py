"""view_image — lets an agent look at an image file (microscopy, plots, overlays).

``read_file`` cannot show an image, so without this tool an agent can only analyse
images blind, through numbers. The tool is task-agnostic: it knows nothing about
what the image shows.

How the picture reaches the model
---------------------------------
The OpenAI chat API rejects images inside a *tool* message, so the tool does not
return the picture. It writes a downsampled JPEG to ``<output scope>/views/`` and
returns a short text that ends with a marker line ``[view_image: <path>]``.
``attach_view_images`` (run by ``ImageViewMiddleware`` right before each model call)
finds those markers in the request and inserts a user message with the pictures
after the tool results. Consequences, all deliberate:

- Nothing but the small text enters the state, the checkpoint DB, ``/history`` or
  the work log, so persistence does not grow by megabytes per image.
- Only the most recent ``MAX_ATTACHED`` pictures of the view are attached; older
  ones stay as text, which bounds the token cost.
- The view stays a pure function of the messages and the files on disk (the JPEG
  name is a hash of the source file and the options), so a rebuilt request is
  identical and prompt caching still works. A JPEG that has gone missing is
  skipped.

Zooming is done with ``crop`` (original pixel coordinates), so the agent can look at
a region at full resolution instead of a 2500 px image squeezed to 1024 px.
"""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path
from typing import Optional

import numpy as np
from langchain.tools import tool
from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage
from PIL import Image

from core.tools.workspace import output_scope

DEFAULT_MAX_SIDE = 1024
MIN_SIDE, MAX_SIDE = 128, 2048
# Pictures attached to one model call (the newest ones); older markers stay text.
MAX_ATTACHED = 4
JPEG_QUALITY = 85
VIEWS_DIR = "views"

MARKER_RE = re.compile(r"^\[view_image: (?P<path>.+)\]\s*$", re.MULTILINE)


# ---------------------------------------------------------------------------- #
# Loading
# ---------------------------------------------------------------------------- #
def _resolve(file_path: str) -> Optional[Path]:
    """Absolute path, else relative to the working directory, else to the output scope."""
    path = Path(file_path).expanduser()
    candidates = [path] if path.is_absolute() else [Path.cwd() / path, output_scope() / path]
    return next((c for c in candidates if c.is_file()), None)


def _read_array(path: Path) -> np.ndarray:
    """The file as an array: (H, W) or (H, W, C).

    TIFFs go through tifffile first: PIL reads a 16-bit multichannel TIFF as 8-bit and
    so loses precision without saying so. Everything else goes through PIL, with
    tifffile as the fallback for what PIL cannot open.
    """
    def with_tifffile() -> np.ndarray:
        import tifffile

        array = np.squeeze(tifffile.imread(path))
        if array.ndim == 3 and array.shape[0] <= 4 < array.shape[-1]:
            array = np.moveaxis(array, 0, -1)  # (C, H, W) → (H, W, C)
        if array.ndim not in (2, 3):
            raise ValueError(f"cannot show an array of shape {array.shape} (need 2-D or 3-D)")
        return array

    def with_pil() -> np.ndarray:
        with Image.open(path) as image:
            if image.mode in ("P", "PA", "LA", "RGBA", "CMYK", "YCbCr", "LAB", "HSV"):
                image = image.convert("RGB")
            return np.array(image)

    readers = (with_tifffile, with_pil) if path.suffix.lower() in (".tif", ".tiff") else (with_pil, with_tifffile)
    try:
        return readers[0]()
    except Exception as first:
        try:
            return readers[1]()
        except Exception:
            raise first from None  # the fallback's "not a TIFF file" would hide the real error


def _to_uint8(array: np.ndarray, stretch: bool) -> np.ndarray:
    """8-bit view of ``array``. Anything above 8 bit is always contrast-stretched
    (1st–99.8th percentile); 8-bit is only stretched on request, so intensities
    stay comparable between images by default."""
    if array.dtype == np.uint8 and not stretch:
        return array
    data = array.astype(np.float64)
    if array.dtype == np.uint8:
        lo, hi = np.percentile(data, (1, 99.8))
    else:
        finite = data[np.isfinite(data)]
        lo, hi = np.percentile(finite, (1, 99.8)) if finite.size else (0.0, 1.0)
    if hi <= lo:
        hi = lo + 1.0
    return (np.clip((data - lo) / (hi - lo), 0, 1) * 255).astype(np.uint8)


def _as_displayable(array: np.ndarray) -> np.ndarray:
    """(H, W) or (H, W, 3) uint8: 2 channels get a zero third, >3 keep the first three."""
    if array.ndim == 3:
        channels = array.shape[-1]
        if channels == 1:
            return array[..., 0]
        if channels == 2:
            return np.concatenate([array, np.zeros_like(array[..., :1])], axis=-1)
        return array[..., :3]
    return array


# ---------------------------------------------------------------------------- #
# Tool
# ---------------------------------------------------------------------------- #
@tool
def view_image(
    file_path: str,
    max_side: int = DEFAULT_MAX_SIDE,
    crop: Optional[list[int]] = None,
    channel: Optional[int] = None,
    stretch: bool = False,
) -> str:
    """Look at an image file (PNG, JPEG, TIFF, …): the picture is attached to your next turn.

    Use it to see microscopy images, plots and your own segmentation overlays instead
    of guessing from numbers. It shows the image only; measure with `python_executor`.
    Large images are downsampled; use `crop` to look at a region at higher resolution.

    Args:
        file_path: Absolute, repository-relative or output-scope-relative path.
        max_side: Longest side in pixels of what you get to see (128-2048, default 1024).
        crop: Optional region [x0, y0, x1, y1] in ORIGINAL pixel coordinates (x to the
            right, y down), applied before downsampling.
        channel: Optional 0-based channel index of a multi-channel image, shown as
            grayscale (for an RGB image: 0 red, 1 green, 2 blue).
        stretch: Stretch contrast to the 1st–99.8th percentile. Images above 8 bit are
            always stretched; leave this off for 8-bit images when comparing brightness.
    """
    try:
        path = _resolve(file_path)
        if path is None:
            return f"Error: no such file: {file_path}"
        array = _read_array(path)
        height, width = array.shape[:2]

        box = None
        if crop is not None:
            if len(crop) != 4:
                return "Error: crop must be [x0, y0, x1, y1] in original pixels."
            x0, y0, x1, y1 = (int(v) for v in crop)
            x0, x1 = sorted((max(0, min(width, x0)), max(0, min(width, x1))))
            y0, y1 = sorted((max(0, min(height, y0)), max(0, min(height, y1))))
            if x1 - x0 < 2 or y1 - y0 < 2:
                return f"Error: crop is empty after clipping to the {width}x{height} image."
            box = (x0, y0, x1, y1)
            array = array[y0:y1, x0:x1]

        if channel is not None:
            channels = array.shape[-1] if array.ndim == 3 else 1
            if not 0 <= int(channel) < channels:
                return f"Error: channel {channel} does not exist; the image has {channels} channel(s)."
            if array.ndim == 3:
                array = array[..., int(channel)]

        side = max(MIN_SIDE, min(MAX_SIDE, int(max_side)))
        shown = _as_displayable(_to_uint8(array, stretch))
        picture = Image.fromarray(shown)
        scale = min(1.0, side / max(picture.size))
        if scale < 1.0:
            picture = picture.resize(
                (max(1, round(picture.width * scale)), max(1, round(picture.height * scale))),
                Image.LANCZOS,
            )

        stat = path.stat()
        digest = hashlib.sha1(
            f"{path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}|{box}|{channel}|{stretch}|{side}".encode()
        ).hexdigest()[:16]
        out = output_scope() / VIEWS_DIR / f"{digest}.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        picture.convert("RGB").save(out, "JPEG", quality=JPEG_QUALITY)
    except Exception as error:  # a bad file must not crash the agent
        return f"Error: could not show {file_path}: {type(error).__name__}: {error}"

    note = []
    if array.dtype != np.uint8 or stretch:
        note.append("contrast stretched to the 1st–99.8th percentile")
    return (
        f"{path.name}: {width}x{height} px, {'region ' + str(list(box)) + ' of it, ' if box else ''}"
        f"shown at {picture.width}x{picture.height} (scale {scale:.2f})"
        f"{'; ' + '; '.join(note) if note else ''}. "
        "The picture is attached to the next message.\n"
        f"[view_image: {out}]"
    )


# ---------------------------------------------------------------------------- #
# Putting the pictures in front of the model
# ---------------------------------------------------------------------------- #
def _message_text(message: BaseMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content or [])


def _marker_path(message: BaseMessage) -> Optional[Path]:
    if not isinstance(message, ToolMessage):
        return None
    match = MARKER_RE.search(_message_text(message))
    return Path(match.group("path")) if match else None


def _picture_message(paths: list[Path]) -> Optional[HumanMessage]:
    blocks: list[dict] = []
    for path in paths:
        try:
            data = base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError:
            continue  # the JPEG is gone: the text result still stands
        blocks.append({"type": "text", "text": f"[view_image result: {path.name}]"})
        blocks.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}})
    return HumanMessage(content=blocks) if blocks else None


def attach_view_images(messages: list[BaseMessage], limit: int = MAX_ATTACHED) -> list[BaseMessage]:
    """``messages`` with a user message of pictures after each run of tool results that
    holds a ``view_image`` marker (only the newest ``limit`` markers get a picture).

    The picture message goes after the whole run of tool results, never between them:
    OpenAI wants every result of an assistant turn to follow it directly. The input
    list is not modified.
    """
    markers = [i for i, m in enumerate(messages) if _marker_path(m) is not None]
    if not markers:
        return messages
    keep = set(markers[-limit:]) if limit > 0 else set()
    out: list[BaseMessage] = []
    pending: list[Path] = []
    for i, message in enumerate(messages):
        if pending and not isinstance(message, ToolMessage):
            picture = _picture_message(pending)
            if picture is not None:
                out.append(picture)
            pending = []
        out.append(message)
        if i in keep:
            pending.append(_marker_path(message))
    if pending:
        picture = _picture_message(pending)
        if picture is not None:
            out.append(picture)
    return out
