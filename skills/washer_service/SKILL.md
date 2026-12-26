---
name: washer_service
description: Reads the BlueWasher interface service, the lab platform that runs wash tests on cage2 — free slots, the state of a submitted run, what a finished run left — and says how a `.prog` program is turned into a wash test. Use before planning a wash test (how many slots are free, what the platform is busy with), to follow or report on a run the human already approved, and to read a run id the human names. Read-only: you cannot start a run from here, so do not use it to try.
---

# Washer service — reading the lab platform

The BlueWasher interface service is the lab platform for wash tests. It takes a BlueWasher
program and the number of washes, builds its own pythonLab process, and runs it on cage2.
It answers with a `run_id` and, while the run lasts, with its status.

You reach it only through `WasherReadClient`. Everything in it reads; there is no method
that starts, changes or cancels a run, and no way to pass it a path or a URL. **Submitting
is not yours to do**: the human approves the files, and the graph submits them afterwards —
see [Submitting a wash test](#submitting-a-wash-test). Writing HTTP to the service by hand
(`requests`, `httpx`) fails by design, so do not try it; if you see "the lab platform is not
reachable from python_executor", that is this rule, not a broken service.

## 1. Reading it

```python
from core.platform.washer_service import WasherReadClient, WasherError

client = WasherReadClient()
print(client.capacity())
```

| Call | Answers | Read it as |
| --- | --- | --- |
| `client.capacity()` | `{"max_parallel": 3, "active": 1, "free": 2}` | `active` counts runs **waiting or running**; `free` is how many more the platform accepts right now. It is a snapshot: another client can take the last slot a moment later, so plan for a submission being refused. |
| `client.run_status(run_id)` | `{"run_id", "status", "request", "submitted_at", "started_at", "finished_at", "error"}` | `status` is `waiting` (queued, no slot yet), `running`, `finished` (every step done) or `failed`. `request` is the test as submitted — the program text, `n_washes`, `coverage_checks`. On `failed`, `error` is the platform's own message. |
| `client.run_result(run_id)` | `{"run_id", "images": [{"after_wash", "image_url"}]}` | Only for a `finished` run; while it is not, the call raises. On the simulated cage2 `images` is always empty — see **What a finished run leaves** below. |

Every failure is one `WasherError`: an unknown run id (404), a result asked for too early
(409), a bad run id, or the service being down. Catch it and say which it was — do not
retry in a loop.

```python
try:
    info = client.run_status(run_id)
except WasherError as exc:
    print(f"could not read {run_id}: {exc}")
```

**What a finished run leaves.** `images` are coverage pictures: `image_url` is an HTTP URL,
so fetch it with `requests` before `view_image`, and measure them yourself with
`retention_check`. On the **simulated cage2 there are never any** — it has no squids, so
`images` is always `[]`. That is not a failed wash and not an error.

What the simulation computed instead arrives on its own, in the `[Lab platform]` message at
the end of the run, not from a call you make. Otto reads it off the simulation's GUI, which
is the only place those numbers exist (`core/platform/sim_readout.py`), and hands you:

- **cell coverage** per wash, in percent of the coverage before the first wash;
- **mean coverage loss per wash**, labelled `compounding`. It is a *ratio*, not a difference:
  each wash acts on what the one before it left, so `coverage_first × (1 − rate)^n_washes`
  gives `coverage_last`. Do not check it against the arithmetic mean of the percentage-point
  drops between checks — those are not per-wash losses and will not agree. This is the number
  to compare two programs on;
- **mean wells a wash did not empty**, and the individual washes that left more than 10
  full. The per-wash counts below that threshold are **not available** — the GUI draws no
  marker for them. Do not report them as zero.

Two things to hold on to. The numbers are a **wash model's output, not a measurement of a
plate**: say so whenever you quote them, because a simulated coverage and a real one read
exactly alike and nothing downstream can tell them apart. And when the message says the run
could not be matched on the GUI, that is the honest end of it — ask the human, and never
fill the gap with numbers you did not read.

**What you cannot ask it.** There is no endpoint that lists runs, and none that cancels
one. So you cannot discover a `run_id` you were not told, and a started run cannot be
stopped from here — the human stops it in the orchestrator's GUI.

## 2. Submitting a wash test

A wash test is one `.prog` program plus two numbers: how often the program is applied to
the plate, and after which washes the cells are imaged. Write them into the program as a
comment line. Otto takes that line back out before posting, so the washer never sees it:

```
# washer-run: n_washes=4 coverage_checks=2
```

- `n_washes` — at least 1. The program runs this many times on the one plate.
- `coverage_checks` — the wash numbers after which a coverage image is taken, comma
  separated, within `0..n_washes`, no repeats. Leave it empty (`coverage_checks=`) for only
  the mandatory checks: the service always images before the first wash and after the last.

Write the program with the `bluewasher_programming` skill as usual and add this line to its
header. Then finish your turn **with `HANDOFF: done`** — handing the programs over *is*
finishing, and the approval step asks the human by itself. Do not end with
`HANDOFF: human` to ask whether to submit: that only adds a round trip. The human sees
the file at the approval step, and on approve
the graph submits exactly the text that was approved, lints it first, and reports back with
a `[Lab platform]` message. A program the linter fails is never submitted.

**What the service does for you.** Do not hand these to the human as manual steps:
you POST it a program and it runs the whole test — it installs the program on the washer,
builds and runs the process for the plate, images it and runs the empty-well check. You write the `.prog` and nothing else — no process file, no
deployment, no plate moves in your plan. What stays with the human is the physical
setup the process cannot do: the plates on the platform and the liquids on the channels.

**One test per free slot — the platform does not hold a queue for you.** `capacity()`
gives `free`; a test submitted when `free` is 0 comes back `409` and is **not** run, and
nothing retries it later. (A test that *was* accepted may sit in `waiting` until a slot
frees — that is the platform's own scheduling, not a queue you can submit into.) So size a
round to the free slots: with 3 free, submit 3 programs and keep the rest for the next
round. If the science needs more arms than there are slots, say so and split the round
explicitly rather than letting the platform drop the extras — an arm that is silently
never run turns into a conclusion drawn from missing data.

Say in your final message what you are asking the human to approve: the program, what one
wash does, `n_washes`, which checks, and how long the whole test should take.

## 3. Reading the report you get back

A `[Lab platform]` message after a submission is the service's own answer:

- `status: finished` — each run is listed as `<program> (<run_id>): ...`. → ANALYSE.
- `status: error` — a run `failed`; `device_response` carries the platform's message, and
  the run is paused, not undone. → FIX.
- `note:` — entries that never started: refused because the platform was full (`409`),
  stopped by the linter, or **`unknown`**. `unknown` means the service gave no answer and
  may or may not have accepted the test. Never ask for it to be sent again on your own: say
  which submission it was, and that the human must check the service's GUI first.
