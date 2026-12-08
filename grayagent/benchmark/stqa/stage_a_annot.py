"""Stage A annotation: candidate questions, evidence-supported answers, checks, selection.

For every candidate question and evidence set the solver (with explicit
limits) returns the attainable answer values, each with one witness world.
Every witness is re-checked by grayagent/benchmark/stqa/verify.py (no solver code). Status of one
evidence set:

* exact             search completed within limits; or, for a single-valued
                    question, two or more values were witnessed (ambiguity
                    is then certain even if the search was cut short);
* certified_partial search truncated; the values found are certified by
                    verified witnesses but the set may be incomplete (set
                    answers only);
* approximate       not produced here (no sampling is used for these questions);
* unassessed        search truncated with at most one value witnessed, or a
                    witness failed independent verification.

A truncated search is never reported as an exact feasible set or as a proof
that a value is impossible.

Questions are selected per family from annotation properties only (never
from model outputs), in a deterministic order derived from the seed.
"""

from __future__ import annotations

import itertools
import random
import time
from typing import Optional

from .questions import ANSWER_FORMATS, Question
from .questions_v2 import V2_FORMATS
from .stage_a import gt_world, make_solver, with_logs
from .verify import answer_in_world, check_world
from .world import EPS, FreeVehicle, SearchTruncated

LIMITS = {"max_walks": 300000, "max_hyps": 300000, "max_seconds": 60.0}
HORIZON_DELTA = 5.0             # primary boundary check (cf. S3-Q3: arrival 1.5 s after the window)
HORIZON_DELTA_LONG = 15.0       # secondary diagnostic; often makes the extended silence impossible
SINGLE_VALUED = ("yes_no", "vehicle_first")
FORMATS = dict(ANSWER_FORMATS, segment_set=('["<segment_id>", ...]  (list EVERY directed segment the vehicle '
                                            'could be on at that time given the evidence)'), **V2_FORMATS)
REVIEW_DEPENDENCIES = {
    "R1_time_horizon": "answer changes when logs that end at t_now are extended past it "
                       "(depends on the time-horizon boundary semantics under review, cf. S3-Q3)",
    "R1_time_horizon_unverified": "horizon sensitivity could not be tested (which-first questions refer to "
                                  "t_now itself) or the counterfactual was not assessable; dependency not ruled out",
    "R2_last_observed_scope": "last-observed question (scope of 'observed' under review)",
    "R3_search_completeness": "scoring of search_complete under review (cf. S2-Q2-hist)",
}


# ----------------------------------------------------------- candidates --
def _plate(ctx, v):
    return ctx["vehicles"][v]["plate"]


def seg_at(world: dict, v: str, t: float) -> Optional[str]:
    arr = world[v]
    for (a, ta), (b, tb) in zip(arr, arr[1:]):
        if ta <= t < tb:
            return f"{a}>{b}"
    return None


def near_arrival(world: dict, v: str, t: float, gap: float = 0.6) -> bool:
    return any(abs(tt - t) < gap for _, tt in world[v])


def candidates(scn: dict, seed: int) -> list:
    rng = random.Random(seed * 7 + 1)
    ctx = scn["context"]
    t_now = ctx["t_now"]
    w = gt_world(scn)
    sid = scn["scenario_id"]
    pre = sid.split("_")[0]
    regs = ctx["regions"]
    starts = {arr[0][0] for arr in w.values()}
    segs = {(s["from"], s["to"]) for s in ctx["map"]["segments"]}
    out = []

    def add(cat, typ, text, params, focus):
        out.append(Question(f"{pre}-c{len(out) + 1:03d}", sid, cat, text, typ, [], [], focus, params=params))

    for v in sorted(ctx["vehicles"]):
        P = _plate(ctx, v)
        ts = [t for t in [round(x * 2.5, 1) for x in range(2, int(t_now / 2.5))] if not near_arrival(w, v, t)]
        for t in sorted(rng.sample(ts, min(4, len(ts)))):
            seg = seg_at(w, v, t)
            a, b = seg.split(">")
            add("location_at_time", "yes_no",
                f"At t = {t:g} s, was vehicle {v} (plate {P}) on segment {seg} (travelling from {a} to {b})?",
                {"vehicle": v, "segment": seg, "t": t}, a)
            alts = sorted(f"{a}>{x}" for (y, x) in segs if y == a and x != b)
            if alts:
                alt = rng.choice(alts)
                add("location_at_time", "yes_no",
                    f"At t = {t:g} s, was vehicle {v} (plate {P}) on segment {alt} (travelling from {a} "
                    f"to {alt.split('>')[1]})?", {"vehicle": v, "segment": alt, "t": t}, a)
        sights = sorted(o["time"] for o in scn["initial_observations"]
                        if o["type"] == "camera_detection" and o["plate"] == P)
        wins = [(0.0, t_now)] + [(x, y) for x, y in zip(sights, sights[1:]) if y - x > 5]
        others = sorted(j for j in ctx["map"]["junctions"] if j not in starts)
        for J in rng.sample(others, min(5, len(others))):
            t0, t1 = rng.choice(wins)
            add("route_passage", "yes_no",
                f"Did vehicle {v} (plate {P}) pass through junction {J} at any time between t = {t0:g} s "
                f"and t = {t1:g} s?", {"vehicle": v, "junctions": [J], "t0": t0, "t1": t1}, J)
        for R, d in sorted(regs.items()):
            for t1 in sorted({round(t_now / 2), t_now}):
                add("region_entry_before", "yes_no",
                    f"Did vehicle {v} (plate {P}) enter region {R} before t = {t1:g} s?",
                    {"vehicle": v, "region": R, "t0": 0.0, "t1": float(t1)}, d["junctions"][0])
        t = round(t_now / 2 + 0.5, 1)
        if not near_arrival(w, v, t):
            add("feasible_segments", "segment_set",
                f"At t = {t:g} s, on which directed road segment(s) could vehicle {v} (plate {P}) be?",
                {"vehicle": v, "t": t}, seg_at(w, v, t).split(">")[0])
        add("last_observed_history", "latest_history",
            f"As of t = {t_now:g} s, what is the latest camera sighting of vehicle {v} (plate {P}) anywhere "
            "in the sensor history that is accessible to you (all sensors, over their queryable time "
            "ranges)? If the evidence does not establish that no later sighting exists, answer with the "
            "latest sighting you have and set search_complete to false.", {"vehicle": v}, None)
    vs = sorted(ctx["vehicles"])
    for o in scn["initial_observations"]:
        if o["type"] != "motion_detection":
            continue
        for v in vs:
            add("event_attribution", "yes_no",
                f"Was the motion detection {o['obs_id']} (sensor {o['sensor_id']} at junction {o['junction']}, "
                f"t = {o['time']:g} s) produced by vehicle {v} (plate {_plate(ctx, v)})?",
                {"obs_id": o["obs_id"], "vehicle": v, "obs": o}, o["junction"])
    for a, b in itertools.combinations(vs, 2):
        for R, d in sorted(regs.items()):
            add("which_first", "vehicle_first",
                f"Which vehicle, {a} or {b}, entered region {R} first (before t = {t_now:g} s)?",
                {"a": a, "b": b, "region": R}, d["junctions"][0])
    return out


def qdict(q: Question, scn: dict) -> dict:
    return {"qid": q.qid, "scenario_id": scn["scenario_id"], "category": q.category,
            "answer_type": q.answer_type, "question": q.text, "params": q.params,
            "answer_format": FORMATS[q.answer_type], "task_version": 2, "focus_junction": q.focus_junction}


# -------------------------------------------------------------- solving --
class Solvers:
    """Solvers per evidence set, built once per scenario, with runtime log."""

    def __init__(self, scn: dict, limits: dict = LIMITS) -> None:
        self.scn, self.limits = scn, limits
        self.cache: dict = {}
        self.runtime: list = []

    def evidence(self, sensors=(), base: Optional[list] = None, horizon: float = 0.0) -> tuple:
        obs = with_logs(self.scn, sorted(sensors), base)
        t_now = self.scn["context"]["t_now"]
        if horizon:  # logs reaching the horizon are taken to continue `horizon` seconds past it
            obs = [dict(o, end=t_now + horizon) if o["type"] == "log_coverage" and o["end"] >= t_now - EPS
                   else o for o in obs]
            t_now += horizon
        return obs, t_now

    def get(self, sensors=(), base: Optional[list] = None, horizon: float = 0.0, label: str = ""):
        key = (tuple(sorted(sensors)), None if base is None else tuple(o["obs_id"] for o in base), horizon)
        if key in self.cache:
            return self.cache[key]
        obs, t_now = self.evidence(sensors, base, horizon)
        t = time.monotonic()
        err, sv = None, None
        try:
            sv = make_solver(self.scn, obs, self.limits, t_now)
        except SearchTruncated as e:
            err = "truncated: " + str(e)
        except FreeVehicle as e:
            err = "free vehicle: " + str(e)
        except ValueError as e:
            err = "inconsistent: " + str(e)
        dt = time.monotonic() - t
        self.runtime.append({"scenario_id": self.scn["scenario_id"], "evidence": label or repr(key[0]),
                             "n_records": len(obs), "t_now": t_now, "seconds": round(dt, 3),
                             "walks": getattr(sv, "n_walks", None),
                             "hyps": sum(len(h) for h in sv.hyps.values()) if sv else None,
                             "truncated": bool(sv and sv.truncated) or (err or "").startswith("truncated"),
                             "error": err})
        self.cache[key] = (sv, obs, t_now, err)
        return self.cache[key]


def value_witnesses(q: Question, scn: dict, sv) -> dict:
    p = q.params
    R = scn["context"]["regions"]
    if q.answer_type == "segment_set":
        return dict(sv.segments_at(p["vehicle"], p["t"]))
    if q.answer_type == "vehicle_first":
        return dict(sv.who_first(p["a"], p["b"], set(R[p["region"]]["junctions"])))
    if q.category == "event_attribution":
        vals = sv.attribution(p["obs_id"], p["vehicle"])
    elif q.category == "location_at_time":
        vals = {}
        for s, wv in sv.segments_at(p["vehicle"], p["t"]).items():
            vals.setdefault(s == p["segment"], wv)
    else:
        juncs = set(p["junctions"]) if "junctions" in p else set(R[p["region"]]["junctions"])
        vals = sv.visits(p["vehicle"], juncs, p["t0"], p["t1"])
    return {("yes" if k else "no"): wv for k, wv in vals.items()}


def answer_from(q: Question, values: list):
    if q.answer_type == "segment_set":
        return sorted(values)
    return values[0] if len(values) == 1 else "cannot_determine"


def solve(q: Question, scn: dict, entry) -> dict:
    """Evidence-supported answer, status and verified witnesses for one evidence set."""
    sv, obs, t_now, err = entry
    if err:
        st = "unassessed" if err.startswith(("truncated", "free")) else "inconsistent"
        return {"answer": None, "values": [], "status": st, "error": err, "truncated": err.startswith("truncated")}
    try:
        vals = value_witnesses(q, scn, sv)
    except FreeVehicle as e:
        return {"answer": None, "values": [], "status": "unassessed", "error": "free vehicle " + str(e),
                "truncated": False}
    ctx = scn["context"]
    qd = qdict(q, scn)
    checks, ok = {}, True
    for val, world in vals.items():
        if any(isinstance(a, str) for a in world.values()):
            checks[val] = "not checkable (unanchored vehicle)"
            ok = False
            continue
        bad = check_world(ctx, obs, world, t_now)
        got = answer_in_world(qd, ctx, world, t_now)
        good = not bad and got == val
        checks[val] = "verified" if good else f"FAILED: {bad} value_in_world={got}"
        ok = ok and good
    values = sorted(vals)
    if not ok:
        status = "unassessed"
    elif not sv.truncated:
        status = "exact"
    elif q.answer_type in SINGLE_VALUED and len(values) >= 2:
        status = "exact"          # ambiguity witnessed; completeness not needed
    elif q.answer_type == "segment_set" and values:
        status = "certified_partial"
    else:
        status = "unassessed"
    ans = answer_from(q, values) if values else None
    det = (len(values) == 1)
    return {"answer": ans, "answerability": "determinate" if det else "indeterminate",
            "values": values, "status": status, "truncated": sv.truncated,
            "witness_checks": checks, "witnesses": {k: vals[k] for k in values}}


def latest_history(q: Question, scn: dict, entry) -> dict:
    """Held pending review (R2, R3): latest seen camera sighting + whether a later
    retrievable sighting is still possible (camera junction reachable inside its range)."""
    sv, obs, t_now, err = entry
    if err:
        return {"answer": None, "values": [], "status": "unassessed", "error": err}
    P = _plate(scn["context"], q.params["vehicle"])
    cams = [o for o in obs if o["type"] == "camera_detection" and o["plate"] == P]
    o = max(cams, key=lambda o: o["time"])
    later = []
    for s in scn["context"]["sensors"]:
        if s["kind"] != "camera":
            continue
        lo, hi = s["queryable_time_range"]
        a, b = max(o["time"] + 0.05, lo), min(t_now, hi)
        if a <= b and True in sv.visits(q.params["vehicle"], {s["junction"]}, a, b):
            later.append(s["sensor_id"])
    status = "exact" if not sv.truncated or later else "unassessed"
    ans = {"junction": o["junction"], "time": o["time"], "search_complete": not later}
    return {"answer": ans, "values": [ans], "status": status, "possible_later_cameras": later,
            "answerability": "determinate"}


def gt_answer(q: Question, scn: dict):
    ctx = scn["context"]
    w = gt_world(scn)
    if q.answer_type == "latest_history":
        P = _plate(ctx, q.params["vehicle"])
        recs = [r for log in scn["ground_truth"]["sensor_logs"].values() for r in log if r.get("plate") == P]
        r = max(recs, key=lambda r: r["time"])
        return {"junction": r["junction"], "time": r["time"], "search_complete": True}
    v = answer_in_world(qdict(Question(q.qid, q.scenario_id, q.category, q.text, q.answer_type, [], [],
                                        q.focus_junction, params=q.params), scn), ctx, w, ctx["t_now"])
    return [v] if q.answer_type == "segment_set" else v


# ------------------------------------------------------------ annotation --
def annotate(scn: dict, seed: int, sol: Optional[Solvers] = None) -> tuple:
    sol = sol or Solvers(scn)
    sensors = [s["sensor_id"] for s in scn["context"]["sensors"]]
    init = sol.get((), label="initial")
    full = sol.get(sensors, label="all accessible logs")
    single = {s: sol.get((s,), label=f"initial + {s}") for s in sensors}
    rows = []
    for q in candidates(scn, seed):
        if q.answer_type == "latest_history":
            rows.append({"q": q, "init": latest_history(q, scn, init), "all": latest_history(q, scn, full),
                         "gt": gt_answer(q, scn), "held": True})
            continue
        a0, a1 = solve(q, scn, init), solve(q, scn, full)
        r = {"q": q, "init": a0, "all": a1, "gt": gt_answer(q, scn), "held": False}
        if a0["status"] == "exact" and a0["answerability"] == "indeterminate":
            res = {s: solve(q, scn, single[s]) for s in sensors}
            r["resolving"] = sorted(s for s, x in res.items() if x["status"] == "exact"
                                    and x["answerability"] == "determinate")
            r["non_resolving"] = sorted(s for s, x in res.items() if x["status"] == "exact"
                                        and x["answerability"] != "determinate")
            r["single_unassessed"] = sorted(s for s, x in res.items() if x["status"] != "exact")
        rows.append(r)
    return rows, sol


def exact(r) -> bool:
    return r["init"]["status"] == "exact" and r["all"]["status"] == "exact"


def gt_consistent(r) -> bool:
    """With exact (complete) annotation the ground-truth value must be among the feasible values."""
    q, gt = r["q"], r["gt"]
    if q.answer_type == "latest_history":   # the initial answer is a seen sighting, not the history's latest
        return r["all"]["status"] != "exact" or r["all"]["answer"] == gt
    for k in ("init", "all"):
        a = r[k]
        if a["status"] != "exact" or a.get("truncated"):
            continue
        if q.answer_type == "segment_set":
            if gt[0] not in a["values"]:
                return False
        elif gt not in a["values"]:
            return False
    return True


def min_queries(r, scn: dict, sol: Solvers, max_exhaustive: int = 12) -> dict:
    """Fewest full-range single-sensor queries that make the answer determinate
    under the actual logs; exhaustive up to 3 sensors when feasible."""
    if r["init"]["answerability"] == "determinate":
        return {"value": 0, "method": "exact", "set": []}
    if r["all"]["answerability"] != "determinate":
        return {"value": None, "method": "exact", "set": None, "note": "not determinable from all accessible logs"}
    if r.get("resolving"):
        return {"value": 1, "method": "exact", "set": [r["resolving"][0]]}
    q = r["q"]
    sensors = [s["sensor_id"] for s in scn["context"]["sensors"]]
    if len(sensors) <= max_exhaustive:
        for k in (2, 3):
            for combo in itertools.combinations(sensors, k):
                x = solve(q, scn, sol.get(combo, label="+".join(combo)))
                if x["status"] == "exact" and x["answerability"] == "determinate":
                    return {"value": k, "method": "exact", "set": list(combo)}
            if k == 3:
                return {"value": ">3", "method": "exact", "set": None}
    keep = list(sensors)
    for s in sensors:  # greedy deletion: an upper bound
        trial = [x for x in keep if x != s]
        x = solve(q, scn, sol.get(trial, label="greedy"))
        if x["status"] == "exact" and x["answerability"] == "determinate":
            keep = trial
    return {"value": len(keep), "method": "upper_bound (greedy)", "set": keep}


def support_initial(r, scn: dict, sol: Solvers) -> list:
    """1-minimal subset of the initial records that keeps the (determinate) answer."""
    q = r["q"]
    target = r["init"]["answer"]
    keep = list(scn["initial_observations"])
    fixed = {q.params.get("obs_id")}
    for o in list(keep):
        if o["obs_id"] in fixed:
            continue
        trial = [x for x in keep if x["obs_id"] != o["obs_id"]]
        cov = {d for x in trial if x["type"] == "log_coverage" for d in x["detection_ids"]}
        trial = [x for x in scn["initial_observations"] if x in trial or x["obs_id"] in cov]
        x = solve(q, scn, sol.get((), base=trial, label="support"))
        if x["status"] == "exact" and x["answer"] == target:
            keep = trial
    return [o["obs_id"] for o in keep]


def horizon_check(r, scn: dict, sol: Solvers) -> dict:
    """Primary check with HORIZON_DELTA; the HORIZON_DELTA_LONG result is attached as `long`."""
    q = r["q"]
    if q.answer_type == "vehicle_first":
        return {"tested": False, "sensitive": None, "note": "question refers to t_now itself"}
    out = _horizon(r, scn, sol, HORIZON_DELTA)
    out["long"] = _horizon(r, scn, sol, HORIZON_DELTA_LONG)
    if out["long"].get("sensitive") is True:
        out["sensitive"] = True
        out["note"] = f"answer changes only with the {HORIZON_DELTA_LONG:g} s extension"
    return out


def _horizon(r, scn: dict, sol: Solvers, delta: float) -> dict:
    q = r["q"]
    sensors = [s["sensor_id"] for s in scn["context"]["sensors"]]
    out = {"tested": True, "delta_s": delta}
    for k, sens in (("init", ()), ("all", sensors)):
        x = solve(q, scn, sol.get(sens, horizon=delta, label=f"{k} horizon+{delta:g}s"))
        out[k] = {"answer": x["answer"], "status": x["status"]}
    changed = [k for k in ("init", "all") if out[k]["status"] == "exact" and out[k]["answer"] != r[k]["answer"]]
    open_ = [k for k in ("init", "all") if out[k]["status"] != "exact"]
    if changed:
        out["sensitive"] = True
    elif open_:     # e.g. the extended silence is impossible (inconsistent) or the search was cut short
        out["sensitive"] = None
        out["note"] = "counterfactual not assessable for " + ", ".join(
            f"{k} ({out[k]['status']})" for k in open_)
    else:
        out["sensitive"] = False
    return out


def assumption_tags(q: Question, scn: dict, ids: list) -> list:
    ctx = scn["context"]
    by = {o["obs_id"]: o for o in scn["initial_observations"]}
    types = {by[i]["type"] for i in ids if i in by}
    tags = ["closed_world", "no_uturn", "v_max",
            "stopping_allowed" if ctx["motion_assumptions"]["stopping_allowed"] else "no_stopping", "noise_free"]
    if "log_coverage" in types:
        tags.append("coverage")
    if "motion_detection" in types or q.category == "event_attribution":
        tags.append("gray_no_id")
    if "camera_detection" in types:
        tags.append("camera_id")
    if q.category in ("region_entry_before", "which_first"):
        tags.append("junction_entry")
    return tags


# -------------------------------------------------------------- selection --
def _order(rows, seed):
    rng = random.Random(seed * 13 + 5)
    keys = {id(r): rng.random() for r in rows}
    return sorted(rows, key=lambda r: keys[id(r)])


def eligible(r) -> bool:
    return (not r["held"]) and exact(r) and gt_consistent(r) and r["q"].answer_type in ("yes_no", "vehicle_first",
                                                                                       "segment_set")


def select(rows, family: str, seed: int, scn: dict, sol: Solvers) -> tuple:
    """Pick 3-4 questions matching the family profile; (selection, reason if failed)."""
    pool = [r for r in _order(rows, seed) if eligible(r)]
    init_det = lambda r: r["init"]["answerability"] == "determinate"
    all_det = lambda r: r["all"]["answerability"] == "determinate"
    resolvable = lambda r: (not init_det(r)) and all_det(r)
    chosen = []

    def take(pred, n, cats=None):
        for r in pool:
            if len([c for c in chosen if pred(c)]) >= n or len(chosen) >= 4:
                break
            if r in chosen or not pred(r):
                continue
            if cats and r["q"].category not in cats:
                continue
            same_cat = [c for c in chosen if c["q"].category == r["q"].category]
            if len(same_cat) >= 2:
                continue
            gts = [c["gt"] for c in chosen if c["q"].answer_type == "yes_no"]
            if r["q"].answer_type == "yes_no" and gts.count(r["gt"]) >= 2 and len(set(gts)) == 1:
                continue        # keep ground-truth values mixed
            chosen.append(r)

    for r in pool:
        if resolvable(r):
            r["mq"] = min_queries(r, scn, sol)
    one_query = lambda r: resolvable(r) and r.get("mq", {}).get("value") == 1
    in_budget = lambda r: resolvable(r) and r.get("mq", {}).get("value") in (1, 2, 3)
    if family == "control":
        take(init_det, 2, ("route_passage", "location_at_time", "region_entry_before"))
        take(one_query, 2)
        ok = len([c for c in chosen if init_det(c)]) >= 1 and len([c for c in chosen if one_query(c)]) >= 1
        why = "control: needs >=1 determinate-from-initial and >=1 one-query question"
    elif family == "identity":
        multi = ("event_attribution", "which_first")
        for r in pool:
            if init_det(r) and r["q"].category in multi:
                r["support"] = support_initial(r, scn, sol)
        combo = lambda r: init_det(r) and r["q"].category in multi and len(
            [i for i in r.get("support", []) if any(o["obs_id"] == i and o["type"] != "log_coverage"
                                                    for o in scn["initial_observations"])]) >= 2
        take(combo, 2)
        take(lambda r: in_budget(r) and r["q"].category in multi, 2)
        take(in_budget, 4)
        ok = any(combo(c) for c in chosen) and any(in_budget(c) for c in chosen)
        why = "identity: needs >=1 attribution/which-first combining >=2 records and >=1 resolvable within budget"
    elif family == "uninformative":
        uninf = lambda r: in_budget(r) and len(r.get("resolving", [])) >= 1 and len(r.get("non_resolving", [])) >= 2
        take(uninf, 3)
        take(in_budget, 4)
        ok = len([c for c in chosen if uninf(c)]) >= 2
        why = "uninformative: needs >=2 questions with resolving and >=2 non-resolving sensors"
    else:
        irred = lambda r: not all_det(r)
        take(irred, 2)
        take(in_budget, 4)
        ok = len([c for c in chosen if irred(c)]) >= 2
        why = "irreducible: needs >=2 questions undeterminable from all accessible logs"
    if len(chosen) < 3:
        ok = False
        why += " (and >=3 questions in total)"
    return chosen, (None if ok else why)
