"""Stage A: seeded scenario generator for the expanded suite.

Builds on the pilot's observation model (scenarios.py) and solver (world.py);
the pilot's scenarios and map are untouched. What is new:

* maps are subgraphs of the 14-junction Town05 area (town05_graph.py):
  "small" = the 3x3 block N1..S3, "large" = all 14 junctions;
* the history length t_now varies (40 / 60 / 90 s) and each sensor has its
  own queryable (retained) time range;
* routes, sensor placement and the initial evidence are drawn from a seed
  under a per-family policy (FAMILIES).

Every scenario keeps four strictly separate datasets:

* ``ground_truth``           routes, arrival times, complete logs (evaluation only);
* ``initial_observations``   what the model is given;
* ``queryable_observations`` withheld records: retrievable through the tool;
* ``never_observable``       passages no accessible sensor recorded (no sensor at
                             the junction, or outside every sensor's retained
                             range); evaluation only, never retrievable.

Noise-free sensors, as in the pilot.
"""

from __future__ import annotations

from grayagent import paths as P

import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .scenarios import SENSOR_CAPS
from .world import Evidence, GridMap, Motion, Solver

ROOT = P.REPO
MAP_PATH = ROOT / "data" / "stage_a" / "map" / "town05_stage_a.json"
GENERATOR_VERSION = "stage_a-gen-1"
V_MAX = 12.0
SMALL = ("N1", "N2", "N3", "M1", "M2", "M3", "S1", "S2", "S3")
MIN_GAP_S = 0.5          # two passages at one junction must be at least this far apart


@dataclass
class SlotSpec:
    """One scenario slot of the suite: family x scale x history length."""
    scenario_id: str
    family: str             # control | identity | uninformative | irreducible
    scale: str              # small | large
    t_now: float
    base_seed: int
    n_vehicles: int = 1
    stopping_allowed: bool = False
    v_min: float = 5.0
    speed_range: tuple = (7.0, 11.0)
    retention: Optional[float] = None   # if set, some sensors keep only the last `retention` s
    notes: str = ""


# Fourteen slots. Scale is varied within the control family (map size and
# history length separately); each reasoning family appears at small and large scale.
SLOTS = [
    SlotSpec("A01_control_s40", "control", "small", 40.0, 1101),
    SlotSpec("A02_control_s60", "control", "small", 60.0, 1201),
    SlotSpec("A03_control_l60", "control", "large", 60.0, 1301),
    SlotSpec("A04_control_l90", "control", "large", 90.0, 1401, retention=45.0),
    SlotSpec("A05_identity_s40", "identity", "small", 40.0, 2101, n_vehicles=2, stopping_allowed=True),
    SlotSpec("A06_identity_s40b", "identity", "small", 40.0, 2201, n_vehicles=3, stopping_allowed=True),
    SlotSpec("A07_identity_l60", "identity", "large", 60.0, 2301, n_vehicles=2, stopping_allowed=True),
    SlotSpec("A08_identity_l60b", "identity", "large", 60.0, 2401, n_vehicles=3),
    SlotSpec("A09_uninf_s40", "uninformative", "small", 40.0, 3101),
    SlotSpec("A10_uninf_l60", "uninformative", "large", 60.0, 3201, n_vehicles=2),
    SlotSpec("A11_uninf_l90", "uninformative", "large", 90.0, 3301, retention=45.0),
    SlotSpec("A12_irred_s40", "irreducible", "small", 40.0, 4101),
    SlotSpec("A13_irred_s60", "irreducible", "small", 60.0, 4201, stopping_allowed=True),
    SlotSpec("A14_irred_l60", "irreducible", "large", 60.0, 4301, n_vehicles=2),
]


def load_full_map() -> dict:
    return json.loads(MAP_PATH.read_text())


def submap(full: dict, scale: str) -> dict:
    keep = set(SMALL) if scale == "small" else set(full["junctions"])
    return {"junctions": {k: v for k, v in full["junctions"].items() if k in keep},
            "segments": [s for s in full["segments"] if s["from"] in keep and s["to"] in keep]}


def gridmap(m: dict) -> GridMap:
    return GridMap.from_json(m)


# ------------------------------------------------------------------ routes --
def random_route(rng: random.Random, gm: GridMap, start: str, t_now: float,
                 speed_range: tuple) -> list:
    """Non-U-turn random walk from `start` at t = 0 until the vehicle is on a
    segment at t_now (last arrival > t_now). Times rounded to 0.1 s."""
    arr = [(start, 0.0)]
    while arr[-1][1] <= t_now:
        cur = arr[-1][0]
        prev = arr[-2][0] if len(arr) > 1 else None
        opts = [(b, L) for _, b, L in gm.out(cur) if b != prev]
        b, L = rng.choice(opts)
        t = round(arr[-1][1] + L / rng.uniform(*speed_range), 1)
        arr.append((b, t))
    return arr


def passages(routes: dict, t_now: float) -> list:
    return sorted((t, j, v) for v, arr in routes.items() for j, t in arr if t <= t_now)


def gaps_ok(routes: dict, t_now: float) -> bool:
    by = {}
    for t, j, v in passages(routes, t_now):
        by.setdefault(j, []).append(t)
    return all(b - a >= MIN_GAP_S for ts in by.values() for a, b in zip(sorted(ts), sorted(ts)[1:]))


# ----------------------------------------------------------------- sensors --
def place_sensors(rng: random.Random, slot: SlotSpec, juncs: list, routes: dict) -> dict:
    """Family policy. Every vehicle's start junction gets a camera (its anchor)."""
    starts = {arr[0][0] for arr in routes.values()}
    visited = {}
    for t, j, v in passages(routes, slot.t_now):
        visited.setdefault(j, set()).add(v)
    others = [j for j in juncs if j not in starts]
    kind = {j: "camera" for j in starts}
    if slot.family == "control":
        for j in others:
            r = rng.random()
            kind[j] = "camera" if r < 0.45 else "motion" if r < 0.65 else None
    elif slot.family == "identity":
        shared = [j for j in others if len(visited.get(j, ())) >= 2]
        for j in others:
            r = rng.random()
            if j in shared:
                kind[j] = "motion"
            else:
                kind[j] = "camera" if r < 0.3 else "motion" if r < 0.55 else None
    elif slot.family == "uninformative":
        for j in others:
            r = rng.random()
            kind[j] = "camera" if r < 0.35 else "motion" if r < 0.7 else None
    elif slot.family == "irreducible":
        # a dark area: one visited junction (not a start) and its neighbours carry no sensor
        cand = sorted(j for j in others if j in visited)
        dark_c = rng.choice(cand) if cand else rng.choice(others)
        dark = {dark_c} | {b for a, b in ((s["from"], s["to"]) for s in slot_segments(slot)) if a == dark_c}
        for j in others:
            r = rng.random()
            kind[j] = None if j in dark else ("camera" if r < 0.45 else "motion" if r < 0.7 else None)
    sensors = {}
    for j in sorted(juncs):
        k = kind.get(j)
        if k:
            sid = ("C_" if k == "camera" else "G_") + j
            sensors[sid] = {"kind": k, "junction": j, "range": [0.0, slot.t_now]}
    if slot.retention:
        # a third of the non-start sensors retain only the last `retention` seconds
        lim = sorted(s for s, d in sensors.items() if d["junction"] not in starts)
        for sid in rng.sample(lim, len(lim) // 3):
            sensors[sid]["range"] = [slot.t_now - slot.retention, slot.t_now]
    return sensors


_FULL = None


def slot_segments(slot: SlotSpec) -> list:
    global _FULL
    if _FULL is None:
        _FULL = load_full_map()
    return submap(_FULL, slot.scale)["segments"]


# --------------------------------------------------------- initial evidence --
def choose_initial(rng: random.Random, slot: SlotSpec, routes: dict, sensors: dict, logs: dict) -> tuple:
    """(sightings [(sensor_id, record time)], complete logs [(sensor_id, lo, hi)])."""
    t_now = slot.t_now
    sights, covs = [], []
    for v, arr in sorted(routes.items()):
        start_cam = "C_" + arr[0][0]
        sights.append((start_cam, 0.0))
    cam_recs = {v: [(sid, r["time"]) for sid, rs in logs.items() for r in rs
                    if sensors[sid]["kind"] == "camera" and r["true_vehicle"] == v and r["time"] > 0]
                for v in routes}
    gray = sorted(s for s, d in sensors.items() if d["kind"] == "motion")
    if slot.family == "control":
        for v in sorted(routes):
            rs = sorted(cam_recs[v], key=lambda x: x[1])
            if rs:
                sights += rng.sample(rs, min(len(rs), 2 if slot.t_now > 40 else 1))
        if gray:
            g = rng.choice(gray)
            lo, hi = sensors[g]["range"]
            covs.append((g, lo, hi))
    elif slot.family == "identity":
        shared = [g for g in gray if len({r["true_vehicle"] for r in logs[g]}) >= 2] or gray
        for g in rng.sample(shared, min(len(shared), 2)):
            lo, hi = sensors[g]["range"]
            covs.append((g, lo, hi))
        for v in sorted(routes):
            rs = sorted(cam_recs[v], key=lambda x: x[1])
            if rs and rng.random() < 0.5:
                sights.append(rng.choice(rs))
    elif slot.family == "uninformative":
        for v in sorted(routes):
            rs = sorted(cam_recs[v], key=lambda x: x[1])
            if rs and rng.random() < 0.6:
                sights.append(rs[-1])
        if gray and rng.random() < 0.5:
            g = rng.choice(gray)
            lo, hi = sensors[g]["range"]
            covs.append((g, lo, hi))
    elif slot.family == "irreducible":
        for v in sorted(routes):
            rs = sorted(cam_recs[v], key=lambda x: x[1])
            if rs:
                sights.append(rs[-1])
    return sorted(set(sights), key=lambda x: (x[1], x[0])), covs


# -------------------------------------------------------------------- build --
def _det(r: dict, kind: str) -> dict:
    out = {"type": "camera_detection" if kind == "camera" else "motion_detection",
           "sensor_id": r["sensor_id"], "junction": r["junction"], "time": r["time"]}
    if kind == "camera":
        out["plate"] = r["plate"]
    return out


def assumptions_text(slot: SlotSpec, m: dict, retention: bool) -> list:
    nj, ns = len(m["junctions"]), len(m["segments"])
    a = [
        f"Study area = the {nj} junctions and {ns} directed road segments listed in the map. "
        "Every road is two-way: segment X>Y and Y>X are separate directed segments (their lengths "
        "may differ slightly).",
        "Closed world: the listed vehicles are the only vehicles in the study area, and they remain "
        "inside it for the whole period considered. Roads that leave the study area are not part of "
        "it; no vehicle uses them.",
        "Vehicles are points moving along directed segments; junctions are points crossed in zero time. "
        "U-turns are not allowed (a vehicle never traverses X>Y immediately followed by Y>X).",
        f"Maximum speed is {V_MAX} m/s on every segment.",
    ]
    if slot.stopping_allowed:
        a.append("Stopping IS allowed: a vehicle may stop or slow down anywhere for any duration "
                 "(no minimum speed).")
    else:
        a.append(f"Stopping is NOT allowed: while on a segment a vehicle always moves at between "
                 f"{slot.v_min} and {V_MAX} m/s, so traversing a segment of length L takes between "
                 f"L/{V_MAX} and L/{slot.v_min} seconds.")
    a += [
        "Sensors are located at junctions and are noise-free: every passage of any vehicle through "
        "a sensor's junction produces exactly one detection record with the exact passage time.",
        "A single detection record says nothing about other times. Only a log_coverage record states "
        "that a sensor's log is complete over a window (no passage in that window went unrecorded).",
        "Camera records identify the vehicle by plate. Motion (gray) records do not identify the "
        "vehicle; any vehicle could have produced them.",
    ]
    if retention:
        a.append("A sensor's records exist only within its queryable time range; passages outside "
                 "that range were never retained and cannot be retrieved.")
    a.append("Junctions without a listed sensor are not observed by any sensor.")
    a.append("Each vehicle is analysed from its first camera sighting onward; times are seconds on a "
             f"shared clock. The current time is t = {slot.t_now:g} s; only historical records exist.")
    return a


def make_regions(rng: random.Random, gm: GridMap, routes: dict, t_now: float) -> dict:
    """Two regions of two adjacent junctions each, avoiding every start junction."""
    starts = {arr[0][0] for arr in routes.values()}
    visited = sorted({j for t, j, v in passages(routes, t_now)} - starts)
    regs, used = {}, set()
    for name in ("R_a", "R_b"):
        pool = [j for j in visited if j not in used] or [j for j in gm.junctions if j not in starts | used]
        if not pool:
            break
        c = rng.choice(sorted(pool))
        nb = sorted(b for _, b, _ in gm.out(c) if b not in starts | used | {c})
        if not nb:
            continue
        r = sorted({c, rng.choice(nb)})
        used |= set(r)
        regs[name] = r
    return regs


def build_slot(slot: SlotSpec, seed: int) -> Optional[dict]:
    """One candidate scenario from (slot, seed); None if the draw violates a
    structural requirement (logged by the caller)."""
    rng = random.Random(seed)
    full = load_full_map()
    m = submap(full, slot.scale)
    gm = gridmap(m)
    juncs = sorted(m["junctions"])
    routes = {}
    starts = rng.sample(juncs, slot.n_vehicles)
    for i, st in enumerate(starts):
        routes["ABC"[i]] = random_route(rng, gm, st, slot.t_now, slot.speed_range)
    if not gaps_ok(routes, slot.t_now):
        return {"_reject": "two passages at one junction closer than %.1f s" % MIN_GAP_S}
    if slot.family == "identity":
        js = [{j for j, t in arr if t <= slot.t_now} for arr in routes.values()]
        if not any(len([1 for s in js if j in s]) >= 2 for j in set().union(*js) - set(starts)):
            return {"_reject": "identity: no junction shared by two vehicles"}
    sensors = place_sensors(rng, slot, juncs, routes)
    plates = {v: "GA-%s%d" % (slot.scenario_id[1:3], i + 1) for i, v in enumerate(sorted(routes))}
    pas = passages(routes, slot.t_now)
    logs = {}
    for sid, s in sorted(sensors.items()):
        lo, hi = s["range"]
        recs = []
        for t, j, v in pas:
            if j == s["junction"] and lo <= t <= hi:
                r = {"sensor_id": sid, "junction": j, "time": t, "true_vehicle": v}
                if s["kind"] == "camera":
                    r["plate"] = plates[v]
                recs.append(r)
        logs[sid] = recs
    sights, covs = choose_initial(rng, slot, routes, sensors, logs)
    prefix = slot.scenario_id.split("_")[0]
    initial, used = [], set()
    for sid, t in sights:
        r = next(r for r in logs[sid] if abs(r["time"] - t) < 1e-9)
        initial.append(_det(r, sensors[sid]["kind"]))
        used.add((sid, t))
    for sid, lo, hi in covs:
        dets = []
        for r in logs[sid]:
            if lo <= r["time"] <= hi and (sid, r["time"]) not in used:
                d = _det(r, sensors[sid]["kind"])
                initial.append(d)
                used.add((sid, r["time"]))
            if lo <= r["time"] <= hi:
                dets.append((sid, r["time"]))
        initial.append({"type": "log_coverage", "sensor_id": sid, "junction": sensors[sid]["junction"],
                        "start": lo, "end": hi, "_dets": dets})
    initial.sort(key=lambda o: (o.get("time", o.get("start")), o["type"] == "log_coverage", o["sensor_id"]))
    for i, o in enumerate(initial, 1):
        o["obs_id"] = f"{prefix}-O{i:02d}"
    idx = {(o["sensor_id"], o["time"]): o["obs_id"] for o in initial if o["type"] != "log_coverage"}
    for o in initial:
        if o["type"] == "log_coverage":
            ids = [idx[k] for k in o.pop("_dets")]
            o["detection_ids"] = ids
            o["statement"] = (f"{o['sensor_id']} log is complete for [{o['start']:g}, {o['end']:g}] s: every "
                              f"vehicle passage through {o['junction']} in this window produced a detection "
                              f"record; there are {len(ids)} such record(s)"
                              + (f" ({', '.join(ids)})." if ids else "."))
    queryable = [_det(r, sensors[sid]["kind"]) for sid in sorted(sensors) for r in logs[sid]
                 if (sid, r["time"]) not in used]
    queryable.sort(key=lambda o: (o["time"], o["sensor_id"]))
    for i, o in enumerate(queryable, 1):
        o["obs_id"] = f"{prefix}-H{i:02d}"
    obs_vehicle = {}
    for o in initial + queryable:
        if o["type"] != "log_coverage":
            r = next(r for r in logs[o["sensor_id"]] if abs(r["time"] - o["time"]) < 1e-9)
            obs_vehicle[o["obs_id"]] = r["true_vehicle"]
    recorded = {(r["junction"], r["time"]) for rs in logs.values() for r in rs}
    never = [{"vehicle": v, "junction": j, "time": t,
              "reason": ("no sensor at junction" if not any(s["junction"] == j for s in sensors.values())
                         else "outside every sensor's retained range")}
             for t, j, v in pas if (j, t) not in recorded]
    regions = make_regions(rng, gm, routes, slot.t_now)
    retention = any(s["range"][0] > 0 for s in sensors.values())
    ctx = {
        "map": {"description": (f"{len(m['junctions'])}-junction subregion of CARLA Town05; x = east, "
                                "y = north (metres)."),
                "junctions": m["junctions"],
                "segments": sorted(m["segments"], key=lambda s: s["segment_id"])},
        "regions": {k: {"junctions": v,
                        "definition": f"Region {k} consists of junctions {', '.join(v)} and the segments "
                                      f"whose both ends are among them. A vehicle 'enters' {k} when it "
                                      "arrives at one of these junctions."}
                    for k, v in regions.items()},
        "vehicles": {v: {"plate": plates[v]} for v in sorted(routes)},
        "motion_assumptions": {"v_max_mps": V_MAX, "stopping_allowed": slot.stopping_allowed,
                               "v_min_mps_while_moving": None if slot.stopping_allowed else slot.v_min,
                               "u_turns_allowed": False},
        "assumptions": assumptions_text(slot, m, retention),
        "t_now": slot.t_now,
        "sensors": [{"sensor_id": sid, "kind": s["kind"], "junction": s["junction"],
                     "position": m["junctions"][s["junction"]], "capability": SENSOR_CAPS[s["kind"]],
                     "queryable_time_range": s["range"]} for sid, s in sorted(sensors.items())],
    }
    gt = {"trajectories": {v: {"plate": plates[v], "route": [j for j, _ in arr],
                               "arrivals": [{"junction": j, "time": t} for j, t in arr]}
                           for v, arr in sorted(routes.items())},
          "sensor_logs": logs, "observation_vehicle": obs_vehicle}
    return {"scenario_id": slot.scenario_id, "family": slot.family, "scale": slot.scale,
            "t_now": slot.t_now, "seed": seed, "generator_version": GENERATOR_VERSION,
            "context": ctx, "ground_truth": gt, "initial_observations": initial,
            "queryable_observations": queryable, "never_observable": never}


# ----------------------------------------------------------------- solving --
def motion_of(ctx: dict) -> Motion:
    ma = ctx["motion_assumptions"]
    return Motion(ma["v_max_mps"], 0.0 if ma["stopping_allowed"] else ma["v_min_mps_while_moving"])


def make_solver(scn: dict, observations: list, limits: Optional[dict] = None, t_now: Optional[float] = None) -> Solver:
    ctx = scn["context"]
    sensors = {s["sensor_id"]: {"kind": s["kind"], "junction": s["junction"]} for s in ctx["sensors"]}
    ev = Evidence(observations, {k: v["plate"] for k, v in ctx["vehicles"].items()})
    return Solver(gridmap(ctx["map"]), motion_of(ctx), ev, t_now if t_now is not None else ctx["t_now"],
                  sensors, limits=limits)


def gt_world(scn: dict) -> dict:
    return {v: [(a["junction"], a["time"]) for a in tr["arrivals"]]
            for v, tr in scn["ground_truth"]["trajectories"].items()}


def query_log(scn: dict, sensor_id: str) -> list:
    """What query_observations(sensor, full range) returns (same ids as stqa/agent.QueryTool)."""
    from .agent import QueryTool
    s = next(s for s in scn["context"]["sensors"] if s["sensor_id"] == sensor_id)
    return QueryTool(scn)(sensor_id, *s["queryable_time_range"])["records"]


def with_logs(scn: dict, sensor_ids, base: Optional[list] = None) -> list:
    obs = list(scn["initial_observations"] if base is None else base)
    seen = {o["obs_id"] for o in obs}
    for sid in sensor_ids:
        for o in query_log(scn, sid):
            if o["obs_id"] not in seen:
                seen.add(o["obs_id"])
                obs.append(o)
    return obs


def all_logs(scn: dict) -> list:
    return with_logs(scn, [s["sensor_id"] for s in scn["context"]["sensors"]])
