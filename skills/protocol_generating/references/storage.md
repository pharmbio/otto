# Storage — `self.hotel1`, `self.hotel2`, `self.fridge`

**Kind:** `LabwareStorageResource`

| attr | `name=` | category | capacity | notes |
| --- | --- | --- | --- | --- |
| `hotel1` | `Hotel1` | `storage` | 6 | general parking; common start position |
| `hotel2` | `Hotel2` | `storage` | 13 | **also the lid park** (`LID_STORAGE`) — keep slots free |
| `fridge` | `Fridge` | `fridges` | 42 | cold parking; same API (translation maps `fridges` → `LabwareStorageResource`) |

## 1. Methods — none you call

Reach storage **only** through the mover:

```python
self.robot_arm.move(cont, self.hotel1)                  # park
self.robot_arm.move(cont, self.hotel2, position=3)      # park in a specific slot
```

`LabwareStorageResource` does define `store(...)` and `eject(...)`, but they are internal to
the orchestrator — **never call them from a process**. The hotels have no wrapper in
`cage2_automation/device_wrappers/`; the arm's interactive transfer handles the handover.

## 2. Start positions

Every plate needs exactly one `set_start_position(resource, position)` in
`init_service_resources`, and storage is the usual place:

```python
def init_service_resources(self):
    super().init_service_resources()                     # ALWAYS first
    for i, cont in enumerate(self.containers):
        cont.set_start_position(self.hotel1, i)          # slots 0..n-1
```

`position` is 0-based and must be `< capacity`. Validator layer 2 fails on both `'plate'
starts at slot N on 'Hotel1' (capacity 6)` and `N plates start on 'Hotel1' but its capacity
is 6`.

Two-group layout (`big_echo_protocol.py`, `echo5plates.py`) — sources in Hotel1,
destinations in Hotel2:

```python
for i, cont in enumerate(self.source_plates):
    cont.set_start_position(self.hotel1, i)
for i, cont in enumerate(self.dest_plates):
    cont.set_start_position(self.hotel2, i)
```

`cont.start_position.resource` gives that resource back later — used by the
read-barcode-in-place idiom (`mover.md` §4).

## 3. Rules

- **Hotel1 holds 6 plates.** More than that → start them in an incubator (`Cytomat1/2`,
  capacity 42) and park intermediates there too.
- **Hotel2 is shared with lids.** Every `lidded=False` move parks a lid in a Hotel2 slot for
  as long as the plate stays unlidded. Filling all 13 slots with plates and then unlidding
  them leaves no park slot ("There is no free slot in the lid storage" at runtime). Budget
  slots for the lids in flight: a plate unlidded **while parked in Hotel2** occupies two.
- The `Fridge` is a `LabwareStorageResource`, not an incubator: no `incubate()`, no
  temperature to set. Just a cold place to park a plate.
- Storage is `lidded=True` **by default, not by requirement** — an explicit request for an
  open park, or for the lid to go back on at a named place, outranks it (`mover.md` §3.2,
  tier 2).
