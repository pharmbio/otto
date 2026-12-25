# Groups, controls and replicates — turning an intent into a layout

"Test three drugs on my cells" is not yet an experiment. Turn it into named plate groups
with controls and replicates — the part of the brief `protocol_generating` depends on most.

## Contents

- **1.** Plate level vs. well level — which one you own
- **2.** Naming groups
- **3.** Controls — propose them, always
- **4.** Replicates — technical, plate, biological
- **5.** Position effects and randomisation
- **6.** What to write in the brief

---

## 1. Two levels of layout — know which one you own

| Level | Decides | Lives in | Do you design it? |
| --- | --- | --- | --- |
| **Plate level** | How many plates, and which get a *different sequence of operations* | The process file, from your brief | **Yes** — this is what the brief carries. |
| **Well level** | Which well gets which compound, dose or replicate | The Echo **transfer map** (a CSV you generate), or the dispenser's named protocol | **Yes, but not in the brief.** For an acoustic run it goes in the transfer map (`SKILL.md` §6.1); inside a dispense protocol it is not yours at all. Either way it is not expressible in the process file. |

This distinction decides how many plates you need. Two conditions applied by **acoustic
transfer** can share wells of the *same* plate — one plate, one sequence. Two conditions
needing **different operations** (an extra wash, fixing 24 h later, a different imaging
protocol) must be **different plate groups**.

Before laying anything out, ask: *do these conditions differ in what happens to the plate,
or only in what is in the wells?*

- Only in the wells → one group; say in the brief that per-well assignment comes from the
  transfer map / dispense protocol.
- In the operations → separate, named groups.

State this reasoning in the brief in one line. It is what a reviewer most often disagrees
with, and it is cheap to correct before the run.

---

## 2. Naming groups

Give every group a short name and use it verbatim in every step:

> **Plates (6 total, 384-well):**
> - `vehicle` (1 plate) — cells + DMSO only, matched to the highest compound DMSO %.
> - `positive` (1 plate) — cells + reference compound at its known effective dose.
> - `treated` (3 plates) — cells + test compounds, doses per the transfer map.
> - `unstained` (1 plate) — cells, no stain; imaging background control.

Then write the procedure per group ("all groups", "`treated` and `positive` only"). A step
whose group is ambiguous is the most common cause of a wrong run.

- **Every plate belongs to exactly one group**; counts must sum to the total.
- **Name by scientific role**, not position (`vehicle`, not `plate_1`) — positions and slots
  are not yours.
- Reuse the human's own physical labels or barcodes where they exist.
- For **Echo runs**, the source/destination split is itself a grouping: the two get
  completely different operations (`compound_treatment.md`).

---

## 3. Controls — propose them, always

A control the human did not ask for is worth proposing; a missing control is a wasted run.
Propose what the assay needs and justify each in one clause:

| Control | When | Why |
| --- | --- | --- |
| **Untreated / medium only** | Any perturbation experiment | The biological baseline. |
| **Vehicle (DMSO) control** | Any compound dosed from DMSO | Separates solvent effect from compound effect. Match the **highest** DMSO % used on any treated plate. |
| **Positive control** | Any assay claiming an effect | Proves the assay worked that day. Without it, "no effect" is uninterpretable. |
| **Unstained / no-dye** | Fluorescence imaging | Measures autofluorescence and background. |
| **Single-stain** | Multiplexed fluorescence | Needed to quantify channel bleed-through; skip for a standard validated panel. |
| **Cell-free / medium-only wells** | Any imaging assay | Catches contamination and dispenser carry-over. |
| **Infected/perturbed, untreated** | Infection or disease-model work | The "disease" arm; without it, drug effect has no reference. Note biosafety implications as a manual step if relevant. |

The human explicitly declines a control → record it under *Assumptions* as their choice.
Never quietly reinstate it, never quietly drop it.

---

## 4. Replicates

- **Technical replicates** (same sample, multiple wells) are cheap and belong at the **well**
  level — from the transfer map or plate map, not from more plates. Propose ≥ 3 wells per
  condition for imaging assays.
- **Plate replicates** cost a full plate of instrument time, and are what you need when the
  *plate* is the unit of variation (one plate per drug, one per timepoint). Say which of the
  two you mean; they are not interchangeable.
- **Biological replicates** (independent cultures/passages) usually mean *separate runs on
  separate days*. Asked for these → say plainly that it is N runs of the same protocol, not
  N plates in one run.
- More replicates means more plates queueing for one washer inside any timed window
  (`lab_capabilities.md` §2). Tight window + many replicates → propose batches.

---

## 5. Position effects and randomisation

- **Edge effects are real.** Outer wells of a 384-well plate evaporate faster and behave
  differently. Two mitigations worth proposing: leave the outermost ring unused (buffer
  wells), or put every condition in both edge and interior wells.
- **Never put one condition in one column and its control in another** — a plate gradient
  then looks exactly like a treatment effect. Interleave or randomise across the plate.
- **Randomise at the well level in the transfer map** — the file you generate — and say in
  one line under *Plates* that you did. The process file cannot randomise.
- **Batch/run order matters.** With serial devices, a slow drift (dye ageing, temperature)
  can track run order. Note that groups should be interleaved in the batch rather than run
  group by group — the scheduler picks the order, so this is a note, not an instruction to
  the machine.
- **One plate = one condition-set only when the operations differ** (§1); otherwise the
  plate itself becomes a confounder.

---

## 6. What to write in the brief

For layout, exactly this — and nothing about slots or devices:

1. **Total plate count** and format.
2. **Each group**: name, plate count, starting well contents (cell line, seeded density if
   known, already-treated or not), and starting location if the human named one.
3. **The well-level story in one or two sentences**, plus where it lives: "doses and
   replicate wells come from the transfer map written for this design — see *Generated
   artifacts*", or "the dispense protocol applies the same reagent to every well".
4. **Which controls are present**, and any the human declined.
5. **What kind of replicate** the counts represent.

Plates start somewhere the human did not state → propose the incubator for live cells, a
hotel for fixed/sealed plates, and tag it.
