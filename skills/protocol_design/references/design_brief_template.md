# The design brief — output contract

Defines the `.md` you write to the output directory. It is the **interface between
`protocol_design` and `protocol_generating`**: that skill reads these headings and nothing
else, so a missing heading is a missing handoff and a renamed one is a section it will not
find.

Write **every** heading, in this order, even when the answer is "none".

## Contents

- **0.** Ownership boundary — which skill decides what (0.1 generated artifacts)
- **1.** Skeleton — every heading, in order
- **2.** Conventions — tags, placeholders, units, group names
- **3.** Worked example — a full brief
- **4.** Before you save

---

## 0. Ownership boundary — the split both skills obey

The two skills share one pipeline and must not share expertise. Unsure whether something
belongs in the brief? This table decides. `protocol_design` writes only the left column;
`protocol_generating` supplies only the right.

| Decision | Owner |
| --- | --- |
| Scientific goal, assay backbone, controls, replicates | `protocol_design` |
| Plate total, plate groups, group names, starting locations | `protocol_design` |
| Reagents, volumes, concentrations, durations, temperatures — in **human units** | `protocol_design` |
| Which **capability** each step needs (wash vs. gentle/spin wash, dispense, acoustic transfer, hold, image, seal, manual step) | `protocol_design` |
| The timing relationships the **science** requires, stated relatively | `protocol_design` |
| Feasibility against the platform, and flagging what it cannot do | `protocol_design` |
| Named protocol strings, barcodes, and any path to a file it did not write | `protocol_design` gives them or leaves a `<... needed: ...>` placeholder; `protocol_generating` never sources one itself |
| **Data artifacts the design implies** — a transfer map above all: writing the file, and every value in it | `protocol_design` (§0.1) |
| **BlueWasher programs** (`.prog`) for spin-based / gentle washes no named protocol covers | `protocol_design`, via the `bluewasher_programming` skill (§0.1) |
| Loading a declared artifact and wiring its path into `process()` | `protocol_generating` |
| Which **device** or pool performs a capability, and which slot | `protocol_generating` |
| Moves between devices, lids on and off, barcode-read kwargs — wherever the human did not ask for one | `protocol_generating` |
| A handling detail the human **explicitly asked for**: a lid state at a point in the run, a named location, a plate that must not move | `protocol_design` quotes it verbatim under *Handling requirements*; `protocol_generating` implements it as given |
| Seconds, step labels, relations, parallelism, device capacities, API signatures | `protocol_generating` |
| Loosening a constraint to reach a feasible schedule | `protocol_generating`, but **only** one the brief did not require — otherwise it returns to `protocol_design` |

Two corollaries. The brief never **invents** a machine, slot, lid or move — noise to the
translator, which inserts its own. And the translator never adds, drops or re-orders science
— a step that maps to nothing here is reported back, not worked around.

The exception that proves the first: when the human **asked for** one of those mechanics, it
becomes a given. It goes under *Handling requirements* as a **state the plate must be in at a
point in the run**, never paraphrased into a *Procedure* step. The reason is asymmetric cost:
the translator defaults every dry step to lidded and picks its own device and slot, so a
handling requirement you leave out is not re-derived downstream — it silently never happens.

**Spelling out the unspoken half of a pair is not inventing** — it is the one derivation this
heading exists for. "Put the lid back on" is only possible if the lid came off, so the brief
carries **both** states, the spoken one `[given]` and its consequence `[entailed]` (§2).
Quoting only the sentence the human happened to say leaves a half-requirement, which the
translator will satisfy by doing nothing at all.

### 0.1 Generated artifacts

Where the design implies a **data file the process file will read** — an Echo transfer map
above all — `protocol_design` writes that file as a sibling of the brief and declares it
under *Generated artifacts*. `protocol_generating` then loads the declared path instead of
stopping on a placeholder.

Each artifact carries one of two tags, and the difference is load-bearing:

- `[generated]` — written and **complete**: every value is either designed (compounds, wells,
  volumes, doses) or given by the human. `protocol_generating` uses the path as it stands.
- `[generated, provisional: <what is missing>]` — structure right, but a **lab-local** value
  inside is unknown; plate barcodes are the usual case. `protocol_generating` uses everything
  the file does carry and hoists the rest to a TODO constant, exactly as for a
  `<... needed: ...>` placeholder. Say precisely what is missing, so it knows what it may
  still rely on.

The rule against inventing lab-local strings (SKILL.md §3.1) applies *inside* an artifact,
and matters more there: a plausible barcode in a CSV looks real and binds the run to the wrong
plate, where a placeholder in prose would have stopped it. Design the file's science; leave
its lab-local cells empty and say so in the tag.

**A BlueWasher program** is an artifact too: a `.prog` file whose **program name** (the file
stem) is what the process file passes to `run_protocol(protocol=...)`. Its bullet names the
program, says what it does, and gives the linter status and the estimated duration;
`[generated, provisional: input channel for PBS]` when a channel token is still open. The
same step in *Procedure* says "Protocol: BlueWasher program `<name>` `[generated]`", and
*Manual steps* carries the deployment of the program to the washer and the balance plate
(`bluewasher_programming` SKILL.md §5).

Declare an artifact with the **absolute** path `prepare_output_path` returned — the process
file embeds it in a `read_csv`. It points inside this conversation's output folder, so a run
on another machine needs the file to travel with it; note that under *Open questions* when it
applies.

---

## 1. Skeleton

```markdown
# <Experiment title>

## Goal
One or two sentences: what is measured, on what biology, to answer what question.

## Plates
Total count and plate format, then one bullet per group:
- `<group_name>` (N plates) — well contents at the start; starting location.

One or two sentences on the well-level design and where it lives (transfer map,
dispense protocol) — see experimental_layout.md §1.

## Generated artifacts
Data files you wrote for this design that the process file must read — one bullet
each: the absolute path, what it contains, and `[generated]` or
`[generated, provisional: ...]` (§0.1). "none" if none.

## Procedure
Numbered steps, one physical operation each, in order. Every step states:
which group(s), the capability, the reagent, volume per well, duration, temperature,
and the named protocol if one is known. Loops written out ("repeat 3×").

## Timing constraints
Relative relationships only ("wash 20–21 min after that plate's fix"). "none" if none.

## Handling requirements
The handling **states** the human pinned — one bullet per state, each naming *what state*,
*which plate*, and *at which point*, with the human's own words quoted after it:

- `test_plate` — lid **off** while it is in the incubator `[entailed]` — from "moves it
  back to hotel2 putting the lid back on": the lid can only go back on if it came off.
- `test_plate` — lid **back on** when it returns to hotel2 `[given]`.

Not a transcript of the request. No timing (that is *Timing constraints*), no operations
(that is *Procedure*), no sentence fragments that state nothing about a plate's state —
"waits 30 seconds" and "moves a lidded plate into cytomat1" are a duration and a move,
not handling states. Where the human's words imply a **pair** (off → on), write both
halves, the unspoken one tagged `[entailed]` (§2). Invent nothing beyond that entailment;
propose nothing. "none" if none — the normal case for a scientific assay.

## Manual steps
Anything a person must do or confirm, including runtime branches. "none" if none.

## Identity / barcodes
Whether barcodes are read/verified, and any given barcode strings. "none" if not needed.

## Endpoint
Per group: final physical state and where the plate should end up.

## Assumptions
Every value you filled in, one per line, with where it came from.

## Needs from you
What is still missing, **grouped so the human can answer in one short reply** — all
the protocol names as a single entry with a line per step, all the barcodes as
another. Never one bullet per string. "none" if none.

## Open questions
Non-blocking confirmations and possible infeasibilities. "none" if none.
```

---

## 2. Conventions inside the brief

**Tag every value**, inline next to it, never in a separate table:

- `[given]` — the human said it, or a reference documents it for this lab;
- `[entailed]` — the **mechanical other half** of something given, not a proposal: a lid
  cannot go back on unless it came off. Only for that; binding downstream exactly like
  `[given]`, and visible so the human can correct the reading;
- `[proposed]` — you filled it from domain knowledge, and the human may override;
- `[generated]` / `[generated, provisional: ...]` — a data file you wrote (§0.1);
- `<... needed: ...>` — a lab-local string you must not invent (SKILL.md §3.1).

> 4. **All groups** — fix: dispense 60 µL/well 4 % PFA `[proposed]`, then hold
>    20 min at 37 °C `[proposed]`. Protocol:
>    `<protocol name needed: 60 µL/well 4 % PFA dispense>`.

**Placeholders are load-bearing** — `<protocol name needed: what the step must do>`,
`<barcodes needed: 1 source plate, 6 destination plates>`, `<dose needed: reference compound
and concentration>`. `protocol_generating` writes each into the process file as a visible TODO
constant instead of guessing, so the file is finished and validated with only the strings left
to fill.

**Human units.** min, h, °C, µL, µM, nM, nL. Never bare seconds, never a clock time.

**Group names are identifiers** — the same string in *Plates*, *Procedure* and *Endpoint*:
`vehicle`, `treated`, `source_plates`, not "the second batch".

**One operation per step.** "Wash 2× with PBS, then dispense 60 µL Triton" is two steps; each
becomes its own scheduled operation.

**No machines, no slots, no parallelism, no moves, no lids of your own invention** (SKILL.md
§4) — unless the human asked for one, in which case it is quoted verbatim under *Handling
requirements* and nowhere else.

---

## 3. Worked example

Illustrative. Note that **every** protocol name is a placeholder: this lab has no registry, so
unless the human supplied one, a placeholder is what you write (`lab_capabilities.md` §3). A
brief full of them is normal, not a failure.

```markdown
# Cell Painting drug efficacy — Vero E6, 3 compounds

## Goal
Measure the morphological effect of three test compounds on Vero E6 cells by Cell
Painting, against vehicle and reference controls, to rank the compounds for
follow-up.

## Plates
6 plates total, 384-well flat clear-bottom `[proposed]`.

- `vehicle` (1 plate) — Vero E6, seeded and in medium `[given]`; DMSO only, matched
  to 0.2 % `[proposed]`. Starts in the incubator `[proposed]`.
- `reference` (1 plate) — Vero E6; reference compound at its known effective dose
  `<dose needed: reference compound and concentration>`. Starts in the incubator.
- `treated` (3 plates) — Vero E6; the three test compounds, 8 half-log doses,
  3 replicate wells each `[proposed]`. Starts in the incubator.
- `unstained` (1 plate) — Vero E6, no stain; imaging background control `[proposed]`.
  Starts in the incubator.

Well-level design (which compound, dose and replicate well, plus randomised dose
positions and DMSO back-fill) comes from the acoustic transfer map written for this
design — see *Generated artifacts*. Outer ring left as buffer wells `[proposed]`.

## Generated artifacts
- `/…/outputs/<conversation>/protocol_designs/cell_painting_vero_e6_transfer_map.csv`
  `[generated, provisional: source and destination plate barcodes]` — 3 compounds ×
  8 half-log doses from a 10 mM source × 3 replicate wells, DMSO back-filled to
  100 nL/well, dose positions randomised across each plate. Every column is filled
  except `Source plate` and `Destination plate`, which stay empty until the barcodes
  under *Needs from you* arrive.

## Procedure
1. **`vehicle`, `reference`, `treated`** — acoustic transfer from the compound source
   plate into each destination plate, per the transfer map; 100 nL/well total
   `[proposed]`, giving ≤ 20 µM and 0.2 % DMSO `[proposed]`.
2. **`vehicle`, `reference`, `treated`, `unstained`** — hold 48 h at 37 °C
   `[proposed]` (compound exposure).
3. **All groups except `unstained`** — live-cell mitochondrial stain: dispense
   MitoTracker Deep Red to ~500 nM in medium `[proposed]`, hold 30 min at 37 °C
   `[proposed]`. Protocol: `<protocol name needed: MitoTracker dispense in medium>`.
4. **All groups** — wash 1× PBS, leaving ~20 µL/well `[proposed]`.
   Protocol: `<protocol name needed: 1× PBS wash, leaves ~20 µL/well>`.
5. **All groups** — fix: dispense 60 µL/well 4 % PFA `[proposed]`, hold 20 min at
   37 °C `[proposed]`. Protocol:
   `<protocol name needed: 60 µL/well 4 % PFA dispense>`, preceded by
   `<protocol name needed: prime the PFA channel>`.
6–8. **All groups** — wash 2× PBS; permeabilise with 60 µL/well 0.1 % Triton X-100,
   hold 20 min at 37 °C; wash 1× PBS `[proposed]`. Same pattern as steps 4–5 — one
   operation per step, each with its own `<protocol name needed: ...>`.
9. **All groups except `unstained`** — stain: dispense 20 µL/well of the five-dye
   post-fix mix `[proposed]`, hold 20 min at 37 °C in the dark `[proposed]`.
   Protocol: `<protocol name needed: 20 µL/well post-fix stain mix dispense>`,
   preceded by `<protocol name needed: prime/mix the stain channel>`.
10. **All groups** — wash 3× PBS, leaving ~20 µL/well `[proposed]`; never aspirate to
    dryness. Protocol: `<protocol name needed: 3× PBS final wash, leaves ~20 µL>`.
11. **All groups** — seal each plate `[proposed]` (evaporation control; irreversible).
12. **All groups** — image each plate, 5 channels, ~45 min/plate `[proposed]`.
    Protocol: `<protocol name needed: 5-channel Cell Painting acquisition>`.

## Timing constraints
- Step 5 (fix) starts within 5 min of step 4 (wash) for each plate `[proposed]` —
  the wells must not sit open.
- Steps 4–10 keep the same order and hold durations for every plate, so profiles stay
  comparable `[proposed]`.
- No timed gap is required between fixation and imaging: fixed, sealed plates are
  stable `[proposed]`.

## Handling requirements
none

## Manual steps
- Prepare and barcode the compound source plate before the run `[given]` —
  outside the platform.
- PFA and Triton waste handling and disposal `[proposed]`.

## Identity / barcodes
Read the barcode of every plate on first handling `[proposed]`. Source and
destination barcodes must match the transfer map:
`<barcodes needed: 1 source plate, 6 destination plates>`.

## Endpoint
- `vehicle`, `reference`, `treated`, `unstained` — fixed, stained, sealed and imaged;
  parked in a hotel afterwards `[proposed]`.
- Compound source plate — returned to cold storage, unwashed and unsealed
  `[proposed]`.

## Assumptions
- 384-well flat clear-bottom plates; 50 µL/well medium `[proposed]` — every volume and
  dose figure depends on this.
- 10 mM compound source in DMSO `[proposed]`; 48 h exposure `[proposed]`, standard for
  Cell Painting profiling.
- 20 min holds at 37 °C for fix / permeabilise / stain `[proposed]`, following this
  lab's existing cell-painting runs.
- Cells arrive already seeded and in medium `[given]`.

## Needs from you
- The barcodes of the source plate and the 6 destination plates, to complete the
  generated transfer map.
- The reference compound and its effective dose.
- The protocol names for every wash, dispense, prime and imaging step above — ten of
  them, none guessable.
- Confirmation that the stain-mix protocol dispenses the five post-fix dyes, and that
  the mitochondrial channel needs its separate live-cell step.

## Open questions
- Is 48 h the intended exposure, or is a shorter acute timepoint wanted too? A second
  timepoint means one extra plate group.
- Six plates × ~45 min on two microscopes is ~2.5 h of imaging; if that is too long,
  split the imaging into two runs.
```

---

## 4. Before you save

Run the self-check in `SKILL.md` §7 — it covers every requirement above, plus the headings in
§1, the tags in §2, and the artifact rules in §0.1.
