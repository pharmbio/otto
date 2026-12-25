# Plate sealer — `self.sealer` (`name="Sealer"`)

**Kind:** `PlateSealerServiceResource` · **Category:** `sealers` · **Capacity:** 1

Heat-seals a plate. Driven by `PlateSealerWrapper` → `ProtocolController.RunProtocol`.

## 1. Method

```python
def seal_plate(self, labware, **kwargs)      # default duration 60 s
```

Verified against `pythonlab/resources/services/sealer.py`. The only method on this class, and
it takes **no `protocol` argument** — the wrapper always calls the server's fixed protocol.
There is no `peel`/`unseal` resource in this lab.

```python
self.robot_arm.move(cont, self.sealer)
self.sealer.seal_plate(cont)
self.robot_arm.move(cont, self.hotel1)
```

## 2. Rules

- **Capacity 1.** Always move the plate off afterwards, or the sealer blocks every other
  plate that needs it.
- Sealing happens **lidded by default** — a dry operation, so no `lidded=False` is forced on
  it (`mover.md` §3.2: tier 1 covers wet devices only). In practice the moves around it carry
  the plate's existing lid state (`usual_process.py`, `show_process.py`).
- A sealed plate stays sealed for the rest of the process; nothing here removes a seal.
  **Where the seal goes is the brief's call.** A brief that seals a plate before a later wet
  step on that plate will pass the validator and be physically wrong: stop and report it
  (SKILL.md §1), never silently re-order the brief.
- Override the 60 s default with `duration=` when you know the real cycle time.
- `label=` / `relations=` work here as on any step (`scheduling.md`) — e.g. seal directly
  after a transfer.

## 3. Typical placement

```python
# ... last wet step done, now seal and store (usual_process.py)
self.robot_arm.move(cont, self.sealer)
self.sealer.seal_plate(cont)
self.robot_arm.move(cont, self.hotel1)

# Echo destination plates: transfer, then seal each one (show_process.py)
for dest_plate in dest_plates:
    self.robot_arm.move(dest_plate, self.sealer)
    self.sealer.seal_plate(dest_plate)
    self.robot_arm.move(dest_plate, self.incubator2)
```
