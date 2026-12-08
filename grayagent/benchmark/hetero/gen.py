"""hetero_v1: development scenarios with more room for acquisition-strategy choice (NOT a test set).

Reuses the Stage A representation unchanged: the same route model (stqa.stage_a.random_route), observation records,
assumption text, context/ground-truth/initial/queryable/never-observable split and file schema, so the existing
query tool, solver, verifier and scorer apply without change. What is new is only *where* sensors are placed and
*which* records are given initially, chosen per scenario type (POLICIES), plus an optional 16-junction map
(hetero/scripts/build_map.py) and longer histories. `build(spec, seed)` with the "stage_a" policies reproduces
stqa.stage_a.build_slot exactly (tests/test_gen.py); grayagent/benchmark/stqa/stage_a.py itself is not modified.
"""
from __future__ import annotations

from grayagent import paths as P

import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from grayagent.benchmark.stqa import stage_a as SA
from grayagent.benchmark.stqa.scenarios import SENSOR_CAPS

ROOT = P.REPO
DATA = ROOT / "data" / "hetero_v1"
EXT_MAP_PATH = DATA / "map" / "town05_ext16.json"
GENERATOR_VERSION = "hetero-gen-1"
# the two Town05 intersections outside the Stage A area that link two or more study-area junctions
EXT_JUNCTIONS = {"T1": (-124.2, 145.9), "B1": (-126.9, -136.6)}


@dataclass
class Spec:
    """One hetero_v1 scenario slot. `place` / `initial` name a policy in PLACE / INITIAL."""
    scenario_id: str
    kind: str                       # scenario type
    scale: str                      # small (9) | mid_ext (11) | large (14) | ext (16)
    t_now: float
    base_seed: int
    place: str
    initial: str
    n_vehicles: int = 1
    stopping_allowed: bool = False
    v_min: float = 5.0
    speed_range: tuple = (7.0, 11.0)
    retention: Optional[float] = None
    family: str = "control"         # Stage A family label, used only by the "stage_a" policies
    notes: str = ""


def scale_map(scale: str) -> dict:
    if scale in ("small", "large"):
        return SA.submap(SA.load_full_map(), scale)
    full = json.loads(EXT_MAP_PATH.read_text())
    keep = set(full["junctions"]) if scale == "ext" else set(SA.SMALL) | set(EXT_JUNCTIONS)
    return {"junctions": {k: v for k, v in full["junctions"].items() if k in keep},
            "segments": [s for s in full["segments"] if s["from"] in keep and s["to"] in keep]}


def _slot(spec: Spec) -> SA.SlotSpec:
    return SA.SlotSpec(spec.scenario_id, spec.family, spec.scale, spec.t_now, spec.base_seed, spec.n_vehicles,
                       spec.stopping_allowed, spec.v_min, spec.speed_range, spec.retention)


# ------------------------------------------------------------ placement --
def _visited(routes: dict, t_now: float) -> dict:
    out = {}
    for t, j, v in SA.passages(routes, t_now):
        out.setdefault(j, set()).add(v)
    return out


def _draw(rng, others, p_cam, p_mot, kind, skip=()):
    for j in others:
        r = rng.random()
        kind[j] = None if j in skip else ("camera" if r < p_cam else "motion" if r < p_mot else None)


def _sensors(spec: Spec, rng, juncs: list, kind: dict, starts: set) -> dict:
    sensors = {}
    for j in sorted(juncs):
        k = kind.get(j)
        if k:
            sid = ("C_" if k == "camera" else "G_") + j
            sensors[sid] = {"kind": k, "junction": j, "range": [0.0, spec.t_now]}
    if spec.retention:
        lim = sorted(s for s, d in sensors.items() if d["junction"] not in starts)
        for sid in rng.sample(lim, len(lim) // 3):
            sensors[sid]["range"] = [spec.t_now - spec.retention, spec.t_now]
    return sensors


def place(spec: Spec, rng, juncs: list, routes: dict, m: dict) -> dict:
    """Every vehicle's start junction gets a camera (its anchor), as in Stage A."""
    if spec.place == "stage_a":
        return SA.place_sensors(rng, _slot(spec), juncs, routes)
    starts = {arr[0][0] for arr in routes.values()}
    others = [j for j in juncs if j not in starts]
    kind = {j: "camera" for j in starts}
    if spec.place == "control":           # Stage A control densities
        _draw(rng, others, 0.45, 0.65, kind)
    elif spec.place == "dense":           # many candidate sources
        _draw(rng, others, 0.6, 0.85, kind)
    elif spec.place == "sparse":          # a third of the junctions unobserved: answers must be inferred around them
        _draw(rng, others, 0.5, 0.65, kind)
    elif spec.place == "mixed":
        _draw(rng, others, 0.45, 0.75, kind)
    elif spec.place == "identity":        # Stage A identity policy: motion sensors at shared junctions
        vis = _visited(routes, spec.t_now)
        shared = {j for j in others if len(vis.get(j, ())) >= 2}
        for j in others:
            r = rng.random()
            kind[j] = "motion" if j in shared else ("camera" if r < 0.3 else "motion" if r < 0.55 else None)
    elif spec.place == "dark":            # Stage A irreducible policy on the scenario's own map
        vis = _visited(routes, spec.t_now)
        cand = sorted(j for j in others if j in vis)
        c = rng.choice(cand) if cand else rng.choice(others)
        dark = {c} | {s["to"] for s in m["segments"] if s["from"] == c}
        _draw(rng, others, 0.45, 0.7, kind, skip=dark)
    else:
        raise ValueError(spec.place)
    return _sensors(spec, rng, juncs, kind, starts)


# ------------------------------------------------------ initial evidence --
def initial(spec: Spec, rng, routes: dict, sensors: dict, logs: dict) -> tuple:
    """(sightings [(sensor_id, time)], complete logs [(sensor_id, lo, hi)])."""
    if spec.initial == "stage_a":
        return SA.choose_initial(rng, _slot(spec), routes, sensors, logs)
    sights = [("C_" + arr[0][0], 0.0) for v, arr in sorted(routes.items())]
    covs = []
    cams = {v: sorted(((sid, r["time"]) for sid, rs in logs.items() for r in rs
                       if sensors[sid]["kind"] == "camera" and r["true_vehicle"] == v and r["time"] > 0),
                      key=lambda x: x[1]) for v in routes}
    gray = sorted(s for s, d in sensors.items() if d["kind"] == "motion")

    def one_gray():
        if gray:
            g = rng.choice(gray)
            covs.append((g, *sensors[g]["range"]))

    if spec.initial == "start_only":          # identity known only at the start
        one_gray()
    elif spec.initial == "early":             # start plus the earliest later sighting, if in the first third
        for v in sorted(routes):
            early = [x for x in cams[v] if x[1] <= spec.t_now / 3]
            if early:
                sights.append(early[0])
        one_gray()
    elif spec.initial == "spread":            # several sightings per vehicle, including its latest
        for v in sorted(routes):
            rs = cams[v]
            if rs:
                pick = set(rng.sample(rs[:-1], min(len(rs) - 1, 2))) | {rs[-1]}
                sights += sorted(pick, key=lambda x: x[1])
        one_gray()
    elif spec.initial in ("gaps", "gaps_gray"):
        # long history: every camera sighting except inside one 25 s gap per vehicle, placed in the first ~55 % of
        # the history (so the uncertainty is local and early, far from the latest sighting; the exact solver stays
        # within its limits because every other stretch is anchored)
        for v in sorted(routes):
            g0 = rng.uniform(0.1 * spec.t_now, 0.55 * spec.t_now - 25.0)
            sights += [x for x in cams[v] if not g0 <= x[1] <= g0 + 25.0]
        if spec.initial == "gaps_gray":
            one_gray()
    elif spec.initial == "most_logs":
        # long history: complete logs (whole retained range) of all but four non-start sensors are given, so the
        # input is long and mostly irrelevant; the rest are withheld (queryable), always including at least two
        # sensors at junctions some vehicle passes in the first 55 % of the history. Single sightings do not prune
        # the solver's walk search, complete logs do; this keeps 120 s histories exact.
        starts = {"C_" + arr[0][0] for arr in routes.values()}
        rest = sorted(s for s in sensors if s not in starts)
        early = sorted({sid for sid in rest for r in logs[sid] if r["time"] <= 0.55 * spec.t_now})
        keep_out = set(rng.sample(early, min(2, len(early))))
        others = [s for s in rest if s not in keep_out]
        keep_out |= set(rng.sample(others, max(0, min(4, len(rest)) - len(keep_out))))
        for sid in rest:
            if sid not in keep_out:
                covs.append((sid, *sensors[sid]["range"]))
    elif spec.initial == "latest":            # Stage A irreducible: start plus each vehicle's latest sighting
        for v in sorted(routes):
            if cams[v]:
                sights.append(cams[v][-1])
    else:
        raise ValueError(spec.initial)
    return sorted(set(sights), key=lambda x: (x[1], x[0])), covs


# ---------------------------------------------------------------- build --
def build(spec: Spec, seed: int) -> dict:
    """One candidate scenario; {"_reject": reason} if the draw violates a structural requirement. The assembly
    below is stqa.stage_a.build_slot's, with the map, placement and initial-evidence policies made pluggable."""
    rng = random.Random(seed)
    m = scale_map(spec.scale)
    gm = SA.gridmap(m)
    juncs = sorted(m["junctions"])
    routes = {}
    starts = rng.sample(juncs, spec.n_vehicles)
    for i, st in enumerate(starts):
        routes["ABC"[i]] = SA.random_route(rng, gm, st, spec.t_now, spec.speed_range)
    if not SA.gaps_ok(routes, spec.t_now):
        return {"_reject": "two passages at one junction closer than %.1f s" % SA.MIN_GAP_S}
    if spec.family == "identity" or spec.place == "identity":
        js = [{j for j, t in arr if t <= spec.t_now} for arr in routes.values()]
        if not any(len([1 for s in js if j in s]) >= 2 for j in set().union(*js) - set(starts)):
            return {"_reject": "identity: no junction shared by two vehicles"}
    sensors = place(spec, rng, juncs, routes, m)
    plates = {v: "GA-%s%d" % (spec.scenario_id[1:3], i + 1) for i, v in enumerate(sorted(routes))}
    pas = SA.passages(routes, spec.t_now)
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
    sights, covs = initial(spec, rng, routes, sensors, logs)
    prefix = spec.scenario_id.split("_")[0]
    init, used = [], set()
    for sid, t in sights:
        r = next(r for r in logs[sid] if abs(r["time"] - t) < 1e-9)
        init.append(SA._det(r, sensors[sid]["kind"]))
        used.add((sid, t))
    for sid, lo, hi in covs:
        dets = []
        for r in logs[sid]:
            if lo <= r["time"] <= hi and (sid, r["time"]) not in used:
                init.append(SA._det(r, sensors[sid]["kind"]))
                used.add((sid, r["time"]))
            if lo <= r["time"] <= hi:
                dets.append((sid, r["time"]))
        init.append({"type": "log_coverage", "sensor_id": sid, "junction": sensors[sid]["junction"],
                     "start": lo, "end": hi, "_dets": dets})
    init.sort(key=lambda o: (o.get("time", o.get("start")), o["type"] == "log_coverage", o["sensor_id"]))
    for i, o in enumerate(init, 1):
        o["obs_id"] = f"{prefix}-O{i:02d}"
    idx = {(o["sensor_id"], o["time"]): o["obs_id"] for o in init if o["type"] != "log_coverage"}
    for o in init:
        if o["type"] == "log_coverage":
            ids = [idx[k] for k in o.pop("_dets")]
            o["detection_ids"] = ids
            o["statement"] = (f"{o['sensor_id']} log is complete for [{o['start']:g}, {o['end']:g}] s: every "
                              f"vehicle passage through {o['junction']} in this window produced a detection "
                              f"record; there are {len(ids)} such record(s)"
                              + (f" ({', '.join(ids)})." if ids else "."))
    queryable = [SA._det(r, sensors[sid]["kind"]) for sid in sorted(sensors) for r in logs[sid]
                 if (sid, r["time"]) not in used]
    queryable.sort(key=lambda o: (o["time"], o["sensor_id"]))
    for i, o in enumerate(queryable, 1):
        o["obs_id"] = f"{prefix}-H{i:02d}"
    obs_vehicle = {}
    for o in init + queryable:
        if o["type"] != "log_coverage":
            r = next(r for r in logs[o["sensor_id"]] if abs(r["time"] - o["time"]) < 1e-9)
            obs_vehicle[o["obs_id"]] = r["true_vehicle"]
    recorded = {(r["junction"], r["time"]) for rs in logs.values() for r in rs}
    never = [{"vehicle": v, "junction": j, "time": t,
              "reason": ("no sensor at junction" if not any(s["junction"] == j for s in sensors.values())
                         else "outside every sensor's retained range")}
             for t, j, v in pas if (j, t) not in recorded]
    regions = SA.make_regions(rng, gm, routes, spec.t_now)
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
        "motion_assumptions": {"v_max_mps": SA.V_MAX, "stopping_allowed": spec.stopping_allowed,
                               "v_min_mps_while_moving": None if spec.stopping_allowed else spec.v_min,
                               "u_turns_allowed": False},
        "assumptions": SA.assumptions_text(spec, m, retention),
        "t_now": spec.t_now,
        "sensors": [{"sensor_id": sid, "kind": s["kind"], "junction": s["junction"],
                     "position": m["junctions"][s["junction"]], "capability": SENSOR_CAPS[s["kind"]],
                     "queryable_time_range": s["range"]} for sid, s in sorted(sensors.items())],
    }
    gt = {"trajectories": {v: {"plate": plates[v], "route": [j for j, _ in arr],
                               "arrivals": [{"junction": j, "time": t} for j, t in arr]}
                           for v, arr in sorted(routes.items())},
          "sensor_logs": logs, "observation_vehicle": obs_vehicle}
    return {"scenario_id": spec.scenario_id, "family": spec.family, "scale": spec.scale,
            "t_now": spec.t_now, "seed": seed, "generator_version": GENERATOR_VERSION,
            "context": ctx, "ground_truth": gt, "initial_observations": init,
            "queryable_observations": queryable, "never_observable": never}
