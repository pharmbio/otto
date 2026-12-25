# Dosing cells with compounds — acoustic transfer and dose design

How compounds get onto plates here, and how to design a dose that is both scientifically
sensible and physically achievable. Read this whenever the request mentions drugs, compounds,
doses, dose–response, IC50, screening, or any treatment that is not a bulk reagent.

**The one structural fact:** there is no tip-based liquid handler (`lab_capabilities.md` §4).
Compounds arrive **acoustically** (Echo), nanolitre-scale, from a **source plate** someone
prepared into the destination plate's wells. Bulk reagents (medium, fixative, detergent,
stain) arrive by whole-plate **dispense**. Nothing else moves liquid.

## Contents

- **1.** The transfer map — columns, and what you must not invent in it
- **2.** What the acoustic step physically involves
- **3.** Dose arithmetic — final concentration and DMSO
- **4.** Designing the dose ladder
- **5.** Pitfalls to design out

---

## 1. The transfer map — you write it, but you invent nothing in it

An acoustic run is driven by a **CSV transfer map**, one row per transfer — the artifact you
generate for this design (`SKILL.md` §6.1). The dose ladder, replicate wells and randomisation
you work out in §3–§4 go into this file, not into the brief's prose. The Echo wrapper reads
these columns:

| Column | Example | Meaning |
| --- | --- | --- |
| `Sample ID` | `C0001_10.0` | compound identifier and its source concentration |
| `Source plate` | `PB000164` | source plate **barcode** — *lab-local* |
| `Source well` | `A1` | which source well the compound sits in |
| `Destination plate` | `PB000146` | destination plate **barcode** — *lab-local* |
| `Destination well` | `A1` | which well receives it |
| `Transfer Volume` | `2.5`, `20`, `50`, `100` | **nanolitres** |
| `Source Plate Type` | `384PP_DMSO2` | source labware type |

Write it with `to_csv(..., index=False)` and the header spelled exactly as above:
`protocol_generating` selects rows on `Source plate` and `Destination plate`, and the device
wrapper reads the rest.

Three consequences for your brief:

1. **The whole well-level design lives in this file** — compound, dose, replicate well,
   randomisation (`experimental_layout.md` §1). Design it in the file; describe it in one or
   two sentences under *Plates*. Never retype the rows into the brief.
2. **The two barcode columns are lab-local strings.** Fill every other column, leave those
   empty when the human has not given them, and tag the artifact `[generated, provisional:
   source and destination plate barcodes]` (`design_brief_template.md` §0.1). Never write a
   barcode you were not given: nothing downstream catches a plausible one, and it binds the
   run to the wrong plate.
3. **Plates are identified by barcode in the map**, so the physical plates must carry them and
   the run should verify them (`plate_handling.md` §6). Ask for the barcodes under *Needs from
   you*.

The human already has a map → take their path as `[given]` and write none. Theirs is the
authority, and a second file is a way to run the wrong doses.

---

## 2. What the acoustic step physically involves

- **Two plate roles.** Source plates (compounds in DMSO, polypropylene) and destination plates
  (cells, imaging-grade) get *completely different* operations — always separate plate groups.
- **One source + one destination on the deck at a time**, with no overlapping operations,
  after one calibration pass per source plate. 3 sources × 4 destinations is 12 sequential
  transfers; that time is real.
- **Volumes are nanolitres, in 2.5 nL steps** — the repo's maps use 2.5–100 nL per well.
- **Destination wells must already contain liquid** (medium): the droplet lands into the
  existing volume. Never dose into a dry well.
- **Both plates are open during transfer** — a wet, open step. Keep it short and return the
  plates to 37 °C (`plate_handling.md` §2, §3).
- Source plates are **reusable** and go back to storage (usually cold).

---

## 3. Dose arithmetic — get this right in the brief

```
final concentration = source concentration × (transfer volume in nL) / (well volume in µL × 1000)
DMSO fraction (%)   = (transfer volume in nL) / (well volume in µL × 1000) × 100
```

Worked with the repo's own numbers (10 mM source, 384-well at 50 µL/well):

| Transfer | Final conc. | DMSO in well |
| --- | --- | --- |
| 2.5 nL | 0.5 µM | 0.005 % |
| 20 nL | 4 µM | 0.04 % |
| 50 nL | 10 µM | 0.1 % |
| 100 nL | 20 µM | 0.2 % |

- **Keep DMSO ≤ 0.5 %, and ≤ 0.1 % where you can.** Above ~0.5 % the solvent itself changes
  cell morphology — exactly what a Cell Painting assay measures. State the highest DMSO % in
  the brief; the vehicle control must match it (`experimental_layout.md` §3).
- **Equalise DMSO across the plate.** Different transfer volumes give low-dose wells less DMSO
  than high-dose wells, confounding dose with solvent. Standard fix: **back-fill with pure
  DMSO** so every well receives the same total volume. Say so in the brief; it is a row in the
  map.
- **A wide dose range needs more than volume.** One source concentration spans only ~40×
  (2.5–100 nL). Beyond that the source plate needs a second, diluted stock — the human's bench
  work, and the brief should say it is needed.
- **Always state the source concentration you assumed**, tagged *Proposed*: every number above
  depends on it.

---

## 4. Designing the dose ladder

- **Dose–response / IC50.** Propose 8 concentrations in a **half-log (√10 ≈ 3.16×) series**
  spanning ≥ two decades and bracketing the expected effect — e.g. 20 µM down to ~6 nM. Fewer
  than 6 points makes a fitted curve unreliable; more than 10 rarely pays.
- **Single-dose screening.** One concentration per compound, typically 1–10 µM, plus a vehicle
  and a positive control. Say that potency cannot be read from it.
- **Replicates** belong at the well level: ≥ 3 wells per compound-dose
  (`experimental_layout.md` §4).
- **Randomise dose position** across the plate; keep the outer ring as buffer wells if
  evaporation is a concern.
- **Exposure time is a design variable, not a detail.** Propose and tag it: 24 h for acute
  effects and most cytotoxicity readouts; 48 h as the standard for Cell Painting profiling and
  anti-proliferative effects; 72 h+ needs a medium change, which is another dispense cycle and
  another open step. Several exposure times → one plate group per timepoint, each fixed at its
  own time, all stained together (`cell_painting.md` §4).
- **Order of operations.** Dose → hold at 37 °C for the exposure → start the assay. A
  live-cell stain goes at the *end* of the exposure, before fixation (`cell_painting.md` §2,
  step 2).

---

## 5. Pitfalls to design out

- **A barcode in the map you were not given** — the run dies at the Echo, or worse runs against
  the wrong plate, with everything committed. Leave the cell empty and mark the artifact
  provisional (§1).
- **A second map when the human already has one.** Theirs wins (§1).
- **No vehicle control, or one matched to the wrong DMSO %** — the most common way a compound
  screen becomes uninterpretable.
- **Unequal DMSO across doses** (§3).
- **Dosing into dry wells**, or before the plate's medium change.
- **Treating source plates like destination plates** — never wash, fix, stain, seal or image
  them; give them their own group and their own short procedure.
- **Underestimating Echo time** in a big sources × destinations cross (§2), then bolting a
  tight timed window onto the assay that follows.
- **Compound stability** — a labile compound over a long exposure needs re-dosing, a second
  acoustic step. Raised by the human → put it in the brief explicitly.
