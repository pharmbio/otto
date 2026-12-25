"""retention_check helpers: coverage, pairing check, per-well ratio, summary (offline, synthetic)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from PIL import Image

from backend.skills_format import read_skill_metadata
from skills.retention_check.scripts.retention import (
    load_channel, pairing_check, parse_well_site, site_coverage, summarize, well_retention,
)


def blob_image(rng, fraction, size=200):
    """Dim noisy background with a stained disc-like patch covering ~``fraction`` of the image."""
    im = rng.normal(20, 3, (size, size)).clip(0)
    side = int(size * np.sqrt(fraction))
    r, c = rng.integers(0, size - side, 2)
    im[r:r + side, c:c + side] += 150
    return im.astype(np.uint8)


def save(path, array):
    Image.fromarray(array).save(path)
    return str(path)


def test_skill_metadata_is_on_one_line():
    meta = read_skill_metadata("retention_check")
    assert meta["name"] == "retention_check" and "before and after" in meta["description"]


def test_parse_well_site():
    assert parse_well_site("after-img_P110916_acqid_9615_B04_site_1_merged.png") == ("B04", 1)
    assert parse_well_site("B04_s3_x2_y0_Fluorescence_561_nm_Ex.tiff") == ("B04", 3)
    assert parse_well_site("AA12_other.png") == ("AA12", 1)
    with pytest.raises(ValueError):
        parse_well_site("nothing.png")


def test_coverage_follows_the_stained_area_and_the_threshold_is_not_a_percentile(tmp_path):
    rng = np.random.default_rng(0)
    for fraction in (0.1, 0.4):
        path = save(tmp_path / f"f{fraction}.png", blob_image(rng, fraction))
        c = site_coverage(path, binning=2)["coverage"]
        assert abs(c - fraction) < 0.04
    # a percentile threshold would give the same coverage for both: the thing the skill forbids
    assert site_coverage(str(tmp_path / "f0.1.png"))["coverage"] < site_coverage(str(tmp_path / "f0.4.png"))["coverage"] - 0.2


def test_otsu_ignores_dimming_but_a_fixed_threshold_does_not(tmp_path):
    rng = np.random.default_rng(1)
    im = blob_image(rng, 0.3)
    dim = (im * 0.3).astype(np.uint8)
    p1, p2 = save(tmp_path / "a.png", im), save(tmp_path / "b.png", dim)
    otsu = [site_coverage(p)["coverage"] for p in (p1, p2)]
    assert abs(otsu[0] - otsu[1]) < 0.03
    fixed_threshold = site_coverage(p1)["threshold"]
    fixed = [site_coverage(p, method=fixed_threshold)["coverage"] for p in (p1, p2)]
    assert fixed[1] < fixed[0] - 0.1


def test_constant_image_has_zero_coverage(tmp_path):
    path = save(tmp_path / "flat.png", np.full((50, 50), 7, np.uint8))
    assert site_coverage(path)["coverage"] == 0.0


def test_load_channel_needs_a_channel_for_rgb(tmp_path):
    rgb = save(tmp_path / "rgb.png", np.zeros((20, 30, 3), np.uint8))
    with pytest.raises(ValueError):
        load_channel(rgb)
    assert load_channel(rgb, channel=1, binning=2).shape == (10, 15)


def table(conditions, rng, paired, n=40):
    rows = []
    for cond, keep in conditions.items():
        before = rng.uniform(0.2, 0.6, n)
        after = before * keep + rng.normal(0, 0.01, n) if paired else rng.permutation(before) * keep
        for i in range(n):
            well = f"B{i + 1:02d}" if i < 24 else f"C{i - 23:02d}"
            rows.append(dict(condition=cond, well=well, site=1, phase="before", coverage=before[i]))
            rows.append(dict(condition=cond, well=well, site=1, phase="after", coverage=after[i]))
    return pd.DataFrame(rows)


def test_pairing_check_separates_same_fields_from_different_fields():
    rng = np.random.default_rng(2)
    good = pairing_check(table({"a": 0.9}, rng, paired=True))
    bad = pairing_check(table({"a": 0.9}, rng, paired=False))
    assert good.site_corr.iloc[0] > 0.9
    assert bad.site_corr.iloc[0] < 0.5


def test_retention_and_summary_rank_conditions_deterministically():
    rng = np.random.default_rng(3)
    df = table({"gentle": 0.95, "harsh": 0.5}, rng, paired=True)
    per_well = well_retention(df)
    assert set(per_well.columns) >= {"condition", "well", "before", "after", "ratio"}
    s1, s2 = summarize(per_well), summarize(per_well)
    pd.testing.assert_frame_equal(s1, s2)
    assert list(s1.condition) == ["gentle", "harsh"]
    assert s1.ci_lo.iloc[0] > s1.ci_hi.iloc[1]  # intervals do not overlap
    assert abs(s1.retained_median.iloc[0] - 0.95) < 0.03


def test_only_sites_with_both_images_count():
    df = pd.DataFrame([
        dict(condition="c", well="B01", site=1, phase="before", coverage=0.4),
        dict(condition="c", well="B01", site=1, phase="after", coverage=0.2),
        dict(condition="c", well="B01", site=2, phase="before", coverage=0.9),  # no after image
    ])
    assert well_retention(df).ratio.iloc[0] == pytest.approx(0.5)
