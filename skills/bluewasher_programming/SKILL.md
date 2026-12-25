---
name: bluewasher_programming
description: Writes BlueWasher programs (.prog command scripts for the centrifugal washer: evacuation spins, gentle decant, dispense, prime, wash cycles) from the BlueWasher steps of a design brief, then checks each with a deterministic linter built from the BlueWasher manual and iterates until it passes. Use inside `protocol_design` whenever a step needs the BlueWasher (spin-based or gentle wash, evacuation, decant) and the human has not named an existing BlueWasher protocol; also on its own for "write a BlueWasher program that ...", and to fix a program after a BlueWasher error (Err=NN). Writes the program file only, never Python.
---

# BlueWasher programming — BlueWasher steps → `.prog` program

The BlueWasher runs **programs**: plain-text lists of firmware commands, one per line
(BlueWasher User Manual V2.0, §6). The process file only names the program:
`self.bluewasher.run_protocol(protocol="<program name>", ...)`. Everything the washer
actually does lives in the `.prog` file this skill writes.

```
protocol_design ──(BlueWasher step, no program named)──▶ [bluewasher_programming]
        │                                                   writes protocol_designs/<program>.prog
        ▼                                                   lints it, returns name + duration
design brief: *Generated artifacts* lists the program ──▶ protocol_generating: run_protocol(protocol="<program>")
```

The washer does **not** check a program before running it. An unknown command is skipped
(Err=15) and the run goes on without that step, and an out-of-range speed can damage the
instrument. So every program goes through `scripts/prog_lint.py` until it reports PASS or
PROVISIONAL.

---

## 0. Read before writing (in this order)

| File | For |
| --- | --- |
| [references/building_blocks.md](references/building_blocks.md) | **Always.** The state contract, the blocks, and four templates that already pass the linter. Start from a template. |
| [references/parameter_guide.md](references/parameter_guide.md) | **Always.** Which values are science (the brief's), mechanics (yours) and lab-local (the human's); rpm ↔ g-force; pressure, staccato, priming; duration. |
| [references/command_reference.md](references/command_reference.md) | The full vocabulary from manual §6: every command and parameter range, the state rules, the error codes. Needed for anything a template does not cover, and for reading a washer error. |

All paths here mean `skills/bluewasher_programming/...`.

---

## 1. Absolute rules

- **The manual is the only vocabulary.** Use only commands and parameter values listed in
  `command_reference.md`. If the linter rejects a value, the program changes, never the
  limit. This holds even where something "would work": acceleration above 1500 rpm/s is out,
  even for a shake.
- **Never invent a lab-local value.** Which liquid is on which input channel is a fact about
  this lab's washer, not a design choice. If the human has not given it, write
  `<TODO: input channel for PBS>` in that parameter position. The linter accepts the token
  and reports the program as **PROVISIONAL**: structurally valid, not yet deployable. A
  plausible guessed channel is the one unrecoverable mistake, because it dispenses the wrong
  liquid onto the plate. A channel the human gives is final, not a design choice to review:
  use it for that liquid in every program of the conversation. Ask for the channels of all
  liquids at once, not one at a time.
- **Science comes from the brief.** Wash cycles, liquid, volume, evacuation strength,
  pressure, and the filled/empty end state are copied from the brief. A missing one is
  proposed from `parameter_guide.md` **and written back into the brief** as `[proposed]`,
  never chosen silently inside the program.
- **One program per distinct BlueWasher operation.** Five plates getting the same wash share
  one program; a wash before staining and a different one after staining are two programs.
- **Start and end at the pick-up position.** Every program starts with the plate just
  delivered (at `RACKOUT`, door open) and must give it back the same way
  (`building_blocks.md` §0).
- **Some requests can't be done.** "Spin the plate down" with the liquid kept, or evacuating
  a non-adherent sample without the human's explicit decision: report it back
  (`parameter_guide.md` §2) and write no program for it.

---

## 2. Lab-local configuration — placeholders until the lab fills them

| Setting | Value | Used for |
| --- | --- | --- |
| Liquid on each input channel (0 blue, 1 green, 2 yellow, 3 red, 4 white, 5 brown, 6 grey) | Any liquid can be connected to any channel; the human names it per run, by colour or number. Until named: `<TODO: lab to fill>` | `Chn` in `dispense` / `prime` |
| Number of shared input valves (4 or 7) | `<TODO: lab to fill>` | Channels 4–6 exist only with 7 valves; `prog_lint(..., valves=)` |
| Shared dispenser head (96 / 384 / 1536) | `<TODO: lab to fill>` | Must match the plate format; 1536 forbids pressure levels 1–2; `prog_lint(..., plate_format=)` |
| Waste (active or passive) | `<TODO: lab to fill>` | Nothing: the waste-pump lines are always written, and they are harmless on a passive drain |
| Dedicated dispensers (0–3) | `<TODO: lab to fill>` | Until known, use only `dispense` / `prime` (the shared dispenser) |

A value **the human gives in the conversation** overrides its placeholder. Use it, and say
in the brief that it came from them. A channel given for one liquid says nothing about the
others.

Convert a colour to its number with the list in the table and write only the number in the
program. If the human gives a colour that is not in the list, do not map it to the nearest
one: keep the `<TODO>` and ask which number it is. If the human gives channel 4, 5 or 6, the
washer needs 7 valves: pass `valves=7` to the linter and write "needs a 7-valve washer" in
the brief.

---

## 3. Procedure

Copy this checklist into your reply and tick items off as you go:

```
BlueWasher program progress:
- [ ] 1. List the BlueWasher operations in the brief
- [ ] 2. Fix each operation's science values (given or [proposed])
- [ ] 3. Pick a template and fill the mechanics
- [ ] 4. Name the program
- [ ] 5. Write the file and lint it until PASS / PROVISIONAL
- [ ] 6. Write the program back into the brief
```

1. **List the operations.** For each procedure step that needs the BlueWasher, write down:
   the plate groups it applies to, what goes in (liquid, µL/well, how many cycles), how the
   old liquid comes out (spin or decant), and whether the plate ends filled or empty. Steps
   with identical values share one program.
2. **Fix the science values.** Copy given values. Propose missing ones from
   `parameter_guide.md` (evacuation from §1, pressure and staccato from §3, priming from §4)
   and tag them `[proposed]` in the brief, with the g-force next to every rpm.
3. **Pick a template** (`building_blocks.md` §2): T1 evacuate only, T2 wash ending filled,
   T3 wash ending empty, T4 gentle decant wash. Fill the slots. Use `loop` for repeats.
4. **Name it**: lower-case letters, digits and `_` only, no spaces, at most 50 characters,
   not starting with a digit. Make it descriptive: `<experiment>_<purpose>`, e.g.
   `vero_cp_postfix_wash_3x`. The file stem is the program name.
5. **Write and lint** (§4). Fix every ERROR and re-lint. Read every warning and fix it unless
   the brief requires that exact value; leave a warning only with a reason you can state.
6. **Write the program back into the brief** (§5).

---

## 4. Writing and linting — in `python_executor`

```python
from skills.bluewasher_programming.scripts.prog_lint import lint_prog, format_report

program = """# vero_cp_postfix_wash_3x - 3x 50 uL PBS, evac 1200 rpm 5 s x2, ends filled
# generated by Otto from protocol_designs/vero_cell_painting.md
setsuctionrotor
suctionpumpon
loop 3
rackhome
rackwaitready
doorclose
rotormoveendless 1200 1000 600 600 1
wait 5000
stopcentrifugation
rotormoveendless -1200 1000 600 600 1
wait 5000
stopcentrifugation
dispense 50 3 <TODO: input channel for PBS> 0 1 0 0 3 5 500 100 1
endloop
setsuctionrotor
suctionpumpoff
"""
path = prepare_output_path("protocol_designs/vero_cp_postfix_wash_3x.prog")
path.write_text(program, encoding="utf-8")
result = lint_prog(str(path), plate_format=384)   # pass valves=4|7 only if the lab gave it
format_report(result)                             # last expression = the tool's output
```

Statuses: **PASS** means deployable. **PROVISIONAL** means valid, with `<TODO>` placeholders
still to fill; the report lists each one. **FAIL** means fix and re-lint. The run is
finished only at PASS or PROVISIONAL, never at FAIL.

The same check runs from a shell:
`python skills/bluewasher_programming/scripts/prog_lint.py <file>.prog [--valves 7] [--plate-format 384]`
(exit 0 PASS, 2 PROVISIONAL, 1 FAIL).

---

## 5. Hand back — what goes into the brief

The program is a **generated artifact**, like an Echo transfer map. In the brief:

- **Generated artifacts**: one bullet per program with the **absolute** `.prog` path, its
  program name, what it does in one line, the linter status, and
  `suggested_duration_s` as the estimated duration. Tag it `[generated]` for PASS, or
  `[generated, provisional: <which placeholders>]` for PROVISIONAL.
- **Procedure**: the BlueWasher step names its program, e.g. "Protocol: BlueWasher program
  `vero_cp_postfix_wash_3x` `[generated]`". It keeps every science value, tagged, so the
  human reads the wash in the brief and not only in the `.prog`.
- **Manual steps**: these are the operator's, since no program can do them:
  - *Deploy* each program to the BlueWasher's program store under its program name (add a
    2-digit index prefix if the server requires one; the orchestrator strips index prefixes
    when it checks names). The run-start check reports a missing program before any plate
    moves. **Only when the program is run through a process file.** A program submitted as
    a wash test goes to the platform instead, which installs it itself (`washer_service`
    skill §2) — listing deployment then invents work for the operator.
  - *Load the balance plate*: a plate of the same type and dry weight as the working plates,
    on the matching carrier (manual §2.1.1, App. D).
  - *Connect each liquid to its channel*: one line per liquid, copied from the human's
    values, e.g. "PBS → red channel (Chn 3)".
  - *Washer initialised* (service program 01) and every input line primed before the run,
    unless the brief has its own prime program.
- **Needs from you**: every `<TODO>` left in a program, consolidated, e.g. "channel (colour
  or number) for PBS and for 4 % PFA".

When the human then gives a missing value, replace the token in the `.prog` file, re-lint,
and update the brief's tag.

---

## 6. Self-check before handing back

- [ ] Every BlueWasher step in the brief has a program, or a stated reason why not (§1, last rule).
- [ ] Every program was linted after its **last** edit: PASS, or PROVISIONAL with only lab-local tokens.
- [ ] No channel number that the human did not give; no command outside `command_reference.md`.
- [ ] Every science value in the program matches the brief, and every proposed one is tagged in the brief.
- [ ] The duration you report is the linter's `estimated_seconds`, not your own
      arithmetic — three runs in a row quoted a figure 30-45 % above the linter's.
- [ ] Repeats use `loop`; the header is a few comment lines (three, plus any the platform asks for, such as `# washer-run:`); no trailing comments.
- [ ] Program name valid (§3 step 4) and equal to the file stem.
- [ ] The brief lists the program under *Generated artifacts* (absolute path, status,
      duration) and has the balance-plate manual step — and the deployment step only if
      the program runs through a process file, not when the platform installs it.

---

## 7. A BlueWasher error from the lab platform

A reply like `BlueWasher ... Err=28` arrives as a lab-platform message with `status: error`
(the code is on its `device_response` line).
Look the code up in `command_reference.md` §7:

- **Program errors** (11, 15, 17, 22, 28, 29, 30, 39, 40, 42, 44): fix the `.prog`, re-lint,
  and tell the human it must be **re-deployed** before the next run.
- **Operator problems** (23, 24, 25, 26, 27, 31–33): no program change fixes these. Report
  the cause and what the operator should check, e.g. Err=33 means the washer is not
  initialised, and Err=26 means check the balance plate.
