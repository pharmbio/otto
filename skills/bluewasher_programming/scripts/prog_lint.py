"""Static checker for BlueWasher ``.prog`` command scripts.

A BlueWasher program is a plain list of firmware commands (BlueWasher User Manual
V2.0, section 6). The washer does not validate a program before running it: an
unknown command is skipped with Err=15 and execution *continues*, an out-of-range
rotor speed can damage the instrument, and a missing ``rackwaitready`` lets the
next command collide with a moving rack. So the agent that writes a program needs
a deterministic check before a human deploys it, the same way process files go
through ``protocol_generating/scripts/validation.py``.

Three layers, all derived from the manual:

1. **syntax**   every line is a comment, a known command, or ``loop``/``endloop``;
                parameter count and ranges match section 6; at most 160 lines
                (Err=42), comments at most 300 characters, loops nested at most 9 deep.
2. **state**    a simulation of door, rack, rotor and waste pump catches the run-time
                errors the manual documents: rotor moving with the door open
                (Err=28), rack moving with the door closed (Err=29), door opening
                during a spin (Err=39), a spin never stopped (Err=44), a rack or rotor
                move not followed by its wait command.
3. **contract** the program starts with the plate at the pick-up position (the
                robot just put it there) and must end there, door open and rotor
                still, so the robot can take it back.

``<TODO: ...>`` tokens stand in for lab-local values that are not known yet (which
input channel holds which reagent, for example). They skip the range check for that
parameter and turn a clean result into PROVISIONAL: structurally valid, but not
deployable until the placeholders are filled.

Usage::

    from skills.bluewasher_programming.scripts.prog_lint import lint_prog, format_report
    result = lint_prog("path/to/program.prog")          # or the program text
    print(format_report(result))

    python skills/bluewasher_programming/scripts/prog_lint.py program.prog \
        [--valves 4|7] [--plate-format 96|384|1536]
    # exit 0 = PASS, 2 = PROVISIONAL, 1 = FAIL
"""

from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# --------------------------------------------------------------------------- #
# Limits from the manual
# --------------------------------------------------------------------------- #
MAX_LINES = 160            # Err=42, readprog/runprog/runservprog
MAX_COMMENT_CHARS = 300    # section 6, "Comments"
MAX_LOOP_NESTING = 9       # section 6, "Loop execution"
MAX_SPIN_MS = 10 * 60 * 1000   # rotormoveendless timeout, Err=44

PLACEHOLDER_RE = re.compile(r"<[^<>]*>")


# --------------------------------------------------------------------------- #
# Command table (section 6)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Param:
    name: str
    lo: Optional[float] = None
    hi: Optional[float] = None
    allowed: Optional[tuple] = None
    kind: str = "int"                 # int | float
    optional: bool = False
    exclude: Optional[tuple] = None   # closed interval that is NOT allowed


def _dispense_params(max_channel: int) -> list[Param]:
    return [
        Param("DispVol (µL/well)", 1, 500, kind="float"),
        Param("DispPlvl (pressure level)", 1, 5),
        Param("Chn (input channel)", 0, max_channel),
        Param("DispOffset (mm)", -5.0, 5.0, kind="float"),
        Param("Dir", allowed=(0, 1, 2)),
        Param("AutoPr", allowed=(0, 1)),
        Param("Stac (staccato)", allowed=(0, 1)),
        Param("StacSteps", 1, 3),
        Param("StacVol (µL)", 1, 10, kind="float"),
        Param("StacPause1 (ms)", 50, 5000),
        Param("StacPause2 (ms)", 50, 5000),
        Param("AutoPrimeVol (mL)", 1, 120, kind="float"),
        Param("AutoPrimePlvl", 1, 5, optional=True),
    ]


def _prime_params(max_channel: int) -> list[Param]:
    return [
        Param("PrimeVol (mL)", 1, 120, kind="float"),
        Param("Chn (input channel)", 0, max_channel),
        Param("PlateEndPos", allowed=(0, 1), optional=True),
        Param("door", allowed=(0, 1), optional=True),
        Param("PrimePlvl", 1, 5, optional=True),
    ]


COMMANDS: dict[str, list[Param]] = {
    # 6.1 transport rack
    "rackhome": [],
    "rackposout": [],
    "rackwaitready": [],
    "rackpos": [Param("Position (mm)", 0, 400, kind="float")],
    "rackposdispense": [Param("side", allowed=(-1, 1))],
    "rackposrel": [Param("Distance (mm)", -215, 215, kind="float")],
    # 6.2 rotor and door
    "doorclose": [],
    "dooropen": [],
    "rotorhome": [],
    "rotorwaitforpos": [],
    "stopcentrifugation": [],
    "rotormoveabs": [Param("Position", -2000, 2000)],
    "rotormoveendless": [
        Param("Velocity (rpm)", -3500, 3500, exclude=(-2, 2)),
        Param("Acceleration (rpm/s)", 1, 1500),
        Param("Deceleration (rpm/s)", 1, 1000),
        Param("Quickdeceleration (rpm/s)", 1, 2000),
        Param("Vibration sensor", allowed=(0, 1)),
    ],
    "rotormoverel": [Param("Distance", -20000, 20000)],
    "rotormoverelfull": [
        Param("Distance", -20000, 20000),
        Param("Velocity (rpm)", 0, 3500),
        Param("Acceleration (rpm/s)", 0, 1500),
        Param("Deceleration (rpm/s)", 0, 1000),
        Param("Quickdeceleration (rpm/s)", 0, 2000),
    ],
    "rotorsetvelocity": [
        Param("Velocity (rpm)", -3500, 3500, exclude=(-2, 2)),
        Param("Vibration sensor", allowed=(0, 1)),
    ],
    "rotorshake": [Param("Distance (amplitude)", 0, 2000)],
    # 6.3 dispenser
    "dispense": _dispense_params(6),
    "dispense1": _dispense_params(7),
    "dispense2": _dispense_params(7),
    "dispense3": _dispense_params(7),
    "prime": _prime_params(6),
    "prime1": _prime_params(7),
    "prime2": _prime_params(7),
    "prime3": _prime_params(7),
    "setsuctionrotor": [],
    "setsuctionrinse": [],
    "suctionpumpon": [],
    "suctionpumpoff": [],
    # 6.6 program flow
    "loop": [Param("number of loops", 1, 999)],
    "endloop": [],
    "wait": [Param("Duration (ms)", 1, 10_000_000)],
}

# "Use only for Flexible dispensing (column skipping) or trouble shooting."
TROUBLESHOOTING_ONLY: dict[str, list[Param]] = {
    "rundosingpump": [Param("Volume (µL)", 1, 100000, kind="float"), Param("pressure level", 1, 5)],
    "rundosingpump1": [Param("Volume (µL)", 1, 100000, kind="float"), Param("pressure level", 1, 5)],
    "rundosingpump2": [Param("Volume (µL)", 1, 100000, kind="float"), Param("pressure level", 1, 5)],
    "rundosingpump3": [Param("Volume (µL)", 1, 100000, kind="float"), Param("pressure level", 1, 5)],
    "setdispreagenton": [Param("Valve number", 1, 6)],
    "setdispreagentoff": [Param("Valve number", 1, 6)],
    "setdisprinseon": [], "setdisprinseoff": [],
    "setdispded1on": [], "setdispded1off": [], "setdispdep1off": [],
    "setdispded2on": [], "setdispded2off": [], "setdispdep2off": [],
    "setdispded3on": [], "setdispded3off": [],
    "setrinseded1on": [], "setrinseded1off": [],
    "setrinseded2on": [], "setrinseded2off": [],
    "setrinseded3on": [], "setrinseded3off": [],
    "setrinsesharedon": [], "setrinsesharedoff": [],
}

# 6.4 status queries: legal, but nothing in a program reads their answer.
QUERIES = {
    "getrackpos", "getstatus", "getinput", "getoutput", "rackgetdispsensor",
    "rackgethomingsensor", "rackgethomingstatus", "rackgetoutsensor", "rotorgetpos",
    "rotorgetstatus", "getlasterror",
}

# Emergency, configuration (6.5) and system (6.6) commands: never in a process program.
FORBIDDEN_REASON = {
    "rotorstop": "emergency stop; needs a restart to resume (6.2)",
    "stopall": "emergency stop; needs re-initialisation (6.6)",
    "rackstopmotor": "error handling only (6.1)",
    "endprog": "ends the running program; leaves a spinning rotor running (6.6)",
}
_SYSTEM_PREFIXES = ("get", "set", "change")
_SYSTEM_COMMANDS = {
    "?", "changelog", "copyprog", "dcmotenable", "deleteprog", "enableinputs",
    "laserteachpositions", "loadbackup", "ocenable", "readprog", "reboot",
    "resetstatus", "restart", "returnerr", "rotorinit", "rotoron", "runprog",
    "runservprog", "runshell", "savebackup", "saveimage", "shutdown", "sminit",
    "updatefirmware", "updateprogs", "rackteachpositions", "dispteachvolume",
    "dispteachvolume1", "dispteachvolume2", "dispteachvolume3",
}

RACK_MOVES = {"rackhome", "rackpos", "rackposdispense", "rackposout", "rackposrel"}
ROTOR_POSITION_MOVES = {"rotorhome", "rotormoveabs", "rotormoverel", "rotormoverelfull", "rotorshake"}
DISPENSES = {"dispense", "dispense1", "dispense2", "dispense3"}
PRIMES = {"prime", "prime1", "prime2", "prime3"}

# Flat time allowances for mechanical commands. NOT from the manual (it gives no
# durations); they only make the suggested pythonlab ``duration=`` less wrong
# than a guess. Waits, spin ramps and rotor moves are computed exactly.
ALLOWANCE_S = {"rack": 3.0, "door": 3.0, "dispense": 15.0, "prime_small": 30.0, "prime_large": 60.0,
               "rotorhome": 2.0}


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
@dataclass
class Cmd:
    line: int
    name: str
    raw_args: list[str]
    values: list[Any] = field(default_factory=list)   # float | None (placeholder) per arg

    def value(self, index: int, default: Any = None) -> Any:
        if index < len(self.values):
            return self.values[index]
        return default


@dataclass
class Loop:
    line: int
    count: Optional[int]
    body: list = field(default_factory=list)


class _Report:
    def __init__(self) -> None:
        self.errors: list[dict] = []
        self.warnings: list[dict] = []
        self.placeholders: list[dict] = []
        self._seen: set = set()

    def error(self, line: Optional[int], message: str) -> None:
        self._add(self.errors, line, message)

    def warn(self, line: Optional[int], message: str) -> None:
        self._add(self.warnings, line, message)

    def _add(self, bucket: list, line: Optional[int], message: str) -> None:
        key = (id(bucket), line, message)
        if key not in self._seen:
            self._seen.add(key)
            bucket.append({"line": line, "message": message})


def _parse_number(token: str, param: Param) -> Optional[float]:
    try:
        value = float(token)
    except ValueError:
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    return value


def _check_args(cmd: Cmd, spec: list[Param], report: _Report) -> None:
    required = sum(1 for p in spec if not p.optional)
    n = len(cmd.raw_args)
    if n < required:
        names = ", ".join(p.name for p in spec[n:required])
        report.error(cmd.line, f"`{cmd.name}` needs {required} parameter(s), got {n}; missing: {names}")
    if n > len(spec):
        report.error(cmd.line, f"`{cmd.name}` takes at most {len(spec)} parameter(s), got {n} "
                               f"(Err=30: too many parameters)")
    for i, token in enumerate(cmd.raw_args):
        if i >= len(spec):
            cmd.values.append(None)
            continue
        param = spec[i]
        if PLACEHOLDER_RE.fullmatch(token):
            report.placeholders.append({"line": cmd.line, "command": cmd.name,
                                        "parameter": param.name, "placeholder": token})
            cmd.values.append(None)
            continue
        value = _parse_number(token, param)
        if value is None:
            report.error(cmd.line, f"`{cmd.name}` {param.name}: '{token}' is not a number")
            cmd.values.append(None)
            continue
        if param.kind == "int" and value != int(value):
            report.error(cmd.line, f"`{cmd.name}` {param.name}: '{token}' must be a whole number")
        if param.allowed is not None and value not in param.allowed:
            report.error(cmd.line, f"`{cmd.name}` {param.name}: {token} not in {list(param.allowed)}")
        if param.lo is not None and value < param.lo:
            report.error(cmd.line, f"`{cmd.name}` {param.name}: {token} below the manual's minimum {param.lo:g}")
        if param.hi is not None and value > param.hi:
            report.error(cmd.line, f"`{cmd.name}` {param.name}: {token} above the manual's maximum {param.hi:g}")
        if param.exclude is not None and param.exclude[0] <= value <= param.exclude[1]:
            report.error(cmd.line, f"`{cmd.name}` {param.name}: {token} not allowed "
                                   f"(values {param.exclude[0]:g} to {param.exclude[1]:g} are invalid)")
        if param.name.startswith("DispOffset") and "." in token and len(token.split(".")[1]) > 1:
            report.warn(cmd.line, f"`{cmd.name}` DispOffset is specified with one decimal; got {token}")
        cmd.values.append(value)


def _parse(text: str, report: _Report) -> tuple[list, int]:
    """Return (program tree, physical line count)."""
    lines = text.splitlines()
    root: list = []
    stack: list[Loop] = []
    current = root
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if len(line.lstrip("#/").strip()) > MAX_COMMENT_CHARS:
                report.error(number, f"comment longer than {MAX_COMMENT_CHARS} characters")
            continue
        if line.startswith("$"):
            line = line[1:].strip()
        if "#" in line:
            report.error(number, "a comment must start its own line ('# text'); trailing comments are "
                                 "sent to the washer as parameters")
            line = line.split("#", 1)[0].strip()
        # Placeholders may contain spaces: protect them before splitting.
        protected = PLACEHOLDER_RE.sub(lambda m: m.group(0).replace(" ", "\x00"), line)
        tokens = [t.replace("\x00", " ") for t in protected.split()]
        name, args = tokens[0], tokens[1:]
        if name != name.lower():
            report.warn(number, f"write `{name}` in lower case, as the manual does")
            name = name.lower()

        if name == "loop":
            cmd = Cmd(number, name, args)
            _check_args(cmd, COMMANDS["loop"], report)
            count = cmd.value(0)
            loop = Loop(number, int(count) if count is not None else None)
            current.append(loop)
            stack.append(loop)
            if len(stack) > MAX_LOOP_NESTING:
                report.error(number, f"more than {MAX_LOOP_NESTING} nested loops")
            current = loop.body
            continue
        if name == "endloop":
            if args:
                report.error(number, "`endloop` takes no parameters")
            if not stack:
                report.error(number, "`endloop` without a matching `loop`")
                continue
            stack.pop()
            current = stack[-1].body if stack else root
            continue

        cmd = Cmd(number, name, args)
        if name in COMMANDS:
            _check_args(cmd, COMMANDS[name], report)
        elif name in TROUBLESHOOTING_ONLY:
            report.warn(number, f"`{name}` is for flexible dispensing / trouble shooting only (manual 6.3); "
                                f"use dispense / prime in a routine program")
            _check_args(cmd, TROUBLESHOOTING_ONLY[name], report)
        elif name in QUERIES:
            report.warn(number, f"`{name}` is a status query; nothing in a program reads its answer")
            cmd.values = [None] * len(args)
        elif name in FORBIDDEN_REASON:
            report.error(number, f"`{name}` is not allowed in a process program: {FORBIDDEN_REASON[name]}")
            continue
        elif name in _SYSTEM_COMMANDS or name.startswith(_SYSTEM_PREFIXES):
            report.error(number, f"`{name}` is a system / configuration command (manual 6.5-6.6), "
                                 f"not allowed in a process program")
            continue
        else:
            report.error(number, f"unknown command `{name}`: the washer answers Err=15 and SKIPS it, "
                                 f"so the program would run without this step")
            continue
        current.append(cmd)

    for loop in stack:
        report.error(loop.line, "`loop` without a matching `endloop`")
    return root, len(lines)


# --------------------------------------------------------------------------- #
# State simulation
# --------------------------------------------------------------------------- #
@dataclass
class _State:
    door: str = "open"       # open | closed
    rack: str = "out"        # out | home | other
    spinning: bool = False
    spin_ms: float = 0.0
    spin_line: Optional[int] = None
    pending: Optional[tuple] = None   # ("rack" | "rotor", line, command)
    suction_valve: Optional[str] = None
    suction_on: bool = False
    shared_channel: Optional[float] = None
    evacuations_without_pump: list = field(default_factory=list)


def _simulate(nodes: list, st: _State, rep: _Report, ctx: dict) -> None:
    for node in nodes:
        if isinstance(node, Loop):
            # Two passes expose every loop-carried state transition; the state
            # machine is deterministic, so further passes repeat the second.
            passes = 2 if node.count is None else min(node.count, 2)
            for _ in range(passes):
                _simulate(node.body, st, rep, ctx)
            continue
        _step(node, st, rep, ctx)


def _step(cmd: Cmd, st: _State, rep: _Report, ctx: dict) -> None:
    name, line = cmd.name, cmd.line

    # ---- a rack / rotor move must be followed by its wait command ---------- #
    if st.pending is not None:
        kind, pline, pname = st.pending
        wanted = "rackwaitready" if kind == "rack" else "rotorwaitforpos"
        if name != wanted:
            rep.error(pline, f"`{pname}` must be followed by `{wanted}` before the next command "
                             f"(manual 6.{1 if kind == 'rack' else 2}); found `{name}` at line {line}")
        st.pending = None

    if name in ("rackwaitready", "rotorwaitforpos"):
        return

    # ---- while the rotor spins, only wait / velocity / pump commands ------- #
    if st.spinning and name not in ("wait", "rotorsetvelocity", "stopcentrifugation",
                                    "setsuctionrotor", "setsuctionrinse", "suctionpumpon",
                                    "suctionpumpoff") and name not in QUERIES:
        if name == "dooropen":
            rep.error(line, "`dooropen` while the rotor spins: emergency stop (Err=39); "
                            "`stopcentrifugation` first")
        else:
            rep.error(line, f"`{name}` while the rotor is spinning (started line {st.spin_line}); "
                            f"`stopcentrifugation` first")
        return

    if name in RACK_MOVES:
        if st.door != "open":
            rep.error(line, f"`{name}` with the door closed: the rack is locked (Err=29); `dooropen` first")
        st.rack = {"rackhome": "home", "rackposout": "out"}.get(name, "other")
        if name in ("rackpos", "rackposrel", "rackposdispense"):
            rep.warn(line, f"`{name}` is meant for flexible dispensing / trouble shooting; "
                           f"use rackhome / rackposout to load and unload")
        st.pending = ("rack", line, name)
        return

    if name == "dooropen":
        st.door = "open"
        return

    if name == "doorclose":
        if st.rack != "home":
            rep.error(line, "`doorclose` with the rack not home: the carrier is in the doorway "
                            "(`rackhome` + `rackwaitready` first)")
        st.door = "closed"
        return

    if name in ROTOR_POSITION_MOVES or name == "rotormoveendless":
        if st.door != "closed":
            rep.error(line, f"`{name}` with the door open: the rotor only turns behind a closed door "
                            f"(Err=28); `doorclose` first")
        if st.rack != "home":
            rep.error(line, f"`{name}` with the rack not home: the carrier is still coupled to the "
                            f"push rod (Err=22 potential collision)")
        if name == "rotormoveendless":
            st.spinning, st.spin_ms, st.spin_line = True, 0.0, line
            if cmd.value(4) == 0:
                rep.warn(line, "vibration sensor off (Par5=0): the manual says it should always be on")
            velocity = cmd.value(0)
            if velocity is not None and 900 <= abs(velocity) <= 1100:
                rep.warn(line, f"{velocity:g} rpm is near the washer's 1000 rpm resonance, where the "
                               f"vibration sensor is most sensitive (manual 6.2)")
            if not st.suction_on:
                st.evacuations_without_pump.append(line)
        else:
            st.pending = ("rotor", line, name)
        return

    if name == "rotorsetvelocity":
        if not st.spinning:
            rep.error(line, "`rotorsetvelocity` only changes the speed of a running `rotormoveendless`")
        if cmd.value(1) == 0:
            rep.warn(line, "vibration sensor off (Par2=0): the manual says it should always be on")
        return

    if name == "wait":
        if st.spinning and cmd.value(0) is not None:
            st.spin_ms += cmd.value(0)
            if st.spin_ms > MAX_SPIN_MS:
                rep.error(line, f"spin started at line {st.spin_line} runs {st.spin_ms / 1000:g} s; "
                                f"`rotormoveendless` times out at 10 min (Err=44)")
        return

    if name == "stopcentrifugation":
        if not st.spinning:
            rep.warn(line, "`stopcentrifugation` with no spin running")
        elif st.spin_ms == 0:
            rep.warn(line, f"no `wait` between `rotormoveendless` (line {st.spin_line}) and "
                           f"`stopcentrifugation`: the spin ends at once")
        st.spinning = False
        return

    if name in DISPENSES:
        _dispense(cmd, st, rep, ctx)
        return

    if name in PRIMES:
        if name == "prime":
            st.shared_channel = cmd.value(1)
        _channel_vs_valves(cmd, cmd.value(1), rep, ctx)
        end = cmd.value(2, 1)
        st.rack = "home" if end == 0 else "out"
        st.door = "open"   # "Door always open after prime"
        return

    if name == "setsuctionrotor":
        st.suction_valve = "rotor"
    elif name == "setsuctionrinse":
        st.suction_valve = "rinse"
    elif name == "suctionpumpon":
        if st.suction_valve is None:
            rep.warn(line, "`suctionpumpon` before choosing the drain: put `setsuctionrotor` first")
        st.suction_on = True
    elif name == "suctionpumpoff":
        st.suction_on = False


def _channel_vs_valves(cmd: Cmd, channel: Optional[float], rep: _Report, ctx: dict) -> None:
    if channel is None:
        return
    if ctx.get("valves") == 4 and 4 <= channel <= 6:
        rep.error(cmd.line, f"channel {channel:g} needs a 7-valve washer; this one has 4 (Err=11)")


def _dispense(cmd: Cmd, st: _State, rep: _Report, ctx: dict) -> None:
    line = cmd.line
    vol, plvl, chn = cmd.value(0), cmd.value(1), cmd.value(2)
    direction, autoprime, stac = cmd.value(4), cmd.value(5), cmd.value(6)
    stac_steps, stac_vol = cmd.value(7), cmd.value(8)

    if stac == 1 and None not in (vol, stac_steps, stac_vol) and stac_steps * stac_vol > vol:
        rep.error(line, f"staccato {stac_steps:g} x {stac_vol:g} µL exceeds the dispense volume "
                        f"{vol:g} µL (Err=40)")
    if ctx.get("plate_format") == 1536 and plvl in (1, 2):
        rep.error(line, "pressure levels 1 and 2 are disabled for 1536-well dispensing")
    if plvl == 1 and stac == 1:
        rep.warn(line, "pressure level 1 with staccato can aggravate volume fluctuation (manual 5.2.11)")
    _channel_vs_valves(cmd, chn, rep, ctx)

    if cmd.name == "dispense" and chn is not None:
        if st.shared_channel is not None and chn != st.shared_channel and autoprime != 1:
            rep.warn(line, f"shared dispenser switches from channel {st.shared_channel:g} to {chn:g} "
                           f"without a prime: the shared path still holds the previous liquid "
                           f"(manual 2.1.3). Add `prime 10 {chn:g} 0 0` before it, or AutoPr=1 with "
                           f"AutoPrimeVol 10")
        st.shared_channel = chn

    if direction == 1 and st.rack == "out":
        rep.warn(line, "Dir=1 dispenses as the plate moves out, but the plate is already out; "
                       "use Dir=0 (dispense moving in) or Dir=2 (choose by position)")
    if direction == 0 and st.rack == "home":
        rep.warn(line, "Dir=0 dispenses as the plate moves in, but the plate is already home; "
                       "use Dir=1 or Dir=2")

    start_out = st.rack == "out"
    if direction == 0 or (direction == 2 and start_out):
        st.rack, st.door = "home", "closed"     # "executes rackhome and doorclose"
    else:
        st.rack, st.door = "out", "open"        # "executes rackposout"


# --------------------------------------------------------------------------- #
# Duration estimate
# --------------------------------------------------------------------------- #
def _estimate(nodes: list, ctx: dict) -> float:
    total = 0.0
    for node in nodes:
        if isinstance(node, Loop):
            total += (node.count or 1) * _estimate(node.body, ctx)
            continue
        name = node.name
        v = node.values
        if name == "wait" and v and v[0] is not None:
            total += v[0] / 1000.0
        elif name == "rotormoveendless" and len(v) >= 3 and None not in v[:3]:
            ctx["spin_v"], ctx["spin_dec"] = abs(v[0]), v[2]
            total += abs(v[0]) / max(v[1], 1)
        elif name == "rotorsetvelocity" and v and v[0] is not None:
            ctx["spin_v"] = abs(v[0])
        elif name == "stopcentrifugation":
            total += ctx.get("spin_v", 0) / max(ctx.get("spin_dec", 600), 1)
        elif name == "rotormoverelfull" and len(v) >= 2 and None not in v[:2]:
            ctx["move_v"] = v[1]
            if v[1] > 0:
                total += (abs(v[0]) / 2000.0) * 60.0 / v[1]
        elif name == "rotorshake" and v and v[0] is not None:
            velocity = max(ctx.get("move_v", 100) or 100, 1)
            total += 5 * 2 * (v[0] / 2000.0) * 60.0 / velocity
        elif name == "rotorhome":
            total += ALLOWANCE_S["rotorhome"]
        elif name in RACK_MOVES:
            total += ALLOWANCE_S["rack"]
        elif name in ("dooropen", "doorclose"):
            total += ALLOWANCE_S["door"]
        elif name in DISPENSES:
            total += ALLOWANCE_S["dispense"]
            if len(v) > 10 and v[6] == 1 and None not in (v[7], v[9], v[10]):
                total += (v[9] + max(v[7] - 2, 0) * v[10]) / 1000.0
            if len(v) > 11 and v[5] == 1:
                total += ALLOWANCE_S["prime_small"]
        elif name in PRIMES:
            volume = v[0] if v and v[0] is not None else 40
            total += ALLOWANCE_S["prime_small"] if volume <= 10 else ALLOWANCE_S["prime_large"]
    return total


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def lint_prog(source: Any, valves: Optional[int] = None, plate_format: Optional[int] = None) -> dict:
    """Check a BlueWasher program.

    Args:
        source: a path to a ``.prog`` file, or the program text itself.
        valves: 4 or 7 shared inputs, if known (lab-local; None skips the check).
        plate_format: 96, 384 or 1536, if known (1536 disables pressure levels 1-2).

    Returns a dict: ``status`` (PASS | PROVISIONAL | FAIL), ``errors``, ``warnings``,
    ``placeholders`` (each with line and message), ``line_count``, ``command_count``,
    ``estimated_seconds`` and ``suggested_duration_s`` (for the pythonlab step).
    """
    text = str(source)
    path = None
    if "\n" not in text and text.endswith((".prog", ".edprog", ".txt")):
        path = Path(text)
        text = path.read_text(encoding="utf-8")

    rep = _Report()
    tree, line_count = _parse(text, rep)
    if line_count > MAX_LINES:
        rep.error(None, f"{line_count} lines; programs over {MAX_LINES} lines are refused (Err=42). "
                        f"Comment and blank lines count too")

    commands = _count(tree)
    if commands == 0:
        rep.error(None, "the program contains no commands")

    st = _State()
    ctx = {"valves": valves, "plate_format": plate_format}
    _simulate(tree, st, rep, ctx)
    if st.pending is not None:
        kind, pline, pname = st.pending
        rep.error(pline, f"`{pname}` at the end of the program is not followed by "
                         f"`{'rackwaitready' if kind == 'rack' else 'rotorwaitforpos'}`")
    if st.spinning:
        rep.error(st.spin_line, "the spin started here is never stopped (`stopcentrifugation`); "
                                "it times out after 10 min with Err=44")
    if st.rack != "out" or st.door != "open":
        rep.error(None, "the program must end with the plate out for the robot: `dooropen`, "
                        "`rackposout`, `rackwaitready` (it ends with "
                        f"rack={st.rack}, door={st.door})")
    if st.suction_on:
        rep.warn(None, "waste pump still on at the end: close with `setsuctionrotor` + `suctionpumpoff`")
    for spin_line in st.evacuations_without_pump:
        rep.warn(spin_line, "spin with the waste pump off: on an active-waste washer the expelled "
                            "liquid is not drained. Start the program with `setsuctionrotor` + "
                            "`suctionpumpon` (harmless on a passive drain)")

    estimate = _estimate(tree, {})
    if rep.errors:
        status = "FAIL"
    elif rep.placeholders:
        status = "PROVISIONAL"
    else:
        status = "PASS"
    return {
        "status": status,
        "source": str(path) if path else None,
        "errors": rep.errors,
        "warnings": rep.warnings,
        "placeholders": rep.placeholders,
        "line_count": line_count,
        "command_count": commands,
        "estimated_seconds": round(estimate, 1),
        "suggested_duration_s": max(60, int(math.ceil((estimate * 1.2) / 30.0)) * 30),
    }


def _count(nodes: list) -> int:
    return sum(_count(n.body) if isinstance(n, Loop) else 1 for n in nodes)


def format_report(result: dict) -> str:
    def where(item: dict) -> str:
        return f"line {item['line']}: " if item.get("line") else ""

    out = [f"[{result['status']}] {result['source'] or 'program'}: {result['command_count']} commands, "
           f"{result['line_count']} lines, ~{result['estimated_seconds']} s "
           f"(suggested pythonlab duration={result['suggested_duration_s']})"]
    for item in result["errors"]:
        out.append(f"  ERROR    {where(item)}{item['message']}")
    for item in result["warnings"]:
        out.append(f"  warning  {where(item)}{item['message']}")
    for item in result["placeholders"]:
        out.append(f"  TODO     line {item['line']}: `{item['command']}` {item['parameter']} = "
                   f"{item['placeholder']}")
    return "\n".join(out)


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("program")
    parser.add_argument("--valves", type=int, choices=(4, 7))
    parser.add_argument("--plate-format", type=int, choices=(96, 384, 1536))
    args = parser.parse_args(argv)
    result = lint_prog(args.program, valves=args.valves, plate_format=args.plate_format)
    print(format_report(result))
    return {"PASS": 0, "PROVISIONAL": 2}.get(result["status"], 1)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
