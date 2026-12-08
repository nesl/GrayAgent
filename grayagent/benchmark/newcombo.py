"""New combination question groups G1-G3 on the T05 act8 scenes (internal design notes).
CPU only, offline, no model calls. Existing modules are imported, not modified.

  python -m grayagent.benchmark.newcombo [secs]

Every label: a FRESH z3 world model (lab.model -> hq_smt.Model) of the stated evidence version, hq_check.Checker
(per-check timeout 60 s; 'timeout' -> label None = unknown, never 'cannot be determined'). Every allowed value has a
witness world re-checked by verify_ext and by a plain-Python value (lab.witness_summary counts them). Counts: the
labeller's int_q / value list only searches up to its cap, so a separate exact-semantics check that 'count >= cap+1' is
INFEASIBLE is run; if it is not infeasible (or times out) the label is None.

Selection rules (hidden world only, fixed before labelling) are in the functions sel_g1 / sel_g3 / g2_questions.
"""
from __future__ import annotations

from grayagent import paths as P

import copy
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, TimeoutError as FT
from pathlib import Path

import z3

from grayagent.benchmark.stqa.stage_a import gt_world
from grayagent.benchmark import hq_build as HB
from grayagent.benchmark import hq_check as HC
from grayagent.benchmark import hq_rep as HR
from grayagent.benchmark import rubric_lab as L

HERE = P.WORK / "newcombo"   # legacy outputs of this module's own main (not used by the benchmark build)
T, R = 80.0, L.R
SCENES = sorted(p.name for p in (L.ACT / "scenarios").iterdir()) if (L.ACT / "scenarios").exists() else []  # legacy set (not shipped)
CAP_RC, CAP_YX, CAP_DJ, CAP_G1, CAP_G3 = 6, 8, HR.CAP_DJ, 6, 8
NOTE = "A pass is an arrival with 0 < t <= 80 s; the first plate sighting at t = 0 is not a pass."


# ----------------------------------------------------------------- evidence versions
def lpr_sensors(scn):
    return sorted(s["sensor_id"] for s in scn["context"]["sensors"] if s["profile"] == "lpr_rgb")


def sensors_at(scn, juncs):
    return sorted(s["sensor_id"] for s in scn["context"]["sensors"] if s["junction"] in set(juncs))


def base_sensors(scn, base, juncs):
    if base == "E1":
        return L.all_sensors(scn), "E1: complete [0,80] logs of all sensors"
    if base == "E0":
        return [], "E0: initial t=0 plate records only"
    if base == "LPR":
        return lpr_sensors(scn), "plate cameras only (complete logs of the lpr_rgb sensors)"
    if base == "E2":
        rem, rule = HB.removed_sensors(scn["context"], juncs)
        return [s for s in L.all_sensors(scn) if s not in rem], f"E2: all sensors except {rem} ({rule})"
    raise ValueError(base)


def plate_version(scn, ver, juncs):
    """full | noplate_all (plate deleted from every log record; t=0 anchors kept) | noplate_atJ (plate deleted only
    from records of sensors at the question junctions)."""
    if ver == "full":
        return scn, "plates kept"
    s = copy.deepcopy(scn)
    only = None if ver == "noplate_all" else set(sensors_at(scn, juncs))
    n = 0
    for r in s["queryable_observations"]:
        if "plate" in r and (only is None or r["sensor_id"] in only):
            r.pop("plate")
            n += 1
    return s, (f"plate deleted from {n} log records" + ("" if only is None else f" of sensors {sorted(only)}"))


# ----------------------------------------------------------------- python values (hidden world / witness worlds)
def first(w, v, j, after=0):
    return HB._first(w[v], j, after)


def referent_py(w, J):
    fs = {v: first(w, v, J) for v in "ABC"}
    hs = [v for v in "ABC" if fs[v] is not None]
    if not hs:
        return "no_vehicle"
    tmin = min(fs[v] for v in hs)
    win = [v for v in hs if fs[v] == tmin]
    return "tie" if len(win) > 1 else win[0]


def g1_py(w, J, K):
    x = referent_py(w, J)
    return x if x in ("tie", "no_vehicle") else HB.py_rc(w, x, K)


def g3_py(w, V, X, Y):
    a = first(w, V, Y)
    b = first(w, V, Y, a) if a is not None else None
    if b is None:
        return "not_twice"
    return sum(1 for j, t in w[V][1:] if j == X and a < t < b)


def dj_py(w, V, road):
    return len({j for j, t in w[V][1:] if t <= T and j not in road})


# ----------------------------------------------------------------- z3 encodings (fresh, per model)
def referent_z(m, J):
    at = {v: HB.z_at(m, v, J) for v in "ABC"}
    ref = {v: z3.And(at[v][0], *[z3.Or(z3.Not(at[u][0]), at[u][1] > at[v][1]) for u in "ABC" if u != v])
           for v in "ABC"}
    ties = []
    for u, v in (("A", "B"), ("A", "C"), ("B", "C")):
        o = ({"A", "B", "C"} - {u, v}).pop()
        ties.append(z3.And(at[u][0], at[v][0], at[u][1] == at[v][1], z3.Or(z3.Not(at[o][0]), at[o][1] >= at[u][1])))
    return ref, z3.Or(ties), z3.And([z3.Not(at[v][0]) for v in "ABC"])


def g1_enc(m, J, K, cap):
    ref, tie, none = referent_z(m, J)
    rc = {v: HB.z_rc(m, v, K) for v in "ABC"}
    enc = {n: z3.Or([z3.And(ref[v], rc[v] == n) for v in "ABC"]) for n in range(cap + 1)}
    enc.update(tie=tie, no_vehicle=none)
    over = z3.Or([z3.And(ref[v], rc[v] >= cap + 1) for v in "ABC"])
    return enc, over


def g3_enc(m, V, X, Y, cap):
    cases = []
    for fs, ka in HB.chain(m, V, Y, 0):
        for fs2, kb in HB.chain(m, V, Y, ka):
            cnt = z3.Sum([z3.If(z3.And(HB.at(m, V, p, X), m.t[V][p] > m.t[V][ka], m.t[V][p] < m.t[V][kb]), 1, 0)
                          for p in range(1, m.N[V] + 1)])
            cases.append((z3.And(fs, fs2), cnt))
    enc = {n: z3.Or([z3.And(c, k == n) for c, k in cases] or [z3.BoolVal(False)]) for n in range(cap + 1)}
    enc["not_twice"] = z3.Not(z3.Or([c for c, _ in cases] or [z3.BoolVal(False)]))
    over = z3.Or([z3.And(c, k >= cap + 1) for c, k in cases] or [z3.BoolVal(False)])
    return enc, over


def dj_z(m, V, road):
    return z3.Sum([z3.If(z3.Or([z3.And(HB.at(m, V, k, j), m.t[V][k] <= R(T)) for k in range(1, m.N[V] + 1)]), 1, 0)
                   for j in sorted(m.jid) if j not in road])


# ----------------------------------------------------------------- labelling
def cap_status(C, over):
    st, _ = C.status(over, [])          # exact semantics, no robustness margin: plain feasibility
    return st


def label(job):
    scn0 = L.load(job["scene"])
    w = gt_world(scn0)
    juncs = job["juncs"]
    sensors, ev_text = base_sensors(scn0, job["base"], juncs)
    scn, pv_text = plate_version(scn0, job.get("plate", "full"), juncs)
    m, km = L.model(scn, sensors)
    C = HC.Checker(m, km, list(km), timeout_s=60)
    q, p = job["q"], job["params"]
    road = set(m.ctx["map"].get("road_nodes", ()))
    t0 = time.time()
    cap = over = None
    if q in ("RC", "YX", "DJ"):
        V = p["V"]
        rob = HC.robust_terms(m, [V], [T], [0])
        if q == "RC":
            expr, py, cap = HB.z_rc(m, V, p["J"]), (lambda x: HB.py_rc(x, V, p["J"])), CAP_RC
        elif q == "YX":
            expr, py, cap = HR.z_yx(m, V, p["X"], p["Y"]), (lambda x: HR.py_yx(x, V, p["X"], p["Y"])), CAP_YX
        else:
            expr, py, cap = dj_z(m, V, road), (lambda x: dj_py(x, V, road)), CAP_DJ
        raw = C.int_q(expr, py, rob, cap)
        allowed = HB._int_allowed(raw)
        over = expr >= cap + 1
    else:
        rob = HC.robust_terms(m, ["A", "B", "C"] if q in ("G1", "REF") else [p["V"]], [T], [0])
        if q == "G1":
            enc, over = g1_enc(m, p["J"], p["K"], CAP_G1)
            py, cap = (lambda x: g1_py(x, p["J"], p["K"])), CAP_G1
        elif q == "REF":
            ref, tie, none = referent_z(m, p["J"])
            enc, py = dict(ref, tie=tie, no_vehicle=none), (lambda x: referent_py(x, p["J"]))
        elif q == "G3":
            enc, over = g3_enc(m, p["V"], p["X"], p["Y"], CAP_G3)
            py, cap = (lambda x: g3_py(x, p["V"], p["X"], p["Y"])), CAP_G3
        else:
            raise ValueError(q)
        raw = C.values(None, list(enc), py, rob, enc=lambda e, v: enc[v])
        st = {k: v["status"] for k, v in raw.items()}
        allowed = None if "timeout" in st.values() else \
            sorted((k for k, s in st.items() if s in ("robust", "boundary")), key=lambda k: (isinstance(k, str), str(k).zfill(3)))
    cap_res = None
    if over is not None:
        cs = cap_status(C, over)
        cap_res = {"cap": cap, "cap_plus_1_status": cs, "closed": cs == "infeasible"}
        if cs != "infeasible":
            allowed = None
    truth = {"RC": lambda: HB.py_rc(w, p["V"], p["J"]), "YX": lambda: HR.py_yx(w, p["V"], p["X"], p["Y"]),
             "DJ": lambda: dj_py(w, p["V"], road), "G1": lambda: g1_py(w, p["J"], p["K"]),
             "REF": lambda: referent_py(w, p["J"]), "G3": lambda: g3_py(w, p["V"], p["X"], p["Y"])}[q]()
    ws = L.witness_summary(raw)
    return {**{k: job[k] for k in ("group", "scene", "q", "params", "base")}, "plate": job.get("plate", "full"),
            "evidence": ev_text + "; " + pv_text, "n_sensors_full_log": len(sensors), "allowed": allowed,
            "truth": truth, "truth_in_allowed": None if allowed is None else truth in allowed,
            "label_seconds": round(time.time() - t0, 2), **ws, "cap_check": cap_res,
            "statuses": {str(k): v["status"] for k, v in raw.get("values", raw).items()}
            if isinstance(raw, dict) else None}


def safe(job):
    try:
        return label(job)
    except Exception as e:                                          # recorded, never hidden
        return {**{k: job[k] for k in ("group", "scene", "q", "params", "base")}, "plate": job.get("plate", "full"),
                "allowed": None, "error": f"{type(e).__name__}: {e}"[:300]}


# ----------------------------------------------------------------- selection rules (hidden world only)
def passes(w, v):
    return [(j, t) for j, t in w[v][1:] if t <= T]


def sel_g1(scn, w):
    """J: among junctions first-passed by >= 2 vehicles in (0, 80], the one whose two earliest first passes are closest
    in time (ties by junction id) - the IR rule. Referent X* = earliest; runner-up U = second earliest.
    K: the junction (passed by X* or U) with the largest |RC(X*, K) - RC(U, K)| in the hidden world, ties by junction
    id; if every difference is 0, K = the junction with the largest RC(X*, K) (ties by id)."""
    cand = []
    for j in sorted({j for v in "ABC" for j, _ in passes(w, v)}):
        fs = sorted((first(w, v, j), v) for v in "ABC" if first(w, v, j) is not None)
        if len(fs) >= 2:
            cand.append((fs[1][0] - fs[0][0], j, fs[0][1], fs[1][1]))
    if not cand:
        return None
    _, J, X, U = min(cand)
    ks = sorted({j for v in (X, U) for j, _ in passes(w, v)})
    K = min(ks, key=lambda k: (-abs(HB.py_rc(w, X, k) - HB.py_rc(w, U, k)), -HB.py_rc(w, X, k), k))
    return dict(J=J, K=K, X_true=X, runner_up=U)


def sel_g3(scn, w):
    """(V, Y): among (vehicle, junction) pairs with >= 2 hidden-world passes, the earliest second pass (ties by vehicle
    letter, then junction) - the FS rule. X: the first junction other than Y that V passes strictly between its first
    and second pass of Y (the YX rule mirrored); skip the scene if there is none."""
    rep = []
    for v in "ABC":
        for j in sorted({j for j, _ in passes(w, v)}):
            ts = sorted(t for jj, t in passes(w, v) if jj == j)
            if len(ts) >= 2:
                rep.append((ts[1], v, j))
    if not rep:
        return None
    _, V, Y = sorted(rep)[0]
    a, b = sorted(t for j, t in passes(w, V) if j == Y)[:2]
    X = next((j for j, t in passes(w, V) if a < t < b and j != Y), None)
    return None if X is None else dict(V=V, X=X, Y=Y)


def g2_questions(scn, w):
    """RC(V, J) for every vehicle V and every junction J that has a plate camera or that V passes in the hidden world
    (road nodes excluded); DJ(V) for every vehicle; YX for the act8 YX items of this scene and the G3 (V, X, Y)."""
    road = set(scn["context"]["map"].get("road_nodes", ()))
    lprj = {s["junction"] for s in scn["context"]["sensors"] if s["profile"] == "lpr_rgb"}
    out = []
    for v in "ABC":
        for j in sorted((lprj | {j for j, _ in passes(w, v)}) - road):
            out.append(("RC", dict(V=v, J=j), [j]))
        out.append(("DJ", dict(V=v), []))
    yx = {(x["params"]["V"], x["params"]["X"], x["params"]["Y"]) for x in L.ITEMS.values()
          if x["fam"] == "YX" and x["scenario_id"] == scn["scenario_id"]}
    g3 = sel_g3(scn, w)
    if g3:
        yx.add((g3["V"], g3["X"], g3["Y"]))
    for V, X, Y in sorted(yx):
        for v in "ABC":                                    # the same YX asked of every vehicle (B is the control)
            out.append(("YX", dict(V=v, X=X, Y=Y), [X, Y]))
    return out


def jobs_all():
    jobs, sel = [], {}
    for sid in SCENES:
        scn = L.load(sid)
        w = gt_world(scn)
        g1, g3 = sel_g1(scn, w), sel_g3(scn, w)
        sel[sid] = {"G1": g1, "G3": g3}
        for base in ("E1", "E2", "E0"):
            if g1:
                pj = dict(J=g1["J"], K=g1["K"])
                jobs.append(dict(group="G1", scene=sid, q="G1", params=pj, base=base, juncs=[g1["J"], g1["K"]]))
                jobs.append(dict(group="G1", scene=sid, q="REF", params=dict(J=g1["J"]), base=base,
                                 juncs=[g1["J"], g1["K"]]))
                for v in "ABC":
                    jobs.append(dict(group="G1", scene=sid, q="RC", params=dict(V=v, J=g1["K"]), base=base,
                                     juncs=[g1["J"], g1["K"]]))
            if g3:
                jobs.append(dict(group="G3", scene=sid, q="G3", params=g3, base=base, juncs=[g3["X"], g3["Y"]]))
                jobs.append(dict(group="G3", scene=sid, q="YX", params=g3, base=base, juncs=[g3["X"], g3["Y"]]))
        for q, p, jj in g2_questions(scn, w):
            vers = [("E1", "full"), ("E1", "noplate_all"), ("LPR", "full"), ("LPR", "noplate_all")]
            if q != "DJ":
                vers += [("E1", "noplate_atJ"), ("LPR", "noplate_atJ"), ("E2", "full"), ("E2", "noplate_all")]
            for base, pv in vers:
                jobs.append(dict(group="G2", scene=sid, q=q, params=p, base=base, plate=pv, juncs=jj))
    return jobs, sel


def main():
    lim = float(sys.argv[1]) if len(sys.argv) > 1 else 1800
    jobs, sel = jobs_all()
    print("jobs", len(jobs), flush=True)
    out, t_end = [], time.time() + lim
    with ProcessPoolExecutor(16) as ex:
        futs = [(j, ex.submit(safe, j)) for j in jobs]
        for j, f in futs:
            try:
                out.append(f.result(timeout=max(1, t_end - time.time())))
            except FT:
                out.append({**{k: j[k] for k in ("group", "scene", "q", "params", "base")},
                            "plate": j.get("plate", "full"), "allowed": None, "error": "not finished in time box"})
        ex.shutdown(wait=False, cancel_futures=True)
    (HERE / "labels_raw.json").write_text(json.dumps({"selection": sel, "labels": out}, indent=1, default=str))
    print("done", len(out), sum(1 for r in out if r.get("error")), flush=True)




# ----------------------------------------------------------------- assembly (labels_raw.json -> results.json)
def qtext(q, p, scn):
    c = scn["context"]["vehicles"]
    vd = lambda v: f"vehicle {v} (plate {c[v]['plate']}, {c[v]['color']} {c[v]['vehicle_type']})"  # noqa: E731
    if q == "G1":
        return (f"Let X be the vehicle whose first pass of junction {p['J']} (during 0 < t <= 80 s) came earliest among "
                f"all vehicles. How many times did X pass junction {p['K']} during 0 < t <= 80 s? Possible values: a "
                f"count, \"tie\" (two or more vehicles share the earliest first pass of {p['J']}, so X is not defined), "
                f"\"no_vehicle\" (no vehicle passed {p['J']} by 80 s). Which vehicle X is may itself be uncertain; the "
                f"answer set covers every consistent world. {NOTE}")
    if q == "REF":
        return f"Which vehicle made the earliest first pass of junction {p['J']} (A, B, C, tie, no_vehicle)? {NOTE}"
    if q == "RC":
        return f"How many times did {vd(p['V'])} pass junction {p['J']} during 0 < t <= 80 s? {NOTE}"
    if q == "DJ":
        return (f"How many different junctions did {vd(p['V'])} pass at least once during 0 < t <= 80 s? {NOTE} "
                f"(A junction passed several times counts once.)")
    if q == "YX":
        return (f"After the first time {vd(p['V'])} passed junction {p['Y']}, how many times did it pass junction "
                f"{p['X']} (passes at times strictly after that first pass of {p['Y']}, up to 80 s)? {NOTE} If it never "
                f"passed {p['Y']} by 80 s, the answer is 0.")
    if q == "G3":
        return (f"How many times did {vd(p['V'])} pass junction {p['X']} strictly between its first and its second "
                f"pass of junction {p['Y']}? {NOTE} If it did not pass {p['Y']} twice by 80 s, answer \"not_twice\".")
    raise ValueError(q)


def assemble():
    d = json.loads((HERE / "labels_raw.json").read_text())
    sel, labs = d["selection"], d["labels"]
    key = lambda r: (r["group"], r["scene"], r["q"], json.dumps(r["params"], sort_keys=True), r["base"], r["plate"])  # noqa
    ix = {key(r): r for r in labs}
    scns = {s: L.load(s) for s in SCENES}
    get = lambda g, s, q, p, b, pv="full": ix.get((g, s, q, json.dumps(p, sort_keys=True), b, pv))  # noqa: E731
    inst = lambda r: None if r is None else {k: r.get(k) for k in (  # noqa: E731
        "evidence", "allowed", "truth", "truth_in_allowed", "label_seconds", "witness_worlds_checked",
        "witness_checks_failed", "cap_check", "error")}
    res = {"rules": {"G1": sel_g1.__doc__, "G3": sel_g3.__doc__, "G2": g2_questions.__doc__},
           "selection": sel, "G1": [], "G2": {}, "G3": []}
    # G1
    for s in SCENES:
        g = sel[s]["G1"]
        if not g:
            continue
        p = dict(J=g["J"], K=g["K"])
        for b in ("E1", "E2", "E0"):
            g1, ref = get("G1", s, "G1", p, b), get("G1", s, "REF", dict(J=g["J"]), b)
            rc = {v: get("G1", s, "RC", dict(V=v, J=g["K"]), b) for v in "ABC"}
            row = {"scene": s, "evidence_base": b, "question": qtext("G1", p, scns[s]), "params": p,
                   "true_referent": g["X_true"], "G1": inst(g1), "referent": inst(ref),
                   "named_RC": {v: inst(rc[v]) for v in "ABC"}}
            ga, ra = g1 and g1["allowed"], ref and ref["allowed"]
            if ga is not None and ra is not None and all(rc[v] and rc[v]["allowed"] is not None for v in "ABC"):
                union = set(x for x in ra if x in ("tie", "no_vehicle"))
                for v in ra:
                    if v in "ABC":
                        union |= set(rc[v]["allowed"])
                ints = sorted(x for x in ga if isinstance(x, int))
                row["compare"] = {
                    "named_RC_of_true_referent": rc[g["X_true"]]["allowed"],
                    "G1_counts": ints,
                    "G1_differs_from_true_referent_RC": ints != rc[g["X_true"]]["allowed"]
                    or any(isinstance(x, str) for x in ga),
                    "union_of_named_RC_over_possible_referents": sorted(union, key=lambda k: (isinstance(k, str), str(k))),
                    "G1_strictly_narrower_than_union (joint feasibility)": set(ga) < union,
                    "G1_equals_union": set(ga) == union}
            res["G1"].append(row)
    # G2: plate-only removal pairs
    pairs = []
    for r in labs:
        if r["group"] != "G2" or r["plate"] == "full":
            continue
        f = get("G2", r["scene"], r["q"], r["params"], r["base"], "full")
        a0, a1 = f and f["allowed"], r["allowed"]
        st = "unknown" if a0 is None or a1 is None else "same" if a0 == a1 else \
            "widened" if set(a0) < set(a1) else "narrowed" if set(a1) < set(a0) else "different"
        pairs.append({"scene": r["scene"], "q": r["q"], "params": r["params"], "base": r["base"], "plate": r["plate"],
                      "status": st, "full": inst(f), "noplate": inst(r)})
    from collections import Counter
    res["G2"]["counts"] = {f"{k[0]}|{k[1]}|{k[2]}": n for k, n in sorted(Counter(
        (p["q"], "B" if p["params"]["V"] == "B" else "A/C", p["status"]) for p in pairs).items())}
    res["G2"]["n_pairs"] = len(pairs)
    res["G2"]["changed"] = [p for p in pairs if p["status"] not in ("same", "unknown")]
    res["G2"]["unknown"] = [{k: p[k] for k in ("scene", "q", "params", "base", "plate")} for p in pairs
                            if p["status"] == "unknown"]
    for p in res["G2"]["changed"]:
        if p["params"]["V"] != "B":
            pb = dict(p["params"], V="B")
            cb = next((x for x in pairs if x["scene"] == p["scene"] and x["q"] == p["q"] and x["params"] == pb
                       and x["base"] == p["base"] and x["plate"] == p["plate"]), None)
            p["B_control"] = None if cb is None else {"status": cb["status"], "full": cb["full"]["allowed"],
                                                       "noplate": cb["noplate"]["allowed"]}
            p["question"] = qtext(p["q"], p["params"], scns[p["scene"]])
    # G3
    for s in SCENES:
        g = sel[s]["G3"]
        if not g:
            continue
        w = gt_world(scns[s])
        a = first(w, g["V"], g["Y"])
        b2 = first(w, g["V"], g["Y"], a)
        for b in ("E1", "E2", "E0"):
            g3, yx = get("G3", s, "G3", g, b), get("G3", s, "YX", g, b)
            row = {"scene": s, "evidence_base": b, "question": qtext("G3", g, scns[s]),
                   "control_question": qtext("YX", g, scns[s]), "params": g,
                   "hidden_world": {"first_Y": a, "second_Y": b2,
                                    "X_passes": [t for j, t in passes(w, g["V"]) if j == g["X"]]},
                   "G3": inst(g3), "YX": inst(yx)}
            if g3 and yx and g3["allowed"] is not None and yx["allowed"] is not None:
                row["compare"] = {"G3": g3["allowed"], "YX": yx["allowed"], "same_set": g3["allowed"] == yx["allowed"],
                                  "truth_G3": g3["truth"], "truth_YX": yx["truth"],
                                  "second_bound_effective_in_hidden_world": g3["truth"] != yx["truth"]}
            res["G3"].append(row)
    allr = [r for r in labs]
    res["totals"] = {"labels": len(allr), "errors": sum(1 for r in allr if r.get("error")),
                     "unknown_allowed": sum(1 for r in allr if r.get("allowed") is None),
                     "witness_worlds_checked": sum(r.get("witness_worlds_checked", 0) for r in allr),
                     "witness_checks_failed": sum(r.get("witness_checks_failed", 0) for r in allr),
                     "cap_checks": sum(1 for r in allr if r.get("cap_check")),
                     "cap_checks_not_closed": sum(1 for r in allr if r.get("cap_check") and not r["cap_check"]["closed"]),
                     "truth_not_in_allowed": sum(1 for r in allr if r.get("truth_in_allowed") is False),
                     "label_seconds_max": max((r.get("label_seconds", 0) for r in allr), default=0)}
    (HERE / "results.json").write_text(json.dumps(res, indent=1, default=str) + "\n")
    print(json.dumps(res["totals"]))


if __name__ == "__main__":
    assemble() if sys.argv[1:2] == ["assemble"] else main()
