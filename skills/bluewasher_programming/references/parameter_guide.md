# Parameter guide — choosing the values in a BlueWasher program

A program mixes two kinds of value, and they have different owners:

| Kind | Examples | Owner |
| --- | --- | --- |
| **Science** — changes what happens to the cells or the readout | wash cycles, liquid, µL/well, evacuation strength (rpm, duration, or decant), dispense pressure, staccato, whether the plate ends filled or empty | **The brief.** Copy a given value verbatim. Propose a missing one from this guide, tagged `[proposed]` **in the brief**, so the human sees it. |
| **Mechanics** — how the washer does it | rack and door sequence, accelerations, vibration sensor, waste pump, wait commands, dispense offset and direction | **This skill**, from `building_blocks.md` and the manual's limits. |
| **Lab-local** — a fact about this lab's washer | which liquid is on which input channel, number of valves, dispenser head, active or passive waste | **The human.** Unknown → `<TODO: ...>` (SKILL.md §2). |

The manual gives limits and mechanisms but **no recommended settings**: it defers those to
BlueCatBio's QuickStartGuide and application notes, which this repo does not have. Every
science value below is therefore a starting point to propose and have confirmed, never a
given.

## Contents

- **1.** Evacuation strength — rpm, g-force, duration
- **2.** What a spin does to the sample
- **3.** Dispense — volume, pressure, staccato
- **4.** Priming and switching liquids
- **5.** Duration for the process file

---

## 1. Evacuation strength — rpm, g-force, duration

The force depends on **rpm and the row**: outer rows sit further from the axis and feel more
(manual §4.5). Compute it for any rpm:

```
g = 1.118e-6 × r_mm × rpm²
```

| Plate | r, centre row → outer row | 500 rpm | 800 rpm | 1200 rpm | 1500 rpm | 2000 rpm | 3500 rpm |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 96-well | 30.3 → 43.5 mm | 8–12 g | 22–31 g | 49–70 g | 76–110 g | 136–195 g | 416–597 g |
| 384-well | 30.1 → 45.2 mm | 8–13 g | 22–32 g | 49–73 g | 76–114 g | 135–202 g | 413–620 g |
| 1536-well | 30.0 → 46.0 mm | 8–13 g | 22–33 g | 48–74 g | 76–116 g | 134–206 g | 412–631 g |

(Values from the manual's §4.5 tables.)

Evacuation ladder to propose from, gentlest first. Always state the g-force in the brief
next to the rpm:

| Strength | Program | Typical use |
| --- | --- | --- |
| Decant | B4 (tilt and shake, no fast spin) | Live, weakly adherent cells, where even a light spin risks detachment |
| Light | 500–800 rpm, 5 s per direction | Live adherent cells; magnetic beads on a magnetic carrier |
| Regular | 1200–1500 rpm, 5 s per direction | Fixed cells; robust monolayers |
| Strong | 2000 rpm and above, 5–10 s per direction | Cell-free plates; foamy buffers, which leave films at low force (manual §5.2.10) |

- **Avoid 900–1100 rpm**: the washer's resonance is about 1000 rpm, where the vibration
  sensor trips most easily (manual 6.2). Pick 800 or 1200.
- **3500 rpm is the absolute maximum.** Lower the ceiling for heavy or non-standard plates.
- **Duration** is the `wait` in ms between start and stop. The spin-up takes
  `rpm / acceleration` seconds (1.2 s for 1200 rpm at 1000 rpm/s), so a `wait` shorter than
  that never reaches the set speed.
- **Residual volume** after an evacuation spin is typically **0.1–0.5 µL/well** (manual §5.4).
  So the wells end **almost dry**, unlike an aspirating washer that leaves ~20 µL. If the
  brief says "never let the wells dry", the evacuation and the next dispense belong in the
  same program, back to back. Never end a program on an evacuation for such a plate.

## 2. What a spin does to the sample

- **A spin removes liquid; it does not pellet anything.** The working plate's wells face
  outwards while the rotor turns (manual §2.2), so centrifugal force throws the liquid **out**
  of the wells. Spinning a plate down with the liquid kept needs the plate inserted upside
  down (manual §5.2.10), which the robot does not do. A brief asking to "centrifuge the
  plate" to settle cells or remove bubbles cannot be met this way: report it, don't
  translate it into an evacuation.
- **Anything not attached leaves with the liquid**: suspension cells, unattached spheroids,
  debris. Magnetic beads stay only on a **magnetic carrier**, which is lab hardware the
  human must confirm. For a non-adherent sample, an evacuation is a science decision the
  human makes explicitly. Without it, raise it under *Open questions* and do not write the
  program.
- **Fixed cells** tolerate regular to strong evacuation. **Live cells** are the risky case:
  start low.

## 3. Dispense — volume, pressure, staccato

- **Volume** (µL/well, 1–500) comes from the brief. It must fit the well: about 100 µL for a
  standard 384-well plate and about 280 µL for a 96-well plate (the manual's §5.4 test fills
  "a bit more than max": 110 and 300 µL).
- **Pressure level** (`DispPlvl`):

  | Sample | Propose |
  | --- | --- |
  | Live, weakly adherent cells | 2, with staccato |
  | Live adherent monolayer | 3, with staccato |
  | Fixed cells | 3 |
  | Cell-free, beads, cleaning | 5 |

  Level 1 is the gentlest (about 35 % of full) but sits at the pump's limit: volumes can
  fluctuate, worse with staccato (manual §5.2.11). Propose it only when the brief insists on
  minimum force. **1536-well heads do not allow levels 1–2.** Dispense into foamy, film-prone
  plates at level 5 (manual §5.2.10).
- **Staccato** (`Stac=1`) lays a protective liquid film over adherent cells before the main
  jet. Use it for every live adherent dispense. Keep the manual defaults `3 5 500 100`
  (3 squirts × 5 µL, 500 / 100 ms pauses). They need `DispVol ≥ 15 µL`; below that, drop
  StacSteps or StacVol so `StacSteps × StacVol ≤ DispVol` (Err=40).
- **Offset 0 and Dir as in `building_blocks.md` B5.** The jet position is a lab calibration,
  set on the washer, not in the program.

## 4. Priming and switching liquids

- The shared dispenser has one internal fluid path. **A different liquid than the previous
  dispense** needs that channel primed first: `AutoPr=1` with `AutoPrimeVol 10` on its first
  dispense, or `prime 10 CH 0 0` (manual §2.1.3, 6.3).
- **A dry external tube** (a new bottle, the first use of the day) needs a 40 mL prime. That
  is a separate program, run once before the plates, and the brief lists it as its own step
  ("prime the PBS line"). Don't bury it inside every plate's program, where it would run
  once per plate.
- Whether a line is already primed at run start is lab practice. If the brief does not say,
  propose a separate prime program for each liquid and list it.

## 5. Duration for the process file

The process file's `run_protocol(..., duration=...)` is in **seconds** and feeds the
scheduler. `prog_lint.py` returns:

- `estimated_seconds`: waits, spin ramps and rotor moves computed exactly from the program,
  plus flat allowances (3 s per rack or door move, 15 s per dispense, 30–60 s per prime). The
  manual gives no timings for these, so the allowances are assumptions.
- `suggested_duration_s`: the estimate plus 20 %, rounded up to 30 s, at least 60 s.

Put `suggested_duration_s` in the brief and report it as an estimate. The first real run
gives the true duration.
