"""Benchmark v1.1 candidate question types: ONE bounded CPU feasibility round on DEVELOPMENT worlds only (no model,
no GPU, no held-out world is read). Development analysis; nothing here is part of the Core Benchmark.

Pass criterion (fixed before running): for each proposal, label completion (every check decided, no z3 timeout, no
wall timeout, no error) >= 90 % under EACH evidence level E1, E0, P2 and P2q.

Worlds (80 s): single-vehicle dev worlds bv1_S T05 190000/190002/190003, BB 190000/190001/190002 and the 80 s prefixes
of the meeting dev worlds fz1_I T05 190500/190501, BB 190512/191407.

Evidence levels (each candidate is relabelled from scratch in its own subprocess; 300 s per check, 900 s wall):
  E1   all logs;  E0  t = 0 records only;
  P2   the two sensors with the most records in [0, 80] (full logs; same rule as alt_templates.py);
  P2q  the sensors at the question's junctions (sorted, at most 2), filled to 2 with the most-recorded other sensor.

Proposals and fixed candidate rules (hidden world + map geometry only; labels never used for selection):
  JFI  joint feasibility from identity / count ambiguity. Per world, non-plate sensors (appearance, presence, event,
       radar) sorted by id, their records in (0, 80] by time, the first 4 records. Record r at junction J, time t_r,
       true vehicle V. Partner W: the other vehicle with the same colour and type if the sensor is appearance_rgb and
       one exists, else the alphabetically first other vehicle. Window (a, b] = (t_r - 3, t_r + 3] clipped to (0, 80].
       c_i = 'vehicle X passed J at least once during a < t <= b' for X in sorted(V, W).
  JFT  joint feasibility from timing (same vehicle). Per world and vehicle V with >= 2 passes by 80 s: J1 = junction of
       V's 2nd pass at a non-road junction, tau = ceil(time of that pass) + 2. J2 = the junction (not a road node, not V's start, not J1)
       with d(s, J2) <= (tau - 1) v_max and min(d(s,J1) + d(J1,J2), d(s,J2) + d(J2,J1)) > (tau + 1) v_max with the
       largest d(s, J2) (ties by name); d = shortest directed path length. c1 = 'V passed J1 during 0 < t <= tau',
       c2 = 'V passed J2 during 0 < t <= tau'.
       JF answer (both): one of jointly_possible / each_possible_not_jointly / only_c1_possible / only_c2_possible /
       neither_possible, from 3 checks (c1, c2, c1 and c2).
  XS   exact vehicle set at a junction: same records as JFI, window (t_r - 8, t_r + 8]: 'Exactly which of A, B, C
       passed J during a < t <= b? List every set that is possible.' 8 checks (one per subset). Interesting = the
       allowed family is not the product of its per-vehicle marginals (per-element labels would lose information).
  MS   localized head-on meeting: per world and pair (AB, AC, BC): the segment X-Y of the pair's first true meeting
       by 80 s (hq_meet definition); with no meeting, the first segment of the first vehicle whose reverse the second
       vehicle also drives by 80 s, else the first vehicle's first segment. 'Did U and W meet head-on on the road
       between X and Y (either direction) with the meeting ending by 80 s?' yes / no: 2 checks.

  python -m grayagent.benchmark.ext.v11_feasibility
Writes v11/v11_feasibility.json (+ a printed summary).
"""
from __future__ import annotations

from grayagent import paths as P

import collections
import heapq
import itertools
import json
import math
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

B = P.WORK / "v11dev"   # outputs of this module's own main (development; not shipped)
ROOT = P.REPO
H = P.SETS
WORLDS = [("bv1_S", "MT_T05_190000_T80"), ("bv1_S", "MT_T05_190002_T80"), ("bv1_S", "MT_T05_190003_T80"),
          ("bv1_S", "MT_BB_190000_T80"), ("bv1_S", "MT_BB_190001_T80"), ("bv1_S", "MT_BB_190002_T80"),
          ("fz1_I", "MT_T05_190500_T80"), ("fz1_I", "MT_T05_190501_T80"), ("fz1_I", "MT_BB_190512_T80"),
          ("fz1_I", "MT_BB_191407_T80")]
HELD_OUT = ("190100", "190101", "190103", "190104", "190505", "190506", "191414", "191427")
assert not any(h in sid for _, sid in WORLDS for h in HELD_OUT)
WALL, CHECK_S, T = 900, 300, 80.0
EVS = ("E1", "E0", "P2", "P2q")
EVS_X = ("E2", "E2n", "S40", "S40q")      # exploratory deployment levels (added after the first run, not part of the pass criterion)


def scene(st, sid):
    d = H / st / "scenarios" / sid
    return {k: json.loads((d / f"{k}.json").read_text()) for k in ("context", "initial_observations",
                                                                  "queryable_observations", "ground_truth")}


def gtw(scn):
    return {v: [(a["junction"], float(a["time"])) for a in tr["arrivals"]]
            for v, tr in scn["ground_truth"]["trajectories"].items()}


# ------------------------------------------------------------------ candidates (fixed rules, see docstring)
def dists(ctx):
    g = collections.defaultdict(list)
    for s in ctx["map"]["segments"]:
        g[s["from"]].append((s["to"], float(s["length_m"])))

    def from_(src):
        d, pq = {src: 0.0}, [(0.0, src)]
        while pq:
            x, u = heapq.heappop(pq)
            if x > d.get(u, 1e18):
                continue
            for v, L in g[u]:
                if x + L < d.get(v, 1e18):
                    d[v] = x + L
                    heapq.heappush(pq, (x + L, v))
        return d
    return from_


def records_nonplate(scn):
    prof = {s["sensor_id"]: s for s in scn["context"]["sensors"]}
    out = []
    for sid in sorted(scn["ground_truth"]["sensor_logs"]):
        if prof[sid]["profile"] == "lpr_rgb":
            continue
        for r in sorted(scn["ground_truth"]["sensor_logs"][sid], key=lambda r: r["time"]):
            if 0 < r["time"] <= T and r.get("true_vehicle"):
                out.append((sid, prof[sid], r))
    return out


def candidates():
    out = []
    for st, sid in WORLDS:
        scn = scene(st, sid)
        ctx, gw = scn["context"], gtw(scn)
        veh = ctx["vehicles"]
        road = set(ctx["map"].get("road_nodes", ()))
        recs = records_nonplate(scn)[:4]
        for s_id, sen, r in recs:
            V, J, tr = r["true_vehicle"], sen["junction"], float(r["time"])
            twins = [w for w in sorted(veh) if w != V and sen["profile"] == "appearance_rgb"
                     and (veh[w].get("color"), veh[w].get("vehicle_type")) == (veh[V].get("color"), veh[V].get("vehicle_type"))]
            W = twins[0] if twins else next(w for w in sorted(veh) if w != V)
            a, b = max(0.0, round(tr - 3, 1)), min(T, round(tr + 3, 1))
            U1, U2 = sorted((V, W))
            out.append(dict(kind="JFI", set=st, sid=sid, src=f"{s_id}@{tr}", qj=[J],
                            c1=dict(V=U1, J=J, a=a, b=b), c2=dict(V=U2, J=J, a=a, b=b),
                            truth_vehicle=V, twin=bool(twins)))
            a8, b8 = max(0.0, round(tr - 8, 1)), min(T, round(tr + 8, 1))
            out.append(dict(kind="XS", set=st, sid=sid, src=f"{s_id}@{tr}", qj=[J], J=J, a=a8, b=b8))
        dfrom = dists(ctx)
        vmax = float(ctx["motion_assumptions"]["v_max_mps"])
        for V in sorted(gw):
            ps = [(j, t) for j, t in gw[V][1:] if 0 < t <= T and j not in road]
            if len(ps) < 2:
                continue
            s0 = gw[V][0][0]
            J1, t1 = ps[1]
            tau = float(math.ceil(t1) + 2)
            d0 = dfrom(s0)
            d1 = dfrom(J1)
            best = None
            for J2 in sorted(ctx["map"]["junctions"]):
                if J2 in road or J2 in (s0, J1) or J2 not in d0:
                    continue
                d2 = dfrom(J2)
                both = min(d0.get(J1, 1e18) + d1.get(J2, 1e18), d0[J2] + d2.get(J1, 1e18))
                if d0[J2] <= (tau - 1) * vmax and both > (tau + 1) * vmax:
                    if best is None or d0[J2] > best[0]:
                        best = (d0[J2], J2)
            if best is None:
                continue
            out.append(dict(kind="JFT", set=st, sid=sid, src=f"{V} 2nd pass {J1}@{t1}", qj=[J1, best[1]],
                            c1=dict(V=V, J=J1, a=0.0, b=tau), c2=dict(V=V, J=best[1], a=0.0, b=tau)))
        segs = lambda a: [(x[0], y[0], x[1], y[1]) for x, y in zip(a, a[1:])]  # noqa: E731
        for U, W in (("A", "B"), ("A", "C"), ("B", "C")):
            ms = [(x, y, min(a2, b2)) for x, y, a1, a2 in segs(gw[U]) for u, v, b1, b2 in segs(gw[W])
                  if (u, v) == (y, x) and a1 < b2 and b1 < a2 and min(a2, b2) <= T]
            if ms:
                X, Y, _ = min(ms, key=lambda m: m[2])
                met = True
            else:
                su = [(x, y) for x, y, a1, a2 in segs(gw[U]) if a1 < T]
                sw = {(x, y) for x, y, b1, b2 in segs(gw[W]) if b1 < T}
                X, Y = next(((x, y) for x, y in su if (y, x) in sw), su[0])
                met = False
            out.append(dict(kind="MS", set=st, sid=sid, src=f"{U}{W} {X}-{Y}", qj=[X, Y], U=U, W=W, X=X, Y=Y,
                            truth_met=met))
    return out


def evid(c, which):
    scn = scene(c["set"], c["sid"])
    Tq = float(c.get("T", T))
    if which == "E1":
        return None
    if which == "E0":
        return []
    cnt = collections.Counter(o["sensor_id"] for o in scn["queryable_observations"] if o.get("time", 0) <= Tq)
    top = [s for s, _ in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))]
    if which in ("E2", "E2n"):
        ctx = scn["context"]
        if which == "E2":
            from grayagent.benchmark import build as BLD
            rem, _ = BLD.rings_removed(ctx, c["qj"])
        else:
            nb = {s["to"] for s in ctx["map"]["segments"] if s["from"] in c["qj"]} | \
                 {s["from"] for s in ctx["map"]["segments"] if s["to"] in c["qj"]}
            rem = [s["sensor_id"] for s in ctx["sensors"] if s["junction"] in nb - set(c["qj"])]
        return [[s["sensor_id"], 0.0, Tq] for s in ctx["sensors"] if s["sensor_id"] not in set(rem)]
    if which in ("S40", "S40q"):     # simulated sparse deployment: start LPRs + a fixed 40 % of the other sensors
        import random
        ctx = scn["context"]
        starts = {tr["arrivals"][0]["junction"] for tr in scn["ground_truth"]["trajectories"].values()}
        keep = sorted(s["sensor_id"] for s in ctx["sensors"] if s["junction"] in starts)
        rest = sorted(s["sensor_id"] for s in ctx["sensors"] if s["sensor_id"] not in set(keep))
        keep += random.Random(f"v11-s40-{c['sid']}").sample(rest, round(0.4 * len(rest)))
        if which == "S40q":
            keep += [s["sensor_id"] for s in ctx["sensors"] if s["junction"] in set(c["qj"])]
        return [[s, 0.0, Tq] for s in sorted(set(keep))]
    if which == "P2":
        sel = top[:2]
    else:
        at = sorted(s["sensor_id"] for s in scn["context"]["sensors"] if s["junction"] in set(c["qj"]))[:2]
        sel = at + [s for s in top if s not in at][: 2 - len(at)]
    return [[s, 0.0, Tq] for s in sel]


# ------------------------------------------------------------------ one labelling job (subprocess)
def one(spec_json, out):
    spec = json.loads(spec_json)
    os.environ["MT_SET"] = spec["set"]
    import z3
    from grayagent.benchmark import build as BLD
    from grayagent.scoring import hq_active_score as AS; from grayagent.benchmark import hq_build as HB; from grayagent.benchmark import hq_check as HC; from grayagent.benchmark import hq_smt as HS
    scn = scene(spec["set"], spec["sid"])
    Tq = float(spec.get("T", T))
    scn.update(scenario_id=spec["sid"], t_now=Tq, never_observable=[], notes="")
    BLD.set_window(Tq)
    t0 = time.time()
    if spec["windows"] is None:
        m, km = HS.model_for(scn)
    else:
        ks = AS.keys_of(scn, [], [tuple(w) for w in spec["windows"]])
        m = HS.Model(scn, list(ks))
        km = {f"{k[0]}@{k[1]:g}-{k[2]:g}": k for k in ks}
    t_model = time.time() - t0
    C = HC.Checker(m, km, sorted(km), timeout_s=CHECK_S)
    R = HC.R

    def P(V, J, a, b):
        return z3.Or([z3.And(HB.at(m, V, k, J), m.t[V][k] > R(a), m.t[V][k] <= R(b)) for k in range(1, m.N[V] + 1)]
                     or [z3.BoolVal(False)])

    def pyP(w, V, J, a, b):
        return any(j == J and Fraction(str(a)) < Fraction(t) <= Fraction(str(b)) for j, t in w[V][1:])

    t1 = time.time()
    st, wit, wbad = {}, [], []

    def run(name, e, pyv, claimed):
        s, md = C.status(e, [])
        st[name] = "possible" if s in ("robust", "boundary") else "impossible" if s == "infeasible" else "timeout"
        if md is not None:
            wv = C.witness(md, pyv, claimed)
            wit.append(bool(wv["matches"] and wv["verify_ext"] == "ok"))
            if not wit[-1]:
                wbad.append({"check": name, **{k: str(v)[:300] for k, v in wv.items()}})
    if spec["kind"] in ("JFI", "JFT"):
        c1, c2 = spec["c1"], spec["c2"]
        e1, e2 = P(c1["V"], c1["J"], c1["a"], c1["b"]), P(c2["V"], c2["J"], c2["a"], c2["b"])
        f1 = lambda w: pyP(w, c1["V"], c1["J"], c1["a"], c1["b"])  # noqa: E731
        f2 = lambda w: pyP(w, c2["V"], c2["J"], c2["a"], c2["b"])  # noqa: E731
        run("c1", e1, f1, True)
        run("c2", e2, f2, True)
        run("both", z3.And(e1, e2), lambda w: f1(w) and f2(w), True)
        if "timeout" in st.values():
            label = None
        elif st["both"] == "possible":
            label = "jointly_possible"
        elif st["c1"] == st["c2"] == "possible":
            label = "each_possible_not_jointly"
        elif st["c1"] == "possible":
            label = "only_c1_possible"
        elif st["c2"] == "possible":
            label = "only_c2_possible"
        else:
            label = "neither_possible"
    elif spec["kind"] == "XS":
        vs = sorted(m.reg)
        es = {v: P(v, spec["J"], spec["a"], spec["b"]) for v in vs}
        for n in range(len(vs) + 1):
            for sub in itertools.combinations(vs, n):
                e = z3.And([es[v] if v in sub else z3.Not(es[v]) for v in vs])
                run("".join(sub) or "none", e,
                    lambda w: "".join(v for v in vs if pyP(w, v, spec["J"], spec["a"], spec["b"])) or "none",
                    "".join(sub) or "none")
        label = None if "timeout" in st.values() else sorted(k for k, x in st.items() if x == "possible")
    else:
        U, W, X, Y = spec["U"], spec["W"], spec["X"], spec["Y"]
        terms = []
        for k in range(m.N[U]):
            for l in range(m.N[W]):
                terms.append(z3.And(m.act[U][k + 1], m.act[W][l + 1],
                                    z3.Or(z3.And(m.x[U][k] == m.jid[X], m.x[U][k + 1] == m.jid[Y]),
                                          z3.And(m.x[U][k] == m.jid[Y], m.x[U][k + 1] == m.jid[X])),
                                    m.x[U][k] == m.x[W][l + 1], m.x[U][k + 1] == m.x[W][l],
                                    m.t[U][k] < m.t[W][l + 1], m.t[W][l] < m.t[U][k + 1],
                                    z3.Or(m.t[U][k + 1] <= R(Tq), m.t[W][l + 1] <= R(Tq))))
        met = z3.Or(terms) if terms else z3.BoolVal(False)

        def pym(w):
            sg = lambda a: [(x[0], y[0], x[1], y[1]) for x, y in zip(a, a[1:])]  # noqa: E731
            return "yes" if any({x, y} == {X, Y} and (u, v) == (y, x) and a1 < b2 and b1 < a2 and min(a2, b2) <= Tq
                                for x, y, a1, a2 in sg(w[U]) for u, v, b1, b2 in sg(w[W])) else "no"
        run("yes", met, pym, "yes")
        run("no", z3.Not(met), pym, "no")
        label = None if "timeout" in st.values() else sorted(k for k, x in st.items() if x == "possible")
    res = {"status": "timeout" if label is None else "ok", "label": label, "checks_status": st,
           "label_seconds": round(time.time() - t1, 1), "model_seconds": round(t_model, 1), "check_s": C.log,
           "witness_ok": all(wit), "n_witness": len(wit), "witness_bad": wbad, "N": dict(m.N), "n_keys": len(km)}
    Path(out).write_text(json.dumps(res, default=str))


def runjob(spec):
    tmp = B / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    out = tmp / f"{spec['kind']}_{spec['sid']}_{abs(hash(json.dumps(spec, sort_keys=True)))}_{spec['ev']}.json"
    t0 = time.time()
    try:
        p = subprocess.run(["nice", "-n", "15", sys.executable, "-m", "grayagent.benchmark.ext.v11_feasibility", "one", json.dumps(spec), str(out)],
                           env=P.subprocess_env(MT_SET=spec["set"]), timeout=WALL, capture_output=True, text=True)
        r = json.loads(out.read_text()) if p.returncode == 0 and out.exists() else {"status": "error", "err": p.stderr[-600:]}
    except subprocess.TimeoutExpired:
        r = {"status": "wall_timeout"}
    r["wall"] = round(time.time() - t0, 1)
    row = dict(spec, **r)
    print(row["kind"], row["sid"], row["src"], row["ev"], row["status"], row.get("label"), row["wall"], flush=True)
    return row


def main():
    kinds = sys.argv[1].split(",") if len(sys.argv) > 1 else ["JFI", "JFT", "XS", "MS"]
    evs = sys.argv[2].split(",") if len(sys.argv) > 2 else list(EVS) + list(EVS_X)
    cs = [c for c in candidates() if c["kind"] in kinds]
    if "MS300" in kinds:     # same pair / segment as MS (chosen on the 80 s prefix), question window 300 s
        cs += [dict(c, kind="MS300", sid=c["sid"].replace("_T80", "_T300"), T=300.0) for c in candidates()
               if c["kind"] == "MS" and c["set"] == "fz1_I"]
    print(collections.Counter(c["kind"] for c in cs), flush=True)
    jobs = [dict(c, ev=e, windows=evid(c, e)) for c in cs for e in evs if not (e in ("E2n", "S40q") and c["kind"] not in ("JFI", "XS"))
            and not (e in ("E2", "E2n", "S40q") and c["kind"] in ("MS", "MS300"))]
    t0 = time.time()
    with ThreadPoolExecutor(16) as ex:
        rows = list(ex.map(runjob, jobs))
    outp = B / "v11_feasibility.json"
    old = json.loads(outp.read_text()) if outp.exists() else []
    keep = [r for r in old if not (r["kind"] in kinds and r["ev"] in evs)]
    outp.write_text(json.dumps(keep + rows, indent=1, default=str))
    print("wall total", round(time.time() - t0, 1))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "one":
        one(sys.argv[2], sys.argv[3])
    else:
        main()
