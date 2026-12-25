# BlueWasher command reference — what a `.prog` may contain

Source: **BlueWasher User Manual V2.0 (2020-05-18), section 6 "Command interface"**, plus
§2.2, §4.4, §5.2.11 and Appendix D where cited. Section numbers below are the manual's.
This file is the whole vocabulary: a command or a parameter value that is not here does
not go into a program.

## Contents

- **0.** File syntax
- **1.** Transport rack (6.1)
- **2.** Door and rotor (6.2)
- **3.** Dispenser, prime and waste pump (6.3)
- **4.** Program flow: `loop`, `endloop`, `wait` (6.6)
- **5.** Commands that never go into a process program
- **6.** State rules — what must be true before each command
- **7.** Error codes — reading a washer reply

---

## 0. File syntax

- **One command per line**: `command par1 par2 ...`, single spaces, lower case. The manual
  prefixes commands with `$` when they are sent over the serial line; program files are
  written **without** it.
- **Comments** start their own line with `#` and hold at most **300 characters**. Never put
  a comment after a command on the same line: it is sent to the washer as extra parameters.
- **At most 160 lines** per program, comments and blank lines included (Err=42). Keep the
  header short.
- **Loops**: `loop N` … `endloop`, N = 1–999, nested at most 9 deep.
- **Unknown commands are skipped, not rejected**: the washer answers Err=15 and *continues*
  with the next line. A typo silently deletes a step — the reason every program goes
  through `scripts/prog_lint.py`.
- Positions: the rotor has **2000 steps per revolution**; `+` turns clockwise, `-`
  counter-clockwise. Rotor position 0 = working plate on top (home), 1000 = balance plate on
  top (working plate at the bottom, 6 o'clock).

---

## 1. Transport rack (6.1)

The rack's push rod carries the plate carrier between the pick-up position outside
(`RACKOUT`), the dispense positions, and home (inside the rotor).

| Command | Parameters | What it does | Rule |
| --- | --- | --- | --- |
| `rackhome` | — | Rack to home, inside the rotor. The carrier detaches from the push rod near home, which is what lets the rotor turn. | Door must be open. Follow with `rackwaitready`. |
| `rackposout` | — | Rack to `RACKOUT`, the robot pick-up / drop-off position. | Door must be open. Follow with `rackwaitready`. |
| `rackwaitready` | — | Holds the next command until the rack has stopped. | **Required after every rack move.** |
| `rackpos` | position, mm `[0, RACKOUT]` | Absolute rack position. Trouble shooting only; the washer does **not** range-check it. | Avoid. Use `rackhome` / `rackposout`. |
| `rackposrel` | distance, mm `[-215, 215]` | Relative rack move. Flexible dispensing only. | Avoid. |
| `rackposdispense` | `-1` (`RACKDISPOUT`) or `1` (`RACKDISPIN`) | Rack to a dispense position. Flexible dispensing only. | Avoid; `dispense` positions the rack itself. |

---

## 2. Door and rotor (6.2)

| Command | Parameters | What it does | Rule |
| --- | --- | --- | --- |
| `doorclose` | — | Closes the rotor door. The rotor stays locked until the door is closed. | Rack must be home. |
| `dooropen` | — | Opens the door. The rack stays locked until the door is fully open. | Never while the rotor spins (Err=39). |
| `rotormoveendless` | velocity rpm `[-3500…-3, 3…3500]`, acceleration rpm/s `[1, 1500]`, deceleration rpm/s `[1, 1000]`, quick-deceleration rpm/s `[1, 2000]`, vibration sensor `[0, 1]` | Starts a continuous spin — **centrifugal evacuation** (§2.2: centrifugal force expels liquid from the outward-facing wells). Negative velocity = counter-clockwise. Deceleration is used by the following `stopcentrifugation`. With acceleration 1000 rpm/s, 3000 rpm is reached after 3 s; a shorter `wait` never reaches it. | Door closed, rack home. Then `wait <ms>`, then `stopcentrifugation`. Stops itself with Err=44 after 10 min. **Vibration sensor always 1.** **Never above 3500 rpm**; lower it for any weight imbalance. |
| `stopcentrifugation` | — | Stops the spin; the rotor ends at home (working plate on top). | Only after `rotormoveendless`. |
| `rotorsetvelocity` | velocity rpm `[-3500, 3500]` (not −2…2), vibration sensor `[0, 1]` | Changes the speed of a running spin. | Only while spinning. |
| `rotormoverelfull` | distance steps `[-20000, 20000]`, velocity rpm `[0, 3500]`, acceleration `[0, 1500]`, deceleration `[0, 1000]`, quick-deceleration `[0, 2000]` | Turns the rotor by a distance (2000 = one turn) with explicit dynamics. Direction comes from the sign of the distance; velocity is always positive. The dynamics it sets are kept by later `rotormoveabs` and `rotorshake`. | Door closed, rack home. Follow with `rotorwaitforpos`. At most 10 turns; use `rotormoveendless` for longer spins. |
| `rotormoverel` | distance steps `[-20000, 20000]` | As above with the default (or last set) dynamics. | Same. |
| `rotormoveabs` | position steps `[-2000, 2000]` | To an absolute position. | Same. |
| `rotorshake` | amplitude steps `[0, 2000]` | Shakes the rotor **five times**, swinging around the 6 o'clock position (working plate facing down) over the given amplitude. Speed and acceleration come from the preceding `rotormoverelfull`. | Door closed, rack home. Follow with `rotorwaitforpos`. |
| `rotorhome` | — | Rotor to home, working plate on top, at fixed slow dynamics (100 rpm, 1000/1000/2000 rpm/s). | Same; follow with `rotorwaitforpos`. |
| `rotorwaitforpos` | — | Holds the next command until the rotor reaches its position. | **Required after every rotor positioning move** ("use after ANY command that moves rotor"). |

Hardware notes from the manual:

- **Resonance at ~1000 rpm.** The vibration sensor is most sensitive around 1000 rpm.
  Sustained spins between about 900 and 1100 rpm are where an imbalance trips it.
- **The balance plate.** The rotor is symmetric. The balance carrier must hold a plate of
  the working plate's **dry** weight (Appendix D), and the carrier type must match the plate
  height (§2.1.1). The operator sets this up, not a program.

---

## 3. Dispenser, prime and waste pump (6.3)

### 3.1 `dispense` — shared dispenser, 12 parameters + 1 optional

```
dispense DispVol DispPlvl Chn DispOffset Dir AutoPr Stac StacSteps StacVol StacPause1 StacPause2 AutoPrimeVol [AutoPrimePlvl]
```

| # | Parameter | Range | Meaning |
| --- | --- | --- | --- |
| 1 | `DispVol` | 1–500 µL | Volume **per well**. |
| 2 | `DispPlvl` | 1–5 | Pressure level. 5 = full; 1 ≈ 35 % of full, for gentle dispensing onto weakly adherent cells. Levels 1–2 are disabled for 1536-well heads. Level 1 is at the pump's limit; with staccato it can make volumes fluctuate (§5.2.11). |
| 3 | `Chn` | 0–6 | Input channel: 0 blue, 1 green, 2 yellow, 3 red, 4 white, 5 brown, 6 grey. 4–6 exist only on 7-valve washers (Err=11 otherwise). **Which liquid sits on which channel is lab-local.** |
| 4 | `DispOffset` | −5.0 to +5.0 mm, one decimal | Fine-tunes where the jet enters the well. Normally `0`. |
| 5 | `Dir` | 0, 1, 2 | 0: dispenses as the plate moves **in**, then `rackhome` + `doorclose` (plate inside). 1 (default): dispenses as the plate moves **out**, then `rackposout` (plate outside). 2: picks by position — plate at `RACKOUT` → 0, plate home → 1, otherwise `dooropen`, `rackhome`, `rackwaitready`, then 1. |
| 6 | `AutoPr` | 0, 1 | Primes this channel with `AutoPrimeVol` mL just before dispensing (door open). Use it to purge the shared path after a channel switch. |
| 7 | `Stac` | 0, 1 | Staccato: small first squirts form a liquid layer that protects adherent cells from the jet, then the rest of the volume follows. |
| 8 | `StacSteps` | 1–3 | Number of staccato squirts (default 3). |
| 9 | `StacVol` | 1–10 µL | Volume per staccato squirt (default 5). `StacSteps × StacVol` must not exceed `DispVol` (Err=40). |
| 10 | `StacPause1` | 50–5000 ms | Pause after the first squirt (default 500). |
| 11 | `StacPause2` | 50–5000 ms | Pause between the later squirts (default 100). |
| 12 | `AutoPrimeVol` | 1–120 mL | Auto-prime volume: 1 mL default; 10 mL to purge the shared path when switching liquids. |
| 13 | `AutoPrimePlvl` | 1–5, optional | Auto-prime pressure level (default 5). |

All 12 must be written even when staccato or auto-prime is off: the positions are fixed.

`dispense1`, `dispense2`, `dispense3` drive optional **dedicated** dispensers with the same
parameters, where channel 7 is that dispenser's own input. Use them only when the lab's
configuration (SKILL.md §2) says the washer has them.

### 3.2 `prime` — 2 parameters + 3 optional

```
prime PrimeVol Chn [PlateEndPos] [door] [PrimePlvl]
```

| # | Parameter | Range | Meaning |
| --- | --- | --- | --- |
| 1 | `PrimeVol` | 1–120 mL | 1 mL: the auto-prime volume before a dispense. 10 mL: "internal volume", for switching inputs when the external tube is already primed. 40 mL: "full volume", internal and external tube, when the external tube is dry. 120 mL: "air purge", to empty the tubes with the tube end in air. |
| 2 | `Chn` | 0–6 | As for `dispense`. |
| 3 | `PlateEndPos` | 0, 1 (default 1) | Where the plate ends: 0 inside (home), 1 outside (`RACKOUT`). |
| 4 | `door` | 0, 1 (default 0) | Door closed (0) or open (1) **during** the prime. |
| 5 | `PrimePlvl` | 1–5, optional | Prime pressure level (default 5). |

`prime` homes the rack first if it is not home, and **the door is always open afterwards**.
Priming goes into the rinse trough, not into the plate. `prime1`–`prime3` are the
dedicated-dispenser versions.

The shared dispenser has **one internal fluid path** for all its inputs (§2.1.3): switching
to another input channel needs a prime of the new channel, or `AutoPr=1` with
`AutoPrimeVol 10` on its first dispense.

### 3.3 Waste pump

| Command | What it does |
| --- | --- |
| `setsuctionrotor` | Waste pump draws from the rotor drain (where evacuated liquid goes). |
| `setsuctionrinse` | Waste pump draws from the rinse trough (where primes go). |
| `suctionpumpon` / `suctionpumpoff` | Waste pump on / off. |

These matter on **active-waste** washers. On passive-drain washers they "can be deleted",
so they do no harm there: keep them, because whether this lab's washer has active waste is
unknown (SKILL.md §2).

---

## 4. Program flow (6.6)

| Command | Parameters | Meaning |
| --- | --- | --- |
| `loop` | count `[1, 999]` | Starts a block repeated `count` times. |
| `endloop` | — | Ends the innermost loop. |
| `wait` | duration, **ms** | Holds the next command for this long. This is how a spin's duration is set: `rotormoveendless` → `wait` → `stopcentrifugation`. |

---

## 5. Commands that never go into a process program

- **Emergency / error handling**: `rotorstop`, `stopall`, `rackstopmotor`, `endprog`
  (`endprog` leaves a spinning rotor running).
- **Configuration (6.5)**: every `get…`, `set…`, `change…`, `dispteachvolume…`,
  `rackteachpositions`. These change calibration, IP address, pump definitions and so on.
- **System (6.6)**: `copyprog`, `deleteprog`, `readprog`, `runprog`, `runservprog`,
  `updateprogs`, `runshell`, `reboot`, `restart`, `shutdown`, `updatefirmware`, backups,
  `changelog`, `returnerr`, `resetstatus`, and the initialisation commands `sminit`,
  `rotorinit`, `rotoron`, `dcmotenable`, `enableinputs`, `ocenable`. Initialisation is the
  operator's job (service program 01, Appendix D).
- **Trouble-shooting dispensing**: `rundosingpump…`, `setdispreagenton/off`,
  `setdisprinseon/off`, `setdispded…`, `setrinseded…`, `setrinseshared…`. The linter only
  warns on these, but a routine program uses `dispense` and `prime`.
- **Status queries (6.4)**: `getstatus`, `rackgetoutsensor`, `rotorgetpos`, … are legal,
  but nothing in a program reads the answer.

---

## 6. State rules — what must be true before each command

The washer has four pieces of state: **door** (open/closed), **rack** (out/home/elsewhere),
**rotor** (still/spinning) and **waste pump** (on/off). `scripts/prog_lint.py` simulates
them and enforces every rule below.

| # | Rule | Manual |
| --- | --- | --- |
| S1 | **Start state**: the robot has just put the plate on the carrier at `RACKOUT`; door open, rotor still at home. | App. D |
| S2 | **End state**: the plate is back at `RACKOUT`, door open, rotor still, so the robot can take it. A program that ends with the plate inside strands it. | App. D |
| S3 | Every rack move (`rackhome`, `rackposout`, …) is followed **immediately** by `rackwaitready`. | 6.1 |
| S4 | Every rotor positioning move (`rotormoverelfull`, `rotormoverel`, `rotormoveabs`, `rotorshake`, `rotorhome`) is followed **immediately** by `rotorwaitforpos`. | 6.2 |
| S5 | The rack moves only with the **door open** (Err=29). | 6.2 |
| S6 | The door closes only with the **rack home**: otherwise the carrier is in the doorway. | 6.1, 6.2 |
| S7 | The rotor turns only with the **door closed** (Err=28) and the **rack home**, so that the carrier is uncoupled (Err=22). | 6.1, 6.2 |
| S8 | Every `rotormoveendless` is followed by `wait` and `stopcentrifugation`, within 10 min (Err=44). While it spins: only `wait`, `rotorsetvelocity`, the waste-pump commands and `stopcentrifugation`. Never `dooropen` (Err=39). | 6.2 |
| S9 | `dispense` and `prime` move the rack and door themselves: after `dispense` with Dir=1 the plate is out and the door open; after Dir=0 the plate is inside with the door closed; after `prime` the door is open and the plate wherever `PlateEndPos` says. | 6.3 |
| S10 | Before an evacuation spin the waste pump runs from the rotor drain (`setsuctionrotor`, `suctionpumpon`), and it is switched off at the end. | 6.3 |

---

## 7. Error codes — reading a washer reply

With `changelog 0` the washer answers only `Err=NN`. **Err=00** means a command was accepted,
and **Err=21** means a program finished successfully. The codes a process program can cause:

| Err | Flag | Cause in a program | Fix |
| --- | --- | --- | --- |
| 11 | INVALID_PARAM | A parameter out of range, e.g. channel 4–6 on a 4-valve washer, or a bad pressure level. | Correct the value; check the lab configuration. |
| 15 | UNKNOWN_CMD | A typo. **The program continues without that line.** | Fix the spelling (§1–4). |
| 17 | SYNTAX_IN_PROGRAM | Malformed line or loop. | Re-lint. |
| 22 | POTENTIAL_COLLISION | Rotor moved while the rack sensor saw the rack or door in the way (S7). | `rackhome` + `rackwaitready` + `doorclose` before rotor moves. |
| 23 | EPOS_STATE | Rotor controller not ready; can be waste liquid backing up into the rotor space. | Operator: check the waste drain, re-initialise. Not a program fix. |
| 24 | DOOR_TIMEOUT | Door did not open or close in time; something is trapped, or the door sensors need adjusting. | Operator. |
| 25 | RACK_TIMEOUT | Rack did not reach its sensor in time. | Operator; check the carrier. |
| 26 | ROTOR_VIBRATIONS | The vibration sensor tripped: imbalance (wrong balance plate), or a speed near the 1000 rpm resonance. | Operator checks the balance plate. In the program, lower the rpm or move it away from ~1000. |
| 27 | CARRIER_POSITION | Carrier missing or in the wrong position. | Operator. |
| 28 | DOOR_OPENED | Rotor asked to spin with the door open (S7). | Add `doorclose` before the spin. |
| 29 | DOOR_CLOSED | Rack asked to move with the door closed (S5). | Add `dooropen` before the rack move. |
| 30 | BUFFER | Too many parameters on a line. | Check the parameter count; remove trailing comments. |
| 31 / 32 | QUICKSTOP / ROTORSTOP | Quick-stop pressed, or a homing/rack sensor changed during a spin. | Operator; re-initialise. |
| 33 | STEPROCKER_ANSWER_TIMEOUT | The washer is **not initialised**. | Operator runs service program 01 (init). Not a program fix. |
| 38 | PROGRAM_IS_RUNNING | A command was sent while another one was still running. | The previous program is still running. |
| 39 | DOOR_OPEN | Door opened during a spin; emergency stop (S8). | Stop the spin before `dooropen`. |
| 40 | INVALID_PARAMETER_COMBINATION | Staccato volume larger than the dispense volume. | `StacSteps × StacVol ≤ DispVol`. |
| 42 | TOO_MANY_LINES | Program over 160 lines. | Shorten it: use loops, trim comments. |
| 44 | TIMEOUT_ROTOR_MOVE_ENDLESS | Spin not stopped within 10 min (S8). | `stopcentrifugation`, and keep each `wait` below 10 min. |
