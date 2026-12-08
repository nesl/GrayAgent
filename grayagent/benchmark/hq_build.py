"""Build the HQ fixed-input exploration set (internal design notes). CPU only.

  python -m grayagent.benchmark.hq_build [--scenes 8] [--workers 8]

Scenes: grayagent.benchmark.gen.world("D80", "T32", seed) for seed = 170000, 170001, ...; the first N that generate and in which
some vehicle passes one junction at least twice in (0, 80] s (skips are recorded).
Questions per scene by fixed structural rules on the ground truth (never on any method's behaviour): RC, SQ, IV, DU,
PS, AT, plus MC on even-numbered scenes. Two evidence conditions per question: E1 = initial records + every sensor's
full log; E2 = E1 without the sensors at the question's junctions. Each condition is
labelled with grayagent/benchmark/hq_check.py (per value: robust / boundary / infeasible / timeout, 60 s per check; witnesses
re-checked with exact rationals against the plain-Python definitions below).

"Pass" = an arrival with 0 < t <= 80 (the t = 0 first plate sighting is not a pass). Position 0 of every vehicle in
the world model is that sighting, so all z3 encodings below range over positions k >= 1.
Output: data/sets/dev/scenarios/<sid>/{context,initial_observations,queryable_observations,ground_truth}.json,
data/sets/dev/items.json (questions, conditions, labels), data/sets/dev/build_log.json.
"""
from __future__ import annotations

from grayagent import paths as P

import argparse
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
from grayagent.benchmark import hq_check as HC
from grayagent.benchmark import hq_smt as HS

ROOT = P.REPO
OUT = P.SETS / "dev"
T, TAU_PS, SEED0 = 80.0, 40.0, 170000
R = HS.R
VEH = ("A", "B", "C")


# ----------------------------------------------------------------- plain-Python definitions (independent of z3)
def passes_w(w):
    return {v: [(j, t) for j, t in w[v] if 0 < t] for v in w}


def py_rc(w, V, J):
    return sum(1 for j, t in w[V][1:] if j == J and t <= T)


def _first(arr, J, after):
    """First arrival at J strictly after time `after`, by T; position 0 (the anchor sighting) is never a pass."""
    return min((t for j, t in arr[1:] if j == J and after < t <= T), default=None)


def py_seq3(w, V, X, Y):
    a = _first(w[V], X, 0)
    b = _first(w[V], Y, a) if a is not None else None
    c = _first(w[V], X, b) if b is not None else None
    return "yes" if c is not None else "no"


def py_seq2(w, V, X, Y):
    a = _first(w[V], X, 0)
    b = _first(w[V], Y, a) if a is not None else None
    return "yes" if b is not None else "no"


def py_iv(w, W, Z, V, X, Y):
    s = _first(w[V], X, 0)
    e = _first(w[V], Y, s) if s is not None else None
    if s is None or e is None:
        return "no"
    return "yes" if any(j == Z and s < t < e for j, t in w[W][1:]) else "no"


def py_du(w, V, X, Y):
    s = _first(w[V], X, 0)
    e = _first(w[V], Y, s) if s is not None else None
    return None if e is None else e - s


def py_at(w, V, J):
    return _first(w[V], J, 0)


def py_ps(w, V):
    return hq.segment_at(w, V, TAU_PS)


def py_or(w, U, J1, W, J2):
    a, b = _first(w[U], J1, 0), _first(w[W], J2, 0)
    if a is None or b is None:
        return "not_both"
    return "first_event" if a < b else "second_event" if a > b else "tie"


def py_mc(w):
    return hq.meet_count(w, "A", "B", T)


# ----------------------------------------------------------------- z3 encodings (positions k >= 1)
def at(m, v, k, J):
    return z3.And(m.act[v][k], m.x[v][k] == m.jid[J])


def z_rc(m, V, J):
    return z3.Sum([z3.If(z3.And(at(m, V, k, J), m.t[V][k] <= R(T)), 1, 0) for k in range(1, m.N[V] + 1)])


def chain(m, V, J, k0):
    """[(is_first, k)] over positions k > k0 (k >= 1): first arrival of V at J after position k0, with t <= T."""
    ks = list(range(max(k0 + 1, 1), m.N[V] + 1))
    c = [z3.And(at(m, V, k, J), m.t[V][k] <= R(T)) for k in ks]
    return [(z3.And(c[i], *[z3.Not(c[h]) for h in range(i)]), ks[i]) for i in range(len(c))]


def z_seq3(m, V, X, Y):
    n = m.N[V] + 1
    return z3.Or([z3.And(at(m, V, i, X), at(m, V, j, Y), at(m, V, k, X), m.t[V][k] <= R(T))
                  for i in range(1, n) for j in range(i + 1, n) for k in range(j + 1, n)] or [z3.BoolVal(False)])


def z_seq2(m, V, X, Y):
    n = m.N[V] + 1
    return z3.Or([z3.And(at(m, V, i, X), at(m, V, j, Y), m.t[V][j] <= R(T))
                  for i in range(1, n) for j in range(i + 1, n)] or [z3.BoolVal(False)])


def z_iv(m, W, Z, V, X, Y):
    opts = []
    for fs, ks in chain(m, V, X, 0):
        for fe, ke in chain(m, V, Y, ks):
            inside = z3.Or([z3.And(at(m, W, l, Z), m.t[W][l] > m.t[V][ks], m.t[W][l] < m.t[V][ke])
                            for l in range(1, m.N[W] + 1)])
            opts.append(z3.And(fs, fe, inside))
    return z3.Or(opts) if opts else z3.BoolVal(False)


def z_du(m, V, X, Y):
    has, val = [], R(0)
    for fs, ks in chain(m, V, X, 0):
        for fe, ke in chain(m, V, Y, ks):
            has.append(z3.And(fs, fe))
            val = z3.If(z3.And(fs, fe), m.t[V][ke] - m.t[V][ks], val)
    return (z3.Or(has) if has else z3.BoolVal(False)), val


def z_at(m, V, J):
    has, val = [], R(0)
    for fs, k in chain(m, V, J, 0):
        has.append(fs)
        val = z3.If(fs, m.t[V][k], val)
    return (z3.Or(has) if has else z3.BoolVal(False)), val


def z_ps(m, V):
    sa, sb = z3.Int(f"psA_{V}"), z3.Int(f"psB_{V}")
    cond = z3.Or([z3.And(m.act[V][k + 1], m.t[V][k] <= R(TAU_PS), m.t[V][k + 1] > R(TAU_PS),
                         sa == m.x[V][k], sb == m.x[V][k + 1]) for k in range(m.N[V])])
    return (sa, sb), cond


# ----------------------------------------------------------------- question selection (structural rules)
def path(w, v):
    return [(j, t) for j, t in w[v][1:] if t <= T]


def adjacency(ctx):
    nb = {}
    for s in ctx["map"]["segments"]:
        nb.setdefault(s["from"], set()).add(s["to"])
        nb.setdefault(s["to"], set()).add(s["from"])
    return nb


def removed_sensors(ctx, junctions):
    at_j = {}
    for s in ctx["sensors"]:
        at_j.setdefault(s["junction"], []).append(s["sensor_id"])
    rem = sorted(sid for j in junctions for sid in at_j.get(j, []))
    rule = "sensors at the question's junctions"
    if not rem:
        nb = adjacency(ctx)
        near = sorted({n for j in junctions for n in nb.get(j, ())} - set(junctions))
        rem = sorted(sid for j in near for sid in at_j.get(j, []))
        rule = "no sensor at the question's junctions: sensors at adjacent junctions"
    return rem, rule


def questions(scn, w, idx):
    ctx = scn["context"]
    veh = {v: f"vehicle {v} (plate {ctx['vehicles'][v]['plate']}, {ctx['vehicles'][v]['color']} "
              f"{ctx['vehicles'][v]['vehicle_type']})" for v in VEH}
    P = {v: path(w, v) for v in VEH}
    Q = []
    # RC
    cands = sorted(((py_rc(w, v, j), v, j) for v in VEH for j in {jj for jj, _ in P[v]}), key=lambda x: (-x[0], x[1], x[2]))
    _, V, J = cands[0]
    Q.append(dict(fam="RC", form="count", params=dict(V=V, J=J), junctions=[J],
                  text=f"How many times did {veh[V]} pass through junction {J} during 0 < t <= 80 s? "
                       f"(Every arrival at {J} in that window counts once; the first plate sighting at t = 0 does not count.)"))
    # SQ
    sq = None
    for v in VEH:
        arr = P[v]
        for i in range(len(arr)):
            for j in range(i + 1, len(arr)):
                if arr[j][0] == arr[i][0]:
                    continue
                if any(arr[k][0] == arr[i][0] for k in range(j + 1, len(arr))):
                    sq = (arr[i][0], arr[j][0])
                    break
            if sq:
                break
        if sq:
            break
    if sq:
        X, Y = sq
        Q.append(dict(fam="SQ", form="vehicle_set", kind="seq3", params=dict(X=X, Y=Y), junctions=[X, Y],
                      text=f"Which vehicles, during 0 < t <= 80 s, passed junction {X}, later passed junction {Y}, "
                           f"and after that passed junction {X} again?"))
    else:
        X, Y = P["A"][1][0], P["A"][3][0]
        Q.append(dict(fam="SQ", form="vehicle_set", kind="seq2", params=dict(X=X, Y=Y), junctions=[X, Y],
                      text=f"Which vehicles, during 0 < t <= 80 s, passed junction {X} and later passed junction {Y}?"))
    # IV
    iv = None
    for V in VEH:
        arr = P[V]
        for i in range(len(arr) - 2):
            X, Y = arr[i][0], arr[i + 2][0]
            s, e = py_at(w, V, X), None
            e = _first(w[V], Y, s) if s is not None else None
            if s is None or e is None or e - s < 10:
                continue
            ev = sorted((t, j, u) for u in VEH if u != V for j, t in P[u] if s < t < e)
            if ev:
                iv = (V, X, Y, ev[0][1])
                break
        if iv:
            break
    if not iv:
        V = "A"
        iv = (V, P[V][0][0], P[V][2][0], P[V][1][0])
    V, X, Y, Z = iv
    others = [u for u in VEH if u != V]
    Q.append(dict(fam="IV", form="vehicle_set", params=dict(V=V, X=X, Y=Y, Z=Z, others=others), junctions=[X, Y, Z],
                  text=f"Consider the time interval from the first time {veh[V]} passed junction {X} (0 < t <= 80 s) "
                       f"to the first time after that it passed junction {Y}. Which of the other vehicles "
                       f"({', '.join(others)}) passed junction {Z} strictly inside that interval?"))
    # DU
    X, Y = P["C"][1][0], P["C"][3][0]
    if X == Y:
        X, Y = P["C"][0][0], P["C"][3][0]
    Q.append(dict(fam="DU", form="range", params=dict(V="C", X=X, Y=Y), junctions=[X, Y],
                  text=f"How many seconds did {veh['C']} take from its first pass through junction {X} "
                       f"(0 < t <= 80 s) to its first pass through junction {Y} after that (also by t = 80 s)?"))
    # PS
    seg = py_ps(w, "B")
    Q.append(dict(fam="PS", form="segment_set", params=dict(V="B", tau=TAU_PS), junctions=seg.split(">"),
                  text=f"On which directed road segments could {veh['B']} be at time t = {TAU_PS:g} s? "
                       f"(A vehicle is on segment P>Q between its arrival at P and its next arrival at Q.)"))
    # AT
    J = P["A"][3][0]
    Q.append(dict(fam="AT", form="range", params=dict(V="A", J=J), junctions=[J],
                  text=f"At what time did {veh['A']} first pass through junction {J} during 0 < t <= 80 s?"))
    # OR: cross-vehicle order of two first passes; the pair of events (different vehicles, path positions 1-5) whose
    # true times are closest, with a gap of at least 1 s
    ev = [(v, j, t) for v in VEH for j, t in P[v][:5] if _first(w[v], j, 0) == t]
    pairs = sorted(((abs(a[2] - b[2]), a, b) for a in ev for b in ev if a[0] < b[0] and abs(a[2] - b[2]) >= 1.0),
                   key=lambda x: (x[0], x[1][:2], x[2][:2]))
    _, (U, J1, _), (W, J2, _) = pairs[0]
    Q.append(dict(fam="OR", form="choice", params=dict(U=U, J1=J1, W=W, J2=J2), junctions=sorted({J1, J2}),
                  text=f"Event 1 = the first time {veh[U]} passed junction {J1}; event 2 = the first time {veh[W]} "
                       f"passed junction {J2} (both counted only within 0 < t <= 80 s). Which happened first? "
                       "Possible values: \"first_event\" (event 1 strictly earlier), \"second_event\" (event 2 "
                       "strictly earlier), \"not_both\" (at least one of the two events did not happen by 80 s)."))
    # MC (labelled on every scene: the plan had even scenes only; extended because more questions were asked for)
    if True:
        segs = [(x, y) for x, y, a1, a2 in hq.segs(w["A"]) for u, v2, b1, b2 in hq.segs(w["B"])
                if (u, v2) == (y, x) and a1 < b2 and b1 < a2 and min(a2, b2) <= T]
        js = sorted({j for xy in segs for j in xy}) or [P["A"][1][0], P["A"][2][0]]
        Q.append(dict(fam="MC", form="count", params=dict(), junctions=js,
                      text=f"How many times did {veh['A']} and {veh['B']} meet head-on, by t = 80 s? Use this exact "
                           "definition: a meeting is a pair of traversals of the same road in opposite directions "
                           "(A drives X>Y during [a1, a2], B drives Y>X during [b1, b2]) whose time intervals overlap "
                           "(a1 < b2 and b1 < a2). Count it only if the meeting must already have happened by 80 s, "
                           "i.e. at least one of the two traversals ended by 80 s (min(a2, b2) <= 80). Vehicles may "
                           "change speed within a segment, so a meeting where both are still on the road at 80 s is "
                           "not counted."))
    return Q


# ----------------------------------------------------------------- labelling
def label(m, km, q, sensors):
    C = HC.Checker(m, km, sensors, timeout_s=60)
    p, f = q["params"], q["fam"]
    if f == "RC":
        rob = HC.robust_terms(m, [p["V"]], [T], [0])
        r = C.int_q(z_rc(m, p["V"], p["J"]), lambda x: py_rc(x, p["V"], p["J"]), rob, 6)
        return {"form": "count", "raw": r, "allowed": _int_allowed(r)}
    if f == "MC":
        rob = HC.robust_terms(m, ["A", "B"], [T], [0])
        r = C.int_q(HS.meet_count(m, "A", "B", T), py_mc, rob, 4)
        return {"form": "count", "raw": r, "allowed": _int_allowed(r)}
    if f == "OR":
        h1, t1 = z_at(m, p["U"], p["J1"])
        h2, t2 = z_at(m, p["W"], p["J2"])
        enc = {"first_event": z3.And(h1, h2, t1 < t2), "second_event": z3.And(h1, h2, t1 > t2),
               "not_both": z3.Not(z3.And(h1, h2))}
        rob = HC.robust_terms(m, [p["U"], p["W"]], [T], [0])
        r = C.values(None, list(enc), lambda x: py_or(x, p["U"], p["J1"], p["W"], p["J2"]), rob,
                     enc=lambda e, v: enc[v])
        st = {k: x["status"] for k, x in r.items()}
        return {"form": "choice", "raw": r, "allowed": None if "timeout" in st.values() else
                sorted(k for k, s_ in st.items() if s_ in ("robust", "boundary"))}
    if f in ("SQ", "IV"):
        out, raw = {}, {}
        vs = VEH if f == "SQ" else p["others"]
        for v in vs:
            if f == "SQ":
                e = (z_seq3 if q["kind"] == "seq3" else z_seq2)(m, v, p["X"], p["Y"])
                py = (lambda x, v=v: py_seq3(x, v, p["X"], p["Y"])) if q["kind"] == "seq3" else \
                     (lambda x, v=v: py_seq2(x, v, p["X"], p["Y"]))
                rob = HC.robust_terms(m, [v], [T], [0])
            else:
                e = z_iv(m, v, p["Z"], p["V"], p["X"], p["Y"])
                py = lambda x, v=v: py_iv(x, v, p["Z"], p["V"], p["X"], p["Y"])
                rob = HC.robust_terms(m, [v, p["V"]], [T], [0])
            r = C.bool_q(e, py, rob)
            raw[v] = r
            st = {k: x["status"] for k, x in r.items()}
            if "timeout" in st.values():
                out[v] = None
            else:
                ok = sorted(k for k, s in st.items() if s in ("robust", "boundary"))
                out[v] = "yes" if ok == ["yes"] else "no" if ok == ["no"] else "either" if ok == ["no", "yes"] else "none"
        return {"form": "vehicle_set", "raw": raw, "allowed": None if None in out.values() else out}
    if f in ("DU", "AT"):
        has, val = (z_du(m, p["V"], p["X"], p["Y"]) if f == "DU" else z_at(m, p["V"], p["J"]))
        py = (lambda x: py_du(x, p["V"], p["X"], p["Y"])) if f == "DU" else (lambda x: py_at(x, p["V"], p["J"]))
        r = C.range_q(has, val, py, [])
        mn, mx = r["range"]["min"], r["range"]["max"]
        ms = r["missing"]["status"]
        if ms == "timeout" or (mn["bound"] is None and mn["witness_value"] is not None) or \
                (mx["bound"] is None and mx["witness_value"] is not None):
            allowed = None
        else:
            f2 = lambda s: None if s is None else float(__import__("fractions").Fraction(s))  # noqa: E731
            lo, hi = f2(mn["witness_value"]), f2(mx["witness_value"])
            allowed = {"min": lo, "max": hi, "may_not_happen": ms in ("robust", "boundary"),
                       "never": lo is None and hi is None}
        return {"form": "range", "raw": r, "allowed": allowed}
    if f == "PS":
        pv, cond = z_ps(m, p["V"])
        rob = HC.robust_terms(m, [p["V"]], [TAU_PS], [0])
        r = C.set_q(pv, cond, lambda x: py_ps(x, p["V"]), rob, fmt=lambda v: f"{m.jname[v[0]]}>{m.jname[v[1]]}",
                    max_items=40)
        ok = r["enumeration"] == "complete" and all(x["status"] != "timeout" for x in r["values"].values())
        return {"form": "segment_set", "raw": r,
                "allowed": sorted(k for k, x in r["values"].items() if x["status"] in ("robust", "boundary")) if ok else None}
    raise ValueError(f)


def _int_allowed(r):
    st = {int(k): x["status"] for k, x in r["values"].items()}
    if "timeout" in st.values() or r["bounds"].get("max") is None or r["bounds"].get("min") is None:
        return None
    return sorted(k for k, s in st.items() if s in ("robust", "boundary"))


def witness_ok(lab):
    raw = lab["raw"]
    vals = []
    def walk(x):
        if isinstance(x, dict):
            if "witness" in x and x["witness"]:
                vals.append(x["witness"].get("matches", True) and x["witness"].get("verify_ext") == "ok")
            if "witness_value" in x and x.get("verify_ext") is not None:      # range end witnesses
                vals.append(x["verify_ext"] == "ok")
            for v in x.values():
                walk(v)
    walk(raw)
    return all(vals), len(vals)


def build_scene(job):
    idx, seed = job
    t0 = time.time()
    w0, why = G.world("D80", "T32", seed)
    if w0 is None:
        return {"seed": seed, "skipped": str(why)}
    scn = w0["scn"]
    w = gt_world(scn)
    if not any(py_rc(w, v, j) >= 2 for v in VEH for j in {jj for jj, _ in w[v][1:]}):
        return {"seed": seed, "skipped": "no repeated pass in (0, 80]"}
    m, km = HS.model_for(scn)
    allS = sorted(km)
    items = []
    for qi, q in enumerate(questions(scn, w, idx)):
        q["qid"] = f"{scn['scenario_id']}-{q['fam']}"
        rem, rule = removed_sensors(scn["context"], q["junctions"])
        truth = truth_of(q, w)
        for cond, ss in (("E1", allS), ("E2", [s for s in allS if s not in rem])):
            t1 = time.time()
            lab = label(m, km, q, ss)
            ok, nw = witness_ok(lab)
            items.append({"item_id": f"{q['qid']}-{cond}", "qid": q["qid"], "scenario_id": scn["scenario_id"],
                          "fam": q["fam"], "form": lab["form"], "question": q["text"], "params": q["params"],
                          "kind": q.get("kind"), "condition": cond, "sensors_included": ss,
                          "sensors_removed": [] if cond == "E1" else rem, "removal_rule": None if cond == "E1" else rule,
                          "in_run": q["fam"] != "MC",   # MC: no head-on meeting in any scene (all labels {0}); kept, not run
                          "truth": truth, "allowed": lab["allowed"], "witness_checks_ok": ok, "n_witnesses": nw,
                          "label_seconds": round(time.time() - t1, 1), "label_raw": lab["raw"]})
    return {"seed": seed, "idx": idx, "scn": scn, "items": items, "seconds": round(time.time() - t0, 1)}


def truth_of(q, w):
    p, f = q["params"], q["fam"]
    if f == "RC":
        return py_rc(w, p["V"], p["J"])
    if f == "MC":
        return py_mc(w)
    if f == "OR":
        return py_or(w, p["U"], p["J1"], p["W"], p["J2"])
    if f == "SQ":
        fn = py_seq3 if q["kind"] == "seq3" else py_seq2
        return {v: fn(w, v, p["X"], p["Y"]) for v in VEH}
    if f == "IV":
        return {v: py_iv(w, v, p["Z"], p["V"], p["X"], p["Y"]) for v in p["others"]}
    if f == "DU":
        d = py_du(w, p["V"], p["X"], p["Y"])
        return None if d is None else round(d, 3)
    if f == "AT":
        return py_at(w, p["V"], p["J"])
    if f == "PS":
        return py_ps(w, p["V"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenes", type=int, default=8)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--max-seeds", type=int, default=40)
    a = ap.parse_args()
    got, log, seed = [], [], SEED0
    with ProcessPoolExecutor(a.workers) as ex:
        while len(got) < a.scenes and seed < SEED0 + a.max_seeds:
            batch = list(range(seed, seed + a.workers))
            seed += a.workers
            for r in ex.map(build_scene, [(None, s) for s in batch]):
                log.append({k: v for k, v in r.items() if k not in ("scn", "items")})
                if "skipped" not in r:
                    got.append(r)
                print(r["seed"], r.get("skipped") or f"{len(r['items'])} items {r['seconds']} s", flush=True)
    got = sorted(got, key=lambda r: r["seed"])[: a.scenes]
    OUT.mkdir(parents=True, exist_ok=True)
    items = []
    for i, r in enumerate(got):
        scn = r["scn"]
        d = OUT / "scenarios" / scn["scenario_id"]
        d.mkdir(parents=True, exist_ok=True)
        for k in ("context", "initial_observations", "queryable_observations", "ground_truth"):
            (d / f"{k}.json").write_text(json.dumps(scn[k], indent=1) + "\n")
        items += r["items"]
    (OUT / "items.json").write_text(json.dumps(items, indent=1, default=str) + "\n")
    (OUT / "build_log.json").write_text(json.dumps({"built": time.strftime("%F %T"), "seed0": SEED0, "log": log,
                                                    "scenes": [r["scn"]["scenario_id"] for r in got],
                                                    "code_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                                                                  capture_output=True, text=True).stdout.strip()},
                                                   indent=1) + "\n")
    print("items", len(items), "unlabelled", sum(it["allowed"] is None for it in items),
          "witness failures", sum(not it["witness_checks_ok"] for it in items))


if __name__ == "__main__":
    sys.exit(main())
