"""Heterogeneous observations from ground-truth trajectories.

Routes come from the unchanged Stage A generator (stqa.stage_a.random_route on the Town05 map): one constant speed
per segment, speed changes only at junctions. For every passage of every vehicle through a sensor's junction the
generator computes the full physical record (plate, colour, type, entry/exit direction, entry/exit speed = the
speeds of the incoming/outgoing segments, average speed over the field of view, field-of-view interval) and then
writes only the fields the sensor's profile exposes (profiles.json). Nothing is invented: entry and exit speeds
differ only because the two segments were driven at different speeds.

Field of view (FOV): approach_m on the incoming segment and departure_m on the outgoing one (at most half the
segment). A field is missing from a record (and named in `not_observed`) when that part of the passage was not
observed: no incoming segment (the vehicle's route starts at the junction) or the FOV exit lies after t_now.

Leakage rules (tests/test_obsgen.py): a public record holds only the base fields and the profile's exposed fields;
obs ids are assigned in time order (initial: O01.., queryable: H01.., as in Stage A); tracklet ids are opaque tokens
of (scenario, sensor, time) and carry neither vehicle identity nor the number of earlier passages.
"""
from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path
from types import SimpleNamespace

from grayagent.benchmark.stqa import stage_a as SA

HERE = Path(__file__).resolve().parent
PROFILES = json.loads((HERE / "profiles.json").read_text())["profiles"]
BASE_FIELDS = ("obs_id", "type", "sensor_id", "profile", "junction", "time", "zone", "not_observed")
ENTRY_FIELDS = ("entry_direction", "entry_speed")
EXIT_FIELDS = ("exit_direction", "exit_speed")
BOTH_FIELDS = ("avg_speed", "fov_interval")
PREFIX = {"lpr_rgb": "L", "appearance_rgb": "A", "presence": "P", "radar": "R", "acoustic": "M",
          "event_camera": "E", "lpr_rgb_restricted": "X"}
V_MAX = SA.V_MAX


def exposed(profile: str) -> list:
    return list(PROFILES[profile]["exposed_attributes"])


def fov(profile: str) -> dict:
    return PROFILES[profile]["fov"]


def capability_text(profile: str) -> str:
    p = PROFILES[profile]
    ex = exposed(profile)
    t = (f"{p['label']}. Each passage of any vehicle through the junction produces one record with the passage time"
         + (f" and these fields: {', '.join(ex)}." if ex else "; no other field is given (anonymous pass event)."))
    if "plate" in ex:
        t += " The plate identifies the vehicle."
    elif {"color", "vehicle_type"} & set(ex):
        t += " Colour and type are not unique: several vehicles may share them."
    if {"entry_direction", "exit_direction"} & set(ex):
        t += (" entry_direction / exit_direction name the neighbouring junction the vehicle came from / went to; a "
              "direction that was not observed is listed in not_observed.")
    if {"entry_speed", "exit_speed", "avg_speed"} & set(ex):
        t += (" Speeds are along-road speeds inside the field of view (m/s): entry_speed on the incoming segment, "
              "exit_speed on the outgoing segment, avg_speed = observed path length / observed duration; fov_interval "
              "is the observed time span [t_in, t_out].")
    if "tracklet_id" in ex:
        t += " tracklet_id is local to this sensor and does not link records across sensors."
    if profile == "lpr_rgb_restricted":
        t += " The device itself reads plates, but only anonymous pass events are available to you."
    return t + f" Assumed conditions: {p['assumed_conditions']}."


def draw_routes(scale: str, t_now: float, n: int, seed: int, speed_range=(7.0, 11.0)):
    rng = random.Random(seed)
    m = SA.submap(SA.load_full_map(), scale)
    gm = SA.gridmap(m)
    juncs = sorted(m["junctions"])
    starts = rng.sample(juncs, n)
    routes = {"ABC"[i]: SA.random_route(rng, gm, st, t_now, speed_range) for i, st in enumerate(starts)}
    return m, routes, SA.gaps_ok(routes, t_now), rng


def _token(scenario_id: str, sid: str, t: float) -> str:
    return "trk-" + hashlib.sha1(f"{scenario_id}|{sid}|{t:.3f}".encode()).hexdigest()[:6]


def physical(scenario_id: str, seg: dict, arr: list, k: int, sid: str, profile: str, t_now: float) -> dict:
    """Every field the passage arr[k] would give a perfect observer of this profile's FOV (ground truth)."""
    j, t = arr[k]
    f = fov(profile)
    out = {"time": t}
    t_in = t_out = r_in = r_out = None
    if k >= 1:
        prev, tp = arr[k - 1]
        L = seg[(prev, j)]
        v_in = L / (t - tp)
        r_in = min(f["approach_m"], L / 2)
        t_in = t - r_in / v_in
        out.update(entry_direction=prev, entry_speed=round(v_in, 1))
    nxt, tn = arr[k + 1]
    Lo = seg[(j, nxt)]
    v_out = Lo / (tn - t)
    r_out = min(f["departure_m"], Lo / 2)
    if t + r_out / v_out <= t_now:
        t_out = t + r_out / v_out
        out.update(exit_direction=nxt, exit_speed=round(v_out, 1))
    if t_in is not None and t_out is not None and t_out > t_in:
        out["avg_speed"] = round((r_in + r_out) / (t_out - t_in), 1)
        out["fov_interval"] = [round(t_in, 2), round(t_out, 2)]
    out["tracklet_id"] = _token(scenario_id, sid, t)
    out["zone"] = {"junction": j, "approach_m": round(r_in if r_in is not None else min(f["approach_m"], 0), 1),
                   "departure_m": round(r_out, 1)}
    return out


def public(rec: dict, sensor: dict, registry: dict) -> dict:
    """The record the agent may see: base fields plus the observed exposed fields."""
    prof = sensor["profile"]
    v = rec["true_vehicle"]
    full = dict(rec, plate=registry[v]["plate"], color=registry[v]["color"], vehicle_type=registry[v]["vehicle_type"])
    # the public zone is the sensor's nominal field of view: the per-passage lengths (capped at half the segment)
    # would reveal which segment the vehicle used, i.e. a direction the profile may not expose
    out = {"type": "detection", "sensor_id": rec["sensor_id"], "profile": prof, "junction": rec["junction"],
           "time": rec["time"], "zone": {"junction": rec["junction"], **fov(prof)}}
    missing = []
    for f in exposed(prof):
        if f in full:
            out[f] = full[f]
        else:
            missing.append(f)
    if missing:
        out["not_observed"] = missing
    return out


def assemble(scenario_id: str, m: dict, routes: dict, t_now: float, sensors: dict, registry: dict,
             choose_initial, stopping_allowed: bool = False, v_min: float = 5.0, notes: str = "") -> dict:
    """sensors: {sensor_id: {"profile", "junction", "range"}}; registry: {vehicle: {plate, color, vehicle_type}};
    choose_initial(logs) -> (sightings [(sensor_id, time)], complete logs [(sensor_id, lo, hi)])."""
    seg = {(s["from"], s["to"]): float(s["length_m"]) for s in m["segments"]}
    pas = SA.passages(routes, t_now)
    logs = {}
    for sid, s in sorted(sensors.items()):
        lo, hi = s["range"]
        recs = []
        for t, j, v in pas:
            if j == s["junction"] and lo <= t <= hi:
                k = next(i for i, (jj, tt) in enumerate(routes[v]) if jj == j and abs(tt - t) < 1e-9)
                r = {"sensor_id": sid, "junction": j, "true_vehicle": v,
                     **physical(scenario_id, seg, routes[v], k, sid, s["profile"], t_now)}
                recs.append(r)
        logs[sid] = recs
    sights, covs = choose_initial(logs)
    prefix = scenario_id.split("_")[0]
    init, used = [], set()
    for sid, t in sights:
        r = next(r for r in logs[sid] if abs(r["time"] - t) < 1e-9)
        init.append(public(r, sensors[sid], registry))
        used.add((sid, t))
    for sid, lo, hi in covs:
        dets = []
        for r in logs[sid]:
            if lo <= r["time"] <= hi and (sid, r["time"]) not in used:
                init.append(public(r, sensors[sid], registry))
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
            o["statement"] = coverage_statement(o["sensor_id"], o["junction"], o["start"], o["end"], ids)
    queryable = [public(r, sensors[sid], registry) for sid in sorted(sensors) for r in logs[sid]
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
    retention = any(s["range"][0] > 0 for s in sensors.values())
    ctx = {
        "map": {"description": (f"{len(m['junctions'])}-junction subregion of CARLA Town05; x = east, "
                                "y = north (metres)."),
                "junctions": m["junctions"], "segments": sorted(m["segments"], key=lambda s: s["segment_id"])},
        "regions": {},
        "vehicles": {v: dict(registry[v]) for v in sorted(routes)},
        "motion_assumptions": {"v_max_mps": V_MAX, "stopping_allowed": stopping_allowed,
                               "v_min_mps_while_moving": None if stopping_allowed else v_min,
                               "u_turns_allowed": False},
        "assumptions": assumptions(m, stopping_allowed, v_min, retention, t_now),
        "t_now": t_now,
        "sensors": [{"sensor_id": sid, "kind": s["profile"], "profile": s["profile"], "junction": s["junction"],
                     "position": m["junctions"][s["junction"]], "capability": capability_text(s["profile"]),
                     "exposed_attributes": exposed(s["profile"]), "queryable_time_range": s["range"]}
                    for sid, s in sorted(sensors.items())],
    }
    gt = {"trajectories": {v: {**registry[v], "route": [j for j, _ in arr],
                               "arrivals": [{"junction": j, "time": t} for j, t in arr],
                               "segment_speeds_mps": [{"segment": f"{a}>{b}", "speed": round(seg[(a, b)] / (tb - ta), 3)}
                                                      for (a, ta), (b, tb) in zip(arr, arr[1:])]}
                           for v, arr in sorted(routes.items())},
          "sensor_logs": logs, "observation_vehicle": obs_vehicle,
          "note": "sensor_logs hold every physical field (ground truth); public records hold only exposed fields"}
    return {"scenario_id": scenario_id, "t_now": t_now, "context": ctx, "ground_truth": gt,
            "initial_observations": init, "queryable_observations": queryable, "never_observable": never,
            "notes": notes}


def coverage_statement(sid: str, j: str, lo: float, hi: float, ids: list) -> str:
    return (f"{sid} log is complete for [{lo:g}, {hi:g}] s: every vehicle passage through {j} in this window produced "
            f"a detection record; there are {len(ids)} such record(s)" + (f" ({', '.join(ids)})." if ids else ".")
            + " A complete log does not identify the vehicles beyond the fields its records carry.")


def assumptions(m: dict, stopping_allowed: bool, v_min: float, retention: bool, t_now: float) -> list:
    base = SA.assumptions_text(SimpleNamespace(stopping_allowed=stopping_allowed, v_min=v_min, t_now=t_now), m, retention)
    old = ("Camera records identify the vehicle by plate. Motion (gray) records do not identify the "
           "vehicle; any vehicle could have produced them.")
    assert old in base
    new = ("Each sensor has a profile; its records carry only the fields that profile exposes (listed per sensor). "
           "A record identifies the vehicle only if it carries a plate. Colour and vehicle type of every vehicle are "
           "public (vehicles table) but not unique: a record showing a colour and type could come from any vehicle "
           "with that colour and type. entry_direction / exit_direction name the neighbouring junction the vehicle "
           "came from / went to. Speeds are local along-road speeds inside the sensor's field of view; under the "
           "motion assumptions they say nothing about the vehicle's speed elsewhere on the segment. A field listed in "
           "a record's not_observed was not observed for that passage; a field the profile does not expose is "
           "unknown, not absent. Tracklet ids are local to one sensor and never link records across sensors.")
    out = [new if a == old else a for a in base]
    out[-1] = out[-1].replace("Each vehicle is analysed from its first camera sighting onward",
                              "Each vehicle is analysed from its first plate-bearing record onward")
    return out
