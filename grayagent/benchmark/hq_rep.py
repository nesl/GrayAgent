"""HQ round 3: single-vehicle repetition and event composition (internal design notes).

  python -m grayagent.benchmark.hq_rep

Scenes: the 8 dev scenes of data/sets/dev. "Pass" = an arrival with 0 < t <= 80 (the t = 0 plate sighting is
not a pass); "first", "second" = in time order. Families (selection on the ground truth only):
  FS  gap between V's first and second pass of J. (V, J): among pairs with >= 2 true passes, the earliest second
      pass, ties by vehicle letter. Range; may_not_happen = the second pass may not exist.
  YX  passes of X strictly after V's first pass of Y (and <= 80); 0 if V never passes Y. V, X as FS; Y = the first
      junction V passes between its first and second pass of X. Count set.
  RS  junctions V passed at least twice. V = the vehicle with the most repeated junctions (ties by letter). All 32
      junctions are candidates; must / may / (unlisted = in no consistent world).
  DJ  number of distinct junctions V passed at least once. V as RS. Count set.
E2 removes the sensors at: FS J; YX X, Y; RS and DJ the junctions V passes at least twice in the ground truth
(fallback to adjacent junctions as hq_build). Output: data/sets/rep/.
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

from grayagent.benchmark import hq_build as HB
from grayagent.benchmark import hq_check as HC
from grayagent.benchmark import hq_smt as HS
from grayagent.benchmark.stqa.stage_a import gt_world

ROOT = P.REPO
DEV = P.SETS / "dev"
OUT = P.SETS / "rep"
T, R = 80.0, HS.R
CAP_DJ = 16


def passes(w, V):
    return [(j, t) for j, t in w[V][1:] if t <= T]


def py_fs(w, V, J):
    a = HB._first(w[V], J, 0)
    b = HB._first(w[V], J, a) if a is not None else None
    return None if b is None else b - a


def py_yx(w, V, X, Y):
    a = HB._first(w[V], Y, 0)
    return 0 if a is None else sum(1 for j, t in w[V][1:] if j == X and a < t <= T)


def py_rs(w, V, j):
    return "yes" if HB.py_rc(w, V, j) >= 2 else "no"


def py_dj(w, V):
    return len({j for j, t in passes(w, V)})


def z_yx(m, V, X, Y):
    tot = z3.IntVal(0)
    for fs, ks in HB.chain(m, V, Y, 0):
        cnt = z3.Sum([z3.If(z3.And(HB.at(m, V, p, X), m.t[V][p] > m.t[V][ks], m.t[V][p] <= R(T)), 1, 0)
                      for p in range(1, m.N[V] + 1)])
        tot = z3.If(fs, cnt, tot)
    return tot


def z_dj(m, V):
    return z3.Sum([z3.If(z3.Or([z3.And(HB.at(m, V, k, j), m.t[V][k] <= R(T)) for k in range(1, m.N[V] + 1)]), 1, 0)
                   for j in sorted(m.jid)])


def questions(scn, w):
    ctx = scn["context"]
    veh = {v: f"vehicle {v} (plate {ctx['vehicles'][v]['plate']}, {ctx['vehicles'][v]['color']} "
              f"{ctx['vehicles'][v]['vehicle_type']})" for v in "ABC"}
    rep = []
    for v in "ABC":
        for j in sorted({j for j, _ in passes(w, v)}):
            ts = sorted(t for jj, t in passes(w, v) if jj == j)
            if len(ts) >= 2:
                rep.append((ts[1], v, j))
    _, V, J = sorted(rep)[0]
    first, second = sorted(t for j, t in passes(w, V) if j == J)[:2]
    Y = next(j for j, t in passes(w, V) if first < t < second and j != J)
    nrep = {v: sum(1 for j in {j for j, _ in passes(w, v)} if HB.py_rc(w, v, j) >= 2) for v in "ABC"}
    V2 = sorted("ABC", key=lambda v: (-nrep[v], v))[0]
    rj = sorted(j for j in {j for j, _ in passes(w, V2)} if HB.py_rc(w, V2, j) >= 2)
    note = ("A pass is an arrival with 0 < t <= 80 s; the first plate sighting at t = 0 is not a pass. 'First' and "
            "'second' are in time order.")
    return [
        dict(fam="FS", form="range", params=dict(V=V, J=J), junctions=[J],
             text=f"How many seconds passed between the first and the second time {veh[V]} passed junction {J}? {note} "
                  f"If the second pass did not happen by 80 s, the event did not happen (use may_not_happen)."),
        dict(fam="YX", form="count", params=dict(V=V, X=J, Y=Y), junctions=[J, Y],
             text=f"After the first time {veh[V]} passed junction {Y}, how many times did it pass junction {J} "
                  f"(passes at times strictly after that first pass of {Y}, up to 80 s)? {note} If it never passed "
                  f"{Y} by 80 s, the answer is 0."),
        dict(fam="RS", form="junction_set", params=dict(V=V2), junctions=rj,
             text=f"Which junctions did {veh[V2]} pass at least twice during 0 < t <= 80 s? {note} Every junction of "
                  f"the map is a candidate."),
        dict(fam="DJ", form="count", params=dict(V=V2), junctions=rj,
             text=f"How many different junctions did {veh[V2]} pass at least once during 0 < t <= 80 s? {note} "
                  f"(A junction passed several times counts once.)"),
    ]


def label(m, km, q, sensors):
    C = HC.Checker(m, km, sensors, timeout_s=60)
    p, f = q["params"], q["fam"]
    rob = HC.robust_terms(m, [p["V"]], [T], [0])
    if f == "FS":
        has, val = HB.z_du(m, p["V"], p["J"], p["J"])
        r = C.range_q(has, val, lambda x: py_fs(x, p["V"], p["J"]), [])
        mn, mx, ms = r["range"]["min"], r["range"]["max"], r["missing"]["status"]
        if ms == "timeout" or (mn["bound"] is None and mn["witness_value"] is not None) or \
                (mx["bound"] is None and mx["witness_value"] is not None):
            return r, None
        f2 = lambda s: None if s is None else float(s)  # noqa: E731
        lo, hi = f2(mn["witness_value"]), f2(mx["witness_value"])
        return r, {"min": lo, "max": hi, "may_not_happen": ms in ("robust", "boundary"), "never": lo is None}
    if f == "YX":
        r = C.int_q(z_yx(m, p["V"], p["X"], p["Y"]), lambda x: py_yx(x, p["V"], p["X"], p["Y"]), rob, 8)
        return r, HB._int_allowed(r)
    if f == "DJ":
        r = C.int_q(z_dj(m, p["V"]), lambda x: py_dj(x, p["V"]), rob, CAP_DJ)
        return r, HB._int_allowed(r)
    if f == "RS":
        raw, out = {}, {}
        for j in sorted(m.jid):
            r = C.bool_q(HB.z_rc(m, p["V"], j) >= 2, lambda x, j=j: py_rs(x, p["V"], j), rob)
            raw[j] = r
            st = {k: v["status"] for k, v in r.items()}
            ok = sorted(k for k, s in st.items() if s in ("robust", "boundary"))
            out[j] = None if "timeout" in st.values() else \
                "yes" if ok == ["yes"] else "no" if ok == ["no"] else "either" if ok == ["no", "yes"] else "none"
        return raw, None if None in out.values() else out
    raise ValueError(f)


def truth_of(q, w, m):
    p = q["params"]
    if q["fam"] == "FS":
        d = py_fs(w, p["V"], p["J"])
        return None if d is None else round(d, 3)
    if q["fam"] == "YX":
        return py_yx(w, p["V"], p["X"], p["Y"])
    if q["fam"] == "RS":
        return {j: py_rs(w, p["V"], j) for j in sorted(m.jid)}
    return py_dj(w, p["V"])


def build(sid):
    t0 = time.time()
    d = DEV / "scenarios" / sid
    scn = {k: json.loads((d / f"{k}.json").read_text()) for k in
           ("context", "initial_observations", "queryable_observations", "ground_truth")}
    scn["scenario_id"] = sid
    w = gt_world(scn)
    m, km = HS.model_for(scn)
    allS = sorted(km)
    items = []
    for q in questions(scn, w):
        q["qid"] = f"{sid}-{q['fam']}"
        rem, rule = HB.removed_sensors(scn["context"], q["junctions"])
        for cond, ss in (("E1", allS), ("E2", [s for s in allS if s not in rem])):
            t1 = time.time()
            raw, allowed = label(m, km, q, ss)
            ok, nw = HB.witness_ok({"raw": raw})
            items.append({"item_id": f"{q['qid']}-{cond}", "qid": q["qid"], "scenario_id": sid, "fam": q["fam"],
                          "form": q["form"], "question": q["text"], "params": q["params"], "condition": cond,
                          "in_run": True, "sensors_included": ss, "sensors_removed": [] if cond == "E1" else rem,
                          "removal_rule": rule if cond == "E2" else None, "truth": truth_of(q, w, m),
                          "allowed": allowed, "witness_checks_ok": ok, "n_witnesses": nw,
                          "label_seconds": round(time.time() - t1, 1), "label_raw": raw})
            print(sid, q["fam"], cond, round(time.time() - t1, 1), "s", flush=True)
    return {"sid": sid, "items": items, "seconds": round(time.time() - t0, 1)}


def main():
    sids = json.loads((DEV / "build_log.json").read_text())["scenes"]
    with ProcessPoolExecutor(8) as ex:
        res = list(ex.map(build, sids))
    OUT.mkdir(parents=True, exist_ok=True)
    items = []
    for r in res:
        shutil.copytree(DEV / "scenarios" / r["sid"], OUT / "scenarios" / r["sid"], dirs_exist_ok=True)
        items += r["items"]
    (OUT / "items.json").write_text(json.dumps(items, indent=1, default=str) + "\n")
    (OUT / "build_log.json").write_text(json.dumps({
        "built": time.strftime("%F %T"), "scenes": sids, "seconds": {r["sid"]: r["seconds"] for r in res},
        "code_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()},
        indent=1) + "\n")
    for it in items:
        a = it["allowed"]
        if it["form"] == "junction_set" and a:
            a = {k: v for k, v in a.items() if v != "no"}
        t = it["truth"]
        if it["form"] == "junction_set":
            t = [k for k, v in t.items() if v == "yes"]
        print(it["item_id"], json.dumps(it["params"]), "truth", json.dumps(t), "allowed", json.dumps(a), "wit",
              it["witness_checks_ok"], it["n_witnesses"], it["label_seconds"], "s rm",
              it["sensors_removed"] if it["condition"] == "E2" else "")


if __name__ == "__main__":
    sys.exit(main())
