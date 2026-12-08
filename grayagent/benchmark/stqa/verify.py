"""Solver-independent checks of concrete worlds.

Nothing here imports grayagent/benchmark/stqa/world.py. The rules are re-implemented directly
from the model-visible assumption list (context.json):

* ``check_world`` -- does a concrete joint world {vehicle: [(junction, time), ...]}
  satisfy a set of observation records under the scenario's motion model?
* ``answer_in_world`` -- the value a question takes in one concrete world.

Used by scripts/check_solver.py to confirm, without the solver, that every
answer value the solver reports as feasible has a witness world that really
satisfies the evidence and really yields that value, and that the
ground-truth world satisfies every evidence set a run saw. It does NOT check
the other direction (that values the solver excludes are infeasible).
"""

from __future__ import annotations

TOL = 2e-3  # witness times are rounded to 1 ms; coverage edges carry a 1 ms margin


def _segments(ctx: dict) -> dict[tuple[str, str], float]:
    return {tuple(s["segment_id"].split(">")): float(s["length_m"]) for s in ctx["map"]["segments"]}


def _plates(ctx: dict) -> dict[str, str]:
    return {v: d["plate"] for v, d in ctx["vehicles"].items()}


def check_world(ctx: dict, observations: list[dict], world: dict, t_now: float = 40.0) -> list[str]:
    """Violations (empty list = the world satisfies the records)."""
    seg = _segments(ctx)
    ma = ctx["motion_assumptions"]
    v_max = ma["v_max_mps"]
    v_min = 0.0 if ma["stopping_allowed"] else ma["v_min_mps_while_moving"]
    plates = _plates(ctx)
    by_plate = {p: v for v, p in plates.items()}
    sensor_kind = {s["sensor_id"]: s["kind"] for s in ctx["sensors"]}
    bad: list[str] = []

    # motion model, per vehicle
    for v, arr in world.items():
        for k in range(1, len(arr)):
            (a, ta), (b, tb) = arr[k - 1], arr[k]
            if (a, b) not in seg:
                bad.append(f"{v}: no segment {a}>{b}")
                continue
            if k >= 2 and not ma.get("u_turns_allowed", False) and arr[k - 2][0] == b:
                bad.append(f"{v}: U-turn at {a}")
            L = seg[(a, b)]
            dt = tb - ta
            if dt < L / v_max - TOL or (v_min > 0 and dt > L / v_min + TOL):
                bad.append(f"{v}: {a}>{b} in {dt:.3f}s outside motion bounds")
        if arr and arr[-1][1] < t_now - TOL:
            bad.append(f"{v}: trajectory ends before t_now")

    # every vehicle starts at its first camera record (the anchor)
    for v, arr in world.items():
        cams = [o for o in observations if o["type"] == "camera_detection" and o["plate"] == plates[v]]
        if cams and arr:
            a = min(cams, key=lambda o: o["time"])
            if arr[0][0] != a["junction"] or abs(arr[0][1] - a["time"]) > TOL:
                bad.append(f"{v}: does not start at its anchor {a['obs_id']}")

    passages = [(v, j, t) for v, arr in world.items() for j, t in arr if t <= t_now + TOL]

    def at(j, t):
        return [p for p in passages if p[1] == j and abs(p[2] - t) <= TOL]

    for o in observations:
        if o["type"] == "camera_detection":
            v = by_plate[o["plate"]]
            if v in world and not any(p[0] == v for p in at(o["junction"], o["time"])):
                bad.append(f"{o['obs_id']}: camera record not matched by {v}")
        elif o["type"] == "motion_detection":
            if len(at(o["junction"], o["time"])) != 1:
                bad.append(f"{o['obs_id']}: gray record explained by {len(at(o['junction'], o['time']))} passages")

    # complete logs: every passage inside a covered window has a record of that sensor
    for c in (o for o in observations if o["type"] == "log_coverage"):
        kind = sensor_kind[c["sensor_id"]]
        recs = [o for o in observations if o.get("sensor_id") == c["sensor_id"]
                and o["type"] in ("camera_detection", "motion_detection")]
        for v, j, t in passages:
            if j != c["junction"] or not (c["start"] - TOL <= t <= c["end"] + TOL):
                continue
            if not any(abs(r["time"] - t) <= TOL and (kind != "camera" or r["plate"] == plates[v])
                       for r in recs):
                bad.append(f"{c['obs_id']}: unrecorded passage of {v} at {j} t={t}")
    return bad


def answer_in_world(q: dict, ctx: dict, world: dict, t_now: float = 40.0):
    """Value of question `q` (a data/qa_all.json record plus its `params`) in
    one concrete world. Mirrors the question semantics in the prompt text."""
    p = q["params"]
    regions = {k: set(v["junctions"]) for k, v in ctx["regions"].items()}

    def seg_at(v, t):
        arr = world[v]
        for (a, ta), (b, tb) in zip(arr, arr[1:]):
            if ta <= t < tb:
                return f"{a}>{b}"
        return None

    def visits(v, juncs, t0, t1):
        return any(j in juncs and t0 - TOL <= t <= t1 + TOL for j, t in world[v])

    cat, typ = q["category"], q["answer_type"]
    if typ == "segment_set":
        return seg_at(p["vehicle"], p["t"])
    if cat == "event_attribution":
        o = p["obs"]
        who = [v for v, arr in world.items()
               if any(j == o["junction"] and abs(t - o["time"]) <= TOL for j, t in arr)]
        return "yes" if who == [p["vehicle"]] else "no"
    if cat == "region_membership":
        s = seg_at(p["vehicle"], p["t"])
        a, b = s.split(">")
        R = regions[p["region"]]
        return "yes" if a in R and b in R else "no"
    if cat == "location_at_time":
        return "yes" if seg_at(p["vehicle"], p["t"]) == p["segment"] else "no"
    if typ == "vehicle_first":
        R = regions[p["region"]]
        first = {v: min((t for j, t in world[v] if j in R and t <= t_now), default=None)
                 for v in (p["a"], p["b"])}
        live = {v: t for v, t in first.items() if t is not None}
        return min(live, key=live.get) if live else "neither"
    if typ == "yes_no":
        juncs = set(p["junctions"]) if "junctions" in p else regions[p["region"]]
        vs = p.get("vehicles", [p.get("vehicle")])
        return "yes" if any(visits(v, juncs, p["t0"], p["t1"]) for v in vs) else "no"
    raise ValueError(q["qid"])
