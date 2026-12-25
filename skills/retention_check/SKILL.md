---
name: retention_check
description: Measure how much stained area (cells, or the stain on them) is retained after a treatment such as a wash, spin or media change, by comparing before and after images of the same plate — pairing check, per-image coverage, per-well ratio, median with bootstrap interval per condition. Use whenever a result you must analyse is before/after microscopy images and the question is what was lost. Method only: which channel carries the stain comes from the plan or the human.
---

# Retention check

Question it answers: *after the treatment, how much of what was there before is still there?*
It is how the lab measured wash-induced peeling. There, washing did not remove cells; it
stripped the stain from the cell interior and left the outline, so the loss showed up as lost
stained **area**, and nothing was segmented or counted. Use the same idea for any
before/after loss (detachment, peeling, stripping).

`read_file` cannot show images. `view_image(file_path, max_side, crop, channel, stretch)` shows
you the picture; `python_executor` measures it. Never score an image you have not looked at.

## Steps

1. **Settle what is measured.** The channel that carries the stain comes from the plan or the
   human. If it is unknown (a merged RGB: which colour is which stain?), look at each channel
   alone (`view_image(..., channel=i)`), pick the one that shows the structure that should
   persist, and mark it [assumption].
2. **Pair before and after, and check the pairing before measuring anything.**
   - Match by plate and well. File names carry plate and acquisition ids: a before and an
     after image of a well must come from the same plate. If the ids differ, stop and tell the
     human.
   - Compute coverage for every site (step 3), then `pairing_check`: the correlation of
     before and after coverage across sites. Same fields give a clearly positive value (the
     lab's good plate: 0.86); different fields give one near zero (0.13–0.23 in the plate it
     excluded). Below about 0.5 treat the pair as unusable [rule of thumb, not calibrated].
     Also open two or three pairs with `view_image`.
   - A plate that fails is excluded and **reported as excluded, with the number**. It is never
     quietly fixed up, and its retention is not interpreted.
3. **Coverage per image.** `site_coverage`: bin 2×2, Gaussian smooth, log(1 + intensity),
   threshold, coverage = fraction above the threshold. No hole filling and no removal of small
   objects: the holes are the signal.
   - **Otsu per image** (the default): the mask follows the stained area and is largely
     insensitive to the whole image dimming (bleaching, exposure drift).
   - **A fixed threshold**, taken from the before image and reused: right when nothing but the
     treatment can change brightness, but it reads any dimming as lost area.
   - Say which you used and why. **Never** take a percentile of the image as the threshold:
     that fixes the coverage of the image it was computed on (a 75th percentile gives 25% by
     construction), so the "before" value no longer measures anything. Check your metric: the
     before coverage should differ between wells.
4. **Per well, then per condition.** `well_retention` gives, per well, the mean coverage over
   its sites after ÷ before (1 = nothing lost). `summarize` gives, per condition, the median
   over wells with a 95% bootstrap interval, and the quartiles. A ratio above 1 is noise or a
   different field, not a gain: look at those wells, do not average them away.
5. **Compare conditions with the intervals.** Conditions whose intervals overlap are not
   separated; say so rather than naming a winner. Do not drop wells after seeing the result.
   Exclusions are decided from the pairing check or from an incomplete acquisition, are
   listed, and are the same for every condition.
6. **Look at the masks.** Save an overlay with `save_overlay`, using the before image's
   `display_range` for both images of the pair, and open it with `view_image`. Include a best
   and a worst well. If the tint does not follow the stain, change the settings and look again.
7. **Say what this cannot show.**
   - A fluorescence image does not show liquid: whether wells are empty cannot be read from it.
   - Retention is area of stain, not a cell count.
   - One plate per condition confounds the wash with the plate. Say so when it is the case.
   - After the first treatment, a later round compared with the earlier after image
     (6 → 12 washes) is a second, separate comparison; do not mix it with "vs unwashed".
8. **Keep the evidence.** Save the per-site CSV, the per-well table, the summary and the
   overlays in the output folder, and write the settings (channel, binning, sigma, threshold
   method, exclusions) into the analysis file.

## Helpers

`skills/retention_check/scripts/retention.py`. Tables have one row per image with
columns `condition, well, site, phase ("before"/"after"), coverage`.

| function | does |
|---|---|
| `load_channel(path, channel, binning)` | one channel, 2-D float32 in native units (not 0–1), binned |
| `parse_well_site(name)` | `(well, site)` from a file name (`B04`, `site_1` / `s3`; site 1 if absent) |
| `stained_mask(im, sigma, log, method)` | mask and threshold; `method` `"otsu"` or a number in native units |
| `site_coverage(path, channel, binning, sigma, log, method)` | `{"coverage", "threshold"}` for one file |
| `pairing_check(df)` | per condition: correlation of before/after coverage across sites |
| `well_retention(df)` | per well: mean before, mean after, ratio |
| `summarize(per_well, n_boot, seed)` | per condition: median, 95% CI, quartiles |
| `display_range(im)`, `save_overlay(im, mask, path, shown)` | grey image with the mask tinted green |

```python
from pathlib import Path
import pandas as pd
from skills.retention_check.scripts.retention import (
    parse_well_site, site_coverage, pairing_check, well_retention, summarize)

rows = []
for condition, folder in {"washopt_0": "path/to/run_1", "washopt_1": "path/to/run_2"}.items():
    for p in sorted(Path(folder).iterdir()):
        if p.name.startswith("before-img_") or p.name.startswith("after-img_"):
            well, site = parse_well_site(p.name)
            phase = "before" if p.name.startswith("before-img_") else "after"
            c = site_coverage(str(p), channel=1)          # channel 1 is an example
            rows.append({"condition": condition, "well": well, "site": site,
                         "phase": phase, "coverage": c["coverage"]})
df = pd.DataFrame(rows)
print(pairing_check(df))
per_well = well_retention(df)
print(summarize(per_well))
```

Then look at the masks with `save_overlay` and `view_image` before trusting the table.

## Tips

- **Many large images.** Process one at a time and keep only the numbers. Look at a few
  representative images, not all.
- **Zoom.** `view_image(..., crop=[x0, y0, x1, y1])` in original pixels shows a region at full
  resolution; `stretch=True` helps with dim structure but changes apparent brightness, so do
  not compare brightness between stretched pictures.
- **Sandbox.** Code runs in `python_executor`: avoid `or`/`and` for defaults, `continue` in
  `for` loops and starred unpacking (they misbehave there); use `if` statements. The helpers
  themselves are ordinary Python.
- **Figures.** Follow the `data_visualization` skill, and call `matplotlib.use("Agg")` before
  importing pyplot (the default macOS backend crashes in the executor's worker thread).
