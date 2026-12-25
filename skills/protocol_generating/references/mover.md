# Mover — `self.robot_arm` (`name="PFonRail"`)

**Kind:** `MoverServiceResource` · **Category:** `movers` · **Capacity:** 1

The only way a plate changes location, and the owner of the two cross-cutting plate-state
kwargs: **lids** (§3) and **barcodes** (§4).

## 1. Methods

```python
def move(self, labware, target_loc, **kwargs)       # verified: pythonlab/resources/services/moving.py
def read_barcode(self, labware, **kwargs)           # standalone read, duration fixed at 40 s
```

`target_loc` is a **service resource**, not a string — `self.washer`, `self.hotel1`,
`self.squid_pool`, … Positional or keyword both work:

```python
self.robot_arm.move(cont, self.washer)                 # repo's usual form
self.robot_arm.move(cont, target_loc=self.hotel2)      # equivalent (mover_test.py)
```

`read_barcode()` as its own step is rarely needed — prefer `read_barcode=True` on a move
(§4), which reads en route instead of costing a step.

## 2. Recognised move kwargs

| kwarg | type | meaning |
| --- | --- | --- |
| `lidded` | bool | lid state to **establish at the destination** |
| `read_barcode` | bool | capture the barcode during this move (§4) |
| `assumed_barcode` | str | bind the plate to an expected barcode (§4) |
| `position` | int | request a specific slot on the target (`0`-based) |
| `role` | `"source"` / `"destination"` | **Echo only** — see `echo.md` |
| `label`, `relations` | see `scheduling.md` | timing links |

Anything else lands in the step's `data` dict and reaches
`WorkerInterface.execute_process_step` as `device_kwargs` — harmless, but inert unless a
wrapper reads it. Never invent kwargs expecting an effect.

`position` is a *request*: omit it and the orchestrator picks the lowest free slot from the
status database. Pin a slot only when the science needs it, and keep it below that device's
`capacity` (`platform_config.yaml`) — the validator checks this.

**Duration:** not yours to set. `PythonLabReader.fill_transfer_times` assigns every move
40 s, +30 s when the step carries a `lidded` kwarg.

## 3. Lids

`lidded=True/False` declares the lid state to establish **at the destination**. The lid is
parked and retrieved automatically as an intermediate action of the move; the park is
`Hotel2` (`LID_STORAGE` in `cage2_automation/worker_adaption.py`), so leave free slots there.
Never manage lids any other way — there is no lid step, and no resource other than the
mover takes a `lidded` kwarg.

### 3.1 Lid state is a per-plate state machine

Every plate carries a lid state. It starts `True` (`BasicProcess.create_resources`), and
each `lidded=` kwarg **sets** it from there on. What the kwarg buys is the *transition*,
not the value:

| you pass | plate currently | what the arm does |
| --- | --- | --- |
| `lidded=False` | lidded | **unlid** — park the lid in the first free `Hotel2` slot |
| `lidded=True` | unlidded | **re-lid** — fetch that plate's lid from where it was parked |
| `lidded=False` | unlidded | nothing |
| `lidded=True` | lidded | nothing |
| omitted | either | nothing; the state carries over unchanged |

The last three rows are the trap. `worker_adaption.py` adds a lidding action only when the
requested state *differs* from the plate's current one (`if not desired_lidding_state ==
cont.lidded`), so a kwarg that restates the current state is a **silent no-op**: no error,
no warning, all three validator layers green — and the schedule still pays the +30 s that
carrying the kwarg adds to the move (§2). Track the state as you write, row by row.

**Omitting the kwarg is a decision too — and the quietest way to lose a requirement.** A
dry destination's default is "lidded", which an already-lidded plate *satisfies by doing
nothing*, so leaving `lidded=` off there feels free and even saves the 30 s. But if the
request wanted the plate **open** there, the requirement now exists nowhere: no kwarg, no
step, nothing for a reviewer or a validator to find. The last row is not the safe choice;
it is the invisible one.

- To start a plate unlidded, set `plate.lidded = False` in a `create_resources` override
  (`show_process.py`) — the initial value of the state machine, not a move.
- At run time the state is re-read from the status database before each move
  (`update_information_from_db`), so a plate physically open when the run starts behaves
  accordingly. Write the file against the process's own state machine; never try to encode
  a guess about the database.

### 3.2 Who decides the value — three tiers, in this order

1. **Device requirement — non-negotiable.** A wet, open device cannot take a lid:
   `washer`, `dispenser`, `bluewasher`, `echo` are always `lidded=False`. Nothing overrides
   this; a request to wash a lidded plate is reported back (SKILL.md §1), not honoured.

   ```python
   self.robot_arm.move(cont, self.washer, lidded=False)     # lid off, parked in Hotel2
   self.washer.run_protocol(labware=cont, protocol=wash_protocol, duration=180)
   self.robot_arm.move(cont, self.hotel1, lidded=True)      # lid back on
   ```

2. **An explicit request — outranks every default below.** The brief's *Handling
   requirements*, or the human's own words: "hold it open", "lid off while it sits in the
   incubator", "put the lid back on at the end", a lidding check. This is a **given**,
   exactly like a protocol name — implement it as written. Never replace it with the
   tier-3 default because the destination happens to be a dry device, and never drop it
   because "lids are handled automatically": automatic means *this kwarg*, not *for you*.

3. **The default, when neither of the above applies.** Storage, incubation, sealing and
   imaging run **lidded** — evaporation and contamination. Same for a plate parked anywhere
   between steps.

Tier 3 is a default, not a device rule: **no dry device in this cage2_automation requires a lid**, so
the only thing that can outrank tier 2 is tier 1. Wetness decides a lid only in tier 1;
everywhere else the request decides, and the default applies solely to the silence.

### 3.3 A lid instruction is a kwarg, never a step

"Take the lid off", "open the lid", "re-lid it", "put the lid back on" describe
**transitions**, and the DSL has exactly one place for them: the `lidded=` of the move that
brings the plate into the state described. A brief step reading "open the lid" is **not** an
unmappable capability — it is this kwarg. Fold it into the neighbouring move; never emit it
as its own step, and never drop it for lack of a table row.

**A re-lid entails an earlier unlid — read the pair out of the request.** `lidded=True`
does something only to an **open** plate (§3.1), so a request that ends with the lid going
back on has already told you where it comes off, even if it never used the word "off":

| the request says | the pair you write |
| --- | --- |
| "a lidded plate goes into X … the lid goes back on at Y" | `lidded=False` into X, `lidded=True` into Y |
| "hold it open for 10 min, then carry on" | `lidded=False` on the move in, `lidded=True` on the move out |
| "it sits open for 10 min" | unlid rides the move **in**, re-lid the move **out**; the hold carries no lid kwarg |
| "leave it open at the end" | `lidded=False` where it opens, no re-lid |

Three rules follow, and they bind in this order:

- **A `lidded=True` with no earlier `lidded=False` for that plate is always wrong.** The
  plate was never open, so nothing happens. Either the unlid is missing, or the re-lid does
  not belong there.
- **A plate that starts lidded, carries no `lidded=False` anywhere, and is asked to end
  "with the lid back on" has had no lid moved at all.** For a request that mentions the
  lid, that is a contradiction, not a translation — and it is exactly what "the destination
  is dry, so the default already holds" talks you into. "A lidded plate goes into the
  incubator" describes the plate you **pick up**, not a reason to leave the lid on: the
  pair's other half is in the words "putting the lid back on".
- An unlid **without** a re-lid is right only where the *Endpoint* says the plate ends open.

Worked round trip — a plate deliberately open while it rests in the incubator, lidded again
at the end:

```python
# state: lidded (the initial value)
self.robot_arm.move(cont, self.incubator1, lidded=False)      # unlid → lid parked in Hotel2
self.incubator1.incubate(cont, duration=30, temperature=None) # rests open, no setpoint
self.robot_arm.move(cont, self.hotel2, lidded=True)           # lid retrieved, put back on
# state: lidded
```

The same file with `lidded=True` on the first move — or with the kwarg simply left off —
passes every validator layer, executes **zero** lidding actions, and tests nothing. The
omitted version hides best: the move reads as innocuous, and the surviving `lidded=True` on
the way out reads as the requirement honoured.

### 3.4 Before you emit — write the trace out

Validator layer 2 enforces the unlidded rule for `WasherDispenserServiceResource` only
(`UNLIDDED_CLASSES` in `scripts/validation.py`). The Echo rule, a no-op lid kwarg, a
**missing** kwarg, a missing unlid and a wrong-but-legal lid state are **all unchecked**, so
this trace is the only guard — and inspecting the kwargs you wrote cannot find a lid change
you never wrote. Trace the **state**: for each plate write the sequence out — the start,
then the state after every move — and put it in your report (SKILL.md §8):

```
test_plate:  lidded → (Cytomat1) OPEN → (Hotel2) lidded
```

Then check the sequence, not the kwargs:

- **Does it contain every transition the request named?** A sequence with no `OPEN` in it,
  for a request that mentions the lid at all, means no lid ever came off (§3.3) — whether
  that is a `lidded=True` no-op or an omitted kwarg.
- **Is every transition carried by a kwarg that changes the state** (§3.1), and does every
  move where the request implied a change carry one *at all*, instead of leaning on the
  lidded default?
- **Is every wet-device entry `OPEN`** (tier 1)? Keep `lidded=False` there **even when it
  looks redundant**: the state is re-read from the status database at run time (§3.1), so
  the kwarg forces the lid off whatever the plate arrives in. Redundancy is a safety net
  here; it is a bug only where you mistook it for an action.
- **Does the final state match the brief's *Endpoint*?**

## 4. Barcodes

`read_barcode=True` adds a `read_barcode` intermediate action to the move; the barcode is
written to the status DB after the step. It pulls in the implicit `BCReader` server (not a
`platform_config.yaml` key, so nothing to declare).

`assumed_barcode="PB000146"` records the barcode the plate is expected to carry — used to
bind numbered containers to the plates named in an Echo transfer map.

Read-in-place idiom (`big_echo_protocol.py`, `two_source_four_dest_echo_process.py`) — move
a plate to where it already is, just to read it:

```python
for plate, bc in zip(self.containers, all_barcodes):
    self.robot_arm.move(plate, plate.start_position.resource,
                        read_barcode=True, assumed_barcode=bc)
```

## 5. Common mistakes

- Interacting with a device without a preceding `move` to it → validator layer 2:
  *"Op '…' runs on 'X', but plate '…' is on 'Y'"*.
- Leaving a plate on a `capacity: 1` device (washer, sealer, microscope) instead of moving
  it off → device contention, and layer 3 `INFEASIBLE`.
- Passing a device **name string** as `target_loc` instead of the resource object.
- `position` ≥ the target's `capacity`.
- A `lidded=` that restates the plate's current state — no lidding happens, nothing
  complains (§3.1). The usual cause: letting the lidded default (tier 3) answer a question
  the brief or the human had already answered (tier 2).
