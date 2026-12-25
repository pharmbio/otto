# BlueWasher — `self.bluewasher` (`name="BlueWasher"`)

**Kind:** `WasherDispenserServiceResource` · **Category:** `washers` · **Capacity:** 1
· **Plate must be unlidded**

A centrifugal washer/dispenser (BlueCatBio-class) with its own SiLA server
(`BlueWasherWrapper`, `BlueProtocolExecutionService`). Unlike `self.washer` it empties wells
by **centrifugal evacuation** (or a gentle decant) instead of an aspirator tip, and it
dispenses. Each run executes a **program** stored on its server.

## 1. Methods — exactly two

```python
def run_protocol(self, protocol, labware, **kwargs)          # default duration 120 s
def execute_custom_steps(self, steps, labware, **kwargs)     # default duration 120 s
```

Same pythonlab class as the washer and dispenser; what differs is which server the step
routes to, and therefore which protocols and step objects are valid.

## 2. Named protocol — the normal case

```python
BW_POSTFIX_WASH = "vero_cp_postfix_wash_3x"   # generated BlueWasher program, see brief
...
self.robot_arm.move(cont, self.bluewasher, lidded=False)
self.bluewasher.run_protocol(protocol=BW_POSTFIX_WASH, labware=cont, duration=150)
self.robot_arm.move(cont, self.hotel2, lidded=True)
```

The protocol string is a **program name** on the BlueWasher server. It reaches you from the
brief in one of three ways, and only these:

| The brief gives | You write |
| --- | --- |
| A **generated program** under *Generated artifacts* (`<path>/<name>.prog`, `[generated]` or `[generated, provisional: ...]`) | `protocol="<name>"`: the **file stem**, without directory or `.prog`. Put the `.prog` path in a comment next to the constant. A `provisional` program still gets its name: the open `<TODO>` is *inside* the `.prog` (an input channel), and the human fills it there. |
| A program name the human gave | That string, verbatim. |
| A `<protocol name needed: ...>` placeholder | A `<TODO: ...>` constant (SKILL.md §0). |

The `.prog` file is the `bluewasher_programming` skill's output, **not yours**. Never write
or edit one here, and never infer a program from the step's prose. **The `.prog`'s own
placeholders stay in the `.prog`.** An open input channel is filled there, not in Python, so
it gets no TODO constant in the process file. The program-name constant is all you write;
list the open channel in your §8 report under *Anything unresolved*. A BlueWasher step with
neither a program nor a name is a placeholder.

**`duration=`** (seconds): the estimated duration the brief gives for that program (the
linter's `suggested_duration_s`). Without one, keep the 120 s default and list it as an
estimate in §8.

Program names may carry a leading numeric index on the server (`"03_my_program"`). The
prerequisite check strips an index prefix, directories and the suffix before comparing, so
the bare name resolves. But the program must have been **deployed** to the server
(*"Protocol X for device BlueWasher not found"* otherwise). Deployment is an operator step
the brief lists under *Manual steps*; repeat it in your §8 report.

## 3. Custom steps — only when the brief asks for them

`execute_custom_steps` sends `bluewasher_sila` command objects instead of a stored program.
Only three are known here (`Prime`, `Dispense`, `Centrifugation`), and they cannot express a
decant, the waste pump or a loop. A brief with a generated program always uses §2. Command
objects come from `bluewasher_sila`, **not** `lhc_python` (`bluewasher_test.py`,
`show_process.py`):

```python
from bluewasher_sila.hardware_comm.commands import Prime, Dispense, Centrifugation

protocol = [
    Prime(channel=3, volume=10),
    Dispense(channel=3, volume=30),
    Centrifugation(duration_in_ms=5000, rpm=300),
]
self.robot_arm.move(cont, self.bluewasher, lidded=False, read_barcode=True)
self.bluewasher.execute_custom_steps(labware=cont, steps=protocol)
self.robot_arm.move(cont, self.hotel2, lidded=True)
```

Every element must be a `SimpleCommand`/`ComplexCommand` from `bluewasher_sila`, and the
list must be non-empty — the wrapper asserts both, then serialises the list with
`program_to_str_list`.

**Watch the units:** `Centrifugation(duration_in_ms=…)` is in **milliseconds** — the one
duration in the whole API that is not in seconds. Step `duration=` on the pythonlab call
stays in seconds.

## 4. Rules

- **`lidded=False` on the move in** — validator-enforced for this class; tier 1
  (`mover.md` §3.2).
- **Capacity 1.** Move the plate off when the protocol is done.
- The device must be connected *and* initialized before a run; otherwise the orchestrator's
  prerequisite check reports *"BlueWasher is connected but not initialized"*. No process
  file can fix that — flag it to the operator.
- Use `self.bluewasher` for washes the brief describes as gentle, spin-based or centrifugal,
  or for which it declares a BlueWasher program, and `self.washer` for standard
  aspirate/dispense washing. **The brief decides which** — never infer it from the sample
  type; an ambiguous brief is reported, not guessed.
- The balance plate and the deployment of each program are operator steps from the brief's
  *Manual steps*. Do not model them as `self.human` steps unless the brief puts them inside
  the run.
