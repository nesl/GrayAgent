"""Solver-independent checks of concrete worlds for heterogeneous records (nothing here imports grayagent/benchmark/stqa/world.py or
solver_ext.py; the rules are re-implemented from the public assumption list).

check_world_ext(ctx, observations, world, t_now) -> violations ([] = the world satisfies the records):
* motion model per vehicle (segments exist, no U-turn, traversal time within the speed bounds, reaches t_now);
* every vehicle starts at its earliest plate-bearing record (its anchor);
* a plate-bearing record is matched by that vehicle's passage; an anonymous record by exactly one passage, of a vehicle
  whose public colour / type fit the record's fields;
* direction fields fit the matched passage: entry_direction = previous junction (unverifiable on the first element of
  the vehicle's world -> reported in `notes`, not a violation), exit_direction = next junction;
* speed fields lie inside the motion assumptions' speed range;
* complete logs: every passage inside a covered window has a record of that sensor at that time that fits the vehicle
  (plate / colour / type / directions).
value_in_world(q, ctx, world, observations, t_now): the question value in one world (route_passage and
event_attribution through stqa.verify.answer_in_world; fov_speed_compare from the held records, 'unknown' speeds
allowing either order).
"""
from __future__ import annotations

from grayagent.benchmark.stqa.verify import answer_in_world

TOL = 2e-3


def _seg(ctx):
    return {tuple(s["segment_id"].split(">")): float(s["length_m"]) for s in ctx["map"]["segments"]}


def _fits(o, v, reg, arr, i):
    r = reg[v]
    if "plate" in o and o["plate"] != r["plate"]:
        return False, None
    if any(o[k] != r[k] for k in ("color", "vehicle_type") if k in o):
        return False, None
    note = None
    if "entry_direction" in o:
        if i == 0:
            note = f"{o.get('obs_id')}: entry_direction on the first element of {v}'s world is not verifiable"
        elif arr[i - 1][0] != o["entry_direction"]:
            return False, None
    if "exit_direction" in o and (i + 1 >= len(arr) or arr[i + 1][0] != o["exit_direction"]):
        return False, None
    return True, note


def check_world_ext(ctx: dict, observations: list, world: dict, t_now: float, notes: list | None = None) -> list:
    seg = _seg(ctx)
    ma = ctx["motion_assumptions"]
    v_max = ma["v_max_mps"]
    v_min = 0.0 if ma["stopping_allowed"] else ma["v_min_mps_while_moving"]
    reg = ctx["vehicles"]
    by_plate = {d["plate"]: v for v, d in reg.items()}
    bad = []
    for v, arr in world.items():
        if isinstance(arr, str):
            bad.append(f"{v}: not a concrete trajectory ({arr})")
            continue
        for k in range(1, len(arr)):
            (a, ta), (b, tb) = arr[k - 1], arr[k]
            if (a, b) not in seg:
                bad.append(f"{v}: no segment {a}>{b}")
                continue
            if k >= 2 and arr[k - 2][0] == b and not ma.get("u_turns_allowed", False):
                bad.append(f"{v}: U-turn at {a}")
            mov = ctx["map"].get("movements")           # full-map support (2026-11-19); absent on earlier maps
            if k >= 2 and mov and [arr[k - 2][0], b] not in [list(x) for x in mov.get(a, [])]:
                bad.append(f"{v}: movement {arr[k - 2][0]}>{a}>{b} not allowed")
            L, dt = seg[(a, b)], tb - ta
            if dt < L / v_max - TOL or (v_min > 0 and dt > L / v_min + TOL):
                bad.append(f"{v}: {a}>{b} in {dt:.3f}s outside motion bounds")
        if arr and arr[-1][1] < t_now - TOL:
            bad.append(f"{v}: trajectory ends before t_now")
    if bad:
        return bad
    dets = [o for o in observations if o["type"] != "log_coverage"]
    for v, arr in world.items():
        mine = [o for o in dets if o.get("plate") == reg[v]["plate"]]
        if mine:
            a = min(mine, key=lambda o: o["time"])
            if arr[0][0] != a["junction"] or abs(arr[0][1] - a["time"]) > TOL:
                bad.append(f"{v}: does not start at its anchor {a['obs_id']}")
    passages = [(v, i, j, t) for v, arr in world.items() for i, (j, t) in enumerate(arr) if t <= t_now + TOL]

    def at(j, t):
        return [p for p in passages if p[2] == j and abs(p[3] - t) <= TOL]

    for o in dets:
        hits = at(o["junction"], o["time"])
        if "plate" in o:
            v = by_plate[o["plate"]]
            hits = [p for p in hits if p[0] == v]
            if not hits:
                bad.append(f"{o['obs_id']}: plate record not matched by {v}")
                continue
        elif len(hits) != 1:
            bad.append(f"{o['obs_id']}: anonymous record explained by {len(hits)} passages")
            continue
        v, i = hits[0][0], hits[0][1]
        ok, note = _fits(o, v, reg, world[v], i)
        if not ok:
            bad.append(f"{o['obs_id']}: fields do not fit {v}'s passage")
        if note and notes is not None:
            notes.append(note)
        for k in ("entry_speed", "exit_speed", "avg_speed"):
            if k in o and not (v_min - 1e-6 <= o[k] <= v_max + 1e-6):
                bad.append(f"{o['obs_id']}: {k} {o[k]} outside the speed range")
    for c in (o for o in observations if o["type"] == "log_coverage"):
        recs = [o for o in dets if o["sensor_id"] == c["sensor_id"]]
        for v, i, j, t in passages:
            if j != c["junction"] or not (c["start"] - TOL <= t <= c["end"] + TOL):
                continue
            if not any(abs(r["time"] - t) <= TOL and _fits(r, v, reg, world[v], i)[0] for r in recs):
                bad.append(f"{c['obs_id']}: unrecorded or unfitting passage of {v} at {j} t={t}")
    return bad


def first_passage(world: dict, v: str, j: str, t0: float, t1: float):
    for jj, t in world[v]:
        if jj == j and t0 - TOL <= t <= t1 + TOL:
            return t
    return None


def value_in_world(q: dict, ctx: dict, world: dict, observations: list, t_now: float):
    """Value of q in one world. For fov_speed_compare returns the SET of values the world allows (an unrecorded
    passage's speed is unknown, so it allows both orders)."""
    if q["category"] != "fov_speed_compare":
        return answer_in_world(q, ctx, world, t_now)
    p = q["params"]
    ta, tb = (first_passage(world, x, p["junction"], p["t0"], p["t1"]) for x in (p["a"], p["b"]))
    if ta is None or tb is None:
        return {"not_both"}
    field = p.get("field", "entry_speed")

    def spd(t):
        rs = [o for o in observations if o["type"] != "log_coverage" and o["junction"] == p["junction"]
              and abs(o["time"] - t) <= TOL and field in o]
        return rs[0][field] if rs else None
    sa, sb = spd(ta), spd(tb)
    if sa is None or sb is None:
        return {p["a"], p["b"]}
    return {p["a"]} if sa > sb else {p["b"]} if sb > sa else {"equal"}


def gt_speed_value(q: dict, gt: dict, t_now: float):
    """Ground-truth value of a fov_speed_compare question (segment speeds of the ground truth)."""
    p = q["params"]
    field = p.get("field", "entry_speed")
    sp = {}
    for x in (p["a"], p["b"]):
        arr = [(a["junction"], a["time"]) for a in gt["trajectories"][x]["arrivals"]]
        k = next((i for i, (j, t) in enumerate(arr) if j == p["junction"] and p["t0"] <= t <= p["t1"]), None)
        if k is None or (field == "entry_speed" and k == 0):
            return "not_both"
        speeds = gt["trajectories"][x]["segment_speeds_mps"]
        sp[x] = round(speeds[k - 1]["speed"] if field == "entry_speed" else speeds[k]["speed"], 1)
    a, b = p["a"], p["b"]
    return a if sp[a] > sp[b] else b if sp[b] > sp[a] else "equal"
