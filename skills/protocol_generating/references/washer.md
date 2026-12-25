# Washer — `self.washer` (`name="Washer"`)

**Kind:** `WasherDispenserServiceResource` · **Category:** `washers` · **Capacity:** 1
· **Plate must be unlidded**

The BioTek 405-class plate washer, driven by `lhc_python` through `WasherDispenserWrapper`.
Wash and fix steps run here.

## 1. Methods — exactly two

```python
def run_protocol(self, protocol, labware, **kwargs)          # default duration 120 s
def execute_custom_steps(self, steps, labware, **kwargs)     # default duration 120 s
```

Verified against the installed `pythonlab/resources/services/washer_dispenser.py`.
**These are the only two methods on this class.**

> A protocol name is **not** a method. The SiLA wrapper tolerates arbitrarily named step
> functions, so an older file may look as though `self.washer.<protocol_name>(...)` works —
> the installed pythonlab resource cannot produce such a step, and no such method exists.
> Always write `run_protocol(protocol=<name>, labware=cont, ...)`.

## 2. Named protocol (preferred)

```python
fix_protocol = ...          # ← the name the brief gave you, verbatim

self.robot_arm.move(cont, self.washer, lidded=False, read_barcode=True)
self.washer.run_protocol(labware=cont, protocol=fix_protocol, label=f"fix_{cont.name}")
self.robot_arm.move(cont, self.hotel1, lidded=True)
```

`protocol` must name a protocol that **exists on the Washer server**. Bare name or full path
both work — the prerequisite check normalises away directory and suffix — so pass whatever
form the brief gave, unchanged. Add `duration=` whenever the brief states a runtime; the
120 s default is a guess and drives the schedule.

```python
self.washer.run_protocol(protocol=wash_protocol, labware=cont, duration=120)
```

Protocol names come from the **brief** only; an invented one is not caught by the validator
and surfaces as *"Protocol X for device Washer not found"* at process start. A
`<protocol name needed: ...>` placeholder becomes a visible TODO constant — see SKILL.md §0.

## 3. Custom steps

When no named protocol fits, build `lhc_python` step objects and pass the list
(`washer_test.py`):

```python
from lhc_python.steps.step_parts import PrimeInstructions, WashInstructions
from lhc_python.steps.ewash_step import EMWashStep
from lhc_python.steps.prime_step import PrimeStep

prime_step = PrimeStep(instructions=PrimeInstructions(
    buffer_choice='B', volume=10, flow_rate=5,
))
wash_step = EMWashStep(settings=WashInstructions(
    num_cycles=1, wells_to_wash=[False, True, False, False], buffer_choice='A',
))

self.robot_arm.move(cont, self.washer, lidded=False)
self.washer.execute_custom_steps(steps=[prime_step, wash_step], labware=cont)
self.robot_arm.move(cont, self.hotel2)
```

Guard the import, as the example processes do, so the file still parses where `lhc_python`
is absent:

```python
try:
    from lhc_python.steps.prime_step import PrimeStep
except ModuleNotFoundError:
    logging.warning("WasherTest will fail without lhc_python being installed")
```

Every element must be an `lhc_python` `Step` subclass and the list must be non-empty — the
wrapper asserts both. Prefer named protocols unless you were handed step objects.

## 4. Rules

- **`lidded=False` on the move in** — validator-enforced for this class (`Op '…' on
  WasherDispenserServiceResource ('Washer') needs an unlidded plate`). Tier 1, non-negotiable
  (`mover.md` §3.2).
- **Capacity 1.** Move the plate off before the next plate needs the washer, or layer 3
  reports contention / `INFEASIBLE`.
- Fix-then-wash with a timed gap is the canonical pattern — express the gap with `label` /
  `relations`, never by hand-scheduling (`scheduling.md`).
- Do not confuse this device with `self.dispenser` (`multiflow.md`) or `self.bluewasher`
  (`bluewasher.md`): same pythonlab class, three physical devices, three protocol sets.
