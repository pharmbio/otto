from __future__ import annotations
import sys, json, logging, importlib.util, inspect, traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
import yaml
from laborchestrator.structures import SchedulingInstance, ProcessExecutionState
from laborchestrator.engine import ScheduleManager, WFGManager
from laborchestrator.workflowgraph import WorkFlowGraph
from labscheduler.scheduler_implementation import Scheduler
from labscheduler.utilities import create_operations_from_json
from labscheduler.structures import SolutionQuality
from datetime import timedelta
from pythonlab.process import PLProcess
from laborchestrator.pythonlab_reader import PythonLabReader
from laborchestrator.structures import MoveStep
import laborchestrator.engine.schedule_manager as _schedule_manager_module
from contextlib import contextmanager
import networkx as nx


@contextmanager
def _without_background_threads():
    """Stop ScheduleManager from spawning its daemon threads.

    ScheduleManager.__init__ starts three of them unconditionally; one polls the
    network for a SiLA scheduler server forever and logs 'Could not discover
    suitable scheduler server.' every few seconds. Validation schedules
    in-process via labscheduler.Scheduler, so none of them are needed -- and in a
    long-lived host (the Otto session) they keep logging after we are done.
    """
    real_thread = _schedule_manager_module.Thread

    class _InertThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            pass

    _schedule_manager_module.Thread = _InertThread
    try:
        yield
    finally:
        _schedule_manager_module.Thread = real_thread



@dataclass
class VContext:
    """Carried through the layers; each layer fills in the fields it produces."""
    process_path: str
    platform_config_path: str = None
    algorithm: str = "CP-Solver"
    time_limit: float = 3.0 
    max_runtime_s: Optional[float] = None   # None => report makespan, don't fail on it
    smp: object = None                       # SMProcess (layer 1)
    config: dict = None                      # parsed platform_config (layer 2)
    declared_devices: set = field(default_factory=set)
    schedule: object = None                  # (layer 3)
    quality: object = None                   # SolutionQuality (layer 3)
    makespan_s: float = None                 # (layer 3)


@dataclass
class LayerResult:
    layer: str
    ok: bool
    message: str
    warnings: list = field(default_factory=list)


# Layer 1: Parsibility
def layer1_parse(ctx: VContext) -> LayerResult:
    try:
        ctx.smp = PythonLabReader.read_process(file_path=ctx.process_path)
    except Exception:
        return LayerResult("1-parse", False, f"Parse failed:\n{traceback.format_exc()}")
    n_steps, n_cont = len(ctx.smp.steps), len(ctx.smp.containers)
    if n_steps == 0:
        return LayerResult("1-parse", False, "Parsed, but the process has 0 steps.")
    return LayerResult("1-parse", True, f"Parsed OK: {n_steps} steps, {n_cont} containers.")


# Layer 2: Static check 
# resource classes that require an unlidded plate to operate (kept narrow to avoid false positives)
UNLIDDED_CLASSES = {"WasherDispenserServiceResource"}


def _config_device_names(cfg) -> dict:
    out = {}
    for cat, devs in cfg["sila_servers"].items():
        for name, params in devs.items():
            out[name] = {"category": cat,
                         "capacity": params.get("capacity", 1),
                         "process_capacity": params.get("process_capacity", params.get("capacity", 1))}
    return out


def _declared_resources(process_path) -> set:
    """Instantiate the process class to read the ServiceResource names it declares."""
    spec = importlib.util.spec_from_file_location("proc_decl_probe", process_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cls = next(o for o in vars(mod).values()
               if inspect.isclass(o) and issubclass(o, PLProcess)
               and o is not PLProcess and o.__module__ == mod.__name__)
    return {r.name for r in cls().service_resources if getattr(r, "name", None)}


def layer2_static(ctx: VContext) -> LayerResult:
    errs = []
    warns = []

    with open(ctx.platform_config_path) as f:
        ctx.config = yaml.safe_load(f)
    cfg_devices = _config_device_names(ctx.config)
    translation = dict(ctx.config["pythonlab_translation"])

    try:
        ctx.declared_devices = _declared_resources(ctx.process_path)
    except Exception:
        ctx.declared_devices = set()
        warns.append("Could not introspect create_resources() names.")

    smp = ctx.smp
    step_by_id = {s.name: s for s in smp.steps}

    # (a) resource name / type validity
    for s in smp.steps:
        for ud in s.used_devices:
            cls_name = getattr(ud.device_type, "__name__", str(ud.device_type))
            if cls_name not in translation.values():
                errs.append(f"Step '{s.name}' uses type '{cls_name}' absent from pythonlab_translation.")
            specific = ud.preferred or ud.name
            if specific is not None and specific not in cfg_devices:
                errs.append(f"Device '{specific}' (tag={ud.tag}) not declared in platform_config.")
            elif specific is not None and ctx.declared_devices and specific not in ctx.declared_devices:
                warns.append(f"Device '{specific}' used but not among create_resources() names.")

    # initial per-plate state (each plate's chain is totally ordered -> schedule-independent)
    loc = {c.name: (c.start_device.name if c.start_device else c.current_device) for c in smp.containers}
    lidded = {c.name: c.lidded for c in smp.containers}

    # (c) static capacity: starting slots + #plates starting per device
    start_count = {}
    for c in smp.containers:
        d = loc[c.name]
        if c.is_reagent or not d:
            continue
        start_count[d] = start_count.get(d, 0) + 1
        if d in cfg_devices and c.current_pos is not None and c.current_pos >= cfg_devices[d]["capacity"]:
            errs.append(f"'{c.name}' starts at slot {c.current_pos} on '{d}' (capacity {cfg_devices[d]['capacity']}).")
    for d, n in start_count.items():
        if d in cfg_devices and n > cfg_devices[d]["capacity"]:
            errs.append(f"{n} plates start on '{d}' but its capacity is {cfg_devices[d]['capacity']}.")

    # (b) physical-state walk
    try:
        order = list(nx.topological_sort(smp.wfg))
    except Exception:
        errs.append("Workflow graph is cyclic (topological sort failed).")
        order = []
    for node in order:
        step = step_by_id.get(node)
        if step is None:
            continue
        main_cont = step.cont
        if isinstance(step, MoveStep):
            origin, target = step.origin_device, step.target_device
            o_name = (origin.preferred or origin.name) if origin else None
            t_name = (target.preferred or target.name) if target else None
            if main_cont in loc and o_name and loc[main_cont] not in (None, o_name):
                errs.append(f"Move '{node}': plate '{main_cont}' is on '{loc[main_cont]}', "
                            f"but the move originates from '{o_name}'.")
            if main_cont in loc:
                loc[main_cont] = t_name
            if "lidded" in step.data:
                lidded[main_cont] = bool(step.data["lidded"])
        else:
            main = step.main_device
            m_name = (main.preferred or main.name) if main else None
            m_cls = getattr(main.device_type, "__name__", "") if main else ""
            if m_name and main_cont in loc and loc[main_cont] not in (None, m_name):
                errs.append(f"Op '{node}' runs on '{m_name}', but plate '{main_cont}' is on '{loc[main_cont]}'.")
            if m_cls in UNLIDDED_CLASSES and lidded.get(main_cont):
                errs.append(f"Op '{node}' on {m_cls} ('{m_name}') needs an unlidded plate, but '{main_cont}' is lidded.")

    # (d) timing sanity
    for s in smp.steps:
        for prior, mn in s.min_wait.items():
            mx = s.max_wait.get(prior)
            if mx is not None and mn > mx:
                errs.append(f"Step '{s.name}': min_wait ({mn}) > max_wait ({mx}) after '{prior}'.")

    if errs:
        return LayerResult("2-static", False, "Static checks failed:\n- " + "\n- ".join(errs), warns)
    return LayerResult("2-static", True, f"Static checks passed ({len(smp.steps)} steps validated).", warns)


# Layer 3: Scheduling check
def layer3_schedule(ctx: VContext) -> LayerResult:
    smp = ctx.smp
    try:
        smp.status = ProcessExecutionState.SCHEDULED
        jssp = SchedulingInstance()
        with _without_background_threads():
            sm = ScheduleManager(jssp)
        sm.hold_rescheduling()                               # no auto/SiLA rescheduling
        jssp.add_process(smp)
        WFGManager(jssp, sm).set_origins()                   # fill implicit move origins
        J = sm.extract_near_future(9999)
        sila_wfg = WorkFlowGraph.create_sila_structure_from_jobs(J.values(), jssp.combined_wfg)
        operations = create_operations_from_json(json.loads(json.dumps(sila_wfg)))
    except Exception:
        return LayerResult("3-schedule", False, f"Failed building scheduling instance:\n{traceback.format_exc()}")
    if not operations:
        return LayerResult("3-schedule", False, "No schedulable operations extracted.")

    scheduler = Scheduler(algorithm=ctx.algorithm, labconfig_path=ctx.platform_config_path)
    if ctx.algorithm not in [a.name for a in scheduler.available_algorithms]:
        scheduler.select_algorithm("BottleneckPD")
    schedule, quality = scheduler.compute_schedule(operations.values(), ctx.time_limit)
    ctx.schedule, ctx.quality = schedule, quality

    if schedule is None or quality == SolutionQuality.INFEASIBLE:
        return LayerResult("3-schedule", False,
                           f"Schedule INFEASIBLE over {len(operations)} ops "
                           f"(deadlock, impossible wait window, or device contention).")

    starts = [a.start for a in schedule.values()]
    finishes = [a.start + timedelta(seconds=operations[i].duration)
                for i, a in schedule.items() if i in operations]
    ctx.makespan_s = (max(finishes) - min(starts)).total_seconds()
    if ctx.max_runtime_s is not None and ctx.makespan_s > ctx.max_runtime_s:
        return LayerResult("3-schedule", False,
                           f"Runtime blow-up: makespan {ctx.makespan_s:.0f}s > budget {ctx.max_runtime_s:.0f}s.")
    return LayerResult("3-schedule", True,
                       f"Schedulable: quality={quality.name}, "
                       f"makespan={ctx.makespan_s:.0f}s over {len(operations)} ops.")


# validate function 
def process_validate(process_path, platform_config_path, max_runtime_s=None, verbose=True):
    ctx = VContext(process_path=str(process_path), platform_config_path=platform_config_path, max_runtime_s=max_runtime_s)
    if verbose:
        print(f'process: {ctx.process_path}')
        print(f"platform_config: {ctx.platform_config_path}")
    results = []
    for fn in (layer1_parse, layer2_static, layer3_schedule):
        r = fn(ctx); results.append(r)
        if verbose:
            for w in r.warnings:
                print("! warn:", w)
            print(f"[{'PASS' if r.ok else 'FAIL'}] {r.layer}: {r.message.splitlines()[0]}")
        if not r.ok:
            if verbose and r.message.count("\n"):
                print("       ", r.message.replace("\n", "\n        "))
            return ctx, results
    if verbose:
        print("ALL LAYERS PASSED")
    return ctx, results

if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(
        description="Validate a pythonlab process file: parse -> static -> schedule.")
    ap.add_argument("process_path", help="path to the process .py file")
    ap.add_argument("platform_config_path", help="path to platform_config.yaml")
    ap.add_argument("--max-runtime-s", type=float, default=None,
                    # None => report the makespan, never fail on it; a budget makes
                    # layer 3 fail when the schedule outruns it.
                    help="fail layer 3 if the makespan exceeds this many seconds")
    args = ap.parse_args()
    _, results = process_validate(args.process_path, args.platform_config_path,
                                  max_runtime_s=args.max_runtime_s)
    sys.exit(0 if all(r.ok for r in results) else 1)
