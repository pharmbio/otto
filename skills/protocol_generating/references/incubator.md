# Incubators — `self.incubator1`, `self.incubator2` (`name="Cytomat1"`, `"Cytomat2"`)

**Kind:** `IncubatorServiceResource` · **Category:** `incubators` · **Capacity:** 42 each

The two Cytomats are the lab's bulk storage as well as its incubators: at capacity 42 they
are where plates live when Hotel1 (6) is too small.

## 1. Method

```python
def incubate(self, labware, duration, temperature, shaking_frequency=0, **kwargs)
```

Verified against `pythonlab/resources/services/incubation.py`. `duration` and `temperature`
have **no defaults** — pass both.

```python
self.robot_arm.move(cont, self.incubator1, lidded=True)          # the default (§2)
self.incubator1.incubate(cont, duration=15*60, temperature=37)   # SECONDS, °C
self.robot_arm.move(cont, self.washer, lidded=False)
```

The same hold with the lid deliberately off — because the brief's *Handling requirements* or
the human asked for it, which outranks the lidded default (`mover.md` §3.2, tier 2):

```python
self.robot_arm.move(cont, self.incubator1, lidded=False)         # unlid on the way in
self.incubator1.incubate(cont, duration=30, temperature=None)    # rests open, no setpoint
self.robot_arm.move(cont, self.hotel2, lidded=True)              # lid back on afterwards
```

`shaking_frequency` defaults to 0 (no shaking); no example process here uses it.
`Cytomat1`/`Cytomat2` appear in both `USE_REAL_SERVERS` and `interactive` in
`cage2_automation/worker_adaption.py` — the arm really hands plates over to them — while the
incubation step itself has no entry in `device_wrappers`.

## 2. Rules

- **`duration` is in seconds.** `15*60` for 15 min, `24*60*60` for a day. A bare `15` is a
  silent 60× error.
- `temperature` in °C — 37 for mammalian culture.
- **A hold that is not thermal** — a handling test, a timed rest, a plate simply waiting
  where it is — passes `temperature=None`. The argument has no default, so it must be passed;
  `None` asks for no setpoint. Never invent 37 °C for a step whose purpose is not
  temperature: an unrequested setpoint is science the brief did not order.
- Incubate **lidded by default** (`lidded=True` on the move in) — evaporation. A default, not
  a device requirement: an explicit request for an open hold wins (`mover.md` §3.2, tier 2).
- Parking without incubating is fine: `move(cont, self.incubator1)` and move it out later.
  `incubate()` is only for a timed hold at temperature.
- A `move` into the incubator does *not* imply an `incubate` — the hold is a separate step,
  and its `duration` is the hold time.
- Capacity 42 is generous, but `set_start_position` slots are 0-based and must stay `< 42`.

## 3. Timed windows

`incubate(duration=…)` is a hold of fixed length. "The next step happens 20–21 min after an
*earlier* step" is a scheduling relation, not an incubation — see `scheduling.md`.

```python
# hold at temperature for exactly 20 min
self.incubator1.incubate(cont, duration=20*60, temperature=37)

# ... vs. "wash 20-21 min after fixing", wherever the plate waits
self.washer.run_protocol(labware=cont, protocol=wash_protocol, duration=180, relations=[
    ("min_wait", f"fix_{cont.name}", [20*60]),
    ("max_wait", f"fix_{cont.name}", [21*60]),
])
```
