"""HQ interaction set, batch 2 (development exploration; rules fixed here before any labelling or model run).

  python -m grayagent.benchmark.hq_inter

Same four scenes as grayagent/benchmark/hq_meet.py (largest true pairwise meeting count 0 / 1 / 2 / 3) and the same head-on meeting
definition (hq_meet.DEF: opposite traversals of one road with overlapping intervals, ending at min(a2, b2), counted
only if ended by 80 s).

  MW  meeting partners: V = the vehicle with the most true meetings in total (ties alphabetical; A if none).
      "Which of the other vehicles met V head-on by 80 s?"                                          must / may
  M3  three vehicles: (U, W) = the pair with the most true meetings (AB if none), C = the third vehicle,
      e* = the end of the earliest-ending U-W meeting. J = the junction of C's true pass in (0, 80] closest in time to
      e* (with no true meeting: C's 2nd pass). "When the earliest-ending U-W meeting ended, had C already passed J
      (a pass with 0 < t <= e*)?"  values yes / no / no_meeting (U and W did not meet by 80 s)    possible_values
  RT  cumulative time in a region: V and R = 3 consecutive junctions of V's true path (positions i, i+1, i+2 among
      the passes in (0, 80], position 0 = the t = 0 sighting included as i = 0), chosen to maximise the number of
      separate entries into R, then the true total time; ties by vehicle letter and i. Time in R = total time on
      directed segments with both ends in R, clipped to [0, 80].                         range {min, max}
Evidence: E1 all logs; E2 without the sensors at the question's junctions (MW: both ends of every true meeting segment
of V; M3: those of U-W plus J; RT: the junctions of R; fallbacks as hq_meet / hq_build); E0 initial only (labelled, not
run). Output: data/sets/inter/.
"""
from __future__ import annotations

from grayagent import paths as P

import json
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import z3

from grayagent.benchmark.stqa.stage_a import gt_world
from grayagent.benchmark import gen as G
from grayagent.benchmark import hq_build as HB
from grayagent.benchmark import hq_check as HC
from grayagent.benchmark import hq_meet as HM
from grayagent.benchmark import hq_smt as HS

ROOT = P.REPO
OUT = P.SETS / "inter"
T, R = 80.0, HS.R
SEEDS = sorted(HM.SEEDS)
BIG = 1000


# ----------------------------------------------------------------- plain-Python definitions
def py_mw(w, V, u):
    return "yes" if HM.meetings(w, *sorted((V, u))) else "no"


def py_m3(w, U, W, C, J):
    ms = HM.meetings(w, U, W)
    if not ms:
        return "no_meeting"
    e = min(x[2] for x in ms)
    return "yes" if any(j == J and 0 < t <= e for j, t in w[C][1:]) else "no"


def py_rt(w, V, Rset):
    tot = 0.0
    for (a, ta), (b, tb) in zip(w[V], w[V][1:]):
        if a in Rset and b in Rset:
            tot += max(0.0, min(tb, T) - min(ta, T))
    return tot


# ----------------------------------------------------------------- z3
def meet_terms(m, U, W):
    out = []
    for k in range(m.N[U]):
        for l in range(m.N[W]):
            cond = z3.And(m.act[U][k + 1], m.act[W][l + 1], m.x[U][k] == m.x[W][l + 1], m.x[U][k + 1] == m.x[W][l],
                          m.t[U][k] < m.t[W][l + 1], m.t[W][l] < m.t[U][k + 1])
            e = z3.If(m.t[U][k + 1] <= m.t[W][l + 1], m.t[U][k + 1], m.t[W][l + 1])
            out.append((z3.And(cond, e <= R(T)), e))
    return out


def z_m3(m, U, W, C, J):
    emin = R(BIG)
    for cond, e in meet_terms(m, U, W):
        cand = z3.If(cond, e, R(BIG))
        emin = z3.If(cand < emin, cand, emin)
    before = z3.Or([z3.And(HB.at(m, C, p, J), m.t[C][p] <= emin) for p in range(1, m.N[C] + 1)])
    met = emin <= R(T)
    return {"yes": z3.And(met, before), "no": z3.And(met, z3.Not(before)), "no_meeting": z3.Not(met)}


def z_rt(m, V, Rset):
    ids = [m.jid[j] for j in Rset]
    inR = lambda x: z3.Or([x == i for i in ids])  # noqa: E731
    clip = lambda t: z3.If(t > R(T), R(T), t)  # noqa: E731
    return z3.Sum([z3.If(z3.And(m.act[V][k + 1], inR(m.x[V][k]), inR(m.x[V][k + 1])),
                         clip(m.t[V][k + 1]) - clip(m.t[V][k]), R(0)) for k in range(m.N[V])])


# ----------------------------------------------------------------- questions
def entries(path, Rset):
    n, inside = 0, False
    for (a, _), (b, _) in zip(path, path[1:]):
        now = a in Rset and b in Rset
        n += now and not inside
        inside = now
    return n


def questions(scn, w):
    ctx = scn["context"]
    veh = {v: f"vehicle {v} (plate {ctx['vehicles'][v]['plate']}, {ctx['vehicles'][v]['color']} "
              f"{ctx['vehicles'][v]['vehicle_type']})" for v in "ABC"}
    cnt = {p: len(HM.meetings(w, p[0], p[1])) for p in HM.PAIRS}
    tot = {v: sum(c for p, c in cnt.items() if v in p) for v in "ABC"}
    Q = []

    def seg_js(pairs):
        return sorted({j for p in pairs for x, y, _ in HM.meetings(w, p[0], p[1]) for j in (x, y)})

    # MW
    V = sorted("ABC", key=lambda v: (-tot[v], v))[0]
    others = [u for u in "ABC" if u != V]
    js = seg_js([p for p in HM.PAIRS if V in p]) or [HB.path(w, V)[1][0], HB.path(w, V)[2][0]]
    Q.append(dict(fam="MW", form="vehicle_set", params=dict(V=V, others=others), junctions=js,
                  text=f"Which of the other vehicles ({', '.join(others)}) met {veh[V]} head-on at least once by "
                       f"t = 80 s? " + HM.DEF.replace("vehicles U and W", "two vehicles U and W")))
    # M3
    P = sorted(HM.PAIRS, key=lambda p: (-cnt[p], p))[0]
    U, W = P
    C = next(v for v in "ABC" if v not in P)
    ms = HM.meetings(w, U, W)
    passesC = [(j, t) for j, t in w[C][1:] if t <= T]
    if ms:
        e = min(x[2] for x in ms)
        J = min(passesC, key=lambda jt: (abs(jt[1] - e), jt[1]))[0]
    else:
        J = passesC[1][0]
    Q.append(dict(fam="M3", form="choice", params=dict(U=U, W=W, C=C, J=J),
                  junctions=sorted(set((seg_js([P]) or [HB.path(w, "A")[1][0], HB.path(w, "A")[2][0]]) + [J])),
                  text=f"Consider the head-on meetings of {veh[U]} and {veh[W]} by t = 80 s. {HM.DEF} Let e be the "
                       f"time the earliest-ending such meeting ended. At time e, had {veh[C]} already passed junction "
                       f"{J}, i.e. is there a pass of {C} at {J} with 0 < t <= e? Possible values: \"yes\", \"no\", "
                       f"\"no_meeting\" ({U} and {W} did not meet head-on by 80 s)."))
    # RT
    best = None
    for v in "ABC":
        path = [(j, t) for j, t in w[v] if t <= T] + [next(((j, t) for j, t in w[v] if t > T), w[v][-1])]
        for i in range(len(path) - 2):
            Rset = sorted({path[i][0], path[i + 1][0], path[i + 2][0]})
            if len(Rset) < 3:
                continue
            key = (-entries(w[v], set(Rset)), -py_rt(w, v, set(Rset)), v, i)
            if best is None or key < best[0]:
                best = (key, v, Rset)
    _, V2, Rset = best
    Q.append(dict(fam="RT", form="range", params=dict(V=V2, R=Rset), junctions=Rset,
                  text=f"Let region R consist of junctions {', '.join(Rset)} and the directed road segments whose both "
                       f"ends are in R. During 0 <= t <= 80 s, how many seconds in total did {veh[V2]} spend driving on "
                       f"segments inside R? Time on a segment counts from the departure at one R junction to the "
                       f"arrival at the other (clipped to the window); time on any other segment does not count. The "
                       f"vehicle may enter and leave R several times. If it never drives inside R, the total is 0 (an "
                       f"event that always happens: answer may_not_happen = false)."))
    return Q, cnt


def label(m, km, q, sensors):
    Cc = HC.Checker(m, km, sensors, timeout_s=60)
    p = q["params"]
    if q["fam"] == "MW":
        raw, out = {}, {}
        for u in p["others"]:
            a, b = sorted((p["V"], u))
            rob = HC.robust_terms(m, [a, b], [T], [0])
            r = Cc.bool_q(HS.meet_count(m, a, b, T) >= 1, lambda x, u=u: py_mw(x, p["V"], u), rob)
            raw[u] = r
            st = {k: v["status"] for k, v in r.items()}
            ok = sorted(k for k, s in st.items() if s in ("robust", "boundary"))
            out[u] = None if "timeout" in st.values() else \
                "yes" if ok == ["yes"] else "no" if ok == ["no"] else "either" if ok == ["no", "yes"] else "none"
        return raw, None if None in out.values() else out
    if q["fam"] == "M3":
        enc = z_m3(m, p["U"], p["W"], p["C"], p["J"])
        rob = HC.robust_terms(m, [p["U"], p["W"], p["C"]], [T], [0])
        r = Cc.values(None, list(enc), lambda x: py_m3(x, p["U"], p["W"], p["C"], p["J"]), rob, enc=lambda e, v: enc[v])
        st = {k: v["status"] for k, v in r.items()}
        return r, None if "timeout" in st.values() else sorted(k for k, s in st.items() if s in ("robust", "boundary"))
    if q["fam"] == "RT":
        Rs = set(p["R"])
        r = Cc.range_q(z3.BoolVal(True), z_rt(m, p["V"], Rs), lambda x: float(py_rt(x, p["V"], Rs)), [], lo=0.0, hi=80.0)
        mn, mx = r["range"]["min"], r["range"]["max"]
        if mn["bound"] is None or mx["bound"] is None:
            return r, None
        return r, {"min": float(mn["witness_value"]), "max": float(mx["witness_value"]), "may_not_happen": False,
                   "never": False}
    raise ValueError(q["fam"])


def truth_of(q, w):
    p = q["params"]
    if q["fam"] == "MW":
        return {u: py_mw(w, p["V"], u) for u in p["others"]}
    if q["fam"] == "M3":
        return py_m3(w, p["U"], p["W"], p["C"], p["J"])
    return round(py_rt(w, p["V"], set(p["R"])), 3)


def build(seed):
    t0 = time.time()
    scn = G.world("D80", "T32", seed)[0]["scn"]
    w = gt_world(scn)
    m, km = HS.model_for(scn)
    allS = sorted(km)
    Qs, cnt = questions(scn, w)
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
    return {"seed": seed, "scn": scn, "items": items, "true_counts": cnt, "seconds": round(time.time() - t0, 1)}


def main():
    with ProcessPoolExecutor(4) as ex:
        res = list(ex.map(build, SEEDS))
    OUT.mkdir(parents=True, exist_ok=True)
    items = []
    for r in res:
        src = P.SETS / "meet/scenarios" / r["scn"]["scenario_id"]
        shutil.copytree(src, OUT / "scenarios" / r["scn"]["scenario_id"], dirs_exist_ok=True)
        items += r["items"]
        print(r["seed"], r["true_counts"], r["seconds"], "s", flush=True)
    (OUT / "items.json").write_text(json.dumps(items, indent=1, default=str) + "\n")
    (OUT / "build_log.json").write_text(json.dumps({
        "built": time.strftime("%F %T"), "scenes": {r["scn"]["scenario_id"]: r["seed"] for r in res},
        "code_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()},
        indent=1) + "\n")
    for it in items:
        print(it["item_id"], "params", json.dumps(it["params"]), "truth", json.dumps(it["truth"]), "allowed",
              json.dumps(it["allowed"]), "wit", it["witness_checks_ok"], it["n_witnesses"], it["label_seconds"], "s",
              "rm", it["sensors_removed"] if it["condition"] == "E2" else "")


if __name__ == "__main__":
    sys.exit(main())
