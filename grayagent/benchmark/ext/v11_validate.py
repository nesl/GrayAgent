"""Benchmark v1.1 dev validation (round 2) for JFI, XS and MS (80 s): sparse deployments. DEVELOPMENT worlds only,
CPU only, no model. Rules below were fixed before the run.

Deployment rules (applied to the scene by rule; never chosen per candidate from its label). qj = the question's
junctions (JFI / XS: J; MS: X, Y). LPR = lpr_rgb (plate readers). Initial t = 0 plate records are always present.
  D1  J+1        sensors at qj + the single most-recorded other sensor of the world (ties by id)
  D2  J-only     sensors at qj only
  D3  ring-np    plate-free sensors (not LPR) at qj and at the 1-hop neighbours of qj
  D4  twin-np    every sensor except LPRs at junctions that a look-alike vehicle (same colour and type as another
                 vehicle) passes in (0, 80] in the hidden world
  D5  no-plate   every non-LPR sensor
Evidence levels inside a deployment D (sensor set S_D, full logs):
  REF  all of S_D (the reference label of the deployment)
  E0   t = 0 records only
  P2   the two sensors of S_D with the most records in [0, 80]
  Mk   prefixes of size k = 1..min(5, |S_D|) of S_D ordered by (hop distance to qj, -records, id); the smallest prefix
       whose label equals REF is the prefix-sufficient set M (found by this fixed order; NOT proven minimal)
Classes (as v1.0): A = E0 label == REF; B = E0 != REF and M exists (|M| <= 5); U = neither (not proven).
Core case in REF: JFI each_possible_not_jointly; XS possible-set family not a product of per-vehicle marginals;
MS both yes and no possible.
Candidates: JFI and XS on every non-plate record in (0, 80] of the 10 dev worlds (rules as v11_feasibility.py);
MS: the 30 v11_feasibility candidates + every further true 80 s meeting segment.
Pass criterion (fixed before running): per (type, deployment), labels complete (all checks decided) for >= 90 % of
candidates at each of REF, E0, P2; 300 s per check; a label taking > 900 s counts as not complete.
One subprocess per (candidate, deployment): one WorldSMT with the keys of S_D, evidence chosen by assumptions
(the reuse path of grayagent/benchmark/smt.py); subprocess wall cap 2400 s.

  python -m grayagent.benchmark.ext.v11_validate
"""
from __future__ import annotations

from grayagent import paths as P

import collections
import itertools
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

B = P.WORK / "v11dev"   # outputs of this module's own main (development; not shipped)
from grayagent.benchmark.ext import v11_feasibility as F  # noqa: E402

ROOT, T, CHECK_S, LABEL_WALL, PROC_WALL = F.ROOT, 80.0, 300, 900, 2400
DEPS = ("D1", "D2", "D3", "D4", "D5")


def candidates():
    out = []
    for st, sid in F.WORLDS:
        scn = F.scene(st, sid)
        veh = scn["context"]["vehicles"]
        for s_id, sen, r in F.records_nonplate(scn):
            V, J, tr = r["true_vehicle"], sen["junction"], float(r["time"])
            twins = [w for w in sorted(veh) if w != V and sen["profile"] == "appearance_rgb"
                     and (veh[w].get("color"), veh[w].get("vehicle_type")) == (veh[V].get("color"), veh[V].get("vehicle_type"))]
            W = twins[0] if twins else next(w for w in sorted(veh) if w != V)
            a, b = max(0.0, round(tr - 3, 1)), min(T, round(tr + 3, 1))
            U1, U2 = sorted((V, W))
            out.append(dict(kind="JFI", set=st, sid=sid, src=f"{s_id}@{tr}", qj=[J], twin=bool(twins),
                            c1=dict(V=U1, J=J, a=a, b=b), c2=dict(V=U2, J=J, a=a, b=b)))
            out.append(dict(kind="XS", set=st, sid=sid, src=f"{s_id}@{tr}", qj=[J], J=J, twin=bool(twins),
                            a=max(0.0, round(tr - 8, 1)), b=min(T, round(tr + 8, 1))))
    ms = [c for c in F.candidates() if c["kind"] == "MS"]
    seen = {(c["sid"], c["U"], c["W"], frozenset((c["X"], c["Y"]))) for c in ms}
    for st, sid in F.WORLDS:
        gw = F.gtw(F.scene(st, sid))
        sg = lambda a: [(x[0], y[0], x[1], y[1]) for x, y in zip(a, a[1:])]  # noqa: E731
        for U, W in (("A", "B"), ("A", "C"), ("B", "C")):
            for x, y, a1, a2 in sg(gw[U]):
                for u, v, b1, b2 in sg(gw[W]):
                    if (u, v) == (y, x) and a1 < b2 and b1 < a2 and min(a2, b2) <= T:
                        k = (sid, U, W, frozenset((x, y)))
                        if k not in seen:
                            seen.add(k)
                            ms.append(dict(kind="MS", set=st, sid=sid, src=f"{U}{W} {x}-{y}", qj=[x, y], U=U, W=W,
                                           X=x, Y=y, truth_met=True))
    return out + ms


def deployment(c, dep):
    scn = F.scene(c["set"], c["sid"])
    ctx, gw = scn["context"], F.gtw(scn)
    sens = ctx["sensors"]
    qj = set(c["qj"])
    cnt = collections.Counter(o["sensor_id"] for o in scn["queryable_observations"] if o.get("time", 0) <= T)
    nb = {s["to"] for s in ctx["map"]["segments"] if s["from"] in qj} | {s["from"] for s in ctx["map"]["segments"] if s["to"] in qj}
    lpr = lambda s: s["profile"] == "lpr_rgb"  # noqa: E731
    if dep == "D1":
        S = [s["sensor_id"] for s in sens if s["junction"] in qj]
        rest = sorted((s["sensor_id"] for s in sens if s["sensor_id"] not in S), key=lambda x: (-cnt[x], x))
        S += rest[:1]
    elif dep == "D2":
        S = [s["sensor_id"] for s in sens if s["junction"] in qj]
    elif dep == "D3":
        S = [s["sensor_id"] for s in sens if not lpr(s) and s["junction"] in qj | nb]
    elif dep == "D4":
        veh = ctx["vehicles"]
        look = [v for v in veh if any(w != v and (veh[w].get("color"), veh[w].get("vehicle_type")) ==
                                      (veh[v].get("color"), veh[v].get("vehicle_type")) for w in veh)]
        route = {j for v in look for j, t in gw[v] if 0 < t <= T}
        S = [s["sensor_id"] for s in sens if not (lpr(s) and s["junction"] in route)]
    else:
        S = [s["sensor_id"] for s in sens if not lpr(s)]
    S = sorted(set(S))
    # hop distance (undirected) from qj
    adj = collections.defaultdict(set)
    for s in ctx["map"]["segments"]:
        adj[s["from"]].add(s["to"])
        adj[s["to"]].add(s["from"])
    dist, fr, d = {j: 0 for j in qj}, set(qj), 0
    while fr:
        d += 1
        fr = {n for j in fr for n in adj[j]} - set(dist)
        for n in fr:
            dist[n] = d
    jn = {s["sensor_id"]: s["junction"] for s in sens}
    order = sorted(S, key=lambda x: (dist.get(jn[x], 99), -cnt[x], x))
    ev = {"REF": S, "E0": [], "P2": sorted(S, key=lambda x: (-cnt[x], x))[:2]}
    for k in range(1, min(5, len(S)) + 1):
        ev[f"M{k}"] = order[:k]
    return S, ev


def one(spec_json, out):
    spec = json.loads(spec_json)
    os.environ["MT_SET"] = spec["set"]
    import z3
    from grayagent.benchmark import build as BLD
    from grayagent.benchmark import hq_build as HB; from grayagent.benchmark import hq_check as HC; from grayagent.benchmark import hq_smt as HS
    scn = F.scene(spec["set"], spec["sid"])
    scn.update(scenario_id=spec["sid"], t_now=T, never_observable=[], notes="")
    BLD.set_window(T)
    t0 = time.time()
    km = {s: (s, 0.0, T) for s in spec["S"]}
    m = HS.Model(scn, list(km.values()))
    t_model = time.time() - t0
    R = HC.R

    def P(V, J, a, b):
        return z3.Or([z3.And(HB.at(m, V, k, J), m.t[V][k] > R(a), m.t[V][k] <= R(b)) for k in range(1, m.N[V] + 1)]
                     or [z3.BoolVal(False)])

    def pyP(w, V, J, a, b):
        return any(j == J and Fraction(str(a)) < Fraction(t) <= Fraction(str(b)) for j, t in w[V][1:])

    if spec["kind"] == "JFI":
        c1, c2 = spec["c1"], spec["c2"]
        e1, e2 = P(c1["V"], c1["J"], c1["a"], c1["b"]), P(c2["V"], c2["J"], c2["a"], c2["b"])
        f1 = lambda w: pyP(w, c1["V"], c1["J"], c1["a"], c1["b"])  # noqa: E731
        f2 = lambda w: pyP(w, c2["V"], c2["J"], c2["a"], c2["b"])  # noqa: E731
        checks = [("c1", e1, f1, True), ("c2", e2, f2, True), ("both", z3.And(e1, e2), lambda w: f1(w) and f2(w), True)]
    elif spec["kind"] == "XS":
        vs = sorted(m.reg)
        es = {v: P(v, spec["J"], spec["a"], spec["b"]) for v in vs}
        name = lambda w: "".join(v for v in vs if pyP(w, v, spec["J"], spec["a"], spec["b"])) or "none"  # noqa: E731
        checks = [("".join(sub) or "none", z3.And([es[v] if v in sub else z3.Not(es[v]) for v in vs]), name,
                   "".join(sub) or "none") for n in range(len(vs) + 1) for sub in itertools.combinations(vs, n)]
    else:
        U, W, X, Y = spec["U"], spec["W"], spec["X"], spec["Y"]
        terms = [z3.And(m.act[U][k + 1], m.act[W][l + 1],
                        z3.Or(z3.And(m.x[U][k] == m.jid[X], m.x[U][k + 1] == m.jid[Y]),
                              z3.And(m.x[U][k] == m.jid[Y], m.x[U][k + 1] == m.jid[X])),
                        m.x[U][k] == m.x[W][l + 1], m.x[U][k + 1] == m.x[W][l],
                        m.t[U][k] < m.t[W][l + 1], m.t[W][l] < m.t[U][k + 1],
                        z3.Or(m.t[U][k + 1] <= R(T), m.t[W][l + 1] <= R(T)))
                 for k in range(m.N[U]) for l in range(m.N[W])]
        met = z3.Or(terms) if terms else z3.BoolVal(False)

        def pym(w):
            sg = lambda a: [(x[0], y[0], x[1], y[1]) for x, y in zip(a, a[1:])]  # noqa: E731
            return "yes" if any({x, y} == {X, Y} and (u, v) == (y, x) and a1 < b2 and b1 < a2 and min(a2, b2) <= T
                                for x, y, a1, a2 in sg(w[U]) for u, v, b1, b2 in sg(w[W])) else "no"
        checks = [("yes", met, pym, "yes"), ("no", z3.Not(met), pym, "no")]

    res = {"model_seconds": round(t_model, 1), "N": dict(m.N), "levels": {}}
    done = {}
    for lev, ss in spec["ev"].items():
        key = tuple(sorted(ss))
        if key in done:
            res["levels"][lev] = dict(res["levels"][done[key]], same_as=done[key])
            continue
        done[key] = lev
        C = HC.Checker(m, km, list(ss), timeout_s=CHECK_S)
        t1 = time.time()
        st, wit, wbad = {}, 0, []
        for nm, e, pyv, claimed in checks:
            s, md = C.status(e, [])
            st[nm] = "possible" if s in ("robust", "boundary") else "impossible" if s == "infeasible" else "unknown"
            if md is not None:
                wv = C.witness(md, pyv, claimed)
                wit += 1
                if not (wv["matches"] and wv["verify_ext"] == "ok"):
                    wbad.append(nm)
        sec = time.time() - t1
        if "unknown" in st.values() or sec > LABEL_WALL:
            label = None
        elif spec["kind"] == "JFI":
            label = ("jointly_possible" if st["both"] == "possible" else "each_possible_not_jointly"
                     if st["c1"] == st["c2"] == "possible" else "only_c1_possible" if st["c1"] == "possible"
                     else "only_c2_possible" if st["c2"] == "possible" else "neither_possible")
        else:
            label = sorted(k for k, x in st.items() if x == "possible")
        res["levels"][lev] = {"label": label, "status": st, "seconds": round(sec, 1), "n_witness": wit,
                              "witness_bad": wbad, "check_s": C.log}
    Path(out).write_text(json.dumps(res, default=str))


def runjob(spec):
    tmp = B / "tmp2"
    tmp.mkdir(parents=True, exist_ok=True)
    out = tmp / f"{spec['kind']}_{spec['dep']}_{abs(hash(json.dumps(spec, sort_keys=True)))}.json"
    t0 = time.time()
    try:
        p = subprocess.run(["nice", "-n", "15", sys.executable, "-m", "grayagent.benchmark.ext.v11_validate", "one", json.dumps(spec), str(out)],
                           env=P.subprocess_env(MT_SET=spec["set"]), timeout=PROC_WALL, capture_output=True, text=True)
        r = json.loads(out.read_text()) if p.returncode == 0 and out.exists() else {"error": p.stderr[-600:]}
    except subprocess.TimeoutExpired:
        r = {"error": "process wall cap"}
    r["wall"] = round(time.time() - t0, 1)
    row = dict(spec, **r)
    lv = row.get("levels", {})
    print(row["kind"], row["dep"], row["sid"], row["src"], len(spec["S"]), row["wall"],
          {k: (v["label"] if not isinstance(v["label"], list) else "/".join(v["label"])) for k, v in lv.items()} or row.get("error"),
          flush=True)
    return row


def main():
    kinds = sys.argv[1].split(",") if len(sys.argv) > 1 else ["JFI", "XS", "MS"]
    cs = [c for c in candidates() if c["kind"] in kinds]
    print(collections.Counter(c["kind"] for c in cs), flush=True)
    jobs = []
    for c in cs:
        for d in DEPS:
            S, ev = deployment(c, d)
            if not S:
                continue
            jobs.append(dict(c, dep=d, S=S, ev=ev))
    print(len(jobs), "jobs", flush=True)
    t0 = time.time()
    with ThreadPoolExecutor(16) as ex:
        rows = list(ex.map(runjob, jobs))
    outp = B / "v11_validate.json"
    old = json.loads(outp.read_text()) if outp.exists() else []
    outp.write_text(json.dumps([r for r in old if r["kind"] not in kinds] + rows, indent=1, default=str))
    print("wall total", round(time.time() - t0, 1))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "one":
        one(sys.argv[2], sys.argv[3])
    else:
        main()
