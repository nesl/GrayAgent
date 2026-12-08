"""Annotation of heterogeneous-observation questions: evidence-supported answers with verified witnesses.

For an evidence set, solve() builds the extended solver (solver_ext, Stage A search limits) and lists every attainable
answer value with one witness world; each witness is re-checked by verify_ext (independent of the solver). Status:
exact (search complete, every witness verified), unassessed (search truncated or a witness failed), inconsistent.
Question categories: route_passage, event_attribution (unchanged Stage A semantics) and fov_speed_compare (new,
record level: which of two vehicles had the higher entry speed at its first passage through a junction in a window).
"""
from __future__ import annotations

import itertools

from grayagent.benchmark.stqa import stage_a_annot as AN
from grayagent.agent.query_tool import evidence_after
from grayagent.benchmark.stqa.world import FreeVehicle; from grayagent.benchmark.stqa.world import SearchTruncated

from . import solver_ext as SX
from . import verify_ext as VX
from .tools_ext import QueryToolExt

LIMITS = AN.LIMITS


class Ctx:
    def __init__(self, scn: dict):
        self.scn, self.cache = scn, {}
        self.tool = QueryToolExt(scn)
        self.sensors = [s["sensor_id"] for s in scn["context"]["sensors"]]

    def log(self, sid: str) -> dict:
        s = next(x for x in self.scn["context"]["sensors"] if x["sensor_id"] == sid)
        return self.tool(sid, *s["queryable_time_range"])

    def evidence(self, sensors=(), base=None, transform=None) -> list:
        obs = evidence_after(self.scn["initial_observations"] if base is None else base,
                             [self.log(s) for s in sorted(sensors)])
        return [transform(o) for o in obs] if transform else obs

    def solver(self, obs: list):
        key = tuple(sorted((o["obs_id"], tuple(sorted(k for k in o))) for o in obs))
        if key not in self.cache:
            try:
                self.cache[key] = (SX.make_solver(self.scn, obs, LIMITS), None)
            except SearchTruncated as e:
                self.cache[key] = (None, "truncated: " + str(e))
            except ValueError as e:
                self.cache[key] = (None, "inconsistent: " + str(e))
        return self.cache[key]


def values(q: dict, sv) -> dict:
    p = q["params"]
    if q["category"] == "route_passage":
        return {("yes" if k else "no"): w for k, w in sv.visits(p["vehicle"], set(p["junctions"]), p["t0"], p["t1"]).items()}
    if q["category"] == "event_attribution":
        if p["obs_id"] not in sv.motion_ids:
            raise ValueError("event_attribution needs an anonymous record")
        return {("yes" if k else "no"): w for k, w in sv.attribution(p["obs_id"], p["vehicle"]).items()}
    if q["category"] == "fov_speed_compare":
        return sv.speed_compare(p["a"], p["b"], p["junction"], p["t0"], p["t1"], p.get("field", "entry_speed"))
    raise ValueError(q["category"])


def solve(q: dict, c: Ctx, obs: list) -> dict:
    sv, err = c.solver(obs)
    if err:
        return {"answer": None, "values": [], "status": "unassessed" if err.startswith("truncated") else "inconsistent",
                "error": err}
    try:
        vals = values(q, sv)
    except FreeVehicle as e:
        return {"answer": None, "values": [], "status": "unassessed", "error": f"free vehicle {e}"}
    ctx, t_now = c.scn["context"], c.scn["context"]["t_now"]
    checks, ok = {}, True
    for val, world in vals.items():
        notes: list = []
        bad = VX.check_world_ext(ctx, obs, world, t_now, notes)
        got = VX.value_in_world(q, ctx, world, obs, t_now)
        good = not bad and (val in got if isinstance(got, set) else got == val)
        checks[val] = "verified" + (f" (notes: {notes})" if notes else "") if good else f"FAILED: {bad[:3]} value={got}"
        ok = ok and good
    vs = sorted(vals)
    status = "exact" if ok and not sv.truncated else "unassessed"
    return {"answer": (vs[0] if len(vs) == 1 else "cannot_determine") if vs else None,
            "answerability": "determinate" if len(vs) == 1 else "indeterminate", "values": vs, "status": status,
            "truncated": sv.truncated, "witness_checks": checks, "witnesses": vals,
            "solver_unsupported": list(sv.unsupported)}


def determinate(q, c, obs) -> bool | None:
    r = solve(q, c, obs)
    return None if r["status"] != "exact" else r["answerability"] == "determinate"


def annotate(q: dict, c: Ctx) -> dict:
    init = solve(q, c, c.evidence())
    full = solve(q, c, c.evidence(c.sensors))
    out = {"init": init, "all": full}
    if init["status"] == "exact" and init["answerability"] == "indeterminate":
        res = {s: determinate(q, c, c.evidence([s])) for s in c.sensors}
        out["resolving"] = sorted(s for s, d in res.items() if d is True)
        out["non_resolving"] = sorted(s for s, d in res.items() if d is False)
        out["single_unassessed"] = sorted(s for s, d in res.items() if d is None)
    out["min_queries"] = min_queries(q, c, out)
    return out


def min_queries(q, c, r) -> dict:
    if r["init"].get("answerability") == "determinate":
        return {"value": 0, "sets": [[]], "method": "exact"}
    if r["all"].get("answerability") != "determinate":
        return {"value": None, "sets": None, "method": "exact", "note": "not determinable from all accessible logs"}
    for k in (1, 2, 3):
        sets = [list(s) for s in itertools.combinations(c.sensors, k) if determinate(q, c, c.evidence(s)) is True]
        if sets:
            return {"value": k, "sets": sets, "method": "exact (all sets of this size listed)"}
    return {"value": ">3", "sets": None, "method": "exact"}


def strip_fields(sensor_id: str, fields) -> callable:
    """Counterfactual exposure: the records of one sensor without some fields."""
    def f(o):
        if o.get("sensor_id") != sensor_id or o["type"] == "log_coverage":
            return o
        return {k: v for k, v in o.items() if k not in fields}
    return f
