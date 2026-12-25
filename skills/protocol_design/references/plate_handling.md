# Plates, volumes and cell handling — the conventions that bite

The wet-lab facts that make a protocol work or fail here. Read for every design: these are
the *Proposed* defaults you fill gaps with, each cheap for the human to correct.

---

## 1. Plate formats and working volumes

| Format | Working volume/well | Notes |
| --- | --- | --- |
| **384-well, flat clear bottom** | 25–80 µL (max ~100 µL) | The imaging workhorse. The lab's dispense protocols add 60 µL/well and 20 µL/well of stain over washes leaving 11–20 µL residual — those numbers only add up in 384-well. |
| **96-well, flat clear bottom** | 100–200 µL (max ~300 µL) | More medium per well, so more forgiving of evaporation; fewer conditions per plate. |
| **384PP polypropylene** | Echo **source** plates only | Compound stocks in DMSO. Never wash, fix, stain, seal or image a PP plate. Echo labware-type strings are set downstream — keep them out of the brief. |

- **Add-on-top is the norm.** Steps dispense onto a residual volume, not into a dry well.
  Give both numbers whenever they matter — what the wash leaves, what the next step adds —
  and check the sum against the max.
- **Never let an imaging plate overflow**: cross-well contamination ruins the plate,
  unrecoverably.
- **State the format in the brief.** Unstated → propose 384-well and tag it; the format
  changes every volume downstream.

---

## 2. Lids, evaporation and open time

- Plates live **lidded by default**, unlidded for wet, open steps (wash, dispense, acoustic
  transfer), re-lidded straight after. You do not write lid steps; you *do* design so they
  are few and consecutive.
- **A lid state the human asked for is design input, not choreography.** "Hold it with the
  lid off", "leave it open 10 min", "put the lid back on at the end", a lidding check — the
  platform can open or close a lid anywhere, wet device or not, so this is a requirement.
  State it under *Handling requirements* (`design_brief_template.md` §1) as a lid **state**
  at a point in the run, their words beside it; never paraphrased into a *Procedure* step, never dropped because plates
  "live lidded". **Pairs:** write the unspoken half too, tagged `[entailed]` (SKILL.md §3).
- **Evaporation kills edge wells** — an open 384-well plate at RT loses meaningful volume
  within tens of minutes, edges first. Keep deliberate open holds under ~10 min; prefer a
  lidded incubator hold over "leave it on the deck". An open hold the human **asked for** is
  theirs to keep: raise the evaporation risk under *Open questions* rather than quietly
  closing the lid on them.
- **Never chain open steps across a long hold.** Wash → dispense → re-lid → incubate, not
  wash → *wait 30 min* → dispense.

---

## 3. Temperature and time out of the incubator

- **37 °C** for mammalian culture holds — the default to propose.
- **Room temperature (~22 °C)** is the deck, a hotel, or wash/dispense/image. Never ask for
  a 22 °C incubator hold when you mean a hotel park.
- **Cold** is the fridge (~4 °C), a passive shelf with no settable temperature: for a
  finished, sealed plate, not for controlled cold incubation.
- **Live cells tolerate ~20–30 min out of the incubator** before pH, temperature and CO₂
  drift the biology. Design live-cell steps as short bursts between holds. Fixed plates are
  patient — why imaging belongs after fixing whenever the science allows.
- Incubators are the only controlled atmosphere: cells held at 37 °C *while* something is
  done to them for an hour does not fit this cage2_automation (`lab_capabilities.md` §4).

---

## 4. Adherent cells, spheroids, and gentle handling

- **Adherent monolayers** survive normal plate washing — the standard case.
- **Spheroids, loosely adherent or suspension samples** can be aspirated out of the well by
  an ordinary washer. The mitigation is wash protocols that **leave a residual volume**, so
  the aspirator never reaches the bottom (`leaves20ul`, `leaves11ul`).
- The **BlueWasher** has no aspirator tip: it empties wells by spinning them outwards, or by
  a gentle tilt-and-shake decant. That is gentle on **attached** layers, including weakly
  adherent ones (light spin or decant, low dispense pressure with staccato). But it removes
  anything **not attached** together with the liquid, so for suspension cells or free
  spheroids it is only an option if the human confirms the sample stays (e.g. magnetic beads
  on a magnetic carrier). Put that under *Open questions*, never assume it.
- "Spheroids", "organoids", "suspension", "primary cells in low-attachment plates" → state
  that washes must be gentle and residual-volume, and say which removal method suits the
  sample. Never silently reuse a monolayer wash.
- After fixation samples are far more robust; the risky washes are the live ones.

---

## 5. Reagent conventions worth stating explicitly

- **Fixative.** 4 % PFA in PBS, 15–20 min at RT — the imaging standard, and the point of no
  return.
- **Permeabilisation.** 0.1 % Triton X-100 in PBS, 10–20 min at RT, for intracellular dye or
  antibody access. Skip for surface-only stains.
- **Washes.** PBS, 1–3 cycles by what is being removed: 1× after a gentle buffer exchange,
  2–3× after fixative or detergent, always after a stain before imaging.
- **Light-sensitive stains** incubate **in the dark** — say so, and prefer a closed
  incubator over an open bench.
- **Line priming.** Each dispenser channel is primed by its own protocol before its first
  dispense of the run (`lab_capabilities.md` §3). New reagent → name the prime as a step.
- **Blocking / antibodies.** Immunostaining means blocking (typically BSA in PBS, 30–60 min)
  plus separate primary and secondary incubations — extra dispense–hold–wash cycles. Spell
  each out; never compress them into "stain".

---

## 6. Traceability

- **Read barcodes on first handling.** Free, and the only link between a physical plate and
  its data. Propose it by default.
- Human-supplied barcodes are **given strings** — copy verbatim, per plate group, so the run
  can verify it has the right plate. Never invent one.
- Where a group's identity matters downstream (Echo source vs. destination, drug A vs. B),
  name the group exactly as the human names it on the physical plate.
