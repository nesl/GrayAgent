"""Round-6 unified builder: one scene -> every askable template, E1 / E2, labelled by z3.

  python -m grayagent.benchmark.hq_b6 --seeds 175001 175002 --out check6

Question selection = each existing module's ground-truth rule (hq_build, hq_rep, hq_meet, hq_inter, hq_r5; CB / CA as
hq_pair.build_cx; MN as hq_r5.build_scene). The old modules are not changed, so the old labels stay reproducible.
Semantics changes for NEW items only:
  S1  MA gets the explicit value no_meeting (as M3) instead of folding 'no meeting' into no.
  S5  OR and PO get 'simultaneous' (both events happen at the same time); IR gets 'tie' (two or more vehicles share
      the earliest first pass of J, so X is not defined). Each value is a z3 condition checked like the others.
E2 = remove the sensors at the question's junctions (hq_build.removed_sensors), as in every earlier round.
JF (label-based selection) is not built here yet.
"""
from __future__ import annotations

from grayagent import paths as P

import argparse
import itertools
import json
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import z3

from grayagent.benchmark.stqa.stage_a import gt_world
from grayagent.benchmark import gen as G
from grayagent.benchmark import hq_build as HB
from grayagent.benchmark import hq_check as HC
from grayagent.benchmark import hq_inter as HI
from grayagent.benchmark import hq_meet as HM
from grayagent.benchmark import hq_pair as HP
from grayagent.benchmark import hq_r5 as H5
from grayagent.benchmark import hq_rep as HR
from grayagent.benchmark import hq_rules6 as R6
from grayagent.benchmark import hq_smt as HS

ROOT = P.REPO
T, R = 80.0, HS.R
SIM = ' "simultaneous" (both happened, at exactly the same time),'
ENVELOPE = (" For a time or duration answer, min and max are the earliest and latest possible values; not every value in "
            "between need be possible, and only min, max and may_not_happen are evaluated.")


def aux_labels(form, raw, allowed):
    """Auxiliary labels: the strict allowed answer keeps EVERY feasible value
    (robust or boundary). value_status records each value's status; allowed_robust keeps only robust values (a value
    feasible only at a boundary, e.g. an exact tie between two strict orders, is dropped). Never used as the strict
    label; scored only as an auxiliary outcome."""
    if allowed is None or form == "jf":
        return None, None
    if form == "choice":
        st = {v: raw[v]["status"] for v in raw}
        rob = [v for v in allowed if st[v] == "robust"]
        return st, (rob or allowed)
    if form == "po":
        st = {k: {v: d[v]["status"] for v in d} for k, d in raw.items()}
        return st, {k: ([v for v in a if st[k][v] == "robust"] or a) for k, a in allowed.items()}
    if form in ("count", "segment_set"):
        st = {str(v): d["status"] for v, d in raw["values"].items()}
        rob = [v for v in allowed if st[str(v)] == "robust"]
        return st, (rob or allowed)
    if form in ("vehicle_set", "pair_set", "junction_set"):
        st = {e: {"yes": d["yes"]["status"], "no": d["no"]["status"]} for e, d in raw.items()}
        out = {}
        for e, a in allowed.items():
            y, n = st[e]["yes"] == "robust", st[e]["no"] == "robust"
            out[e] = "either" if y and n else "yes" if y else "no" if n else a
        return st, out
    if form == "range":
        ms = raw["missing"]["status"]
        return {"missing": ms}, dict(allowed, may_not_happen=allowed["may_not_happen"] and ms == "robust") \
            if allowed["min"] is not None else allowed
    return None, None


# ------------------------------------------------------------------ new value sets (S1, S5)
def ma6_py(x, U, W, J):
    return "no_meeting" if not HM.meetings(x, U, W) else HM.py_ma(x, U, W, J)


def ma6_z(m, U, W, J):
    met = HS.meet_count(m, U, W, T) >= 1
    y = HM.z_ma(m, U, W, J)
    return {"yes": z3.And(met, y), "no": z3.And(met, z3.Not(y)), "no_meeting": z3.Not(met)}


def or6_py(x, U, J1, W, J2):
    r = HB.py_or(x, U, J1, W, J2)
    return "simultaneous" if r == "tie" else r


def or6_z(m, U, J1, W, J2):
    h1, t1 = HB.z_at(m, U, J1)
    h2, t2 = HB.z_at(m, W, J2)
    return {"first_event": z3.And(h1, h2, t1 < t2), "second_event": z3.And(h1, h2, t1 > t2),
            "simultaneous": z3.And(h1, h2, t1 == t2), "not_both": z3.Not(z3.And(h1, h2))}


def po6_py(x, e1, e2):
    r = H5.rel_py(x, e1, e2)
    return "simultaneous" if r == "tie" else r


def po6_z(m, e1, e2):
    d = H5.rel_z(m, e1, e2)
    h1, t1 = HB.z_at(m, *e1)
    h2, t2 = HB.z_at(m, *e2)
    d["simultaneous"] = z3.And(h1, h2, t1 == t2)
    return d


def ir6_z(m, J, K):
    d = H5.ir_z(m, J, K)
    at = {v: HB.z_at(m, v, J) for v in "ABC"}
    ties = []
    for u, v in itertools.combinations("ABC", 2):
        w = ({"A", "B", "C"} - {u, v}).pop()
        ties.append(z3.And(at[u][0], at[v][0], at[u][1] == at[v][1], z3.Or(z3.Not(at[w][0]), at[w][1] >= at[u][1])))
    d["tie"] = z3.Or(ties)
    return d


# ------------------------------------------------------------------ questions
def cbca_questions(scn, w):
    P = {v: {j for j, t in w[v][1:] if t <= T} for v in "ABC"}
    U, W = sorted(itertools.combinations("ABC", 2), key=lambda p: (-len(P[p[0]] & P[p[1]]), p))[0]
    if not (P[U] & P[W]) or not (P[U] - P[W]):
        return []
    veh = {v: f"vehicle {v} (plate {scn['context']['vehicles'][v]['plate']})" for v in "ABC"}
    note = (" The first plate sighting at t = 0 is not a pass. Decide each junction jointly: 'must' = true in every "
            "consistent world, 'may' = true in some consistent world but not all.")
    common = sorted(P[U] & P[W])
    return [dict(fam="CB", form="junction_set", params=dict(U=U, W=W), junctions=common,
                 text=f"Which junctions did both {veh[U]} and {veh[W]} pass (each at least once during 0 < t <= 80 s)?"
                      + note),
            dict(fam="CA", form="junction_set", params=dict(U=U, W=W), junctions=common,
                 text=f"Which junctions did {veh[U]} pass (at least once during 0 < t <= 80 s) that {veh[W]} did not "
                      f"pass during 0 < t <= 80 s?" + note)]


def mw_question(scn, w):
    """MW as hq_inter (vehicle with most true meetings, alphabetical ties); E2 junctions = meeting segment ends, else
    the vehicle's first junction passes that exist (the old fallback indexed passes 2 and 3 unconditionally)."""
    cnt = {p: len(HM.meetings(w, p[0], p[1])) for p in HM.PAIRS}
    tot = {v: sum(c for p, c in cnt.items() if v in p) for v in "ABC"}
    V = sorted("ABC", key=lambda v: (-tot[v], v))[0]
    others = [u for u in "ABC" if u != V]
    road = R6.road_nodes(scn)
    js = sorted({j for p in HM.PAIRS if V in p for x, y, _ in HM.meetings(w, p[0], p[1]) for j in (x, y)}) or \
        [j for j, _ in R6.jpath(w, V, road)[1:3]] or [j for j, _ in R6.jpath(w, V, road)[:1]]
    veh = R6.veh_text(scn)
    return dict(fam="MW", form="vehicle_set", params=dict(V=V, others=others), junctions=js,
                text=f"Which of the other vehicles ({', '.join(others)}) met {veh[V]} head-on at least once by "
                     f"t = 80 s? " + HM.DEF.replace("vehicles U and W", "two vehicles U and W"))


def all_questions(scn, w, m):
    out, notes = R6.rules(scn, w)          # robust per-template rules for the hq_build / hq_rep templates
    road = R6.road_nodes(scn)
    for name, f in (("meet", lambda: HM.questions(scn, w)[0]), ("inter", lambda: HI.questions(scn, w)[0]),
                    ("r5", lambda: H5.questions(scn, w, m)), ("cbca", lambda: cbca_questions(scn, w))):
        try:
            qs = f()
        except (IndexError, ValueError, KeyError) as e:
            notes.append(f"{name}: module rule raised ({type(e).__name__}); its templates are skipped"
                         + (" except MW (built separately)" if name == "inter" else ""))
            qs = [mw_question(scn, w)] if name == "inter" else []
        for q in qs:
            pj = {x for k, x in q["params"].items() if isinstance(x, str)} | set(q["params"].get("R", [])) | \
                {e[1] for e in q["params"].get("events", [])}
            if pj & road:
                notes.append(f"{q['fam']}: skipped (its rule picked a road node {sorted(pj & road)})")
                continue
            q["module"] = name
            out.append(q)
    for q in out:                                         # S1 / S5 value sets in the question text
        if q["fam"] == "MA":
            q["text"] = q["text"].split(" If ")[0] + ' Possible values: "yes", "no", "no_meeting" (the two vehicles did ' \
                                                      'not meet head-on by 80 s, so e is not defined).'
        if q["fam"] == "OR":
            q["text"] = q["text"].replace(' "not_both"', SIM + ' "not_both"')
        if q["form"] == "range":
            q["text"] += ENVELOPE
        if q["fam"] == "PO":
            q["text"] = q["text"].replace(' "not_both"', SIM + ' "not_both"')
        if q["fam"] == "IR":
            q["text"] = q["text"].replace('"no_vehicle" (no vehicle passed', '"tie" (two or more vehicles share the '
                                          'earliest first pass of the junction, so X is not defined), "no_vehicle" '
                                          '(no vehicle passed')
    return out, notes


# ------------------------------------------------------------------ labels
def label(m, km, q, ss):
    p, f = q["params"], q["fam"]
    if q["module"] == "dev":
        lab = HB.label(m, km, q, ss)
        if f != "OR":
            return lab["raw"], lab["allowed"]
    C = HC.Checker(m, km, ss, timeout_s=60)
    if f == "OR":
        rob = HC.robust_terms(m, [p["U"], p["W"]], [T], [0])
        return H5.choice_label(C, or6_z(m, p["U"], p["J1"], p["W"], p["J2"]),
                               lambda x: or6_py(x, p["U"], p["J1"], p["W"], p["J2"]), rob)
    if f == "MA":
        rob = HC.robust_terms(m, [p["U"], p["W"]], [T], [0])
        return H5.choice_label(C, ma6_z(m, p["U"], p["W"], p["J"]), lambda x: ma6_py(x, p["U"], p["W"], p["J"]), rob)
    if f == "IR":
        rob = HC.robust_terms(m, ["A", "B", "C"], [T], [0])
        py = lambda x: (lambda r: r)(H5.ir_py(x, p["J"], p["K"]))  # noqa: E731  ('tie' already returned)
        return H5.choice_label(C, ir6_z(m, p["J"], p["K"]), py, rob)
    if f == "PO":
        raw, out = {}, {}
        ev = [tuple(e) for e in p["events"]]
        for i, k in ((0, 1), (0, 2), (1, 2)):
            rob = HC.robust_terms(m, sorted({ev[i][0], ev[k][0]}), [T], [0])
            r, a = H5.choice_label(C, po6_z(m, ev[i], ev[k]), lambda x, i=i, k=k: po6_py(x, ev[i], ev[k]), rob)
            raw[f"e{i + 1}-e{k + 1}"], out[f"e{i + 1}-e{k + 1}"] = r, a
        return raw, None if None in out.values() else out
    road = set(m.ctx["map"].get("road_nodes", ()))
    juncs = [j for j in sorted(m.jid) if j not in road]
    if f == "DJ":                         # as hq_rep, distinct JUNCTIONS (road nodes excluded)
        V = p["V"]
        expr = z3.Sum([z3.If(z3.Or([z3.And(HB.at(m, V, k, j), m.t[V][k] <= R(T)) for k in range(1, m.N[V] + 1)]), 1, 0)
                       for j in juncs])
        rob = HC.robust_terms(m, [V], [T], [0])
        r = C.int_q(expr, lambda x: len({j for j, t in x[V][1:] if t <= T and j not in road}), rob, HR.CAP_DJ)
        return r, HB._int_allowed(r)
    if f == "RS":
        V = p["V"]
        rob = HC.robust_terms(m, [V], [T], [0])
        raw, out = {}, {}
        for j in juncs:
            r = C.bool_q(HB.z_rc(m, V, j) >= 2, lambda x, j=j: HR.py_rs(x, V, j), rob)
            raw[j] = r
            st = {k: v["status"] for k, v in r.items()}
            ok = sorted(k for k, s_ in st.items() if s_ in ("robust", "boundary"))
            out[j] = None if "timeout" in st.values() else \
                "yes" if ok == ["yes"] else "no" if ok == ["no"] else "either" if ok == ["no", "yes"] else "none"
        return raw, None if None in out.values() else out
    if f in ("CB", "CA"):
        U, W = p["U"], p["W"]
        rob = HC.robust_terms(m, [U, W], [T], [0])
        pas = lambda x, v: {a for a, t in x[v][1:] if t <= T}  # noqa: E731
        raw, out = {}, {}
        for j in juncs:
            st_z = z3.And(HP.passes_any(m, U, j), HP.passes_any(m, W, j)) if f == "CB" else \
                z3.And(HP.passes_any(m, U, j), z3.Not(HP.passes_any(m, W, j)))
            py = (lambda x, j=j: "yes" if j in pas(x, U) and j in pas(x, W) else "no") if f == "CB" else \
                (lambda x, j=j: "yes" if j in pas(x, U) and j not in pas(x, W) else "no")
            r = C.bool_q(st_z, py, rob)
            raw[j] = r
            st = {k: v["status"] for k, v in r.items()}
            ok = sorted(k for k, s in st.items() if s in ("robust", "boundary"))
            out[j] = None if "timeout" in st.values() else "yes" if ok == ["yes"] else "no" if ok == ["no"] else "either"
        return raw, None if None in out.values() else out
    if f == "RT":
        # as hq_inter.label, plus: an end whose bisection never met a feasible check (e.g. the vehicle cannot enter R,
        # total always 0) has a bound but no witness; take a witness AT the bound instead of failing
        Rs = set(p["R"])
        val = HI.z_rt(m, p["V"], Rs)
        py = lambda x: float(HI.py_rt(x, p["V"], Rs))  # noqa: E731
        r = C.range_q(z3.BoolVal(True), val, py, [], lo=0.0, hi=80.0)
        for e in ("min", "max"):
            d = r["range"][e]
            if d["bound"] is not None and d["witness_value"] is None:
                st, md = C.status(val == R(d["bound"]), [])
                if st in ("robust", "boundary"):
                    d["witness_value"] = py(HC.world_exact(m, md))
                    d["verify_ext"] = "ok" if not HC.VX.check_world_ext(m.ctx, C.ev, m.world(md), m.t_now, []) else "fail"
        for e in ("min", "max"):
            # an end that is an infimum / supremum AT the window edge can give a witness with an arrival in
            # (t_now, t_now + 2 ms), which verify_ext counts as inside the logs; re-check with a witness whose value
            # is within the bisection step of the bound and whose arrivals avoid (t_now, t_now + EDGE_GAP)
            d = r["range"][e]
            if d["verify_ext"] == "fail" and d["bound"] is not None:
                near = val <= R(d["bound"] + 0.05) if e == "min" else val >= R(d["bound"] - 0.05)
                gap = [z3.Implies(m.act[v][k], z3.Or(m.t[v][k] <= R(m.t_now), m.t[v][k] >= R(m.t_now + HC.EDGE_GAP)))
                       for v in m.reg for k in range(1, m.N[v] + 1)]
                st, md = C.status(z3.And(near, *gap), [])
                if st in ("robust", "boundary"):
                    d["verify_ext"] = "ok" if not HC.VX.check_world_ext(m.ctx, C.ev, m.world(md), m.t_now, []) else "fail"
                    d["witness_near_bound"] = py(HC.world_exact(m, md))
        mn, mx = r["range"]["min"], r["range"]["max"]
        if mn["witness_value"] is None or mx["witness_value"] is None:
            return r, None
        return r, {"min": float(mn["witness_value"]), "max": float(mx["witness_value"]), "may_not_happen": False,
                   "never": False}
    mod = {"rep": HR, "meet": HM, "inter": HI, "r5": H5}[q["module"]]
    return mod.label(m, km, q, ss)


def truth(q, w, m):
    p, f = q["params"], q["fam"]
    if f == "OR":
        return or6_py(w, p["U"], p["J1"], p["W"], p["J2"])
    if f == "MA":
        return ma6_py(w, p["U"], p["W"], p["J"])
    if f == "PO":
        ev = [tuple(e) for e in p["events"]]
        return {f"e{i + 1}-e{k + 1}": po6_py(w, ev[i], ev[k]) for i, k in ((0, 1), (0, 2), (1, 2))}
    road = set(m.ctx["map"].get("road_nodes", ()))
    juncs = [j for j in sorted(m.jid) if j not in road]
    if f in ("CB", "CA"):
        pas = {v: {a for a, t in w[v][1:] if t <= T} for v in "ABC"}
        U, W = p["U"], p["W"]
        return {j: "yes" if j in pas[U] and ((j in pas[W]) == (f == "CB")) else "no" for j in juncs}
    if f == "DJ":
        return len({j for j, t in w[p["V"]][1:] if t <= T and j not in road})
    if f == "RS":
        return {j: HR.py_rs(w, p["V"], j) for j in juncs}
    if q["module"] == "dev":
        return HB.truth_of(q, w)
    if q["module"] == "rep":
        return HR.truth_of(q, w, m)
    if q["module"] in ("meet", "inter"):
        return {"meet": HM, "inter": HI}[q["module"]].truth_of(q, w)
    return H5.truth(q, w)


def mn_question(scn, w, m, km, allS):
    """MN as hq_r5.build_scene: first (V, J) in (vehicle, junction) order whose E2 label (sensors at J removed) allows
    both 'happens' and 'missing'. Shared by build() and hq_sel6.build (the latter omitted MN before 2026-11-19)."""
    road = R6.road_nodes(scn)
    for V in "ABC":
        for J in sorted({j for j, t in w[V][1:] if t <= T and j not in road}):
            rem, _ = HB.removed_sensors(scn["context"], [J])
            q = dict(fam="MN", form="range", module="r5", params=dict(V=V, J=J), junctions=[J],
                     text=f"At what time did {H5.veh(scn)[V]} pass junction {J} for the second time? If there was no "
                          f"second pass by 80 s, the event did not happen: answer may_not_happen accordingly (and give "
                          f"min/max over the worlds where it happens, or null if it never can)." + H5.NOTE)
            _, a = H5.label(m, km, q, [s for s in allS if s not in rem])
            if a and a["may_not_happen"] and a["min"] is not None:
                q["text"] += ENVELOPE
                return q, None
    return None, "MN: no (V, J) with an uncertain second pass under E2"


def build(seed, mapname="T32"):
    t0 = time.time()
    scn = G.world("D80", mapname, seed)[0]["scn"]
    w = gt_world(scn)
    m, km = HS.model_for(scn)
    allS = sorted(km)
    qs, notes = all_questions(scn, w, m)
    q, note = mn_question(scn, w, m, km, allS)
    qs += [q] if q else []
    notes += [note] if note else []
    items = []
    for q in qs:
        q["qid"] = f"{scn['scenario_id']}-{q['fam']}"
        rem, rule = HB.removed_sensors(scn["context"], q["junctions"])
        for cond, ss in (("E1", allS), ("E2", [s for s in allS if s not in rem])):
            t1 = time.time()
            raw, allowed = label(m, km, q, ss)
            ok, nw = HB.witness_ok({"raw": raw})
            vst, arob = aux_labels(q["form"], raw, allowed)
            items.append(dict(item_id=f"{q['qid']}-{cond}", qid=q["qid"], scenario_id=scn["scenario_id"], fam=q["fam"],
                              form=q["form"], question=q["text"], params=q["params"], kind=q.get("kind"),
                              condition=cond, in_run=True, sensors_included=ss, partial_sensors=[],
                              sensors_removed=[] if cond == "E1" else rem,
                              removal_rule=rule if cond == "E2" else None, truth=truth(q, w, m), allowed=allowed,
                              value_status=vst, allowed_robust=arob, witness_checks_ok=ok, n_witnesses=nw, label_seconds=round(time.time() - t1, 1),
                              label_raw=raw, module=q["module"]))
            print(seed, q["fam"], cond, items[-1]["label_seconds"], "s", flush=True)
    return {"seed": seed, "scn": scn, "items": items, "notes": notes, "seconds": round(time.time() - t0, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--map", default="T32")
    a = ap.parse_args()
    out = P.SETS / a.out
    (out / "scenarios").mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(a.workers) as ex:
        res = list(ex.map(build, a.seeds, [a.map] * len(a.seeds)))
    items = []
    for r in res:
        d = out / "scenarios" / r["scn"]["scenario_id"]
        d.mkdir(exist_ok=True)
        for k in ("context", "initial_observations", "queryable_observations", "ground_truth"):
            (d / f"{k}.json").write_text(json.dumps(r["scn"][k], indent=1) + "\n")
        items += r["items"]
    (out / "items.json").write_text(json.dumps(items, indent=1, default=str) + "\n")
    (out / "build_log.json").write_text(json.dumps([{k: r[k] for k in ("seed", "notes", "seconds")} for r in res],
                                                   indent=1) + "\n")
    print(len(items), "items", [(r["seed"], r["seconds"], r["notes"]) for r in res])


if __name__ == "__main__":
    main()
