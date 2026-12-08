"""HQ interaction set: head-on meetings (development exploration; rules fixed here before any labelling or model run).

  python -m grayagent.benchmark.hq_meet

Meeting (fixed definition, stated in every question): vehicles U and W meet head-on when U traverses X>Y during
[a1, a2] and W traverses Y>X during [b1, b2] with a1 < b2 and b1 < a2 (the traversal intervals overlap). The meeting
ENDS at e = min(a2, b2) (the first of the two traversals to finish); only meetings with e <= 80 s are counted, because
speed may vary within a segment and a meeting with both vehicles still on the road at 80 s is not certain to have
happened. The traversal from the t = 0 plate sighting onwards counts (vehicles are on the road from t = 0).

Scenes (structural rule, on the ground truth only): from a scan of seeds 171000-172999 (grayagent.benchmark.gen.world D80/T32), in
seed order, the first scene whose largest pairwise true meeting count is 0, 1, 2 and 3: seeds 171000, 171004, 171025,
171857. Every pair's true count is listed in build_log.json.

Questions per scene (pair P = the pair with the most true meetings, ties alphabetical; AB when nobody meets):
  MC  count: how many head-on meetings did P have by 80 s?                          possible_values
  MP  pair set: which of AB, AC, BC met head-on at least once by 80 s?               must / may
  MA  meeting then event (scenes with a meeting): U = first vehicle of P, e* = end of P's earliest-ending meeting;
      J = the second junction U arrives at after e* (the first if only one, by 80 s). Did U pass J at some t with
      e* < t <= 80?  (no meeting by 80 s -> "no")                                        possible_values {yes, no}
Evidence: E1 = initial records + all logs; E2 = E1 without the sensors at both ends of every true meeting segment of
P (MC, MA; MA also J) or of any pair (MP); with no true meeting, at the junctions both vehicles of the pair pass in
(0, 80] (else A's 2nd and 3rd passes); with no sensor there, at adjacent junctions (as grayagent/benchmark/hq_build.py).
E0 = initial records only: labelled for the evidence ladder shown in the meeting material, not run.
Output: data/sets/meet/{scenarios/,items.json,build_log.json}.
"""
from __future__ import annotations

from grayagent import paths as P

import json
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import z3

from grayagent.benchmark.stqa.stage_a import gt_world
from grayagent.benchmark import gen as G
from grayagent.benchmark import hq
from grayagent.benchmark import hq_build as HB
from grayagent.benchmark import hq_check as HC
from grayagent.benchmark import hq_smt as HS

ROOT = P.REPO
OUT = P.SETS / "meet"
T, R = 80.0, HS.R
SEEDS = {171000: 0, 171004: 1, 171025: 2, 171857: 3}
PAIRS = ("AB", "AC", "BC")
DEF = ("Definition: vehicles U and W meet head-on when U drives X>Y during [a1, a2] and W drives Y>X during [b1, b2] "
       "on the same road with overlapping intervals (a1 < b2 and b1 < a2). The meeting ends at min(a2, b2), when the "
       "first of the two traversals ends; count a meeting only if it ended by 80 s (min(a2, b2) <= 80). Vehicles may "
       "change speed within a segment, so a meeting with both vehicles still on that road at 80 s is not counted.")


def meetings(w, U, W):
    return [(x, y, min(a2, b2)) for x, y, a1, a2 in hq.segs(w[U]) for u, v, b1, b2 in hq.segs(w[W])
            if (u, v) == (y, x) and a1 < b2 and b1 < a2 and min(a2, b2) <= T]


def py_ma(w, U, W, J):
    ms = meetings(w, U, W)
    if not ms:
        return "no"
    e = min(m[2] for m in ms)
    return "yes" if any(j == J and e < t <= T for j, t in w[U][1:]) else "no"


def z_ma(m, U, W, J):
    opts = []
    for k in range(m.N[U]):
        for l in range(m.N[W]):
            meet = z3.And(m.act[U][k + 1], m.act[W][l + 1], m.x[U][k] == m.x[W][l + 1], m.x[U][k + 1] == m.x[W][l],
                          m.t[U][k] < m.t[W][l + 1], m.t[W][l] < m.t[U][k + 1])
            e = z3.If(m.t[U][k + 1] <= m.t[W][l + 1], m.t[U][k + 1], m.t[W][l + 1])
            later = z3.Or([z3.And(HB.at(m, U, p, J), m.t[U][p] > e, m.t[U][p] <= R(T)) for p in range(1, m.N[U] + 1)])
            opts.append(z3.And(meet, e <= R(T), later))
    return z3.Or(opts) if opts else z3.BoolVal(False)


def questions(scn, w):
    ctx = scn["context"]
    veh = {v: f"vehicle {v} (plate {ctx['vehicles'][v]['plate']}, {ctx['vehicles'][v]['color']} "
              f"{ctx['vehicles'][v]['vehicle_type']})" for v in "ABC"}
    cnt = {p: len(meetings(w, p[0], p[1])) for p in PAIRS}
    P = sorted(PAIRS, key=lambda p: (-cnt[p], p))[0]
    U, W = P

    def ev_junctions(pairs):
        js = sorted({j for p in pairs for x, y, _ in meetings(w, p[0], p[1]) for j in (x, y)})
        if not js:
            both = {j for j, t in w[U][1:] if t <= T} & {j for j, t in w[W][1:] if t <= T}
            js = sorted(both) or [HB.path(w, "A")[1][0], HB.path(w, "A")[2][0]]
        return js

    Q = [dict(fam="MC", form="count", params=dict(U=U, W=W), junctions=ev_junctions([P]),
              text=f"How many times did {veh[U]} and {veh[W]} meet head-on by t = 80 s? {DEF}"),
         dict(fam="MP", form="pair_set", params={}, junctions=ev_junctions(PAIRS),
              text="Which pairs of vehicles (AB, AC, BC) met head-on at least once by t = 80 s? "
                   + DEF.replace("vehicles U and W", "two vehicles U and W"))]
    ms = meetings(w, U, W)
    if ms:
        e = min(x[2] for x in ms)
        after = [j for j, t in w[U][1:] if e < t <= T]
        J = after[1] if len(after) > 1 else after[0] if after else min(ms, key=lambda x: x[2])[1]
        Q.append(dict(fam="MA", form="choice", params=dict(U=U, W=W, J=J), junctions=sorted(set(ev_junctions([P]) + [J])),
                      text=f"Consider the head-on meetings of {veh[U]} and {veh[W]} by t = 80 s. {DEF} Let e be the "
                           f"time the earliest-ending such meeting ended. Did vehicle {U} pass junction {J} at some time "
                           f"t with e < t <= 80 s? If {U} and {W} did not meet by 80 s, the answer is no. Possible "
                           'values: "yes", "no".'))
    return Q, cnt, P


def label(m, km, q, sensors):
    C = HC.Checker(m, km, sensors, timeout_s=60)
    p = q["params"]
    if q["fam"] == "MC":
        rob = HC.robust_terms(m, [p["U"], p["W"]], [T], [0])
        r = C.int_q(HS.meet_count(m, p["U"], p["W"], T), lambda x: len(meetings(x, p["U"], p["W"])), rob, 4)
        if r["bounds"].get("max") == 4:     # the cap was reached: larger values were not checked, so check up to 8
            r = C.int_q(HS.meet_count(m, p["U"], p["W"], T), lambda x: len(meetings(x, p["U"], p["W"])), rob, 8)
            r["cap"] = 8
        return r, HB._int_allowed(r)
    if q["fam"] == "MP":
        raw, out = {}, {}
        for pr in PAIRS:
            rob = HC.robust_terms(m, list(pr), [T], [0])
            r = C.bool_q(HS.meet_count(m, pr[0], pr[1], T) >= 1,
                         lambda x, pr=pr: "yes" if meetings(x, pr[0], pr[1]) else "no", rob)
            raw[pr] = r
            st = {k: v["status"] for k, v in r.items()}
            ok = sorted(k for k, s in st.items() if s in ("robust", "boundary"))
            out[pr] = None if "timeout" in st.values() else \
                "yes" if ok == ["yes"] else "no" if ok == ["no"] else "either" if ok == ["no", "yes"] else "none"
        return raw, None if None in out.values() else out
    if q["fam"] == "MA":
        rob = HC.robust_terms(m, [p["U"], p["W"]], [T], [0])
        r = C.bool_q(z_ma(m, p["U"], p["W"], p["J"]), lambda x: py_ma(x, p["U"], p["W"], p["J"]), rob)
        st = {k: v["status"] for k, v in r.items()}
        return r, None if "timeout" in st.values() else sorted(k for k, s in st.items() if s in ("robust", "boundary"))
    raise ValueError(q["fam"])


def truth_of(q, w):
    p = q["params"]
    if q["fam"] == "MC":
        return len(meetings(w, p["U"], p["W"]))
    if q["fam"] == "MP":
        return {pr: "yes" if meetings(w, pr[0], pr[1]) else "no" for pr in PAIRS}
    return py_ma(w, p["U"], p["W"], p["J"])


def build(seed):
    t0 = time.time()
    w0, why = G.world("D80", "T32", seed)
    scn = w0["scn"]
    w = gt_world(scn)
    m, km = HS.model_for(scn)
    allS = sorted(km)
    Qs, cnt, P = questions(scn, w)
    items = []
    for q in Qs:
        q["qid"] = f"{scn['scenario_id']}-{q['fam']}"
        rem, rule = HB.removed_sensors(scn["context"], q["junctions"])
        for cond, ss in (("E1", allS), ("E2", [s for s in allS if s not in rem]), ("E0", [])):
            t1 = time.time()
            raw, allowed = label(m, km, q, ss)
            ok, nw = HB.witness_ok({"raw": raw})
            items.append({"item_id": f"{q['qid']}-{cond}", "qid": q["qid"], "scenario_id": scn["scenario_id"],
                          "fam": q["fam"], "form": q["form"], "question": q["text"], "params": q["params"],
                          "condition": cond, "in_run": cond != "E0", "sensors_included": ss,
                          "sensors_removed": {"E1": [], "E2": rem, "E0": allS}[cond],
                          "removal_rule": rule if cond == "E2" else None, "truth": truth_of(q, w), "allowed": allowed,
                          "witness_checks_ok": ok, "n_witnesses": nw, "label_seconds": round(time.time() - t1, 1),
                          "label_raw": raw})
    return {"seed": seed, "scn": scn, "items": items, "true_counts": cnt, "pair": P, "seconds": round(time.time() - t0, 1)}


def main():
    with ProcessPoolExecutor(4) as ex:
        res = list(ex.map(build, sorted(SEEDS)))
    OUT.mkdir(parents=True, exist_ok=True)
    items = []
    for r in res:
        d = OUT / "scenarios" / r["scn"]["scenario_id"]
        d.mkdir(parents=True, exist_ok=True)
        for k in ("context", "initial_observations", "queryable_observations", "ground_truth"):
            (d / f"{k}.json").write_text(json.dumps(r["scn"][k], indent=1) + "\n")
        items += r["items"]
        print(r["seed"], r["true_counts"], r["pair"], r["seconds"], "s", flush=True)
    (OUT / "items.json").write_text(json.dumps(items, indent=1, default=str) + "\n")
    (OUT / "build_log.json").write_text(json.dumps({
        "built": time.strftime("%F %T"), "rule": "first seed >= 171000 whose largest pairwise true meeting count is 0/1/2/3",
        "scenes": {r["scn"]["scenario_id"]: {"seed": r["seed"], "true_counts": r["true_counts"], "pair": r["pair"]} for r in res},
        "code_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()},
        indent=1) + "\n")
    for it in items:
        print(it["item_id"], "truth", json.dumps(it["truth"]), "allowed", json.dumps(it["allowed"]), "wit",
              it["witness_checks_ok"], it["n_witnesses"], it["label_seconds"], "s rm", it["sensors_removed"] if it["condition"] == "E2" else "")


if __name__ == "__main__":
    sys.exit(main())
