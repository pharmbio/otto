# Dispenser — `self.dispenser` (`name="MultiFlow"`)

**Kind:** `WasherDispenserServiceResource` · **Category:** `dispensers` · **Capacity:** 1
· **Plate must be unlidded**

The MultiFlo-class reagent dispenser, driven by `lhc_python` through
`WasherDispenserWrapper`. It **adds** reagent — stains, PFA, Triton, compound — where
`self.washer` removes it.

## 1. Methods — exactly two

```python
def run_protocol(self, protocol, labware, **kwargs)          # default duration 120 s
def execute_custom_steps(self, steps, labware, **kwargs)     # default duration 120 s
```

Same class as the washer: the same two methods and nothing else. `protocol` must exist on
the **MultiFlow** server.

## 2. Named protocol (preferred)

```python
pfa_protocol = ...          # ← the name the brief gave you, verbatim

self.robot_arm.move(cont, self.dispenser, lidded=False)
self.dispenser.run_protocol(protocol=pfa_protocol, labware=cont, duration=90)
self.robot_arm.move(cont, self.incubator1, lidded=True)
self.incubator1.incubate(cont, duration=20*60, temperature=37)
```

Dispense steps often come as **prime-then-dispense pairs** — one protocol primes the reagent
channel, a second dispenses it — and the brief names both when a reagent is new to the run:

```python
pfa_prime    = ...          # ← both names from the brief
pfa_dispense = ...
```

Priming has its own runtime: run the two as separate steps with their own `duration`s, or
one combined protocol with the summed `duration` — whichever the brief describes. Always set
`duration=` when the brief gives one; the 120 s default drives the schedule.

Protocol names — including the prime — come from the **brief** only; an invented one
surfaces as *"Protocol X for device MultiFlow not found"* at process start, not in the
validator. A placeholder becomes a visible TODO constant (SKILL.md §0).

## 3. Custom steps

`lhc_python` `DemoStep` objects carry a raw step-definition string (`multiflow_test.py`,
`show_process.py`):

```python
from lhc_python.steps.step_interface import DemoStep

prime_step = DemoStep(name="prime_demo",
                      step_def="DV103|2|True|300|3|High|True|0|2", body="")
self.dispenser.execute_custom_steps(labware=cont, steps=[prime_step])
```

Use only a `step_def` string you were given — the field layout is device firmware syntax and
cannot be guessed.

## 4. Rules

- **`lidded=False` on the move in** — validator-enforced for this class; tier 1
  (`mover.md` §3.2).
- **Capacity 1.** Move the plate off before another plate needs the dispenser.
- For the call in context — prime, dispense, move out, hold — see `cell_painting_malin.py`
  and `cell_painting_spheroids.py`. Read them for **syntax**, not the recipe: which reagents
  in which order is the brief's.
- A dispense that must follow another step within a time window uses `label` / `relations`
  (`scheduling.md`), never manual ordering.
