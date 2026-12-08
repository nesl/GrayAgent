"""Three small, seeded scenarios on the Town05 3x3 study area.

Each scenario produces three strictly separate datasets:

* ``ground_truth``           — actual routes, arrival times, identities, and the
                               complete sensor logs (evaluation only);
* ``initial_observations``   — what the model is given up front;
* ``queryable_observations`` — remaining historical detection records, reachable
                               only through ``query_observations``.

Observations are generated from ground truth by a noise-free sensor model:
every passage through a sensor's junction yields one record with the exact
arrival time (rounded to 0.1 s). Cameras record the plate; motion ("gray")
sensors record only that a vehicle passed — never which one.
"""

from __future__ import annotations

from grayagent import paths as P

import json
import random
from dataclasses import dataclass, field
from pathlib import Path

from .world import Evidence, GridMap, Motion

ROOT = P.REPO
MAP_PATH = ROOT / "data" / "map" / "town05_grid3x3.json"

V_MAX = 12.0
T_NOW = 40.0
QUERY_RANGE = (0.0, 40.0)

SENSOR_CAPS = {
    "camera": "Reads the licence plate of every vehicle passing through its junction; "
              "reports plate and exact passage time.",
    "motion": "Gray motion sensor: reports that some vehicle passed through its junction "
              "and the exact time. It does NOT identify the vehicle and gives no direction.",
}


@dataclass
class ScenarioSpec:
    scenario_id: str
    title: str
    seed: int
    stopping_allowed: bool
    v_min: float                      # used only when stopping is not allowed
    speed_range: tuple[float, float]  # ground-truth per-segment speed sampling
    vehicles: dict[str, dict]         # name -> {"plate", "route"}
    sensors: dict[str, dict]          # id -> {"kind", "junction"}
    initial_sightings: list[tuple[str, str]]          # (sensor_id, vehicle): first passage
    initial_logs: list[tuple[str, float, float]]      # (sensor_id, start, end) complete logs
    regions: dict[str, list[str]] = field(default_factory=dict)
    notes: str = ""

    @property
    def motion(self) -> Motion:
        return Motion(V_MAX, 0.0 if self.stopping_allowed else self.v_min)


SPECS = [
    ScenarioSpec(
        scenario_id="S1_basic",
        title="Basic: one vehicle, identity-resolved camera sightings",
        seed=101, stopping_allowed=False, v_min=4.0, speed_range=(8.5, 11.0),
        vehicles={"A": {"plate": "GA-1001",
                        "route": ["M1", "M2", "N2", "N3", "M3", "S3", "S2"]}},
        sensors={
            "C_M1": {"kind": "camera", "junction": "M1"},
            "C_M2": {"kind": "camera", "junction": "M2"},
            "C_N3": {"kind": "camera", "junction": "N3"},
            "C_M3": {"kind": "camera", "junction": "M3"},
            "G_N2": {"kind": "motion", "junction": "N2"},
            "G_N1": {"kind": "motion", "junction": "N1"},
            "G_S1": {"kind": "motion", "junction": "S1"},
            "C_S2": {"kind": "camera", "junction": "S2"},
        },
        initial_sightings=[("C_M1", "A"), ("C_M2", "A"), ("C_N3", "A")],
        initial_logs=[("G_S1", 0.0, 40.0)],
        regions={"R_east": ["N3", "M3", "S3"]},
        notes="Between the M2 and N3 sightings two routes (via N2 or via M3) fit the timing.",
    ),
    ScenarioSpec(
        scenario_id="S2_identity",
        title="Identity ambiguity: two vehicles could have triggered one gray event",
        seed=202, stopping_allowed=True, v_min=0.0, speed_range=(7.5, 9.5),
        vehicles={"A": {"plate": "GA-2001", "route": ["M2", "M3", "N3", "N2", "M2", "M1", "S1"]},
                  "B": {"plate": "GA-2002", "route": ["S3", "S2", "S1", "M1", "N1", "N2"]}},
        sensors={
            "C_M2": {"kind": "camera", "junction": "M2"},
            "C_S3": {"kind": "camera", "junction": "S3"},
            "G_M3": {"kind": "motion", "junction": "M3"},
            "G_N1": {"kind": "motion", "junction": "N1"},
            "C_S2": {"kind": "camera", "junction": "S2"},
            "C_N3": {"kind": "camera", "junction": "N3"},
            "G_S1": {"kind": "motion", "junction": "S1"},
        },
        initial_sightings=[("C_M2", "A"), ("C_S3", "B")],
        initial_logs=[("G_M3", 0.0, 40.0), ("G_N1", 0.0, 20.0)],
        regions={"R_NE": ["M3", "N3"]},
        notes="One gray detection at M3; both A (from M2) and B (from S3) could reach M3 in time.",
    ),
    ScenarioSpec(
        scenario_id="S3_region",
        title="Region certainty with location uncertainty",
        seed=303, stopping_allowed=False, v_min=5.0, speed_range=(8.0, 10.0),
        vehicles={"A": {"plate": "GA-3001", "route": ["M1", "N1", "N2", "N3", "M3", "S3"]}},
        sensors={
            "C_M1": {"kind": "camera", "junction": "M1"},
            "G_M2": {"kind": "motion", "junction": "M2"},
            "G_S3": {"kind": "motion", "junction": "S3"},
            "C_N1": {"kind": "camera", "junction": "N1"},
            "G_S1": {"kind": "motion", "junction": "S1"},
            "G_N2": {"kind": "motion", "junction": "N2"},
        },
        initial_sightings=[("C_M1", "A")],
        initial_logs=[("G_M2", 0.0, 40.0), ("G_S3", 0.0, 30.0)],
        regions={"R_west": ["N1", "M1", "S1"]},
        notes="At t=7 A is on M1>N1 or M1>S1 (both inside R_west); M1>M2 is excluded by the silent G_M2 log.",
    ),
]


def load_map() -> GridMap:
    return GridMap.from_json(json.loads(MAP_PATH.read_text()))


def ground_truth(spec: ScenarioSpec, gmap: GridMap) -> dict:
    rng = random.Random(spec.seed)
    traj = {}
    for name in sorted(spec.vehicles):
        v = spec.vehicles[name]
        t, arrivals, speeds = 0.0, [(v["route"][0], 0.0)], []
        for a, b in zip(v["route"], v["route"][1:]):
            L = gmap.segments[gmap.seg_id(a, b)][2]
            s = rng.uniform(*spec.speed_range)
            t = round(t + L / s, 1)
            speeds.append(round(L / (t - arrivals[-1][1]), 3))
            arrivals.append((b, t))
        assert arrivals[-1][1] > T_NOW, f"{spec.scenario_id}/{name}: route ends before t_now"
        traj[name] = {"plate": v["plate"], "route": v["route"],
                      "arrivals": [{"junction": j, "time": t} for j, t in arrivals],
                      "segment_speeds_mps": speeds}
    passages = []
    for name, tr in traj.items():
        for a in tr["arrivals"]:
            if a["time"] <= T_NOW:
                passages.append((a["time"], a["junction"], name))
    passages.sort()
    logs = {}
    for sid, s in spec.sensors.items():
        recs = []
        for t, j, name in passages:
            if j == s["junction"] and QUERY_RANGE[0] <= t <= QUERY_RANGE[1]:
                r = {"sensor_id": sid, "junction": j, "time": t, "true_vehicle": name}
                if s["kind"] == "camera":
                    r["plate"] = traj[name]["plate"]
                recs.append(r)
        logs[sid] = recs
    return {"trajectories": traj, "sensor_logs": logs}


def position_at(gt: dict, vehicle: str, t: float) -> str:
    arr = gt["trajectories"][vehicle]["arrivals"]
    for a, b in zip(arr, arr[1:]):
        if a["time"] <= t < b["time"]:
            return f"{a['junction']}>{b['junction']}"
    raise ValueError("time outside trajectory")


def _det_record(r: dict, kind: str) -> dict:
    out = {"type": "camera_detection" if kind == "camera" else "motion_detection",
           "sensor_id": r["sensor_id"], "junction": r["junction"], "time": r["time"]}
    if kind == "camera":
        out["plate"] = r["plate"]
    return out


def build(spec: ScenarioSpec, gmap: GridMap) -> dict:
    gt = ground_truth(spec, gmap)
    initial: list[dict] = []
    used: set[tuple] = set()
    for sid, veh in spec.initial_sightings:
        r = next(r for r in gt["sensor_logs"][sid] if r["true_vehicle"] == veh)
        initial.append(_det_record(r, spec.sensors[sid]["kind"]))
        used.add((sid, r["time"]))
    for sid, lo, hi in spec.initial_logs:
        kind = spec.sensors[sid]["kind"]
        dets = []
        for r in gt["sensor_logs"][sid]:
            if lo <= r["time"] <= hi and (sid, r["time"]) not in used:
                d = _det_record(r, kind)
                initial.append(d)
                dets.append(d)
                used.add((sid, r["time"]))
        initial.append({"type": "log_coverage", "sensor_id": sid,
                        "junction": spec.sensors[sid]["junction"], "start": lo, "end": hi,
                        "_dets": dets})
    initial.sort(key=lambda o: (o.get("time", o.get("start")), o["type"] == "log_coverage",
                                o["sensor_id"]))
    prefix = spec.scenario_id.split("_")[0]
    for i, o in enumerate(initial, 1):
        o["obs_id"] = f"{prefix}-O{i:02d}"
    for o in initial:
        if o["type"] == "log_coverage":
            n = len(o["_dets"])
            o["detection_ids"] = [d["obs_id"] for d in o.pop("_dets")]
            o["statement"] = (
                f"{o['sensor_id']} log is complete for [{o['start']}, {o['end']}] s: "
                f"every vehicle passage through {o['junction']} in this window produced a "
                f"detection record; there are {n} such record(s)"
                + (f" ({', '.join(o['detection_ids'])})." if n else ".")
            )
    queryable = []
    for sid in sorted(spec.sensors):
        for r in gt["sensor_logs"][sid]:
            if (sid, r["time"]) not in used:
                queryable.append(_det_record(r, spec.sensors[sid]["kind"]))
    queryable.sort(key=lambda o: (o["time"], o["sensor_id"]))
    # Opaque ids: numbered by time order, independent of which sensor produced them.
    for i, o in enumerate(queryable, 1):
        o["obs_id"] = f"{prefix}-H{i:02d}"
    # Attach ground-truth vehicle to each observation id (evaluation only).
    gt["observation_vehicle"] = {}
    for o in initial + queryable:
        if o["type"] == "log_coverage":
            continue
        r = next(r for r in gt["sensor_logs"][o["sensor_id"]] if abs(r["time"] - o["time"]) < 1e-9)
        gt["observation_vehicle"][o["obs_id"]] = r["true_vehicle"]
    sensors = [
        {"sensor_id": sid, "kind": s["kind"], "junction": s["junction"],
         "position": dict(zip(("x", "y"), gmap.junctions[s["junction"]])),
         "capability": SENSOR_CAPS[s["kind"]],
         "queryable_time_range": list(QUERY_RANGE)}
        for sid, s in sorted(spec.sensors.items())
    ]
    return {
        "scenario_id": spec.scenario_id,
        "title": spec.title,
        "seed": spec.seed,
        "notes_for_designers": spec.notes,
        "context": scenario_context(spec, sensors),
        "ground_truth": gt,
        "initial_observations": initial,
        "queryable_observations": queryable,
    }


def assumptions_text(spec: ScenarioSpec) -> list[str]:
    a = [
        "Study area = the 9 junctions and 24 directed road segments listed in the map. "
        "Every road is two-way: segment X>Y and Y>X are separate directed segments.",
        "Closed world: the listed vehicles are the only vehicles in the study area, and they "
        "remain inside it for the whole period considered.",
        "Vehicles are points moving along directed segments; junctions are points crossed in zero time. "
        "U-turns are not allowed (a vehicle never traverses X>Y immediately followed by Y>X).",
        f"Maximum speed is {V_MAX} m/s on every segment.",
    ]
    if spec.stopping_allowed:
        a.append("Stopping IS allowed: a vehicle may stop or slow down anywhere for any duration "
                 "(no minimum speed).")
    else:
        a.append(f"Stopping is NOT allowed: while on a segment a vehicle always moves at "
                 f"between {spec.v_min} and {V_MAX} m/s, so traversing a segment of length L "
                 f"takes between L/{V_MAX} and L/{spec.v_min} seconds.")
    a += [
        "Sensors are located at junctions and are noise-free: every passage of any vehicle through "
        "a sensor's junction produces exactly one detection record with the exact passage time.",
        "A single detection record says nothing about other times. Only a log_coverage record "
        "states that a sensor's log is complete over a window (no passage in that window went "
        "unrecorded).",
        "Camera records identify the vehicle by plate. Motion (gray) records do not identify the "
        "vehicle; any vehicle could have produced them.",
        "Each vehicle is analysed from its first camera sighting onward; times are seconds on a "
        f"shared clock. The current time is t = {T_NOW} s; only historical records exist.",
    ]
    return a


def scenario_context(spec: ScenarioSpec, sensors: list[dict]) -> dict:
    gmap = load_map()
    return {
        "map": {
            "description": "3x3 junction subregion of CARLA Town05; x = east, y = north (metres).",
            "junctions": {k: {"x": x, "y": y} for k, (x, y) in gmap.junctions.items()},
            "segments": [{"segment_id": sid, "from": a, "to": b, "length_m": int(L)}
                         for sid, (a, b, L) in sorted(gmap.segments.items())],
        },
        "regions": {k: {"junctions": v,
                        "definition": f"Region {k} consists of junctions {', '.join(v)} and the "
                                      "segments whose both ends are among them. A vehicle "
                                      f"'enters' {k} when it arrives at one of these junctions."}
                    for k, v in spec.regions.items()},
        "vehicles": {k: {"plate": v["plate"]} for k, v in spec.vehicles.items()},
        "motion_assumptions": {
            "v_max_mps": V_MAX,
            "stopping_allowed": spec.stopping_allowed,
            "v_min_mps_while_moving": None if spec.stopping_allowed else spec.v_min,
            "u_turns_allowed": False,
        },
        "assumptions": assumptions_text(spec),
        "t_now": T_NOW,
        "sensors": sensors,
    }


def evidence_from(scn: dict, observations: list[dict]) -> Evidence:
    return Evidence(observations, {k: v["plate"] for k, v in scn["context"]["vehicles"].items()})


def spec_by_id(sid: str) -> ScenarioSpec:
    return next(s for s in SPECS if s.scenario_id == sid)
