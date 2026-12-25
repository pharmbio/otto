---
name: protocol_generating
description: Translates a natural-language protocol design brief into a runnable pythonlab process file — one `BasicProcess` subclass written to the task's own output folder — then validates it with the three-layer validator and iterates until it passes. Use after `protocol_design`, whenever the task is to turn a written protocol into a process ("generate the process file", "make this protocol runnable", "write/fix/validate a pythonlab process"), or to repair an existing process against the validator. Translates only: a gap in the brief is reported back, never invented. Not before a brief exists.
---

# Protocol Generating — design brief → pythonlab process file

## 0. Your input is a design brief; your job is translation

`protocol_design` wrote a Markdown brief to the output directory, normally
`protocol_designs/<experiment>.md` (find it via `output_scope` / `written_files`, or ask for
the path). Read it **in full** first. Its headings — *Goal*, *Plates*, *Generated
artifacts*, *Procedure*, *Timing constraints*, *Handling requirements*, *Manual steps*,
*Identity / barcodes*, *Endpoint*, *Assumptions*, *Needs from you*, *Open questions* — are a
contract defined in [references/design_brief_template.md](references/design_brief_template.md).
**Read that file too**: its §0 ownership table says which decisions are the brief's and
which are yours.

```
human requirement → protocol_design → [protocol_generating] → scheduler → hardware
                     design brief .md    process .py file       (timing)
```

The brief owns the science: plate groups, reagents, durations, order, controls. You own the
mapping onto this lab's resources and the mechanics the brief **omits** — transport, lids,
barcodes, device selection, seconds, labels, relations. Where the brief *does* state one —
under *Handling requirements*, or in the human's own words — it is a given you implement,
not a default you may re-decide (§4; `mover.md` §3.2).

Four absolute rules:

- **Never invent a lab-local string — and never stop because one is missing.** Hoist each
  `<... needed: ...>` placeholder to a named constant at the top of `process()`:

  ```python
  FIX_PROTOCOL = "<TODO: 60 µL/well 4 % PFA dispense>"   # placeholder from the brief
  ```

  Safe by construction: the validator never inspects protocol names, and a `<TODO: ...>`
  cannot collide with a real protocol — it fails the orchestrator's prerequisite check at
  process start, before a plate moves. A **plausible invented name** is the danger, since it
  may quietly match the wrong protocol. Finish the file; list every TODO in §8.
- **A declared artifact is a real input, not a guess.** Load each path in *Generated
  artifacts* **verbatim** — never re-derive the data, inline it, or substitute another CSV.
  `[generated, provisional: ...]` means incomplete: use what it carries, hoist the rest to
  TODO constants. It stops you only when the missing value changes your code's **shape**
  (unknown source-plate count blocks the loop; unknown barcodes do not). A **BlueWasher
  program** (`.prog`) is the other artifact kind: its file stem is a real protocol name, so
  write `run_protocol(protocol="<stem>")` (`bluewasher.md` §2). Its `provisional` part (an
  input channel) is filled inside the `.prog`, so it is the one provisional value you do
  **not** hoist to a TODO constant.
- **Never add or drop science.** No extra wash, no changed incubation, no dropped control
  plate. A step mapping to no capability here → stop and report it (§1).
- **Never re-open a decision the brief made.** `[proposed]` values are the human's to
  correct; treat them as given. So is `[entailed]` — the unspoken half of something the
  human did say ("the lid goes back on" entails that it came off), spelled out by
  `protocol_design` precisely so it reaches you. A *Handling requirement* is given the same
  way: even though lids, moves and slots are otherwise yours to choose, a lid state the
  human asked for is theirs, and substituting your default for it is the same class of error
  as dropping a wash.

Brief missing, unreadable, or without a *Procedure* → say so and ask. Never reconstruct a
protocol from chat history.

---

## 0.1 Sources of truth (read before authoring; never guess an API)

- **`cage2_automation/processes/basic_process.py`** — usable resources (§3).
- **`cage2_automation/platform_config.yaml`** — devices and capacities (§3).
- **`cage2_automation/processes/*.py`** — the lab's own process library: working examples, and the
  final word on which method
  forms this lab's installed pythonlab accepts. Read them for **call syntax only**: their
  protocol names and paths are illustrative scaffolding, not real lab values (several pass
  `""` to the live call). Every such string comes from the brief.
- **`references/`** — step vocabulary, scheduling and device rules. Every `references/…`
  link in this file means `skills/protocol_generating/references/…`. Start at
  [device_index.md](references/device_index.md), then the file for each device you touch plus
  [scheduling.md](references/scheduling.md). Two full brief-to-file translations — an assay,
  and a handling-only request whose lid states are the whole content:
  [worked_example.md](references/worked_example.md). `design_brief_template.md` and
  `compound_treatment.md` are owned by `protocol_design` and mirrored here.

---

## 1. What you produce (and what you do NOT)

One Python file in **this task's output folder**, `processes/<name>.py` (§2), containing
one `BasicProcess` subclass that describes the experiment as an **abstract step graph** in
the pythonlab DSL.

You do **not** control hardware, decide execution order / parallelism / device assignment, or
write SiLA / scheduler / wrapper code. A deterministic **scheduler** reads your file and
decides *when* and *on which device* each step runs.

> Your steps declare **per-plate data dependencies**, not a timeline. Independent plates are
> parallelised automatically. Specify *what* happens to each plate, in what order *for that
> plate*.

**Golden rule:** every resource, method, kwarg and device name must already exist. Invent
none. If the experiment needs a capability no resource provides, stop and report it.

---

## 2. Required file structure

Copy `cage2_automation/processes/empty_process.py` from the lab's library. The skeleton is fixed;
fill in these three
methods:

```python
from cage2_automation.processes.basic_process import BasicProcess


class MyProcess(BasicProcess):                 # unique within this task's processes/
    def __init__(self):
        super().__init__(
            num_plates=4,                      # the brief's plate total
            process_name="MyProcess",          # unique; derived from the brief's title
            priority=7,                        # 0 = HIGHEST; default 7
        )

    def init_service_resources(self):
        super().init_service_resources()       # ALWAYS call super() first
        for i, cont in enumerate(self.containers):
            cont.set_start_position(self.hotel1, i)   # per the brief's start locations

    def process(self):
        ...                                    # the recipe (§4)
```

Override `create_resources` (calling `super()` first) **only** to tag plates before the run —
partition groups, set `plate.kwargs[...]`, set `plate.lidded`. The brief's plate groups
become named slices, keeping the brief's names so file and brief read side by side:

```python
def create_resources(self):
    super().create_resources()
    self.vehicle = self.containers[:1]
    self.reference = self.containers[1:2]
    self.treated = self.containers[2:5]
```

**Where the file goes.** Into **this task's own output folder**, under `processes/`, with
`prepare_output_path(...)` — the same helper that writes the brief and the washer programs.
The process file is this task's product: it belongs beside the brief it came from, and two
tasks can each hold a `wash.py` without overwriting one another.

```python
process_path = prepare_output_path("processes/my_process.py")   # snake_case, after the brief
process_path.write_text(process_code, encoding="utf-8")
str(process_path)   # report this path, and validate this same path (§7)
```

Do **not** write into `cage2_automation/processes/`. That is the lab's own library — the `BasicProcess`
base class and the hand-written examples you read in §0.1 — and writing there would edit the
reference every later task depends on. `prepare_output_path` refuses a name starting with
`cage2_automation/` for that reason.

The human is shown what you wrote from that folder, and the operator takes the approved file
from there to the orchestrator. Report the path `prepare_output_path` gave you, so the path
you report is the file you wrote and validated.

---

## 3. Resources & capacities — READ them, do NOT memorise them

**What you may call → `BasicProcess.create_resources`.** The only authoritative list. For
each resource it gives the **attribute** (`self.washer`), the pythonlab **kind**
(`MoverServiceResource`, … — which determines the methods in §4), and the **device name**
passed as `name=`. `self.containers` is your `num_plates` plates (default lidded, empty).
`name=None` means "any free device of that kind" — a **pool**; prefer a pool over pinning.

**How big each device is → `platform_config.yaml`**, under `sila_servers:`. `capacity` is the
max plates held at once; some devices also declare `process_capacity` and `allows_overlap`
(an acoustic dispenser may be `capacity: 2` but `process_capacity: 1, allows_overlap: False`
→ never overlap two operations).

- Never exceed `capacity`, and never assume a `capacity: 1` device holds two plates at the
  same logical time.
- Honour `process_capacity` / `allows_overlap` when present.
- Some storage doubles as the **lid park** — often the second hotel.

> Build an attribute → kind → device-name → capacity table for *this* lab from those two
> files. `references/device_index.md` holds a snapshot, but confirm it against them.

---

## 4. Step vocabulary at a glance

Brief line → resource + method. **Exact signatures, kwargs, scheduling constraints and device
rules** (lids, barcodes, Echo order, custom steps, human branching) live in `references/` —
read the relevant files **before** writing `process()`.

| Brief says | Resource kind (example attr) | Primary call | Reference |
| --- | --- | --- | --- |
| (transport — never in the brief) | `MoverServiceResource` (`self.robot_arm`) | `move(cont, target_loc=self.X, **kwargs)` | [mover.md](references/mover.md) |
| "lid off / lid back on", "hold it open", a lidding check — *Handling requirements* | `MoverServiceResource` (`self.robot_arm`) | `move(cont, target, lidded=False/True)` — a **kwarg on the neighbouring move**, never its own step; a re-lid is worthless without its unlid | [mover.md](references/mover.md) §3 |
| "wash", "fix", "aspirate", residual-volume wash | `WasherDispenserServiceResource` (`self.washer`) | `run_protocol(labware=cont, protocol="...", duration=…)` | [washer.md](references/washer.md) |
| "dispense N µL/well", "prime the line" | `WasherDispenserServiceResource` (`self.dispenser`) | `run_protocol(...)` | [multiflow.md](references/multiflow.md) |
| "gentle wash", "wash with a spin", "centrifuge" | `WasherDispenserServiceResource` (`self.bluewasher`) | `run_protocol(...)` / `execute_custom_steps(...)` | [bluewasher.md](references/bluewasher.md) |
| "hold N min at T °C" | `IncubatorServiceResource` (`self.incubator1`) | `incubate(cont, duration=…, temperature=…)` | [incubator.md](references/incubator.md) |
| "image", "acquire" | `MicroscopeServiceResource` (`self.squid_pool`) | `run_protocol(labware=cont, protocol="...", duration=…)` | [microscope.md](references/microscope.md) |
| "seal" | `PlateSealerServiceResource` (`self.sealer`) | `seal_plate(cont)` | [sealer.md](references/sealer.md) |
| "acoustic transfer", "per the transfer map" | `EchoServiceResource` (`self.echo`) | survey → transfer (strict order) | [echo.md](references/echo.md) |
| *Manual steps*, runtime branch on a number | `HumanServiceResource` (`self.human`) | `ask_for_ok` / `do_task` / `request_number` | [human.md](references/human.md) |
| "starts in / ends in the hotel, fridge" | `LabwareStorageResource` (`self.hotel1`) | reach **only** via `move` | [storage.md](references/storage.md) |
| *Timing constraints* | — | `label=` / `relations=`, `min_wait` / `max_wait` | [scheduling.md](references/scheduling.md) |

Three rules to keep in view: **durations are always in seconds** (`20*60`, never `20`); **wet
devices force `lidded=False`, and everywhere else the lid follows the request first and the
lidded default only in its silence** (`mover.md` §3.2) — a `lidded=` that restates the plate's
current state does nothing at all; add `label=` / `relations=` **only for the relationships
the brief's *Timing constraints* lists** — the scheduler owns the rest.

---

## 5. Authoring procedure

Copy this checklist into your reply and tick items off as you go:

```
Translation progress:
- [ ] 1. Read the brief end to end; collect placeholders and artifacts
- [ ] 2. Restate the Procedure as ordered operations per plate group
- [ ] 3. Take plate count and start positions
- [ ] 4. Map each operation to a resource + method
- [ ] 5. Convert every duration to seconds
- [ ] 6. Insert the moves
- [ ] 7. Add the brief's timing constraints
- [ ] 8. Apply the device rules; trace each plate's lid state
- [ ] 9. Write the file
- [ ] 10. Self-check, then validate until all layers PASS
```

1. **Read the brief** (§0), *Needs from you* and *Open questions* included. Collect every
   placeholder into TODO constants; read each declared artifact, whose shape decides how you
   loop.
2. **Restate the *Procedure*** as ordered operations per plate group — a re-indexing, not a
   redesign: every brief step appears once, in the same order. Fold each *Handling
   requirement* into the operation it qualifies: it is a state on a move, not an operation of
   its own (§4). A brief step phrased as "open the lid" belongs there too.
3. **Plate count and start positions** from *Plates*, within each device's `capacity` (§3).
   Groups become slices (§2).
4. **Map each operation** to a resource + method (§4), reading that device's reference file
   for the exact call. No match → stop and report (§1).
5. **Seconds and °C** — convert every duration and temperature.
6. **Moves** before every device interaction, and after, to free the device — with each lid
   state on the move that establishes it (`mover.md` §3.3), not on a step of its own. Write a
   lid **pair** in one go: a plate that gets its lid back on had it taken off at an earlier
   move, so place both halves before moving on.
7. **Timing constraints from the brief** — and only those.
8. **Device rules**: barcodes, Echo order + `plate_type`, human steps — and **trace each
   plate's lid state end to end** (`mover.md` §3.4).
9. **Write the file** per §2 with `prepare_output_path("processes/<name>.py")` — never
   into `cage2_automation/processes/` (§2, *Where the file goes*) — with a module docstring naming
   the source brief and the brief's group names mirrored in comments.
10. **Self-check** (§6), then **validate (§7) until all layers PASS**. Report per §8.

---

## 6. Self-check before emitting (the contract)

Reject your draft unless ALL hold:

- [ ] Every step in the brief's *Procedure* appears in `process()`, in order, for the groups
      the brief names — nothing added, nothing dropped.
- [ ] Every duration/temperature matches the brief, in **seconds** / °C.
- [ ] Every *Timing constraint* expressed with `label` / `relations`; none invented.
- [ ] Every *Manual step* is a `self.human` step; every barcode requirement a
      `read_barcode=` kwarg.
- [ ] Every placeholder became a visible TODO constant — none guessed, none abandoning the
      file (§0).
- [ ] Every `[generated]` artifact loaded from the **absolute path the brief gives**.
- [ ] Subclasses `BasicProcess`; `__init__`, `init_service_resources`, `process` present,
      with `super()` called first in `init_service_resources` and any `create_resources`.
- [ ] Exactly one `set_start_position(resource, position)` per plate, matching the brief.
- [ ] Only existing things used (§1), every device `name=` a key in `platform_config.yaml`.
- [ ] Every device interaction preceded by a `move(...)`.
- [ ] Occupancy within `capacity` (and `process_capacity` / `allows_overlap`).
- [ ] All `protocol=` names come from the **brief** — none invented, none borrowed from an
      example process (§0.1).
- [ ] Wet steps `lidded=False`; Echo flows tag `plate_type`, set `role=`, survey first.
- [ ] Lid state **written out** per plate as a sequence, not inspected kwarg by kwarg
      (`mover.md` §3.4): `lidded → (Cytomat1) OPEN → (Hotel2) lidded`. It contains every
      transition the request named; no `lidded=` restates a state the plate already holds; no
      move that needed one omits it; and the last state is the *Endpoint*'s. A redundant
      `lidded=False` at a wet device stays.
- [ ] Every label in `relations=[...]` defined on an earlier step and unique per plate.
- [ ] Class name and `process_name` unique within this task's `processes/`; file imports
      cleanly.

---

## 7. Automated validation — run it and fix until green (MANDATORY)

The self-check is not enough. After writing the file you **must** run the validator and
iterate until every layer PASSES. The task is not done, and the file does not go to a
reviewer, while any layer FAILs.

**Run it** (needs `laborchestrator`, `labscheduler` and `pythonlab` importable — the repo's
runtime environment, not bare system python):

```bash
python skills/protocol_generating/scripts/validation.py \
    outputs/<task>/processes/<your_process>.py cage2_automation/platform_config.yaml
```

or, in `python_executor`:

```python
from skills.protocol_generating.scripts.validation import process_validate

ctx, results = process_validate(process_path, platform_config_path=platform_config_path)
```

It prints one line per layer, short-circuits on the first failure, and exits 0 only on
`ALL LAYERS PASSED`:

```
[PASS] 1-parse: Parsed OK: 44 steps, 4 containers.
[PASS] 2-static: Static checks passed (44 steps validated).
[PASS] 3-schedule: Schedulable: quality=FEASIBLE, makespan=9510s over 44 ops.
```

Any `[FAIL]` → read the message (it names the exact problem), fix the **process file**,
re-run.

| Layer | A `[FAIL]` means | Fix in the process file |
| --- | --- | --- |
| 1 parse | import error, typo, a bug in `process()`, or 0 steps | code / imports (§2; the device reference files) |
| 2 static | invalid device/type, plate acted on where it isn't, wrong lid at a wet device, capacity exceeded, or `min_wait > max_wait` | §3; the device reference files |
| 3 schedule | `INFEASIBLE` — deadlock, impossible wait window, or device contention | loosen an over-tight `relations`/wait (`scheduling.md` §5), or the plate/device layout |

**Fixing layer 3 without breaking the science.** `INFEASIBLE` is usually the brief's timing
meeting a `capacity: 1` device — a 1-minute window on eight plates and one washer. Loosen
only a constraint the brief did **not** require. When the brief does require it, the design
must change: report how many plates the window can support and let the human or
`protocol_design` decide. Never quietly widen a science-critical window; never drop plates to
make the schedule fit.

---

## 8. Report back

Once all layers PASS, tell the human:

1. **File path**, class, `process_name`.
2. **Plain-language recap** mapped to the brief's steps, so they can see the translation was
   faithful.
3. **Mechanics you added**: moves, lid states, barcode reads, device choices, and each
   `duration=` you estimated because the brief gave none. Where the brief stated a *Handling
   requirement*, name the move that carries it. Include the **lid trace** for each plate as a
   single line (`mover.md` §3.4) — `test_plate: lidded → (Cytomat1) OPEN → (Hotel2) lidded`.
   A trace that never opens is visible in one glance; a file that never opens is not.
4. **Anything unresolved**: placeholders still in the file, steps you could not map, any
   constraint you loosened — with the reason.
5. **Validator result**, verbatim enough to be trusted.

**Finishing is the default.** A file whose only gaps are TODO constants is a finished
deliverable — hand it over with the TODOs in one place for a single fill-in pass. Stop only
when a step maps to no capability here, or the brief's own science makes the schedule
infeasible (§7): then say what blocked you and what would unblock it, and leave the partial
file out rather than shipping a guess.

---

## 9. Top silent bugs

Plausible-looking values that §6 and §7 can miss — check by hand:

- **Durations in minutes.** A bare `15` where `15*60` was meant is a silent 60× error the
  scheduler accepts, and the likeliest way to mistranslate a brief.
- **A plausible-looking protocol name** substituted for a placeholder — invented or lifted
  from an example process. The one unrecoverable mistake: it can match the wrong protocol and
  run, with plates committed.
- **A group applied to the wrong plates.** An off-by-one in `self.containers[a:b]` silently
  treats a control plate as treated.
- **Duplicate class name or `process_name`** — the process becomes silently undiscoverable.
- **A lid change that never happens** — either a `lidded=` that restates the plate's current
  state, or **no kwarg at all** on the move where the lid should have come off, because the
  destination is dry and the lidded default "already holds". Both execute no lidding action,
  raise no error, and pass all three layers; the second has no kwarg to review, so only the
  written lid trace finds it (`mover.md` §3.1, §3.4).

Everything else — invented resources/methods, plate not at the device, a lidded plate at a
wet device, over-tight timing, exceeded capacity, Echo ordering — is caught by §6 and §7. A
lid state that is wrong but legal is caught by neither unless you trace it.
