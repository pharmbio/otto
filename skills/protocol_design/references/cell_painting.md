# Cell Painting and other fix → stain → image assays

The lab's flagship workflow, and the template for any morphological-profiling or
immunofluorescence assay. Use it to propose a complete staining protocol from a one-line
request, then let the human correct the two or three numbers specific to their sample.

Two kinds of statement below, kept deliberately separate:

- **Standard practice** — the published Cell Painting recipe. Solid ground for a *Proposed*
  value; always tagged as proposed in the brief.
- **Observed in this repo** — what the process files here actually do. Prefer these over
  the literature when they conflict: they reflect this cage2_automation and these cells.

## Contents

- **1.** Design consequences
- **2.** The canonical sequence — steps, reagents, durations, dye panel
- **3.** How this lab actually runs it
- **4.** Variants: immunofluorescence, minimal stain, timepoints, spheroids
- **5.** Pitfalls to design out

---

## 1. Design consequences

Cell Painting stains six subcellular compartments and images every well; the output is
thousands of morphological features per cell, not a number per well. What that forces:

- **Imaging is the readout** — no plate-reader endpoint exists here
  (`lab_capabilities.md` §4), so acquisition quality *is* the experiment.
- **Fix before the long acquisition.** Live cells drift over a multi-hour imaging batch.
- **Treat every plate identically.** Profiles are compared across plates, so a plate that
  sat 30 min longer in a dye is a plate whose data differs.
- **Background is signal.** Unbound dye, autofluorescence and evaporation all become
  features — hence the wash discipline and the background controls in
  `experimental_layout.md` §3.

---

## 2. The canonical sequence

Standard practice, with the parameters to propose when the human gives none:

| # | Step | Reagent / condition | Duration | Temp | Notes |
| --- | --- | --- | --- | --- | --- |
| 1 | Compound exposure | per transfer map | 24–48 h | 37 °C | `compound_treatment.md`. Skip if plates arrive already treated. |
| 2 | **Live-cell mitochondrial stain** | MitoTracker Deep Red, ~500 nM in medium | 30 min | 37 °C | **Live cells, before fixation.** Omit it and the mitochondrial channel is empty — a silent, unrecoverable loss. |
| 3 | Wash | PBS, 1× | — | RT | Gentle, residual-volume. |
| 4 | **Fix** | 4 % PFA in PBS, onto the residual volume | 15–20 min | RT | The point of no return. PFA is hazardous waste (§5). |
| 5 | Wash | PBS, 2× | — | RT | Remove all fixative before detergent. |
| 6 | **Permeabilise** | 0.1 % Triton X-100 in PBS | 10–20 min | RT | Lets dyes reach intracellular targets. |
| 7 | Wash | PBS, 1–2× | — | RT | Leftover detergent strips subsequent stains. |
| 8 | **Stain** | dye mix in 1 % BSA/PBS | 30–60 min | RT, **in the dark** | The five post-fix dyes, one dispense (§3). |
| 9 | Wash | PBS, 3× | — | RT | Unbound dye is background. Never aspirate to dryness. |
| 10 | Seal | — | — | — | Optional but recommended before a long acquisition — it stops evaporation. **Irreversible.** |
| 11 | **Image** | named imaging protocol | 30–60 min/plate | RT | Channels, objective, exposure and well list all live inside the protocol name. |

The post-fix dye panel:

| Dye | Compartment |
| --- | --- |
| Hoechst 33342 | nucleus (DNA) |
| Concanavalin A–Alexa 488 | endoplasmic reticulum |
| SYTO 14 | nucleoli, cytoplasmic RNA |
| Phalloidin–Alexa 568 | F-actin cytoskeleton |
| Wheat-germ agglutinin–Alexa 555 | Golgi, plasma membrane |
| (MitoTracker Deep Red, step 2) | mitochondria — **live-cell step** |

Propose the panel as a **single stain-mix dispense**, which is how this lab runs it (§3) —
not as five separate stains.

---

## 3. How this lab actually runs it

**Observed** in `cage2_automation/processes/cell_painting_spheroids.py` and
`cell_painting_malin.py`: the **shape** of the run and its hold times, which is all those
files record. Their protocol-name strings encode nothing real (`lab_capabilities.md` §3) —
never read a recipe out of them.

```
wash  →  dispense fixative   →  hold 20 min, 37 °C
wash  →  dispense detergent  →  hold 20 min, 37 °C
wash  →  dispense stain mix  →  hold 20 min, 37 °C
```

Reuse that shape in your proposals:

- **Three dispense–hold cycles**: fixative, detergent, stain mix. One dispense per
  chemistry, each preceded by its own wash, each followed by a lidded hold.
- **20 min holds at 37 °C in the incubator**, not on the bench. Propose that and tag it.
- **Volumes, wash cycle counts and residual volumes are recorded nowhere you can read** —
  they live inside the named protocols on the instruments. Propose them from §2 and
  `plate_handling.md`, tag each *Proposed*, and ask the human to confirm them alongside the
  protocol names.
- **Residual-volume washes** are the right proposal for spheroids and loosely attached cells
  (`plate_handling.md` §4) — but you must ask for the protocol that implements one.
- **Each reagent line is primed by its own protocol** before first use. Name the prime as a
  step when the reagent is new to the run, and ask for its name too.
- `cell_painting_malin.py` runs the same shape with the **spin-based wash** (BlueWasher)
  instead of the plate washer — the gentler route.
- Imaging is a separate, later phase: seal each plate, then image it.

**Ask about:** every protocol name the recipe needs; and whether the stain mix includes the
mitochondrial dye. Neither the mix composition nor the panel is visible in any file here —
both live inside the instrument protocol. For the full six-channel panel, confirm whether
the mitochondrial stain is in the mix and, if not, that it needs its own live-cell dispense
before fixation.

---

## 4. Variants you will be asked for

- **Immunofluorescence.** Insert blocking (1 % BSA in PBS, 30–60 min), primary antibody
  (1–2 h RT, or overnight at 4 °C — the fridge and a second run), wash 3×, secondary (1 h RT
  in the dark), wash 3×. Each is its own dispense–hold–wash cycle; write them out.
- **Nuclei only.** Hoechst alone after fixation — valid for cell count or
  viability-by-nuclei; say that no morphological profile comes from it.
- **Live-cell imaging.** A poor fit: cells cannot be held at 37 °C on the microscope
  (`lab_capabilities.md` §4). Propose fixed timepoints instead.
- **Timepoint series.** One plate group per timepoint, each fixed at its own time, all
  stained and imaged together; state that only the *fixation* times differ.
- **Dose–response.** Layer §2 on top of `compound_treatment.md`: dose by acoustic transfer,
  incubate, then the fix–stain–image block unchanged.
- **Spheroids / organoids.** Same recipe, gentler handling: spin-based or residual-volume
  washes throughout, and the upper end of every incubation.

---

## 5. Pitfalls to design out

- **Fixing before the live-cell stain** — unrecoverable. A panel with MitoTracker takes
  step 2, on live cells.
- **A long open hold** — wet, unlidded plates evaporate edge-first. Holds happen lidded, in
  the incubator.
- **Skipping the wash after detergent or stain** — residual Triton strips the next stain;
  residual dye is background in every well.
- **Aspirating to dryness** — cells lift and the well is lost.
- **Sealing too early** — nothing here can un-seal a plate.
- **Light exposure after staining** — stained plates hold in the dark.
- **Inconsistent timing across plates.** With one washer, plate 8 is handled well after
  plate 1. Tight, equal exposure → keep the group small and say so in *Timing constraints*;
  the scheduler cannot make eight plates simultaneous.
- **PFA and Triton waste** — hazardous handling and disposal are a person's job; put them in
  the brief as a manual step.
