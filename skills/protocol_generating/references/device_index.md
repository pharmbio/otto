# pythonlab API reference — device index

One file per device. Read this index, then **only the files for the devices your recipe
touches**, plus `scheduling.md` (it applies to every step).

Signatures are verified against the **installed** pythonlab
(`pythonlab/resources/services/*.py`), this repo's `cage2_automation/device_wrappers/` (what the
SiLA layer actually accepts), and the working processes in `cage2_automation/processes/`. Where
the framework and this repo differ, **the repo form wins** — it matches the installed
version.

Every method call **appends a step to the graph**. You never get hardware results back,
except `human.request_number` (`human.md`).

---

## 1. Device → reference file

Snapshot of this lab (Uppsala cage2_automation 2), from `BasicProcess.create_resources`
(`cage2_automation/processes/basic_process.py`) + `cage2_automation/platform_config.yaml`. **A
convenience, not the source of truth** — re-read those two files and confirm before authoring
(SKILL.md §0.1, §3).

| `self.<attr>` | pythonlab kind | `name=` | config category | capacity | read |
| --- | --- | --- | --- | --- | --- |
| `robot_arm` | `MoverServiceResource` | `PFonRail` | `movers` | 1 | [mover.md](mover.md) |
| `hotel1` | `LabwareStorageResource` | `Hotel1` | `storage` | 6 | [storage.md](storage.md) |
| `hotel2` | `LabwareStorageResource` | `Hotel2` | `storage` | 13 | [storage.md](storage.md) |
| `fridge` | `LabwareStorageResource` | `Fridge` | `fridges` | 42 | [storage.md](storage.md) |
| `incubator1` | `IncubatorServiceResource` | `Cytomat1` | `incubators` | 42 | [incubator.md](incubator.md) |
| `incubator2` | `IncubatorServiceResource` | `Cytomat2` | `incubators` | 42 | [incubator.md](incubator.md) |
| `washer` | `WasherDispenserServiceResource` | `Washer` | `washers` | 1 | [washer.md](washer.md) |
| `dispenser` | `WasherDispenserServiceResource` | `MultiFlow` | `dispensers` | 1 | [multiflow.md](multiflow.md) |
| `bluewasher` | `WasherDispenserServiceResource` | `BlueWasher` | `washers` | 1 | [bluewasher.md](bluewasher.md) |
| `squid1` | `MicroscopeServiceResource` | `Squid1` | `microscopes` | 1 | [microscope.md](microscope.md) |
| `squid2` | `MicroscopeServiceResource` | `Squid2` | `microscopes` | 1 | [microscope.md](microscope.md) |
| `squid_pool` | `MicroscopeServiceResource` | `None` (pool) | `microscopes` | — | [microscope.md](microscope.md) |
| `sealer` | `PlateSealerServiceResource` | `Sealer` | `sealers` | 1 | [sealer.md](sealer.md) |
| `echo` | `EchoServiceResource` (repo extension) | `Echo` | `acoustic_dispensers` | 2, `process_capacity: 1`, `allows_overlap: False` | [echo.md](echo.md) |
| `human` | `HumanServiceResource` | `Human` | `humans` | 2, `process_capacity: 99` | [human.md](human.md) |

Cross-device, not a device:

| Topic | read |
| --- | --- |
| `label` / `relations`, `min_wait` / `max_wait` / `wait_cost`, durations | [scheduling.md](scheduling.md) |
| lids (`lidded=`, a per-plate state machine with a precedence rule) and barcodes (`read_barcode=`) — both are **move** kwargs | [mover.md](mover.md) |

---

## 2. Operation → device

| Operation | Call | File |
| --- | --- | --- |
| Move a plate anywhere | `self.robot_arm.move(cont, target)` | mover.md |
| Park / retrieve a plate | `move(cont, self.hotel1 / hotel2 / fridge)` | storage.md |
| Incubate at temperature | `self.incubator1.incubate(cont, duration=…, temperature=…)` | incubator.md |
| Wash (BioTek 405-class) | `self.washer.run_protocol(...)` / `execute_custom_steps(...)` | washer.md |
| Dispense (MultiFlo FX-class) | `self.dispenser.run_protocol(...)` / `execute_custom_steps(...)` | multiflow.md |
| Wash + centrifuge (BlueWasher) | `self.bluewasher.run_protocol(...)` / `execute_custom_steps(...)` | bluewasher.md |
| Image | `self.squid_pool.run_protocol(...)` | microscope.md |
| Seal | `self.sealer.seal_plate(cont)` | sealer.md |
| Acoustic transfer | `survey_for_protocol` → `execute_transfer_protocol` | echo.md |
| Manual step / runtime branch | `ask_for_ok` / `do_task` / `request_number` | human.md |

No row matches the operation you need → **stop and report it** (SKILL.md §1, Golden rule).

---

## 3. The four rules that apply to every file here

1. **Durations are in seconds.** `15*60`, never `15` (`scheduling.md` §1).
2. **Precede every device interaction with a `move`** bringing the plate there — and normally
   follow it with one, to free the device.
3. **Invent nothing.** Only resources from `create_resources`, methods/kwargs from these
   files, and device `name=`s that are keys in `platform_config.yaml`. Every protocol name
   and file path comes from the **brief** (SKILL.md §0).
4. **A lid is a move kwarg with a precedence rule.** Wet devices (washer, dispenser,
   BlueWasher, Echo) **force** `lidded=False`; everywhere else an explicit request wins, and
   the lidded default applies only where nothing was asked. A `lidded=` that restates the
   plate's current state does nothing at all, silently — so trace the state per plate
   (`mover.md` §3).
