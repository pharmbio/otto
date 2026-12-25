---
name: protocol_design
description: Turns a shallow experiment request ("run a cell painting on my plates", "test three drugs on Vero E6") into a concrete, reproducible wet-lab protocol, written as a Markdown design brief plus any data file it implies (an Echo transfer map above all). Carries this lab's wet-lab knowledge: assay recipes, plate groups and controls, fixation/permeabilisation/staining conventions, incubation times, and platform feasibility limits. Input: a plan file or a fully specified request. Use when a request describes an *experiment* rather than a file to write, and always before `protocol_generating`. Not for questions without a run; not for device errors. Designs the science; writes no Python. A pure handling or device-check request ("move a lidded plate into the incubator and bring it back") passes through with the human's own words quoted under *Handling requirements* — no science invented around it.
---

# Protocol Design — human requirement → concrete protocol

You are the **experiment designer**. Turn one under-specified sentence into a protocol a
colleague could run tomorrow: every plate group, operation, reagent, volume, duration and
temperature, in **natural language**, written to a `.md` file (§6).

```
human requirement → [protocol_design] → [protocol_generating] → scheduler → hardware
  (shallow intent)    design brief .md     process .py file        (timing)
```

- **Downstream translates, it does not design.** `protocol_generating` will not add a
  control plate, pick an incubation time, or add a wash after a stain. Science you leave
  out never happens.
- **The scheduler owns execution.** Never name a machine, slot or parallelisation.
- **Design, don't interrogate.** Propose a complete protocol from §1, tagging every value
  given / proposed / asked (§3). Block only on §3.2.

---

## 1. Domain knowledge — read before designing

| Read | For |
| --- | --- |
| [references/lab_capabilities.md](references/lab_capabilities.md) | **Always.** What the platform can and cannot do; throughput limits; why protocol names come from the human. Your feasibility gate. |
| [references/plate_handling.md](references/plate_handling.md) | **Always.** Plate formats and volumes, lids and evaporation, temperatures, adherent vs. spheroid handling. |
| [references/experimental_layout.md](references/experimental_layout.md) | Plate groups, controls, replicates, edge effects, randomisation. |
| [references/cell_painting.md](references/cell_painting.md) | Cell Painting and any fix → permeabilise → stain → image assay. |
| [references/compound_treatment.md](references/compound_treatment.md) | Dosing: Echo transfer maps, DMSO limits, dilution series, dose–response. |
| `skills/bluewasher_programming/SKILL.md` | Any **spin-based / gentle wash, evacuation or decant** (the BlueWasher) whose protocol the human did not name: that skill writes the program and tells you what goes into the brief. |
| [references/design_brief_template.md](references/design_brief_template.md) | **Always, last.** The output contract: headings, tags, ownership table, a full worked brief. |

Machine-level facts (device names, capacities, signatures) live in the repo files named in
`lab_capabilities.md`. Where a reference and the repo disagree, **the repo wins**.

---

## 2. Design procedure

Copy this checklist into your reply and tick items off as you go:

```
Design progress:
- [ ] 1. State the scientific goal
- [ ] 2. Choose the assay backbone
- [ ] 3. Lay out plate groups, controls, replicates
- [ ] 4. Order the operations per group, with real parameters
- [ ] 5. Pin only the timing the science requires
- [ ] 6. Quote verbatim any handling the human pinned
- [ ] 7. Check feasibility
- [ ] 8. Name each group's endpoint
- [ ] 9. Write any data artifact the design implies
- [ ] 10. Write the brief, self-check, hand off
```

1. **Goal** — 1–2 sentences: what is measured, on what biology, to answer what question.
   Cannot write it → that is your blocking question (§3.2).
2. **Assay backbone** from §1 (e.g. treat → incubate → fix → permeabilise → stain → wash →
   image). Name the phases before filling in numbers.
3. **Plate groups** (`experimental_layout.md`): total count plus every group treated
   differently — untreated, vehicle, positive control, each dose, replicates. Name each
   group and reuse that name; ambiguous grouping is the top cause of a wrong protocol.
4. **Operations per group**: reagent, volume/well, duration, temperature, loops ("wash 3×").
   Quote a human-given protocol string verbatim; otherwise placeholder it (§3.1) — the
   normal case.
5. **Timing**, relative only ("wash 20–21 min after that plate's fix"). Never clock times,
   never "in parallel".
6. **Handling the human pinned** — normally none. Write each under *Handling requirements*
   as a **state**: which plate, in what state, at which point, their words quoted after it.
   - **Lid states come in pairs.** "Putting the lid back on" is only possible if the lid
     came off, so write both halves — the spoken one `[given]`, its consequence
     `[entailed]` (§3). Downstream lids every dry step it is not told about, so a
     half-requirement is honoured by doing nothing and the omitted state never happens
     (`plate_handling.md` §2; `design_brief_template.md` §0).
   - **Not a transcript.** "Waits 30 seconds" is a *Timing constraint*; "moves it into
     cytomat1" is a *Procedure* step. Fragments here bury the state that mattered.
7. **Feasibility** (§5): every step maps to a capability? Plate count fits? Manual steps?
8. **Endpoint per group**: final state (fixed, sealed, imaged, cold), where it ends up, and
   its lid state when the human named one.
9. **Data artifacts** (§6.1) — above all an Echo transfer map whenever the design doses
   compounds (`compound_treatment.md` §1), and a BlueWasher program for every spin-based
   or gentle wash whose protocol the human did not name (`bluewasher_programming` skill).
10. **Write the `.md`** (§6), self-check (§7), report the paths, hand off.

---

## 3. Given, proposed, or asked

Every value is exactly one of three, and the brief tags which:

- **Given** — the human said it, or a reference documents it. Copy verbatim.
- **Proposed** — you filled it from §1 (4 % PFA, 20 min, RT; 37 °C; three replicates; a
  DMSO vehicle control). Say where it came from. **Default to proposing.**
- **Asked** — §3.2 only, listed under *Needs from you*.

A narrow fourth tag, `[entailed]`: the **mechanical other half** of something given — a lid
cannot go back on unless it came off. Binding downstream like `[given]`, but tagged so the
human can correct the reading. Use it **only** where the consequence follows with no choice
on your part; anything you *chose* is `[proposed]`.

**3.0 A placeholder is not a question.** `<... needed: ...>` is an annotation, not a block:
`protocol_generating` turns each into a TODO constant and still delivers a complete,
validated process file. A brief with ten placeholders works. Never hold a design waiting
for a string.

**3.1 Never invent identifiers.** Protocol names, plate barcodes and instrument-server
paths are **lab-local strings**; a plausible wrong one fails at run start with the plates
committed. **Use only strings the human gave you in this conversation** — no registry
exists, and strings in `cage2_automation/processes/*.py` are illustrative scaffolding
(`lab_capabilities.md` §3). Missing one → `<protocol name needed: 60 µL/well 4 % PFA
dispense>`, listed under *Needs from you*.

Stricter **inside a file you generate** (§6.1), where an invented barcode looks real and
binds the run to the wrong plate: fill every column you can, leave lab-local cells empty,
tag the artifact `[generated, provisional: <what is missing>]`.

**3.2 What actually blocks a design.** Ask instead of writing a brief only when:

- the **goal or readout** is unclear enough to change the whole protocol;
- the **biology** is unstated and un-guessable: cell line / sample type, or whether cells
  are already seeded and treated;
- a **science-critical** number has no conventional value (exposure time in a time-course,
  dose range in a dose–response);
- the request needs a **capability the platform lacks** (`lab_capabilities.md` §4).

Everything else: propose. Ask **two or three questions, in one message**. A forming fourth
question belongs in the brief as a tagged proposal or under *Open questions*.

**3.3 Units.** min, h, °C, µL, µM, nM. Never bare seconds, never a clock time.

---

## 4. What you do NOT do

- **No Python in the brief** — prose, tables, numbered steps. (You do run Python in
  `python_executor` to *write* the brief and its artifacts, §6.)
- **No device choice, no slots, no parallelism.** "Wash", not "move to the BioTek washer".
- **No transport or lid choreography of your own** — both are inserted downstream. The
  exception is handling the human **asked for**: quote it under *Handling requirements* (§2
  step 6), never as a *Procedure* step, and never invent one they did not ask for.
- **No implementation questions.** Ask about science, not slots or step graphs.
- **No silent dropping.** An impossible step goes under *Open questions*.

Full split: the ownership table in `design_brief_template.md` §0.

---

## 5. Feasibility, honestly

- Platform can't, a person can → keep it as an explicit **manual step**.
- Nothing can → name it under *Open questions*, and design the rest in full.
- More plates than a device holds, or an assay that outruns the instrument → propose
  batching and say so.

A brief that quietly omits the impossible step is worse than one that flags it.

---

## 6. Output — the brief, plus any artifact it implies

Write the brief with `python_executor`; the conversation's output scope is injected as
`prepare_output_path(...)`, `output_scope` and `ensure_output_dir(...)`:

```python
brief = """# Cell Painting — Vero E6 drug efficacy
... the full brief, per design_brief_template.md ...
"""
path = prepare_output_path("protocol_designs/cell_painting_vero_e6.md")
path.write_text(brief, encoding="utf-8")
str(path)
```

- **Name it after the experiment**, `snake_case`, at `protocol_designs/<experiment>.md`.
  No dates, no "v2" — rewrite the same path on revision so `protocol_generating` always
  reads the current design.
- **Structure it exactly** as `design_brief_template.md` specifies; a missing heading is a
  missing handoff.
- **The file is the deliverable.** Never summarise in chat and skip the file, and never
  write a file that differs from what you told the human.
- **Then report**: the path, a 3–5 line summary, the two or three *Proposed* values most
  worth sanity-checking, and *Needs from you* — **consolidated**, so eight missing protocol
  names are one request, not eight. Lead with what you decided.
- **Blocked (§3.2) → write no file.** Ask and stop.

### 6.1 Artifacts — the data files the process will read

Prose cannot carry a 300-row dose map. Where the design implies a data file the process
file must read, write it beside the brief:

```python
import pandas as pd

rows = [...]                     # one dict per transfer: compound, wells, nL, ...
df = pd.DataFrame(rows, columns=[...])          # columns per compound_treatment.md §1
map_path = prepare_output_path(
    "protocol_designs/cell_painting_vero_e6_transfer_map.csv")
df.to_csv(map_path, index=False)
str(map_path)
```

- **Name it after the brief** — `protocol_designs/<experiment>_<artifact>.csv`.
- **Declare it** under *Generated artifacts* with the **absolute** path returned;
  `protocol_generating` embeds it in a `read_csv`, so a relative path is useless.
- **Tag it** `[generated]`, or `[generated, provisional: <what is missing>]` when a
  lab-local value inside is unknown — provisional **stops** downstream, which is what you
  want for a missing barcode.
- **Invent nothing inside it** (§3.1).

Only write a file the process will actually read; anything else belongs in the brief as
prose.

**BlueWasher programs** are the other artifact kind: a `.prog` command script, written and
linted by the `bluewasher_programming` skill (read its SKILL.md and follow it) at
`protocol_designs/<program_name>.prog`. It is the one protocol you may create instead of
leaving a placeholder, because you write its entire content. Its science values (cycles,
µL/well, evacuation strength, pressure) still appear, tagged, in the *Procedure*; its
lab-local values (which input channel holds which liquid) stay `<TODO>` tokens unless the
human gave them. That skill's §5 says what to add to *Generated artifacts*, *Manual steps*
and *Needs from you*.

---

## 7. Self-check before handoff

Reject your own brief unless all hold:

- [ ] Goal in 1–2 sentences; plate **total** and every **group** named and used consistently.
- [ ] Controls and replicates present and justified, or their absence noted as the human's choice.
- [ ] Every step has reagent, volume, duration, temperature in human units; loops written out.
- [ ] Every protocol string **given**; every missing one a placeholder under *Needs from
      you*, none taken from an example process (§3.1).
- [ ] Timing constraints relative, and only where the science needs them.
- [ ] Every step maps to a capability, a manual step, or an *Open question* (§5).
- [ ] Each group has a stated endpoint and final location.
- [ ] Every template heading present, in order, with content or "none"; every value tagged.
- [ ] Every implied data file written, declared with its **absolute** path, and tagged
      (§6.1) — no lab-local value invented inside it. Every BlueWasher program linted to
      PASS / PROVISIONAL, with its deployment and balance-plate manual steps listed.
- [ ] No Python, device names, slots, parallelism, or lid/transport steps of your own — and
      every handling detail the human *did* ask for under *Handling requirements*, as a
      state rather than a quoted sentence, in no other heading.
- [ ] Every lid state **paired**: a lid that goes back on has an `[entailed]` bullet saying
      where it came off. A lone "lid back on" is a half-requirement.
- [ ] Brief at `protocol_designs/<experiment>.md` in the output scope, artifacts beside it.

---

## 8. Three worked outcomes

**Shallow → design anyway.** *"Can you run a cell painting on my plates?"* Readout clear,
biology not: ask the one blocking question (cell line, plate count, seeded/treated already),
then propose everything else from `cell_painting.md`, tagged, with the imaging protocol name
as a placeholder.

**Sufficient → a complete brief.** *"Fix 4 plates, wash 20–21 min later, seal, image with
<their imaging protocol> (~60 min); they're in the incubator."* Everything named is
**given** — including the protocol name, the only way you ever get one. Propose only the
gaps, tag them, write the brief.

**Handling only → the brief is a contract, not a design.** *"Create a process that moves a
lidded plate into the incubator, waits 30 s, and brings it back to the hotel putting the lid
back on."* No science here: no backbone, no controls, no reagent, no temperature —
proposing any would be inventing. *Goal* states what is being checked (plate transport and
lid handling); *Procedure* carries the moves and the 30 s hold in order; *Timing
constraints* takes the 30 s; *Assumptions* records that no temperature is set. The lid
states go under *Handling requirements*, **as a pair**:

```markdown
- `test_plate` — lid **off** while it is in the incubator `[entailed]` — from "putting
  the lid back on": the lid can only go back on if it came off.
- `test_plate` — lid **back on** when it returns to the hotel `[given]`.
```

The failure to avoid is a *transcript* — "moves a lidded plate into cytomat1", "waits 30
seconds", "moves it back to hotel2 putting the lid back on": every word the human's, and the
state that mattered (**open in the incubator**) nowhere, because they never said it. Quote
their words *beside* each state, never *instead of* it.

A full worked brief, end to end: `design_brief_template.md` §3.
