# Worked examples — brief extract to process file

Two translations: a scientific assay, and a handling-only request where the brief's
*Handling requirements* are the whole point.

---

## 1. An assay — fix, wash, seal, image

Brief extract:

> **Plates:** 4 plates, one group `cells` — adherent cells, start in the incubator.
> **Procedure:** 1. `cells` — fix each plate; protocol name `[given]`.
> 2. `cells` — wash each plate, ~3 min; protocol name `[given]`.
> 3. `cells` — seal each plate. 4. `cells` — image each plate, ~60 min; protocol
> `<protocol name needed: 5-channel acquisition, ~60 min>`.
> **Timing constraints:** wash 20–21 min after that plate's fix.
> **Identity / barcodes:** read on first handling.
> **Endpoint:** sealed, imaged, returned to a hotel.

Bind all three names as constants — the two given ones verbatim, the missing one as a visible
TODO. Nothing else about the file changes.

```python
"""Generated from protocol_designs/fix_wash_seal_image.md."""

from cage2_automation.processes.basic_process import BasicProcess


class FixWashSealImage(BasicProcess):
    def __init__(self):
        super().__init__(num_plates=4, process_name="FixWashSealImage", priority=7)

    def init_service_resources(self):
        super().init_service_resources()
        for i, cont in enumerate(self.containers):
            cont.set_start_position(self.incubator1, i)   # 4 ≤ Cytomat1 capacity (42) ✓

    def process(self):
        fix_protocol   = ...    # ← the exact strings the brief gave, verbatim
        wash_protocol  = ...
        image_protocol = "<TODO: 5-channel acquisition, ~60 min>"   # placeholder

        for cont in self.containers:                       # group `cells`
            # step 1 — fix
            self.robot_arm.move(cont, self.washer, lidded=False, read_barcode=True)
            self.washer.run_protocol(labware=cont, protocol=fix_protocol,
                                     label=f"fix_{cont.name}")
            self.robot_arm.move(cont, self.hotel1, lidded=True)

            # step 2 — wash, 20-21 min after this plate's fix
            self.robot_arm.move(cont, self.washer, lidded=False)
            self.washer.run_protocol(labware=cont, protocol=wash_protocol, duration=180,
                                     relations=[
                                         ("min_wait", f"fix_{cont.name}", [20*60]),
                                         ("max_wait", f"fix_{cont.name}", [21*60]),
                                     ])

            # step 3 — seal
            self.robot_arm.move(cont, self.sealer)
            self.sealer.seal_plate(cont)

            # step 4 — image on any free microscope
            self.robot_arm.move(cont, self.squid_pool)
            self.squid_pool.run_protocol(labware=cont, protocol=image_protocol, duration=60*60)
            self.robot_arm.move(cont, self.hotel1)         # endpoint
```

From the brief: counts, order, the two given protocol names, the 20–21 min window, the barcode
read, the endpoint. Added by you: every `move`, every `lidded=`, the `label`, the seconds
conversion, `squid_pool` rather than a pinned scope. That split is the whole skill — and the
missing third name cost nothing: the file is complete, all three layers pass, and the report
is one line, *"`image_protocol` still needs its name"*.

---

## 2. A handling requirement — the lid state the human pinned

Not every request is an assay. A handling or device check carries no science to translate, and
everything it *does* state is a given, including the mechanics you would otherwise choose
yourself (`mover.md` §3.2, tier 2).

Brief extract:

> **Plates:** 1 plate, group `test_plate` — empty, starts in Hotel2.
> **Procedure:** 1. `test_plate` — move into the incubator. 2. `test_plate` — rest there 30 s.
> 3. `test_plate` — return to Hotel2.
> **Timing constraints:** the rest lasts 30 s.
> **Handling requirements:** `test_plate` — lid **off** while it is in the incubator
> `[entailed]`, from "putting the lid back on"; lid **back on** when it returns to Hotel2
> `[given]`.
> **Endpoint:** `test_plate` — lidded, back in Hotel2.

The two handling bullets are **not** two steps. They are a **pair**, and they are the `lidded=`
of the moves in steps 1 and 3 (`mover.md` §3.3). The human never said "lid off" —
`[entailed]` is the brief spelling out what "putting the lid back on" requires, and it binds
exactly like `[given]`:

```python
"""Generated from protocol_designs/lidding_test.md."""

from cage2_automation.processes.basic_process import BasicProcess


class LiddingTest(BasicProcess):
    def __init__(self):
        super().__init__(num_plates=1, process_name="LiddingTest")

    def init_service_resources(self):
        super().init_service_resources()
        for i, cont in enumerate(self.containers):
            cont.set_start_position(self.hotel2, i)       # 1 ≤ Hotel2 capacity (13) ✓

    def process(self):
        cont = self.containers[0]                         # group `test_plate`
        # state: lidded. Step 1, carrying "lid off while it is in the incubator"
        self.robot_arm.move(cont, self.incubator1, lidded=False)
        # step 2 — a 30 s rest, no setpoint: this is not a thermal hold
        self.incubator1.incubate(cont, duration=30, temperature=None)
        # step 3, carrying "lid back on when it returns to Hotel2"
        self.robot_arm.move(cont, self.hotel2, lidded=True)
        # state: lidded — the Endpoint, reached
```

What makes this right:

- **`lidded=False` on the move in**, although the Cytomat is a dry device whose default is
  lidded. The request outranks the default; wetness never entered into it.
- **`lidded=True` on the move out** does something only because the lid came off in step 1.
  With `lidded=True` on *both* moves, or the first move carrying **no** `lidded=` at all, the
  file still passes all three validator layers, executes **no** lidding action, and the test
  proves nothing — the failure this example exists for, and the one the trace `lidded →
  (Cytomat1) lidded → (Hotel2) lidded` makes visible (`mover.md` §3.1, §3.3).
- **`temperature=None`**: nothing asked for a temperature, so none is set (`incubator.md` §2).
  Proposing 37 °C here would be inventing science.
- One plate in Hotel2, with its lid parked in a second Hotel2 slot while it is off
  (`storage.md` §3).

From the brief: the plate, the order, the 30 s, both lid states, the endpoint. Added by you:
the resource names, `temperature=None`, the seconds, and nothing else.
