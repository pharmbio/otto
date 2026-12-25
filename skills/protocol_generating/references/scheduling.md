# Scheduling constraints — cross-device

Not a device. This covers what you may express about **time**, and it applies to every step
in every other file here. Read it whenever the recipe says "after", "within", "for N
minutes".

**The scheduler owns timing.** Your `process()` declares per-plate data dependencies, not a
timeline: independent plates are parallelised automatically, and device assignment is not
yours. Add a constraint only when the science demands it — every one narrows the schedule and
can make it `INFEASIBLE`.

## 1. Durations are seconds

```python
self.incubator1.incubate(cont, duration=15*60, temperature=37)   # 15 minutes
self.squid_pool.run_protocol(labware=cont, protocol=p, duration=60*60)   # 1 hour
```

Write `15*60`, never `15`: a bare `15` is accepted silently and is a 60× error. The one
exception in the codebase is BlueWasher's `Centrifugation(duration_in_ms=…)`, which is
milliseconds (`bluewasher.md`).

Defaults when you omit `duration=`: move 40 s (+30 s if the step carries `lidded`),
washer/dispenser/bluewasher 120 s, microscope 150 s, sealer 60 s, Echo survey 70 s, Echo
transfer 120 s, human 5/5/60 s. `incubate` has **no** default. These defaults are guesses that
go straight into the schedule — override them whenever you know the real runtime.

## 2. Per-plate waits — `LabwareResource` methods

Set on the **plate**, consumed by that plate's **next** step:

```python
cont.min_wait(20*60)      # at least 20 min before this plate's next step
cont.max_wait(21*60)      # at most 21 min before it
cont.wait_cost(40)        # soft penalty per second of idling; discourages parking this plate
```

Each is one-shot: consumed by the next step involving the plate, then reset. So place the
call immediately before the step it constrains (`show_process.py` uses `cont.min_wait(20*60)`
this way; `usual_process.py` and the Echo processes sprinkle `wait_cost` to keep hot plates
moving).

`wait_cost` is a *preference*; `min_wait`/`max_wait` are hard.

## 3. Links between named steps — `label` and `relations`

For "step B happens N seconds after step A", label A and reference the label in B:

```python
self.washer.run_protocol(labware=cont, protocol=fix_protocol,
                         label=f"fix_{cont.name}")
...
self.washer.run_protocol(labware=cont, protocol=wash_protocol, duration=180, relations=[
    ("min_wait", f"fix_{cont.name}", [20*60]),    # wash ≥ 20 min after fix
    ("max_wait", f"fix_{cont.name}", [21*60]),    # and ≤ 21 min after fix
])
```

| relation | args | meaning |
| --- | --- | --- |
| `("direct_after", "<label>", [])` | none | run as soon as possible after that step (a strong wait penalty, not a hard zero gap) |
| `("min_wait", "<label>", [seconds])` | one | at least this long after that step |
| `("max_wait", "<label>", [seconds])` | one | at most this long after that step |

- **The label must already be defined** on an earlier step. Labels resolve through a
  `label_to_node` lookup while parsing, so a forward or misspelled reference is a `KeyError`
  in validator layer 1.
- **Make labels unique per plate.** In a `for cont in self.containers` loop use
  `f"fix_{cont.name}"`, never a constant `"fix"` — a reused label silently points at the last
  step that claimed it.
- `label=` and `relations=` are ordinary step kwargs: they work on *any* call in this
  reference, moves included.
- Relations link **steps** and are independent of labware, so they can also tie two different
  plates together (a destination plate's transfer to a source plate's survey).

## 4. What you must NOT hand-code

- **Parallelism.** Never stagger plates, interleave loops, or add waits to "make room". Write
  each plate's chain; the scheduler overlaps them.
- **Device choice.** Prefer a pool (`self.squid_pool`) over pinning a device.
- **Slot bookkeeping.** Omit `position=` unless a slot is genuinely required.
- **Lid handling** beyond the `lidded=` kwarg (`mover.md` §3).

## 5. When layer 3 says INFEASIBLE

Layer 3 runs the real scheduler (`CP-Solver`, falling back to `BottleneckPD`). `INFEASIBLE`
means deadlock, an impossible wait window, or device contention. In order of likelihood:

1. **A `max_wait` that cannot be met** — the work between the two steps outlasts the window,
   especially with several plates queueing for a `capacity: 1` device. Widen the window, or
   reduce `num_plates`.
2. **`min_wait > max_wait`** on the same pair — caught earlier, in layer 2.
3. **Over-tight `direct_after` chains** competing for one device.
4. **A plate left occupying a `capacity: 1` device** because no `move` takes it off.
5. **More plates than a device can hold**, or start positions exceeding `capacity`.

Loosen the constraint the science does not require, and re-run. Never fix `INFEASIBLE` by
inventing devices or by hand-scheduling.
