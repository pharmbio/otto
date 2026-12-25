# Automation Platform Overview — Uppsala Cage 2 (`cage2_automation`)

What the cage2_automation is, which instruments sit in it, what each one is for, and how a written
protocol turns into hardware motion.

`cage2_automation/` is not an application. It is the lab-specific plug-in that
[`laborchestrator`](https://gitlab.com/OpenLabAutomation) imports — an instance of the
[OpenLabAutomation adaption-template](https://gitlab.com/OpenLabAutomation/adaption-template)
describing **one** physical enclosure: *Cage 2, Uppsala*. It contributes three things and
nothing else:

1. the device inventory (`platform_config.yaml`),
2. the experiment descriptions (`processes/*.py`),
3. the glue from an abstract process step to a concrete instrument command
   (`worker_adaption.py` + `device_wrappers/*.py`).

## Contents

- [1. How the platform is put together](#1-how-the-platform-is-put-together)
- [2. The device inventory at a glance](#2-the-device-inventory-at-a-glance)
- [3. The devices in detail](#3-the-devices-in-detail)
- [4. Cross-cutting concepts](#4-cross-cutting-concepts)
- [5. What this cage2_automation cannot do](#5-what-this-cage2_automation-cannot-do)
- [6. Runtime services](#6-runtime-services)
- [7. Registries, and what breaks when they disagree](#7-registries-and-what-breaks-when-they-disagree)
- [8. Where to look next](#8-where-to-look-next)

---

## 1. How the platform is put together

### 1.1 Three layers, kept in sync by hand

```
processes/*.py            pythonlab       WHAT to do    (plates, moves, protocol names)
        │
        │  laborchestrator + labscheduler turn the step graph into a timed schedule
        ▼
worker_adaption.py        Worker          WHO does it   (device → wrapper → SiLA client)
        ▼
device_wrappers/*.py      SiLA 2          HOW to say it (step.function → SiLA command)
```

- **Layer 1 — the process.** A `BasicProcess` subclass declares plates and calls methods on
  service resources (`self.robot_arm.move(...)`, `self.washer.run_protocol(...)`). Nothing
  executes; each call *appends a step to a graph*. Durations, priorities and timing
  relations are declared here.
- **Layer 2 — the scheduler + worker.** `laborchestrator` asks `labscheduler` (default
  solver: **CP-Solver**, 3 s budget) for a timed assignment of steps to devices, then
  `Worker.execute_process_step` fires each step when its start time arrives and its
  prerequisites hold.
- **Layer 3 — the wrappers.** One class per device implements the single contract
  `DeviceInterface.get_SiLA_handler(step, labware, sila_client, **kwargs) -> Observable`.
  It branches on `step.function` and returns a running, observable SiLA command.

### 1.2 The files that define the platform

| File | Role |
| --- | --- |
| `config.py` | The entry point `laborchestrator` reads: worker class, process module, status DB, lab config path, solver + scheduling budget, GUI defaults. |
| `platform_config.yaml` | The inventory: category → device name → `capacity` (plus `process_capacity`, `allows_overlap`), and `pythonlab_translation` mapping each category to a pythonlab `ServiceResource` class. |
| `worker_adaption.py` | Four registries — `USE_REAL_SERVERS`, `device_wrappers`, `sila_server_name`, `interactive` — plus lid handling, barcode capture, destination-position policy and the pre-run prerequisite check. |
| `device_wrappers/` | One wrapper per device family; `device_interface.py` holds the contract, `labware_site.py` the SiLA LabwareTransfer typing. |
| `processes/` | Experiment descriptions. `basic_process.py` builds the complete Cage 2 resource set that every process inherits. |
| `server_memory.py` | Caches discovered SiLA servers in `known_servers.json`. |
| `slack_bot.py` | DMs run errors to a Slack user. |
| `start_servers.py` | Starts the demo SiLA servers (human, generic arm, greeter) on 50053+. |

### 1.3 Communication

Everything instrument-facing speaks **SiLA 2** over gRPC. Servers are found by *server
name* (zeroconf discovery, with a JSON cache), not by hard-coded address — the port table in
[§6.4](#64-sila-server-ports) is documentation, not configuration.

---

## 2. The device inventory at a glance

Source of truth: `platform_config.yaml` + `BasicProcess.create_resources()`.

| Process attribute | Device name | Category | Capacity | pythonlab resource | Live? |
| --- | --- | --- | --- | --- | --- |
| `self.robot_arm` | `PFonRail` | `movers` | 1 | `MoverServiceResource` | ✅ real |
| `self.hotel1` | `Hotel1` | `storage` | 6 | `LabwareStorageResource` | passive |
| `self.hotel2` | `Hotel2` | `storage` | 13 | `LabwareStorageResource` | passive |
| `self.fridge` | `Fridge` | `fridges` | 42 | `LabwareStorageResource` | passive |
| `self.incubator1` | `Cytomat1` | `incubators` | 42 | `IncubatorServiceResource` | ✅ real |
| `self.incubator2` | `Cytomat2` | `incubators` | 42 | `IncubatorServiceResource` | ✅ real |
| `self.washer` | `Washer` | `washers` | 1 | `WasherDispenserServiceResource` | ✅ real |
| `self.bluewasher` | `BlueWasher` | `washers` | 1 | `WasherDispenserServiceResource` | ✅ real |
| `self.dispenser` | `MultiFlow` | `dispensers` | 1 | `WasherDispenserServiceResource` | ✅ real |
| `self.echo` | `Echo` | `acoustic_dispensers` | 2 · `process_capacity: 1` · `allows_overlap: False` | `EchoServiceResource` *(repo extension)* | ✅ real |
| `self.squid1` | `Squid1` | `microscopes` | 1 | `MicroscopeServiceResource` | ⚠️ simulated |
| `self.squid2` | `Squid2` | `microscopes` | 1 | `MicroscopeServiceResource` | ⚠️ simulated |
| `self.squid_pool` | *(name `None` → pool)* | `microscopes` | — | `MicroscopeServiceResource` | ⚠️ simulated |
| `self.sealer` | `Sealer` | `sealers` | 1 | `PlateSealerServiceResource` | ⚠️ simulated |
| `self.human` | `Human` | `humans` | 2 hands · `process_capacity: 99` | `HumanServiceResource` | ✅ real |
| *(no resource)* | `BCReader` | — | — | — | ✅ real, used via moves |

**"Live?"** means presence in `USE_REAL_SERVERS` in `worker_adaption.py`. Anything absent is
**simulated**: the worker returns a `DummyHandler` that sleeps a random 2–12 s and reports
success, *ignoring* the step's declared `duration`. That is a per-deployment switch, not a
statement about the hardware — the Squids and the Sealer are physically present but are
currently not driven from the orchestrator.

**Capacity** is slot count, and the scheduler enforces it. Note the asymmetry that shapes
every protocol: transport, wash, dispense, seal, image and acoustic transfer are all
**capacity 1** — strictly one plate at a time — while the incubators (42 each) and the
fridge (42) are where a batch actually lives.

---

## 3. The devices in detail

### 3.1 Transport — `PFonRail` (the mover)

**What it is.** A PreciseFlex-class robot arm on a linear rail, capacity 1. It is the only
way a plate changes location in the cage2_automation; every other device is a destination.

**What it does.** `self.robot_arm.move(labware, target_loc, **kwargs)` — and a rarely needed
standalone `read_barcode(labware)`. Recognised move kwargs:

| kwarg | meaning |
| --- | --- |
| `lidded` | the lid state to *establish at the destination* ([§4.2](#42-lids)) |
| `read_barcode` | read the plate's barcode en route ([§4.3](#43-barcodes)) |
| `assumed_barcode` | bind the plate to an expected barcode |
| `position` | request a specific slot on the target (0-based) |
| `role` | **Echo only** — `"source"` or `"destination"` ([§3.5](#35-acoustic-compound-transfer--echo)) |
| `label`, `relations` | timing links for the scheduler |

**How the move actually runs.** `LabwareTransferHandler` (in
`generic_robot_arm_wrapper.py`) implements the SiLA *LabwareTransfer* feature as a
handshake, not a blind pick-and-place:

```
source.PrepareForOutput  ─┐
arm.PrepareForInput      ─┴→ arm.GetLabware(handover, intermediate_actions)
                            → source.LabwareRemoved       (fire-and-forget thread)
arm.PrepareForOutput     ─┐
target.PrepareForInput   ─┴→ arm.PutLabware(handover, intermediate_actions)
                            → target.LabwareDelivered     (fire-and-forget thread)
```

Devices that participate in that handshake are listed in `interactive`: **Echo, Washer,
Sealer, Cytomat1, Cytomat2, BlueWasher, MultiFlow**. Hotels and the fridge are passive
shelves — the arm just places into them.

> ⚠️ **1-based handover positions.** The SiLA LabwareTransfer feature counts slots from 1
> while everything else in the stack counts from 0. The wrappers add `+ 1` at that boundary.
> Do not add it a second time.

### 3.2 Storage and environment — hotels, fridge, Cytomats

| Device | What it is | Used for |
| --- | --- | --- |
| **Hotel1** (6), **Hotel2** (13) | Passive room-temperature plate racks | Working buffer: staging plates, parking a plate mid-run. Small and shared with run traffic — not bulk storage. **Hotel2 is also the lid store** (`LID_STORAGE`), so leave free slots in it or unlidding fails. |
| **Fridge** (42) | A passive cold shelf | Cold parking. **No settable temperature** — it is not a cold incubator. |
| **Cytomat1**, **Cytomat2** (42 each) | Automated incubators with SiLA servers, interactive handover | Timed holds at a set temperature — `incubate(cont, duration=…, temperature=…)`, seconds and °C, neither with a default. At 42 slots each they double as the platform's bulk storage: where a batch waits while the capacity-1 devices work through it one plate at a time. |

> ⚠️ **Known gap.** `Cytomat1`/`Cytomat2` appear in `USE_REAL_SERVERS` and `sila_server_name`
> but have **no entry in `device_wrappers`**. Moves *into* a Cytomat work (they are executed
> by `PFonRail`, which reaches the Cytomat through the `interactive` handshake), but an
> `incubate()` step is dispatched to the Cytomat itself and raises `KeyError: 'Cytomat1'`,
> which `laborchestrator` logs as a failed step start. A Cytomat wrapper is the missing piece.

### 3.3 Washing — `Washer` and `BlueWasher`

Both are capacity 1, both require the plate **unlidded**, and both expose exactly two
methods on `WasherDispenserServiceResource`:

```python
run_protocol(protocol, labware, **kwargs)        # default duration 120 s
execute_custom_steps(steps, labware, **kwargs)   # default duration 120 s
```

A protocol name is *not* a method — always `run_protocol(protocol=<name>, labware=cont)`.

**`Washer` — the BioTek 405-class plate washer.** Driven through `lhc_python` by
`WasherDispenserWrapper` → `ProtocolExecutionService`. Buffer exchange, aspirate/dispense
cycles, fixation washes; can leave a defined residual volume per well (that is what a name
like `3_W_1X_beforePFA_leaves20ul_PBS.LHC` encodes). Custom steps are `lhc_python` step
objects — `PrimeStep`, `EMWashStep` — serialised to strings and sent to
`ExecuteCustomProtocol` (see `processes/washer_test.py`).

**`BlueWasher` — a BlueCatBio-class centrifugal washer.** Its own SiLA server
(`BlueProtocolExecutionService`) via `BlueWasherWrapper`. It washes **and centrifuges**,
which makes it the tool for spheroids and loosely attached cells that an aspirating washer
would pull off the plate. It is the only spin capability in the cage2_automation. Custom steps are
`bluewasher_sila` commands — `Prime`, `Dispense`, `Centrifugation` (see
`processes/bluewasher_test.py`). Its protocol names may carry a leading numeric index
(`"3 my_protocol"`); the prerequisite check strips index, directory and suffix before
comparing.

### 3.4 Dispensing — `MultiFlow`

A MultiFlo FX-class multi-channel reagent dispenser, capacity 1, plate unlidded, same
`WasherDispenserServiceResource` class and same two methods as the washers — what differs is
which server the step routes to.

Where the washer *removes* liquid, the dispenser *adds* it: PFA, Triton, stain mixes, media.
It dispenses the **same pattern to the whole plate** (or a well subset defined inside the
protocol) — it is not a cherry-picking liquid handler. Each reagent line normally needs a
separate **prime** protocol run before its dispense; `processes/multiflow_test.py` shows
priming with raw `DemoStep` definitions.

### 3.5 Acoustic compound transfer — `Echo`

**What it is.** An Echo 550 acoustic dispenser: nanolitre, tip-free, well-to-well transfer
from a **source** plate to a **destination** plate. This is how compounds get onto assay
plates. It is driven by `EchoServiceResource`, a **repo extension** to pythonlab
(`processes/pythonlab_extensions/echo_service_resource.py`), through `EchoWrapper` →
`EchoProtocolController`.

**The most constrained device in the cage2_automation:** `capacity: 2` (it holds a source *and* a
destination), but `process_capacity: 1` and `allows_overlap: False` — it does exactly one
operation at a time. S source plates × D destination plates is S×D sequential transfers.

**Two methods, and the order matters:**

```python
echo.survey_for_protocol(source_plate, protocol, **kwargs)                 # first
echo.execute_transfer_protocol(source_plate, target_plate, protocol, ...)  # then
```

`protocol` may be either a **name string** (a CSV on the Echo server) or a **pandas
DataFrame** transfer map, and that choice changes the generated step function:

| call | `protocol` type | `step.function` | default duration |
| --- | --- | --- | --- |
| `survey_for_protocol` | `str` | `survey` | 70 s |
| `survey_for_protocol` | `DataFrame` | `custom_survey` (rectangle derived from the map) | `num_rows * num_cols` |
| `execute_transfer_protocol` | `str` | `execute_protocol` | 120 s |
| `execute_transfer_protocol` | `DataFrame` | `custom_protocol` (columns *source well*, *destination well*, *transfer volume*) | `len(protocol)` |

> ⚠️ **Echo positions are fixed.** `role="source"` → position 0, `role="destination"` → 1
> (`Worker.determine_destination_position`). Omitting `role` on a move into the Echo logs a
> warning and picks the next free slot, which is usually wrong.

Plates also carry a `plate_type` (`plate.kwargs["plate_type"] = "384PP_DMSO2"` for a source,
`"384PP_Dest"` for a destination) — see `processes/echo5plates.py` and
`processes/full_echo_protocol.py`.

### 3.6 Readout — `Squid1`, `Squid2`

Two [Squid](https://github.com/hongquanli/octopi-research) open-source microscopes, capacity
1 each, driven by `SquidWrapper` → `ProtocolController.RunProtocol`.

```python
squid_pool.run_protocol(protocol, labware, **kwargs)     # default duration 150 s
```

That is the whole surface: no `acquire`, no `focus`, no channel argument. **Channels,
exposure, objective and well selection all live inside the named protocol on the Squid
server.** Prefer `self.squid_pool` (declared with `name=None`, so the scheduler assigns
whichever scope is free) over pinning `squid1`/`squid2`.

Imaging is normally the throughput ceiling — roughly 30–60 min per plate across two scopes.
Microscopy is also the **only readout in this cage2_automation**: there is no plate reader.

### 3.7 Finishing — `Sealer`

A heat sealer, capacity 1. `self.sealer.seal_plate(cont)` (default duration 60 s) →
`PlateSealerWrapper` → `ProtocolController.RunProtocol`.

**Sealing is irreversible here** — there is no de-sealer or peeler in the cage2_automation, so a sealed
plate is finished for that run. Seal only after a plate's last wet step.

### 3.8 Identification — `BCReader`

A barcode reader with its own SiLA server. It has no process resource and is never a move
target: it is used *through* the arm. `read_barcode=True` on a move adds `"read_barcode"` to
the move's `intermediate_actions`, and when the step finishes `Worker.process_step_finished`
pulls `LastBarcode` / `LastReadingTime` from the reader, checks the reading is newer than
the step start, and writes the barcode to the status DB. If the read failed it logs a
warning and assigns a random placeholder (`Grumpycat_<n>`) so the run continues.

### 3.9 The human as a device — `Human`

A scheduled operator, modelled like any other resource: `capacity: 2` (two hands),
`process_capacity: 99` (can be involved in many processes at once). Backed by a real
`human_server` SiLA server that puts a prompt in front of a person.

```python
human.ask_for_ok(cont)                                   # a go/no-go gate
human.do_task(cont, message="Put it in the freezer…")    # an instructed manual step
number = human.request_number(cont, message="…")         # the ONE call that returns a value
```

`request_number` is the only way a value comes back from the floor into the process, which
makes it the hook for runtime branching. Everything else in a process is fire-and-forget.
Use the human for anything the instruments cannot do ([§5](#5-what-this-cage2_automation-cannot-do)) —
but a manual step is not free, and one person handles a plate or two at a time.

---

## 4. Cross-cutting concepts

### 4.1 Labware

Plates are `LabwareResource` objects created by `BasicProcess` (`lidded=True, filled=False`
by default) and given a start position in `init_service_resources()`:

```python
cont.set_start_position(resource=self.incubator1, position=i)
```

At runtime each plate is a `ContainerInfo` carrying `barcode`, `current_device`,
`current_pos`, `lidded`, `lid_site`, `filled`. Before every step the worker re-reads that
record from the status DB — by barcode first, falling back to position — because **the
database is considered more reliable than the in-memory plan**.

### 4.2 Lids

`lidded=` is a **move kwarg**, not a step: it declares the lid state to establish *at the
destination*. The worker compares it to the plate's current state and, only if they differ,
appends an intermediate action to the move:

- `lidded=False` → find the first free slot in **Hotel2** (`LID_STORAGE`), issue
  `unlid_Hotel2_<slot>`, and remember the slot in `step.data["lid_target"]`.
- `lidded=True` → read the lid's remembered site and issue `lid_<device>_<pos>`.

Consequences worth internalising: wet devices (washer, dispenser, BlueWasher, Echo) require
`lidded=False`; a `lidded=` that restates the plate's current state does **nothing, silently**;
and if Hotel2 has no free slot, unlidding fails.

### 4.3 Barcodes

See [§3.8](#38-identification--bcreader). `assumed_barcode=` on a move binds a plate to an
expected string — `full_echo_protocol.py` uses a round of read-and-replace moves at the top
of the run to confirm that the plates on the deck are the ones the transfer map names.

### 4.4 Scheduling hints

Timing is declared in the process, in **seconds**, and enforced by the solver:

- `duration=` on a step — the scheduler's estimate of how long the device is busy.
- `label="fix_A"` names a step so later steps can refer to it.
- `relations=[("min_wait", "fix_A", [1200]), ("max_wait", "fix_A", [1260])]` — the
  fix→wash window that makes a cell-painting protocol correct.
- `cont.wait_cost(40)` — how expensive it is to leave *this* plate idle, which is how you
  tell the solver a plate is sitting open and evaporating.
- `priority=` on the process (0 = highest).

A tight window shrinks as plates queue: "wash 20–21 min after fix" is easy for 4 plates and
impossible for 20, because every plate needs the same single washer inside its own
one-minute window.

### 4.5 Named protocols are device-side files

Strings like `"3_W_1X_beforePFA_leaves20ul_PBS.LHC"` or
`"4.1_D_SA_60ul_PFA.LHC"` are **file names on that instrument's server**. They are not a
registry, and no list of the real ones exists in this repo. `check_prerequisites` verifies
them against the server for **`Washer`, `MultiFlow`, `BlueWasher` only** — an Echo or Squid
protocol name is not checked at all and fails with the plate already committed.

Never copy a protocol name from an example process into a new one. Several example files
pass `""` to the live call and keep the descriptive names only in commented-out lines.

### 4.6 Simulation

A device absent from `USE_REAL_SERVERS` is transparently simulated: `DummyHandler` sleeps
`randint(2, 12)` seconds and reports success. The whole package also stays importable on
machines without the hardware stack — every driver import
(`echo_server`, `cell_washer`, `bluewasher_sila`, `genericroboticarm`, `lhc_python`,
`microscope_server`, `sealer_server`, `human_server`) sits under `try/except
ModuleNotFoundError` with a fallback to a plain `SilaClient`. Keep that pattern when adding
a wrapper.

---

## 5. What this cage2_automation cannot do

Design around these, or route them to a person:

- **No plate reader** — no absorbance, fluorescence-intensity or luminescence endpoint.
  Microscope imaging is the only readout.
- **No tip-based liquid handler** — no cherry-picking, no per-well pipetting, no serial
  dilution on deck. Compounds arrive by acoustic transfer from a prepared source plate;
  bulk reagents by whole-plate dispense.
- **No standalone centrifuge** — only the BlueWasher's built-in spin.
- **No de-sealer or peeler** — sealing is terminal for that plate in that run.
- **No cell seeding, trypsinising, passaging or counting** — cells arrive already seeded.
- **No settable cold incubation** — the fridge is a passive shelf.
- **No aspiration to dryness by design** — washers leave a residual volume per well. Truly
  dry wells need a manual step.
- **No thermocycling; no shaking outside an incubator hold.**

---

## 6. Runtime services

### 6.1 Status database

`config.py` wires in `platform_status_db` (`StatusDBImplementation`) as the authority on
where every plate is, what its barcode is, and whether it is lidded. The worker reads from
it before each step and writes back barcode reads and lid/unlid events. Set `db_client =
None` to run without it.

### 6.2 Server discovery

`Worker.get_client(device_name)` resolves a device to a SiLA client in three tiers: reuse a
cached client (re-verifying `SiLAService.ServerName`), else load address/port from
`ServerMemory`'s `known_servers.json`, else zeroconf-discover by server name (5 s timeout)
and memorise the result. A cached entry whose server name no longer matches is dropped —
delete `known_servers.json` if discovery goes stale.

### 6.3 Pre-run checks and error reporting

`check_prerequisites(process)` runs once when a process starts and reports, without
blocking: clients that could not be created; `interactive` devices the arm is not set up
for, plus an actual `ConnectToDevice` attempt for each; whether the BlueWasher is connected
*and* initialized; and whether every washer/dispenser/BlueWasher protocol name in the
process exists on its server.

At runtime, `report_error` DMs failures to Slack (`slack_bot.py`, needs `SLACK_BOT_TOKEN`;
without it the module raises `ImportError` and the worker degrades to printing).

### 6.4 SiLA server ports

Documentation only — servers are located by name, not port.

| Server | Port |
| --- | --- |
| PF (`PFonRail`) | 50052 |
| BCReader | 50053 |
| BlueWasher | 50054 |
| Washer | 50055 |
| Cytomat1 | 50056 |
| Cytomat2 | 50057 |
| Echo | 50058 |
| MultiFlow | 50059 |
| Sealer | 50060 |
| Squid | 50061 |
| Ot2Controller | 50065 |
| Scheduler | 50066 |

`Ot2Controller` (an Opentrons controller) has a reserved port but is **not** part of the
configured inventory — it has no entry in `platform_config.yaml`, no resource and no wrapper.

### 6.5 Running it

Use the **`safechem` conda env** — it carries `laborchestrator` / `labscheduler` /
`pythonlab`.

```bash
# orchestrator + Dash GUI (arm view, labware DB view, SiLA browser)
python -m laborchestrator.start_script

# demo SiLA servers (human, generic arm, greeter) on 50053+
start_sila_servers

# validate a process file — parse / schedule / simulate — from the repo root
python skills/protocol_generating/scripts/validation.py \
    cage2_automation/processes/<process>.py cage2_automation/platform_config.yaml
```

---

## 7. Registries, and what breaks when they disagree

Adding or renaming a device touches **five** places, and a mismatch fails quietly:

| # | Place | What goes in it | If it is missing |
| --- | --- | --- | --- |
| 1 | `platform_config.yaml` | category → name → `capacity` | The scheduler does not know the device exists. |
| 2 | `processes/basic_process.py` | a `ServiceResource` whose `name=` matches | Processes cannot address it. |
| 3 | `device_wrappers/<x>_wrapper.py` + `__init__.py` export | `get_SiLA_handler` | `KeyError` at step dispatch ([§3.2](#32-storage-and-environment--hotels-fridge-cytomats)). |
| 4 | `worker_adaption.py` → `sila_server_name` | device name → SiLA server name | `get_client` returns `None`; the step silently simulates. |
| 5 | `worker_adaption.py` → `USE_REAL_SERVERS` (and `interactive`, if it does handshaked handover) | the device name | Steps run as a 2–12 s sleep; handovers into it are blind. |

The category in (1) must also have a row in `pythonlab_translation` at the bottom of
`platform_config.yaml`, mapping it to the `ServiceResource` class processes must use.

---

## 8. Where to look next

| Question | File |
| --- | --- |
| Exact pythonlab signatures, per device | `skills/protocol_generating/references/device_index.md` → one file per device |
| Timing, labels, relations, durations | `skills/protocol_generating/references/scheduling.md` |
| Wet-lab capability menu (design-level) | `skills/protocol_design/references/lab_capabilities.md` |
| Working examples | `cage2_automation/processes/` — `cell_painting_spheroids.py` (wash/dispense/incubate loop), `full_echo_protocol.py` (multi-plate acoustic transfer), `*_test.py` (one device each) |
| Developer notes for this package | `cage2_automation/CLAUDE.md` |
| Install, ports, validator | repo-root `README.md` |
