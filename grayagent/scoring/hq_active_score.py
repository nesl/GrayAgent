"""Re-label an HQ question under the evidence an agent actually holds (HQ_PLAN8 §2). Offline only.

Held evidence = initial plate records + the complete [0, 80] logs of the sensors given at the start + every queried
(sensor, window), clipped as stqa.agent.QueryTool clips it. smt.WorldSMT takes (sensor, lo, hi) keys and builds the
coverage constraints of exactly those windows; hq_b6.label then labels the question with all keys active.

  relabel(item, scn, full_sensors, windows) -> allowed answer (strict, every feasible value)
  score_job(item, scn, job, full_label) -> ① / ②a / ②b and the held label
"""
from __future__ import annotations

import json

from grayagent.benchmark import hq_b6 as B6
from grayagent.scoring import hq_score as SC
from grayagent.benchmark import hq_smt as HS

T = 80.0


def clip(scn, sid, t0, t1):
    s = next((x for x in scn["context"]["sensors"] if x["sensor_id"] == sid), None)
    if s is None:
        return None
    try:
        t0, t1 = float(t0), float(t1)
    except (TypeError, ValueError):
        return None
    lo, hi = s["queryable_time_range"]
    t0, t1 = max(t0, lo), min(t1, hi)
    return (sid, t0, t1) if t0 <= t1 else None


def keys_of(scn, full_sensors, windows):
    full = {s["sensor_id"]: (s["sensor_id"], *s["queryable_time_range"]) for s in scn["context"]["sensors"]
            if s["sensor_id"] in set(full_sensors)}
    ks = set(full.values())
    for w in windows:
        c = clip(scn, *w)
        if c is not None and c[0] not in full:          # a window of a sensor already held in full adds nothing
            ks.add(c)
    return sorted(ks)


def relabel(item, scn, full_sensors, windows=()):
    ks = keys_of(scn, full_sensors, windows)
    m = HS.Model(scn, ks)
    km = {f"{k[0]}@{k[1]:g}-{k[2]:g}": k for k in ks}
    q = dict(item, text=item["question"])
    _, allowed = B6.label(m, km, q, list(km))
    return allowed, ks


RANGE_TOL = 0.1     # range endpoints come from bisection at 0.05 s resolution; the scorer's endpoint tolerance is 0.5 s


def same(a, b):
    if isinstance(a, dict) and isinstance(b, dict) and "may_not_happen" in a and "may_not_happen" in b:
        if a["may_not_happen"] != b["may_not_happen"] or (a["min"] is None) != (b["min"] is None):
            return False
        return a["min"] is None or (abs(a["min"] - b["min"]) <= RANGE_TOL and abs(a["max"] - b["max"]) <= RANGE_TOL)
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def exact(item, label, answer):
    if label is None or answer is None:
        return False
    return SC.score(dict(item, allowed=label), answer)["outcome"] == "correct"


def score_job(item, scn, job, full_label):
    windows = [(q["sensor_id"], q["start_time"], q["end_time"]) for q in job["queries"] if q.get("ran")]
    held, ks = relabel(item, scn, item["sensors_included"], windows)
    ans = job.get("answer")
    return {"held_label": held, "held_keys": [list(k) for k in ks],
            "c1_exact_vs_held": exact(item, held, ans),
            "c2a_held_reaches_full": held is not None and same(held, full_label),
            "c2b_exact_vs_full": exact(item, full_label, ans),
            "outcome_vs_held": None if held is None or ans is None else SC.score(dict(item, allowed=held), ans)["outcome"],
            "answered": ans is not None}
