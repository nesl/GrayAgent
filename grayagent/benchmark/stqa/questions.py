"""QA instances, designed together with the scenarios.

For every question the annotation pipeline computes:

* ``evidence_supported_answer`` — from the solver over the *initial*
  observations only (never from ground truth);
* ``ground_truth_answer``       — from ground truth (trajectories / full logs);
* ``answerability``             — determinate / partially_determinate / indeterminate;
* ``interpretations``           — for non-determinate answers, one concrete
  trajectory per distinct answer value, all consistent with the same evidence;
* hand-annotated ``supporting_observation_ids`` and ``required_assumptions``,
  validated by re-solving with only the supporting records.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .scenarios import T_NOW, QUERY_RANGE, evidence_from, load_map, spec_by_id
from .world import FreeVehicle, Solver

ASSUMPTION_TAGS = {
    "closed_world": "Only the listed vehicles are in the study area and they stay inside it.",
    "no_uturn": "U-turns are not allowed.",
    "v_max": "Maximum speed 12 m/s.",
    "no_stopping": "Stopping not allowed; minimum moving speed applies.",
    "stopping_allowed": "Stopping allowed (no minimum speed).",
    "noise_free": "Sensors register every passage with exact time.",
    "coverage": "A log_coverage record means the sensor log is complete over its window.",
    "gray_no_id": "Motion (gray) records do not identify the vehicle.",
    "camera_id": "Camera records identify the vehicle by plate.",
    "junction_entry": "Entering a region = arriving at one of its junctions.",
}

ANSWER_FORMATS = {
    "junction_time": '{"junction": "<junction id>", "time": <seconds>}',
    "segment_set": '["<segment_id>", ...]  (list EVERY directed segment the vehicle could be on '
                   'at that time given the evidence; a single segment only if certain)',
    "yes_no": '"yes" | "no" | "cannot_determine"',
    "vehicle_first": '"A" | "B" | "neither" | "cannot_determine"',
    "sensor_set": '["<sensor_id>", ...]  (every sensor whose historical log, if queried, could '
                  'determine the answer depending on what it shows; most useful first; [] if none could)',
}


@dataclass
class Question:
    qid: str
    scenario_id: str
    category: str
    text: str
    answer_type: str
    supporting_ids: list[str]
    assumptions: list[str]
    focus_junction: str
    paired: Optional[dict] = None   # {"decisive": [...], "irrelevant": [...]}
    agent: bool = False
    params: dict = field(default_factory=dict)


Q = Question
QUESTIONS = [
    # ------------------------------------------------------------- S1 --
    Q("S1-Q1", "S1_basic", "last_observed",
      "As of t = 40 s, what is the last directly observed location of vehicle A (plate GA-1001), "
      "and at what time was it observed there?",
      "junction_time", ["S1-O04"], ["camera_id"], "N3",
      paired={"decisive": ["S1-O04"], "irrelevant": ["S1-O02"]}, params={"vehicle": "A"}),
    Q("S1-Q2", "S1_basic", "feasible_segments",
      "At t = 12 s, on which directed road segment(s) could vehicle A be?",
      "segment_set", ["S1-O03", "S1-O04"],
      ["closed_world", "no_uturn", "v_max", "no_stopping", "camera_id"], "M2",
      params={"vehicle": "A", "t": 12.0}),
    Q("S1-Q3", "S1_basic", "route_passage",
      "Did vehicle A pass through junction N2 between its sightings at t = 7.7 s (M2) and "
      "t = 24.9 s (N3)?",
      "yes_no", ["S1-O03", "S1-O04"],
      ["closed_world", "no_uturn", "v_max", "no_stopping", "camera_id"], "N2",
      agent=True, params={"vehicle": "A", "junctions": ["N2"], "t0": 7.7, "t1": 24.9}),
    Q("S1-Q4", "S1_basic", "region_entry_before",
      "Did vehicle A enter region R_east before t = 22 s?",
      "yes_no", ["S1-O03", "S1-O04"],
      ["closed_world", "no_uturn", "v_max", "no_stopping", "camera_id", "junction_entry"], "M3",
      params={"vehicle": "A", "region": "R_east", "t0": 0.0, "t1": 22.0}),
    Q("S1-Q5", "S1_basic", "region_entry_before",
      "Did vehicle A enter region R_east before t = 40 s?",
      "yes_no", ["S1-O04"], ["camera_id", "junction_entry"], "N3",
      paired={"decisive": ["S1-O04"], "irrelevant": ["S1-O02"]},
      params={"vehicle": "A", "region": "R_east", "t0": 0.0, "t1": 40.0}),
    Q("S1-Q6", "S1_basic", "resolving_source",
      "Which sensor's historical log (queried over its full range) could determine whether "
      "vehicle A passed through junction N2 between t = 7.7 s and t = 24.9 s?",
      "sensor_set", ["S1-O03", "S1-O04"],
      ["closed_world", "no_uturn", "v_max", "no_stopping", "noise_free", "coverage"], "N2",
      params={"target": "S1-Q3"}),
    # ------------------------------------------------------------- S2 --
    Q("S2-Q1", "S2_identity", "event_attribution",
      "Was the motion detection S2-O05 (sensor G_M3 at junction M3, t = 8.8 s) produced by "
      "vehicle A (plate GA-2001)?",
      "yes_no", ["S2-O01", "S2-O02", "S2-O03", "S2-O05"],
      ["closed_world", "v_max", "stopping_allowed", "noise_free", "coverage", "gray_no_id",
       "camera_id"], "M3",
      agent=True, params={"obs_id": "S2-O05", "vehicle": "A"}),
    Q("S2-Q2", "S2_identity", "last_observed",
      "As of t = 40 s, what is the last directly observed location of vehicle B (plate GA-2002), "
      "and at what time was it observed there?",
      "junction_time", ["S2-O02"], ["camera_id", "gray_no_id"], "S3",
      params={"vehicle": "B"}),
    Q("S2-Q3", "S2_identity", "which_first",
      "Which vehicle, A or B, entered region R_NE first (before t = 40 s)?",
      "vehicle_first", ["S2-O01", "S2-O02", "S2-O03", "S2-O05"],
      ["closed_world", "no_uturn", "v_max", "stopping_allowed", "noise_free", "coverage",
       "gray_no_id", "junction_entry"], "M3",
      params={"a": "A", "b": "B", "region": "R_NE"}),
    Q("S2-Q4", "S2_identity", "feasible_segments",
      "At t = 5 s, on which directed road segment(s) could vehicle B be?",
      "segment_set", ["S2-O02"], ["closed_world", "v_max", "stopping_allowed", "camera_id"], "S3",
      params={"vehicle": "B", "t": 5.0}),
    Q("S2-Q5", "S2_identity", "region_entry_before",
      "Did at least one of the two vehicles (A or B) enter region R_NE before t = 20 s?",
      "yes_no", ["S2-O05"], ["closed_world", "junction_entry", "noise_free"], "M3",
      paired={"decisive": ["S2-O03", "S2-O05"], "irrelevant": ["S2-O04"]},
      params={"vehicles": ["A", "B"], "region": "R_NE", "t0": 0.0, "t1": 20.0}),
    Q("S2-Q6", "S2_identity", "resolving_source",
      "Which sensor's historical log (queried over its full range) could determine whether the "
      "motion detection S2-O05 was produced by vehicle A?",
      "sensor_set", ["S2-O01", "S2-O02", "S2-O03", "S2-O05"],
      ["closed_world", "v_max", "stopping_allowed", "noise_free", "coverage", "gray_no_id"], "M3",
      params={"target": "S2-Q1"}),
    # ------------------------------------------------------------- S3 --
    Q("S3-Q1", "S3_region", "region_membership",
      "At t = 7 s, was vehicle A (plate GA-3001) inside region R_west (i.e. on a segment whose "
      "both ends are in R_west)?",
      "yes_no", ["S3-O01", "S3-O02"],
      ["closed_world", "no_uturn", "v_max", "no_stopping", "noise_free", "coverage"], "M1",
      paired={"decisive": ["S3-O02"], "irrelevant": ["S3-O03"]},
      params={"vehicle": "A", "region": "R_west", "t": 7.0}),
    Q("S3-Q2", "S3_region", "feasible_segments",
      "At t = 7 s, on which directed road segment(s) could vehicle A be?",
      "segment_set", ["S3-O01", "S3-O02"],
      ["closed_world", "no_uturn", "v_max", "no_stopping", "noise_free", "coverage"], "M1",
      params={"vehicle": "A", "t": 7.0}),
    Q("S3-Q3", "S3_region", "location_at_time",
      "At t = 7 s, was vehicle A on segment M1>N1 (heading north from M1)?",
      "yes_no", ["S3-O01", "S3-O02"],
      ["closed_world", "no_uturn", "v_max", "no_stopping", "noise_free", "coverage"], "M1",
      agent=True, params={"vehicle": "A", "segment": "M1>N1", "t": 7.0}),
    Q("S3-Q4", "S3_region", "last_observed",
      "As of t = 40 s, what is the last directly observed location of vehicle A, and at what time "
      "was it observed there?",
      "junction_time", ["S3-O01"], ["camera_id"], "M1", params={"vehicle": "A"}),
    Q("S3-Q5", "S3_region", "route_passage",
      "Did vehicle A pass through junction M2 at any time between t = 0 s and t = 30 s?",
      "yes_no", ["S3-O02"], ["noise_free", "coverage"], "M2",
      paired={"decisive": ["S3-O02"], "irrelevant": ["S3-O03"]},
      params={"vehicle": "A", "junctions": ["M2"], "t0": 0.0, "t1": 30.0}),
    Q("S3-Q6", "S3_region", "resolving_source",
      "Which sensor's historical log (queried over its full range) could determine whether "
      "vehicle A was on segment M1>N1 at t = 7 s?",
      "sensor_set", ["S3-O01", "S3-O02"],
      ["closed_world", "no_uturn", "v_max", "no_stopping", "noise_free", "coverage"], "M1",
      params={"target": "S3-Q3"}),
]
QBY = {q.qid: q for q in QUESTIONS}


# ------------------------------------------------------------ evaluation --
def make_solver(scn: dict, observations: list[dict]) -> Solver:
    spec = spec_by_id(scn["scenario_id"])
    return Solver(load_map(), spec.motion, evidence_from(scn, observations), T_NOW, spec.sensors)


def _yn(vals: dict) -> tuple[str, dict]:
    keys = set(vals)
    ans = "yes" if keys == {True} else "no" if keys == {False} else "cannot_determine"
    return ans, {("yes" if k else "no"): w for k, w in vals.items()}


def last_observed(observations: list[dict], plate: str) -> Optional[dict]:
    cams = [o for o in observations if o["type"] == "camera_detection" and o["plate"] == plate]
    if not cams:
        return None
    o = max(cams, key=lambda o: o["time"])
    return {"junction": o["junction"], "time": o["time"], "obs_id": o["obs_id"]}


def possible_later_sightings(scn: dict, observations: list[dict], vehicle: str,
                             latest: Optional[dict]) -> list[str]:
    """Cameras that could still hold an unseen sighting of `vehicle` later
    than `latest`: the vehicle can reach the camera's junction in
    (latest.time, t_now] at a time not covered by a known complete log of
    that camera. The answer "latest sighting = `latest`" is complete only
    when this list is empty."""
    if latest is None:
        return []
    sv = make_solver(scn, observations)  # empty feasible set raises; see solve_question
    out = []
    for s in scn["context"]["sensors"]:
        if s["kind"] != "camera":
            continue
        vals = sv.visits(vehicle, {s["junction"]}, latest["time"] + 0.05, T_NOW)
        if True in vals:
            out.append(s["sensor_id"])
    return out


INCONSISTENT = "inconsistent_evidence"


def inconsistent(note: str) -> dict:
    """F(E) is empty: no world satisfies the records under the stated
    assumptions. No answer is evidence-supported; every definite answer to
    such evidence is scored as a mismatch (never as 'determinate')."""
    return {"answer": INCONSISTENT, "answerability": "inconsistent", "values": [],
            "interpretations": {}, "note": note}


def solve_question(q: Question, scn: dict, observations: list[dict]) -> dict:
    """Evidence-supported answer for q from `observations` only.

    Returns {"answer", "answerability", "values", "interpretations"}; when
    the observations admit no feasible world, the `inconsistent` result.
    """
    p = q.params
    regions = scn["context"]["regions"]
    plate = lambda v: scn["context"]["vehicles"][v]["plate"]
    if q.answer_type == "junction_time":
        lo = last_observed(observations, plate(p["vehicle"]))
        try:
            later = possible_later_sightings(scn, observations, p["vehicle"], lo)
        except FreeVehicle:
            later = []
        except ValueError as e:
            return inconsistent(str(e))
        return {"answer": lo, "answerability": "determinate" if lo else "indeterminate",
                "values": [lo], "interpretations": {},
                "later_sighting_possible": bool(later), "possible_later_cameras": later}
    if q.answer_type == "sensor_set":
        return resolving_sensors(QBY[p["target"]], scn, observations)
    try:
        sv = make_solver(scn, observations)
    except FreeVehicle:
        raise
    except ValueError as e:
        return inconsistent(str(e))
    try:
        return _solve_with(q, scn, sv)
    except FreeVehicle:
        # The evidence never identifies the vehicle the question is about.
        if q.answer_type == "segment_set":
            ans = sorted(scn_segments(scn))
            return {"answer": ans, "answerability": "partially_determinate", "values": ans,
                    "interpretations": {}, "note": "vehicle never identified in evidence"}
        vals = ["A", "B", "neither"] if q.answer_type == "vehicle_first" else ["no", "yes"]
        return {"answer": "cannot_determine", "answerability": "indeterminate", "values": vals,
                "interpretations": {}, "note": "vehicle never identified in evidence"}


def scn_segments(scn: dict) -> list[str]:
    return [s["segment_id"] for s in scn["context"]["map"]["segments"]]


def _solve_with(q: Question, scn: dict, sv: Solver) -> dict:
    p = q.params
    regions = scn["context"]["regions"]
    if q.answer_type == "segment_set":
        vals = sv.segments_at(p["vehicle"], p["t"])
        ans = sorted(vals)
        return {"answer": ans,
                "answerability": "determinate" if len(ans) == 1 else "partially_determinate",
                "values": ans, "interpretations": vals if len(ans) > 1 else {}}
    if q.category == "event_attribution":
        vals = sv.attribution(p["obs_id"], p["vehicle"])
    elif q.category == "region_membership":
        vals = sv.inside_at(p["vehicle"], set(regions[p["region"]]["junctions"]), p["t"])
    elif q.category == "location_at_time":
        a, b = p["segment"].split(">")
        segs = sv.segments_at(p["vehicle"], p["t"])
        vals = {}
        for s, w in segs.items():
            vals.setdefault(s == p["segment"], w)
    elif q.answer_type == "yes_no":
        juncs = set(p["junctions"]) if "junctions" in p else set(regions[p["region"]]["junctions"])
        if "vehicles" in p:  # any-of over the listed vehicles
            vals = {}
            forced = [o for o in sv.det_by_id.values() if o["type"] == "motion_detection"
                      and o["junction"] in juncs and p["t0"] <= o["time"] <= p["t1"]]
            if forced:  # closed world: some listed vehicle produced this record
                vals[True] = sv._witness(sv.joint_keys[0], {})
            else:
                per = {v: sv.visits(v, juncs, p["t0"], p["t1"]) for v in p["vehicles"]}
                for v in p["vehicles"]:
                    if True in per[v]:
                        vals[True] = per[v][True]
                        break
                w = _all_false_jointly(sv, p["vehicles"], juncs, p["t0"], p["t1"])
                if w is not None:
                    vals[False] = w
        else:
            vals = sv.visits(p["vehicle"], juncs, p["t0"], p["t1"])
    elif q.answer_type == "vehicle_first":
        vals = sv.who_first(p["a"], p["b"], set(regions[p["region"]]["junctions"]))
        ans = next(iter(vals)) if len(vals) == 1 else "cannot_determine"
        return {"answer": ans,
                "answerability": "determinate" if len(vals) == 1 else "indeterminate",
                "values": sorted(vals), "interpretations": vals if len(vals) > 1 else {}}
    else:
        raise ValueError(q.qid)
    ans, interp = _yn(vals)
    return {"answer": ans,
            "answerability": "determinate" if ans != "cannot_determine" else "indeterminate",
            "values": sorted(interp), "interpretations": interp if len(interp) > 1 else {}}


def _all_false_jointly(sv: Solver, vehicles, juncs, t0, t1):
    """Witness where no listed vehicle visits `juncs` in [t0, t1] (joint)."""
    from .world import EPS, INF, norm
    outside = norm([(-INF, t0 - EPS), (t1 + EPS, INF)])
    for jk in sv.joint_keys:
        picks = {}
        for v in vehicles:
            if v in sv.free:
                picks[v] = None
                continue
            for h in sv.hyps_for_key(v, jk[v]):
                ex = {k: outside for k, j in enumerate(h.walk) if j in juncs}
                if sv.restrict(h, ex) is not None:
                    picks[v] = (h, ex)
                    break
        if len(picks) == len(vehicles):
            return sv._witness(jk, {v: pk for v, pk in picks.items() if pk is not None})
    return None


# ----------------------------------------------------- resolving sources --
def log_from_world(world: dict, sensor: dict, plates: dict, prefix: str,
                   existing: list[dict] = ()) -> list[dict]:
    """Complete log of `sensor` over its queryable range in a concrete world
    {vehicle: [(junction, time), ...]}. A record identical to one already in
    `existing` keeps that record's id and is not duplicated."""
    lo, hi = QUERY_RANGE
    recs = []
    for v, arr in world.items():
        for j, t in arr:
            if j == sensor["junction"] and lo <= t <= hi:
                r = {"type": "camera_detection" if sensor["kind"] == "camera" else "motion_detection",
                     "sensor_id": sensor["sensor_id"], "junction": j, "time": t}
                if sensor["kind"] == "camera":
                    r["plate"] = plates[v]
                recs.append(r)
    recs.sort(key=lambda r: r["time"])
    new = []
    for i, r in enumerate(recs):
        same = next((o for o in existing if o["type"] == r["type"]
                     and o["sensor_id"] == r["sensor_id"] and abs(o["time"] - r["time"]) < 1e-6),
                    None)
        if same is not None:
            r["obs_id"] = same["obs_id"]
        else:
            r["obs_id"] = f"{prefix}-{sensor['sensor_id']}-{i}"
            new.append(r)
    cov = {"type": "log_coverage", "sensor_id": sensor["sensor_id"], "junction": sensor["junction"],
           "start": lo, "end": hi, "obs_id": f"{prefix}-{sensor['sensor_id']}-cov",
           "detection_ids": [r["obs_id"] for r in recs]}
    return new + [cov]


def gt_world(scn: dict) -> dict:
    return {v: [(a["junction"], a["time"]) for a in tr["arrivals"]]
            for v, tr in scn["ground_truth"]["trajectories"].items()}


def resolves(target: Question, scn: dict, observations: list[dict], world: dict, sensor: dict) -> bool:
    plates = {v: d["plate"] for v, d in scn["context"]["vehicles"].items()}
    extra = log_from_world(world, sensor, plates, "X", observations)
    try:
        r = solve_question(target, scn, observations + extra)
    except ValueError:
        return False  # this world's log contradicts the evidence (cannot happen for valid worlds)
    return r["answerability"] == "determinate"


def sample_worlds(scn: dict, observations: list[dict], n_max: int = 300,
                  fracs: tuple[float, ...] = (0.15, 0.5, 0.85)) -> list[dict]:
    """Concrete joint worlds consistent with the evidence: every joint record
    assignment x every cross-vehicle pairing of trajectory hypotheses x three
    timings (early / middle / late within the feasible intervals),
    deterministically thinned to at most n_max."""
    sv = make_solver(scn, observations)
    cands = []
    for jk in sv.joint_keys:
        lists = [[(v, h) for h in sv.hyps_for_key(v, k)] for v, k in jk.items()
                 if v not in sv.free]
        for combo in itertools.product(*lists):
            for frac in fracs:
                cands.append((combo, frac))
    step = max(1, -(-len(cands) // n_max))
    worlds, seen = [], set()
    for combo, frac in cands[::step]:
        w = {v: sv.concretize(h, frac=frac) for v, h in combo}
        key = repr(w)
        if key not in seen:
            seen.add(key)
            worlds.append(w)
    return worlds


def resolving_sensors(target: Question, scn: dict, observations: list[dict],
                      **sample_kw) -> dict:
    """Which single sensor log *could* make `target` determinate.

    Over a deterministic sample of evidence-consistent worlds, a sensor is
    'possibly resolving' if its full log makes the target determinate in at
    least one world (this is the evidence-supported answer: the question asks
    what COULD resolve it), and 'guaranteed' if it does so in every sampled
    world (an upper bound on the truly guaranteed set). Because worlds are
    sampled, 'possibly resolving' is a lower bound."""
    base = solve_question(target, scn, observations)
    if base["answerability"] == "inconsistent":
        return base
    if base["answerability"] == "determinate":
        return {"answer": [], "answerability": "determinate", "values": [],
                "interpretations": {}, "note": "target already determinate"}
    worlds = sample_worlds(scn, observations, **sample_kw)
    sensors = scn["context"]["sensors"]
    always, some = [], []
    for s in sensors:
        res = [resolves(target, scn, observations, w, s) for w in worlds]
        if all(res):
            always.append(s["sensor_id"])
        if any(res):
            some.append(s["sensor_id"])
    return {"answer": some,
            "answerability": "determinate",
            "values": some, "guaranteed_resolving": always, "interpretations": {},
            "n_sampled_worlds": len(worlds)}


def ground_truth_answer(q: Question, scn: dict) -> Any:
    p = q.params
    gt = scn["ground_truth"]
    regions = scn["context"]["regions"]
    world = gt_world(scn)
    if q.answer_type == "junction_time":
        plate = scn["context"]["vehicles"][p["vehicle"]]["plate"]
        recs = [dict(r, obs_id=None) for log in gt["sensor_logs"].values() for r in log
                if r.get("plate") == plate and r["time"] <= T_NOW]
        r = max(recs, key=lambda r: r["time"])
        return {"junction": r["junction"], "time": r["time"],
                "note": "latest camera record in the complete sensor logs"}
    if q.answer_type == "sensor_set":
        target = QBY[p["target"]]
        return [s["sensor_id"] for s in scn["context"]["sensors"]
                if resolves(target, scn, scn["initial_observations"], world, s)]

    def seg_at(v, t):
        arr = world[v]
        return next(f"{a}>{b}" for (a, ta), (b, tb) in zip(arr, arr[1:]) if ta <= t < tb)

    def visits(v, juncs, t0, t1):
        return any(j in juncs and t0 <= t <= t1 for j, t in world[v])

    if q.answer_type == "segment_set":
        return [seg_at(p["vehicle"], p["t"])]
    if q.category == "event_attribution":
        return "yes" if gt["observation_vehicle"][p["obs_id"]] == p["vehicle"] else "no"
    if q.category == "region_membership":
        a, b = seg_at(p["vehicle"], p["t"]).split(">")
        R = set(regions[p["region"]]["junctions"])
        return "yes" if a in R and b in R else "no"
    if q.category == "location_at_time":
        return "yes" if seg_at(p["vehicle"], p["t"]) == p["segment"] else "no"
    if q.answer_type == "vehicle_first":
        R = set(regions[p["region"]]["junctions"])
        first = {v: min((t for j, t in world[v] if j in R and t <= T_NOW), default=None)
                 for v in (p["a"], p["b"])}
        live = {v: t for v, t in first.items() if t is not None}
        return min(live, key=live.get) if live else "neither"
    if q.answer_type == "yes_no":
        juncs = set(p["junctions"]) if "junctions" in p else set(regions[p["region"]]["junctions"])
        vs = p.get("vehicles", [p.get("vehicle")])
        return "yes" if any(visits(v, juncs, p["t0"], p["t1"]) for v in vs) else "no"
    raise ValueError(q.qid)


def with_coverage_dets(ids: list[str], observations: list[dict]) -> list[dict]:
    """Observation subset for `ids`, pulling in the detections a cited
    coverage record lists (a coverage record is meaningless without them)."""
    by = {o["obs_id"]: o for o in observations}
    keep = {i for i in ids if i in by}
    for i in list(keep):
        keep |= set(by[i].get("detection_ids", []))
    return [o for o in observations if o["obs_id"] in keep]


def without_ids(ids: list[str], observations: list[dict]) -> list[dict]:
    return [o for o in observations if o["obs_id"] not in set(ids)]
