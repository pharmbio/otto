# Microscopes — `self.squid1`, `self.squid2`, `self.squid_pool`

**Kind:** `MicroscopeServiceResource` · **Category:** `microscopes`

| attr | `name=` | capacity | use |
| --- | --- | --- | --- |
| `squid_pool` | `None` → **pool** | — | **prefer this**: any free microscope |
| `squid1` | `Squid1` | 1 | only when the image must come from this scope |
| `squid2` | `Squid2` | 1 | only when the image must come from this scope |

Squid open-source microscopes, driven by `SquidWrapper` → `ProtocolController.RunProtocol`.

## 1. Method

```python
def run_protocol(self, protocol, labware, **kwargs)      # default duration 150 s
```

Verified against `pythonlab/resources/services/microscope.py`. The only method on this class
— there is no `acquire`, `focus`, `snap`, or channel argument. Channels, exposure and well
selection all live inside the named protocol on the Squid server.

```python
image_protocol = ...        # ← the name the brief gave you, verbatim

self.robot_arm.move(cont, self.squid_pool)
self.squid_pool.run_protocol(labware=cont, protocol=image_protocol, duration=60*60)
self.robot_arm.move(cont, self.hotel1)
```

## 2. Prefer the pool

`squid_pool` is constructed with `name=None` — "any free device of this kind". The scheduler
then places imaging on whichever Squid is free, almost always what you want for a plate
batch:

```python
for cont in self.containers:
    self.robot_arm.move(cont, self.squid_pool, lidded=True)
    self.squid_pool.run_protocol(labware=cont, protocol=imaging_protocol,
                                 duration=30*60)
    self.robot_arm.move(cont, self.hotel1, lidded=True)
```

Pin `squid1`/`squid2` only for a real constraint (a specific objective, a calibration);
pinning halves throughput for a batch.

A pool device has no `name=`, so the validator checks only the plate's *device class* across
a pool move, not the device name — and no `platform_config.yaml` key is required.

## 3. Rules

- **Imaging is long.** Set `duration=` from the real acquisition time (`30*60`, `60*60`); the
  150 s default wrecks the schedule.
- **Capacity 1 per scope.** Move the plate off when acquisition is done.
- Image **lidded by default** — the Squid images through the plate bottom, and the lid
  protects the sample (`usual_process.py` images lidded). A default, not a device
  requirement: an explicit request to image open wins (`mover.md` §3.2, tier 2).
- `protocol` must exist on the Squid server and comes from the **brief** (SKILL.md §0).
  Imaging protocols are **not** covered by the orchestrator's protocol-existence check
  (Washer, MultiFlow and BlueWasher only), so an invented name fails at runtime with the
  plate already on the scope, and nothing catches it earlier.
- To image immediately after another step, use `relations=[("direct_after", "<label>", [])]`
  (`scheduling.md`); `cytomat_test.py` shows the form.
