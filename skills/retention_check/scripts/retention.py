"""Helpers for the ``retention_check`` skill: how much stained area is still there after a
treatment (a wash, a spin, a media change) compared with the same plate before it.

The method follows the lab's wash-peeling analysis: per image, bin, smooth, log, threshold,
coverage = fraction of the image above the threshold; per well, ratio of the mean coverage
after to the mean coverage before; per condition, the median over wells with a bootstrap
interval; and a pairing check that before and after show the same fields.

Plain numpy / pandas / scikit-image. No assay is assumed: which channel carries the stain
comes from the plan or the human. Import by full package path::

    from skills.retention_check.scripts.retention import (
        load_channel, parse_well_site, stained_mask, site_coverage,
        pairing_check, well_retention, summarize, display_range, save_overlay)

Images are read in their native units (counts, or 0-255 for 8-bit files), not rescaled to
0-1: the log transform and the printed thresholds mean something only in those units.
"""

from __future__ import annotations

import re

import numpy as np
import pandas as pd
from PIL import Image
from skimage.filters import gaussian, threshold_otsu

from core.tools.view_image import _read_array, _resolve

_WELL = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,2}\d{2})(?![0-9])")
_SITE = re.compile(r"(?:site_?|_s)(\d+)(?:_|\.|$)")


# ---------------------------------------------------------------------------- #
# Loading
# ---------------------------------------------------------------------------- #
def load_channel(path: str, channel: int | None = None, binning: int = 2) -> np.ndarray:
    """One channel of an image as 2-D float32 in native units, binned by ``binning`` (mean).

    ``channel`` is the 0-based index for a multi-channel file (RGB: 0 red, 1 green, 2 blue);
    leave it None for a single-channel file. Binning 2 turns 2500 px into 1250 px, which
    makes a plate's worth of images quick to process and barely changes a coverage fraction.
    ``path`` is absolute, repo-relative or relative to the conversation's output folder.
    """
    resolved = _resolve(str(path))
    if resolved is None:
        raise FileNotFoundError(f"no such file: {path}")
    array = _read_array(resolved)
    if array.ndim == 3:
        if channel is None:
            raise ValueError(f"{resolved.name} has {array.shape[-1]} channels: pass channel=")
        array = array[..., channel]
    elif channel not in (None, 0):
        raise ValueError(f"{resolved.name} has a single channel, not channel {channel}")
    im = array.astype(np.float32)
    if binning and binning > 1:
        h, w = im.shape
        im = im[: h // binning * binning, : w // binning * binning]
        im = im.reshape(h // binning, binning, w // binning, binning).mean((1, 3))
    return im


def parse_well_site(name: str) -> tuple[str, int]:
    """``(well, site)`` from a file name such as ``..._B04_site_1_merged.png`` or
    ``B04_s3_x2_y0_....tiff``; the site is 1 when the name has none."""
    well = _WELL.findall(name)
    if not well:
        raise ValueError(f"no well name (like B04) in {name!r}")
    site = _SITE.search(name)
    return well[-1], int(site.group(1)) if site else 1


# ---------------------------------------------------------------------------- #
# Coverage
# ---------------------------------------------------------------------------- #
def stained_mask(im: np.ndarray, sigma: float = 1.0, log: bool = True, method="otsu"):
    """Mask of the stained area of a 2-D image, and the threshold used (native units).

    Smooths (Gaussian ``sigma``, in binned pixels), takes log(1 + intensity) when ``log``,
    then thresholds. ``method="otsu"`` sets the threshold from this image alone, so the mask
    follows the stained area and is largely insensitive to the whole image dimming; a number
    is a fixed threshold in native units, shared by every image you give it to, which reads
    dimming as lost area. Which is right depends on what can change between before and
    after; say which you used and why. No hole filling, no object filtering: the holes
    that peeling or detachment leaves are the signal.
    """
    smooth = gaussian(im, sigma, preserve_range=True) if sigma and sigma > 0 else im
    values = np.log1p(smooth) if log else smooth
    if isinstance(method, (int, float)):
        t = float(np.log1p(method)) if log else float(method)
    elif method == "otsu":
        t = float(values.max()) + 1e-6 if values.max() == values.min() else float(threshold_otsu(values))
    else:
        raise ValueError("method must be 'otsu' or a number in native units")
    mask = values > t
    return mask, float(np.expm1(t)) if log else t


def site_coverage(path: str, channel: int | None = None, binning: int = 2, sigma: float = 1.0,
                  log: bool = True, method="otsu") -> dict:
    """Coverage of one image: ``{"coverage": fraction above the threshold, "threshold": ...}``."""
    mask, threshold = stained_mask(load_channel(path, channel, binning), sigma, log, method)
    return {"coverage": float(mask.mean()), "threshold": threshold}


# ---------------------------------------------------------------------------- #
# Pairing, retention, summary
# ---------------------------------------------------------------------------- #
# Tables have one row per image: condition, well, site, phase ("before" / "after"), coverage.
_KEY = ["condition", "well", "site"]


def _paired(df: pd.DataFrame) -> pd.DataFrame:
    b = df[df.phase == "before"].set_index(_KEY).coverage.rename("before")
    a = df[df.phase == "after"].set_index(_KEY).coverage.rename("after")
    return pd.concat([b, a], axis=1).dropna().reset_index()


def pairing_check(df: pd.DataFrame) -> pd.DataFrame:
    """Do before and after show the same fields? Per condition: the correlation of coverage
    between the before and the after image of each site, across all its sites.

    The same fields give a clearly positive correlation (0.86 in the lab's good plate);
    different fields give one near zero (0.13-0.23 in the plate it excluded). As a rule of
    thumb, below about 0.5 the pair is not usable. This is a rule of thumb, not a
    calibrated cut-off, so also look at a few pairs with ``view_image``. With few sites the
    value is noisy (8 sites: treat it as a hint). Returns ``condition, n_sites, site_corr``.
    """
    rows = []
    for condition, g in _paired(df).groupby("condition"):
        r = float(np.corrcoef(g.before, g.after)[0, 1]) if len(g) > 2 else float("nan")
        rows.append({"condition": condition, "n_sites": len(g), "site_corr": round(r, 3)})
    return pd.DataFrame(rows)


def well_retention(df: pd.DataFrame) -> pd.DataFrame:
    """Per well: mean coverage over its sites before and after, and ``ratio = after / before``
    (1 = nothing lost; below 1 = lost). Only sites that have both images are used. A ratio
    above 1 means noise or a different field, not a gain: look at those wells."""
    w = _paired(df).groupby(["condition", "well"])[["before", "after"]].mean().reset_index()
    w["ratio"] = w.after / w.before
    return w


def summarize(per_well: pd.DataFrame, n_boot: int = 2000, seed: int = 0) -> pd.DataFrame:
    """Per condition: n wells, median ratio, 95% bootstrap interval of the median over wells
    (``n_boot`` resamples, fixed ``seed``), and the quartiles. Conditions whose intervals
    overlap are not separated by these data."""
    rng = np.random.default_rng(seed)
    rows = []
    for condition, g in per_well.groupby("condition"):
        x = g.ratio.to_numpy()
        boot = [np.median(rng.choice(x, len(x))) for _ in range(n_boot)]
        rows.append({
            "condition": condition, "n_wells": len(x),
            "coverage_before": round(float(g.before.mean()), 4),
            "coverage_after": round(float(g.after.mean()), 4),
            "retained_median": round(float(np.median(x)), 3),
            "ci_lo": round(float(np.percentile(boot, 2.5)), 3),
            "ci_hi": round(float(np.percentile(boot, 97.5)), 3),
            "q1": round(float(np.quantile(x, 0.25)), 3), "q3": round(float(np.quantile(x, 0.75)), 3),
        })
    return pd.DataFrame(rows).sort_values("retained_median", ascending=False).reset_index(drop=True)


# ---------------------------------------------------------------------------- #
# Looking at it
# ---------------------------------------------------------------------------- #
def display_range(im: np.ndarray, low: float = 1, high: float = 99.7) -> tuple[float, float]:
    """Display range from this image's percentiles. Take it from the BEFORE image and use it
    for both, so a dimmer after image looks dimmer."""
    lo, hi = np.percentile(im, [low, high])
    return float(lo), float(max(hi, lo + 1e-6))


def save_overlay(im: np.ndarray, mask: np.ndarray, path, shown: tuple[float, float] | None = None) -> str:
    """Save ``im`` as grey with the stained area (``mask``) tinted green, to ``path``.

    Make the path with ``prepare_output_path("overlays/<name>.png")`` and open it with
    ``view_image`` to check the mask by eye. Pass the before image's ``display_range`` as
    ``shown`` for both images of a pair.
    """
    lo, hi = shown if shown is not None else display_range(im)
    g = (np.clip((im - lo) / (hi - lo), 0, 1) * 255).astype(np.uint8)
    rgb = np.stack([g, g, g], -1)
    rgb[mask, 1] = np.maximum(rgb[mask, 1], 120)
    Image.fromarray(rgb).save(str(path))
    return str(path)
