import base64
import json
import re
from pathlib import Path
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field, model_validator
from dotenv import load_dotenv

from backend.chat_models import OPENLLM_MODEL, build_chat_model

load_dotenv()

# System prompt for the vision model. The five keys it returns must match
# FigureFeedback below; the rules mirror this skill's SKILL.md.
FIGURE_EVALUATION_SYSTEM_PROMPT = """You review one scientific figure against publication standards and tell
its author exactly what to fix. Judge only what you can see in the image.

Check five dimensions:

1. Readability: every piece of text legible at the printed size (body text about
   7 pt, ticks and legend about 6 pt); no overlapping or clipped text; enough
   contrast; no chart junk (grid lines, 3D effects, shadows, heavy frames,
   redundant titles).
2. Panel Arrangement: panels in a logical reading order, aligned, evenly spaced and
   consistently sized; a multi-panel figure carries bold panel labels (A, B, C...)
   at the upper left of each panel; no wasted space or cramped panels.
3. Axis Labels: every axis labelled, with units in parentheses where the quantity
   has units; tick labels readable and not overlapping (rotate or thin them);
   top and right spines removed; sensible ranges and scales (log when the data
   span orders of magnitude).
4. Legend: present whenever colour, marker or line style encodes something, and
   absent when it would only repeat an axis label; no frame; placed where it
   covers no data; font no larger than the tick labels.
5. Color: colour-blind safe (e.g. the Wong 2011 palette for categories); no
   jet or rainbow colormaps (viridis for sequential data, a diverging map such as
   RdBu_r centred on the meaningful midpoint); every colorbar labelled with its
   quantity and units; colours used consistently across panels.

Also flag, under the dimension it fits best: bar charts for small samples (n < 30)
where a box or strip plot with the points would be honest, and statistics or
error bars that are not explained in the figure.

For each dimension write one short paragraph: the concrete problems, each with the
fix (for example "y-axis label 'Coverage' has no unit: use 'Coverage (%)'"). If
the dimension has no problem, write "OK" and nothing else.

Return ONLY this JSON object, with no code fences and no text around it:
{"Readability": "...", "Panel Arrangement": "...", "Axis Labels": "...", "Legend": "...", "Color": "..."}
"""

# Pydantic output schema
class FigureFeedback(BaseModel):
    """Structured, validated output from the figure evaluation LLM."""

    Readability: str = Field(
        default="No feedback provided.",
        description="Feedback on font sizes, text overlap, contrast, and ink economy.",
    )
    Panel_Arrangement: str = Field(
        default="No feedback provided.",
        alias="Panel Arrangement",
        description="Feedback on panel ordering, spacing, sizing, and panel labels.",
    )
    Axis_Labels: str = Field(
        default="No feedback provided.",
        alias="Axis Labels",
        description="Feedback on axis label clarity, units, tick legibility, and spines.",
    )
    Legend: str = Field(
        default="No feedback provided.",
        description="Feedback on legend frame, placement, font size, and redundancy.",
    )
    Color: str = Field(
        default="No feedback provided.",
        description="Feedback on colorblind safety, colormap choice, and colorbar labels.",
    )

    model_config = {"populate_by_name": True}

    @model_validator(mode="before")
    @classmethod
    def _strip_empty_strings(cls, values: dict) -> dict:
        """Replace blank strings with the default fallback message."""
        fallback = "No feedback provided."
        return {
            k: (v if isinstance(v, str) and v.strip() else fallback)
            for k, v in values.items()
        }

    def to_dict(self) -> dict[str, str]:
        """Return feedback keyed by the original five dimension names."""
        return {
            "Readability":       self.Readability,
            "Panel Arrangement": self.Panel_Arrangement,
            "Axis Labels":       self.Axis_Labels,
            "Legend":            self.Legend,
            "Color":             self.Color,
        }


# Helper functions

def _encode_image(figure_path: str) -> tuple[str, str]:
    """Read an image file and return (base64_data, media_type)."""
    path = Path(figure_path)
    suffix = path.suffix.lower()
    media_type_map = {
        ".png":  "image/png",
        ".jpg":  "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif":  "image/gif",
        ".webp": "image/webp",
        ".svg":  "image/svg+xml",
    }
    media_type = media_type_map.get(suffix, "image/png")
    with open(path, "rb") as fh:
        data = base64.standard_b64encode(fh.read()).decode("utf-8")
    return data, media_type


def _call_llm(
    image_data: str,
    media_type: str,
    system_prompt: str,
    llm: str = OPENLLM_MODEL,
) -> str:
    """
    Call the vision model on the Open LLM service with an image message.

    Reads OPENLLM_API_KEY from the environment (backend/chat_models.py).
    The model has to be a multimodal served id — Qwen3-235B-A22B is not one.
    Streaming is off: the reply is a single JSON object, so there is nothing to
    show token by token.

    Args:
    ----------
    image_data : base64-encoded image string
    media_type : MIME type, e.g. "image/png"
    system_prompt : system prompt text
    llm : served model id

    Returns:
    -------
    str — the assistant's raw reply
    """
    llm = build_chat_model(llm, stream=False)

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=[
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:{media_type};base64,{image_data}",
                    "detail": "high",
                },
            },
            {
                "type": "text",
                "text": (
                    "Evaluate this scientific figure according to the publication standards in your system prompt. Return ONLY the JSON object described in the output format."
                ),
            },
        ]),
    ]

    response = llm.invoke(messages)
    return response.content


def _parse_with_pydantic(raw: str) -> FigureFeedback:
    """
    Parse and validate raw LLM output into a FigureFeedback Pydantic model.
    """
    # Strip markdown code fences
    clean = re.sub(r"```(?:json)?", "", raw).replace("```", "").strip()

    data: dict = {}

    # Direct parse
    try:
        data = json.loads(clean)
    except json.JSONDecodeError:
        pass

    # Brace-extraction fallback
    if not data:
        start = clean.find("{")
        end   = clean.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                data = json.loads(clean[start : end + 1])
            except json.JSONDecodeError:
                pass

    # Validate with Pydantic
    return FigureFeedback.model_validate(data)


# Main tool
def figure_check(
    figure_path: str,
    llm: str = OPENLLM_MODEL,
) -> dict[str, str]:
    """
    Evaluate a figure image on five publication-quality dimensions.

    Args
    ----------
    figure_path : str
        Absolute or relative path to the figure file
        (PNG, JPG, JPEG, GIF, WEBP, or SVG).
    llm : str
        Served model id on the Open LLM service. Must be multimodal.

    Returns
    -------
    dict[str, str]
        A dictionary with exactly five keys:
        "Readability", "Panel Arrangement", "Axis Labels", "Legend", "Color"
    """
    # Load image
    path = Path(figure_path)
    if not path.exists():
        raise FileNotFoundError(f"Figure not found: {figure_path}")
    if path.suffix.lower() == ".svg":
        # Vision models take raster images only; the skill saves a PNG beside the SVG.
        raise ValueError(f"figure_check needs a raster image; pass the PNG, not {path.name}")

    image_data, media_type = _encode_image(figure_path)

    # Call LLM
    raw_evaluation = _call_llm(
        image_data=image_data,
        media_type=media_type,
        system_prompt=FIGURE_EVALUATION_SYSTEM_PROMPT,
        llm=llm,
    )

    # Parse results
    feedback = _parse_with_pydantic(raw_evaluation)

    return feedback.to_dict()


__all__ = [
    "figure_check",
    "FigureFeedback",
]
