"""HQ round 5: coverage gaps on NEW scenes (internal design notes).

  python -m grayagent.benchmark.hq_r5

Scenes: the first 4 seeds >= 173000 that generate (D80/T32) and have a repeated pass in (0, 80].
"Pass" = arrival with 0 < t <= 80; "first pass" = earliest. Selection rules (ground truth / solver results only):
  IR  J = a junction passed by >= 2 vehicles whose two earliest first passes are closest; the referent is the vehicle
      with the strictly earliest first pass of J; K = the junction the true referent passes 2 steps after that pass
      (1 step if none by 80). Values yes / no / no_vehicle. E2: sensors at J and K.
  PO  per vehicle, its first pass (of that junction) with true time closest to 40 s -> events e1 (A), e2 (B), e3 (C);
      per pair: possible relations before / after / not_both (at least one of the two did not happen by 80 s).
      E2: sensors at the three junctions.
  MN  second pass of J by V: the first (V, J) in (vehicle, junction) order whose E2 label (sensors at J removed) both
      allows the event and allows it to be missing. Range + may_not_happen.
  AC  regions R = 3 consecutive junctions of U's true path; pair (U, W) and R where both have true time > 0 in R,
      chosen with the smallest true difference; values first_longer / second_longer / equal. E2: sensors in R.
  ID  identity-necessary pairs: an appearance camera whose junction is passed by a vehicle with an appearance twin;
      version 'lpr' adds the true plate to that camera's records (profile -> licence-plate). Question RC for the twin
      at that junction. The first pair whose answer narrows and the first redundant one.
  JF  2-condition (cross-vehicle, jointly infeasible) and 3-condition (pairwise feasible, jointly infeasible) on two
      new scenes, conditions 'v passes j' / 'v does not pass j' that are uncertain under the IR-E2 evidence.
  DEC decomposition prompts for 170004-FS-E2 and 170004-YX-E2 (same evidence and labels as the round-3 items).
Output: data/sets/r5/.
"""
from __future__ import annotations

from grayagent import paths as P

import copy
import itertools
import json
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import z3

from grayagent.benchmark.stqa.stage_a import gt_world
from grayagent.benchmark import gen as G
from grayagent.benchmark import hq_build as HB
from grayagent.benchmark import hq_check as HC
from grayagent.benchmark import hq_inter as HI
from grayagent.benchmark import hq_pair as HP
from grayagent.benchmark import hq_rep as HR
from grayagent.benchmark import hq_smt as HS

ROOT = P.REPO
OUT = P.SETS / "r5"
T, R = 80.0, HS.R
NOTE = " A pass is an arrival with 0 < t <= 80 s; the first plate sighting at t = 0 is not a pass."


def veh(scn):
    c = scn["context"]["vehicles"]
    return {v: f"vehicle {v} (plate {c[v]['plate']}, {c[v]['color']} {c[v]['vehicle_type']})" for v in "ABC"}


def first(x, v, j):
    return HB._first(x[v], j, 0)


# ----------------------------------------------------------------- IR
def ir_py(x, J, K):
    fs = {v: first(x, v, J) for v in "ABC"}
    hs = [v for v in "ABC" if fs[v] is not None]
    if not hs:
        return "no_vehicle"
    tmin = min(fs[v] for v in hs)
    win = [v for v in hs if fs[v] == tmin]
    if len(win) > 1:
        return "tie"
    v = win[0]
    return "yes" if any(j == K and fs[v] < t <= T for j, t in x[v][1:]) else "no"


def ir_z(m, J, K):
    at = {v: HB.z_at(m, v, J) for v in "ABC"}
    ref = {v: z3.And(at[v][0], *[z3.Or(z3.Not(at[u][0]), at[u][1] > at[v][1]) for u in "ABC" if u != v]) for v in "ABC"}
    after = {v: z3.Or([z3.And(HB.at(m, v, p, K), m.t[v][p] > at[v][1], m.t[v][p] <= R(T))
                       for p in range(1, m.N[v] + 1)]) for v in "ABC"}
    return {"yes": z3.Or([z3.And(ref[v], after[v]) for v in "ABC"]),
            "no": z3.Or([z3.And(ref[v], z3.Not(after[v])) for v in "ABC"]),
            "no_vehicle": z3.And([z3.Not(at[v][0]) for v in "ABC"])}


# ----------------------------------------------------------------- PO
def rel_py(x, e1, e2):
    a, b = first(x, *e1), first(x, *e2)
    return "not_both" if a is None or b is None else "before" if a < b else "after" if a > b else "tie"


def rel_z(m, e1, e2):
    h1, t1 = HB.z_at(m, *e1)
    h2, t2 = HB.z_at(m, *e2)
    return {"before": z3.And(h1, h2, t1 < t2), "after": z3.And(h1, h2, t1 > t2), "not_both": z3.Not(z3.And(h1, h2))}


# ----------------------------------------------------------------- AC
def ac_py(x, U, W, Rs):
    d = HI.py_rt(x, U, Rs) - HI.py_rt(x, W, Rs)       # float arithmetic (T = 80.0): equality up to 1e-9
    return "first_longer" if d > 1e-9 else "second_longer" if d < -1e-9 else "equal"


def choice_label(C, enc, py, rob):
    r = C.values(None, list(enc), py, rob, enc=lambda e, v: enc[v])
    st = {k: v["status"] for k, v in r.items()}
    return r, (None if "timeout" in st.values() else sorted(k for k, s in st.items() if s in ("robust", "boundary")))


def questions(scn, w, m):
    V = veh(scn)
    P = {v: [(j, t) for j, t in w[v][1:] if t <= T] for v in "ABC"}
    Q = []
    # IR
    cand = []
    for j in sorted(m.jid):
        fs = sorted((first(w, v, j), v) for v in "ABC" if first(w, v, j) is not None)
        if len(fs) >= 2:
            cand.append((fs[1][0] - fs[0][0], j, fs[0][1]))
    if cand:
        _, J, ref = min(cand)
        t0 = first(w, ref, J)
        after = [j for j, t in P[ref] if t > t0]
        K = after[1] if len(after) > 1 else after[0] if after else J
        Q.append(dict(fam="IR", form="choice", params=dict(J=J, K=K), junctions=[J, K],
                      text=f"Let X be the vehicle whose first pass of junction {J} (during 0 < t <= 80 s) came earliest "
                           f"among all vehicles. After that pass, did X pass junction {K} (by t = 80 s)? Possible "
                           f"values: \"yes\", \"no\", \"no_vehicle\" (no vehicle passed {J} by 80 s). Which vehicle X is "
                           f"may itself be uncertain; the answer set covers every consistent world." + NOTE))
    # PO
    ev = []
    for v in "ABC":
        fp = [(j, t) for j, t in P[v] if first(w, v, j) == t]
        if fp:
            ev.append((v, min(fp, key=lambda jt: abs(jt[1] - 40))[0]))
    if len(ev) == 3:
        txt = "; ".join(f"e{i + 1} = the first pass of {V[v]} at junction {j}" for i, (v, j) in enumerate(ev))
        Q.append(dict(fam="PO", form="po", params=dict(events=ev), junctions=[j for _, j in ev],
                      text=f"Events: {txt} (each only within 0 < t <= 80 s). For each pair (e1, e2), (e1, e3), (e2, e3), "
                           "which relations are possible: \"before\" (the first event strictly earlier), \"after\" "
                           "(strictly later), \"not_both\" (at least one of the two did not happen by 80 s)?" + NOTE))
    # AC
    best = None
    for U, W in itertools.permutations("ABC", 2):
        path = [(j, t) for j, t in w[U] if t <= T]
        for i in range(len(path) - 2):
            Rs = sorted({path[i][0], path[i + 1][0], path[i + 2][0]})
            if len(Rs) < 3:
                continue
            a, b = HI.py_rt(w, U, set(Rs)), HI.py_rt(w, W, set(Rs))
            if a > 0 and b > 0 and abs(a - b) > 0.5:
                key = (abs(a - b), U, W, i)
                if best is None or key < best[0]:
                    best = (key, U, W, Rs)
    if best:
        _, U, W, Rs = best
        Q.append(dict(fam="AC", form="choice", params=dict(U=U, W=W, R=Rs), junctions=Rs,
                      text=f"Let region R consist of junctions {', '.join(Rs)} and the directed segments whose both ends "
                           f"are in R. Total time in R = total time on those segments during 0 <= t <= 80 s (clipped to "
                           f"the window; a vehicle may enter and leave several times). Compare {V[U]} (first) with {V[W]} "
                           "(second). Possible values: \"first_longer\", \"second_longer\", \"equal\"."))
    return Q


def label(m, km, q, ss):
    C = HC.Checker(m, km, ss, timeout_s=60)
    p = q["params"]
    if q["fam"] == "IR":
        rob = HC.robust_terms(m, ["A", "B", "C"], [T], [0])
        return choice_label(C, ir_z(m, p["J"], p["K"]), lambda x: ir_py(x, p["J"], p["K"]), rob)
    if q["fam"] == "PO":
        raw, out = {}, {}
        ev = [tuple(e) for e in p["events"]]
        for i, k in ((0, 1), (0, 2), (1, 2)):
            rob = HC.robust_terms(m, sorted({ev[i][0], ev[k][0]}), [T], [0])
            r, a = choice_label(C, rel_z(m, ev[i], ev[k]), lambda x, i=i, k=k: rel_py(x, ev[i], ev[k]), rob)
            raw[f"e{i + 1}-e{k + 1}"], out[f"e{i + 1}-e{k + 1}"] = r, a
        return raw, None if None in out.values() else out
    if q["fam"] == "AC":
        Rs = set(p["R"])
        d = HI.z_rt(m, p["U"], Rs) - HI.z_rt(m, p["W"], Rs)
        enc = {"first_longer": d > 0, "second_longer": d < 0, "equal": d == 0}
        return choice_label(C, enc, lambda x: ac_py(x, p["U"], p["W"], Rs), [])
    if q["fam"] == "MN":
        has, val = HR.second(m, p["V"], p["J"]) if hasattr(HR, "second") else sec_z(m, p["V"], p["J"])
        r = C.range_q(has, val, lambda x: sec_py(x, p["V"], p["J"]), [])
        mn, mx, ms = r["range"]["min"], r["range"]["max"], r["missing"]["status"]
        lo = None if mn["witness_value"] is None else float(mn["witness_value"])
        hi = None if mx["witness_value"] is None else float(mx["witness_value"])
        return r, (None if ms == "timeout" else {"min": lo, "max": hi, "may_not_happen": ms in ("robust", "boundary"),
                                                  "never": lo is None})
    if q["fam"] == "RC":
        lab = HB.label(m, km, dict(fam="RC", params=p), ss)
        return lab["raw"], lab["allowed"]
    raise ValueError(q["fam"])


def sec_z(m, V, J):
    has, val = [], R(0)
    for f1, k1 in HB.chain(m, V, J, 0):
        for f2, k2 in HB.chain(m, V, J, k1):
            has.append(z3.And(f1, f2))
            val = z3.If(z3.And(f1, f2), m.t[V][k2], val)
    return (z3.Or(has) if has else z3.BoolVal(False)), val


def sec_py(x, V, J):
    a = HB._first(x[V], J, 0)
    return HB._first(x[V], J, a) if a is not None else None


def truth(q, w):
    p = q["params"]
    f = q["fam"]
    if f == "IR":
        return ir_py(w, p["J"], p["K"])
    if f == "PO":
        ev = [tuple(e) for e in p["events"]]
        return {f"e{i + 1}-e{k + 1}": rel_py(w, ev[i], ev[k]) for i, k in ((0, 1), (0, 2), (1, 2))}
    if f == "AC":
        return ac_py(w, p["U"], p["W"], set(p["R"]))
    if f == "MN":
        s = sec_py(w, p["V"], p["J"])
        return None if s is None else float(s)
    return HB.py_rc(w, p["V"], p["J"]) if f == "RC" else None


def item(scn, q, cond, ss, rem, raw, allowed, w, extra=None):
    ok, nw = HB.witness_ok({"raw": raw})
    d = dict(item_id=f"{scn['scenario_id']}-{q['fam']}-{cond}", qid=f"{scn['scenario_id']}-{q['fam']}",
             scenario_id=scn["scenario_id"], fam=q["fam"], form=q["form"], question=q["text"], params=q["params"],
             condition=cond, in_run=True, sensors_included=ss, partial_sensors=[], sensors_removed=rem,
             truth=truth(q, w), allowed=allowed, witness_checks_ok=ok, n_witnesses=nw, label_raw=raw)
    d.update(extra or {})
    return d


def build_scene(seed):
    t0 = time.time()
    scn = G.world("D80", "T32", seed)[0]["scn"]
    w = gt_world(scn)
    m, km = HS.model_for(scn)
    allS = sorted(km)
    items = []
    for q in questions(scn, w, m):
        rem, _ = HB.removed_sensors(scn["context"], q["junctions"])
        for cond, ss in (("E1", allS), ("E2", [s for s in allS if s not in rem])):
            raw, a = label(m, km, q, ss)
            items.append(item(scn, q, cond, ss, [] if cond == "E1" else rem, raw, a, w))
    # MN: first (V, J) whose E2 label allows both 'happens' and 'missing'
    for V in "ABC":
        done = False
        for J in sorted({j for j, t in w[V][1:] if t <= T}):
            rem, _ = HB.removed_sensors(scn["context"], [J])
            ss = [s for s in allS if s not in rem]
            q = dict(fam="MN", form="range", params=dict(V=V, J=J), junctions=[J],
                     text=f"At what time did {veh(scn)[V]} pass junction {J} for the second time? If there was no "
                          f"second pass by 80 s, the event did not happen: answer may_not_happen accordingly (and give "
                          f"min/max over the worlds where it happens, or null if it never can)." + NOTE)
            raw, a = label(m, km, q, ss)
            if a and a["may_not_happen"] and a["min"] is not None:
                raw1, a1 = label(m, km, q, allS)
                items.append(item(scn, q, "E1", allS, [], raw1, a1, w))
                items.append(item(scn, q, "E2", ss, rem, raw, a, w))
                done = True
                break
        if done:
            break
    return {"seed": seed, "scn": scn, "items": items, "seconds": round(time.time() - t0, 1)}


def scenes():
    out, s = [], 173000
    while len(out) < 4:
        w0, _ = G.world("D80", "T32", s)
        if w0 is not None:
            w = gt_world(w0["scn"])
            if any(HB.py_rc(w, v, j) >= 2 for v in "ABC" for j in {jj for jj, _ in w[v][1:]}):
                out.append(s)
        s += 1
    return out


# ----------------------------------------------------------------- ID pairs, JF, DEC
def build_id(scns):
    out = []
    for want in ("narrows", "redundant"):
        found = False
        for scn in scns:
            if found:
                break
            w = gt_world(scn)
            vc = scn["context"]["vehicles"]
            twins = {v for v in "ABC" for u in "ABC" if u != v and
                     (vc[u]["color"], vc[u]["vehicle_type"]) == (vc[v]["color"], vc[v]["vehicle_type"])}
            for s in sorted(scn["context"]["sensors"], key=lambda s: s["sensor_id"]):
                if s["profile"] != "appearance_rgb":
                    continue
                J = s["junction"]
                for V in sorted(twins):
                    if HB.py_rc(w, V, J) < 1:
                        continue
                    lp = copy.deepcopy(scn)
                    for x in lp["context"]["sensors"]:
                        if x["sensor_id"] == s["sensor_id"]:
                            x["profile"] = x["kind"] = "lpr_rgb"
                            x["exposed_attributes"] = HP.FIELDS["lpr_rgb"]
                    owner = {}
                    for v in "ABC":
                        for j, t in w[v][1:]:
                            owner[(j, round(float(t), 3))] = v
                    for r in lp["queryable_observations"]:
                        if r["sensor_id"] == s["sensor_id"]:
                            r["plate"] = vc[owner[(J, round(float(r["time"]), 3))]]["plate"]
                            r["profile"] = "lpr_rgb"
                    q = dict(fam="RC", form="count", params=dict(V=V, J=J), junctions=[J],
                             text=f"How many times did {veh(scn)[V]} pass junction {J} during 0 < t <= 80 s?" + NOTE)
                    labs = {}
                    for kind, sc in (("app", scn), ("lpr", lp)):
                        m, km = HS.model_for(sc)
                        labs[kind] = (sc,) + label(m, km, q, sorted(km))
                    diff = labs["app"][2] != labs["lpr"][2]
                    if labs["app"][2] is None or labs["lpr"][2] is None or diff != (want == "narrows"):
                        continue
                    for kind, (sc, raw, a) in labs.items():
                        vid = f"{scn['scenario_id']}__{kind}{s['sensor_id']}"
                        it = item(scn, q, kind, sorted(x["sensor_id"] for x in sc["context"]["sensors"]), [], raw,
                                  a, w, dict(group="H-ID2", pair_tag=want, base_scenario=scn["scenario_id"],
                                             item_id=f"{scn['scenario_id']}-RC{V}{J}-H-ID2-{kind}", scenario_id=vid,
                                             qid=f"{scn['scenario_id']}-RC{V}{J}-H-ID2"))
                        it["_prompt_scn"] = sc
                        out.append(it)
                    found = True
                    break
                if found:
                    break
    return out


def build_jf(scns, irs):
    out = []
    for scn in scns[:2]:
        w = gt_world(scn)
        m, km = HS.model_for(scn)
        ev = next(x["sensors_included"] for x in irs if x["scenario_id"] == scn["scenario_id"] and x["condition"] == "E2")
        C = HC.Checker(m, km, ev, timeout_s=60)

        def feas(c):
            m.s.push()
            m.s.add(c, m.d == 0)
            m.s.set("timeout", 30000)
            r = m.s.check(*C.assume)
            m.s.pop()
            return r

        lit = lambda c: HP.passes_any(m, c[0], c[1]) if c[2] else z3.Not(HP.passes_any(m, c[0], c[1]))  # noqa: E731
        unc = [(v, j) for v in "ABC" for j in sorted(m.jid)
               if feas(HP.passes_any(m, v, j)) == z3.sat and feas(z3.Not(HP.passes_any(m, v, j))) == z3.sat]
        pool = [(v, j, s) for v, j in unc for s in (True, False)]
        V = veh(scn)
        txt = lambda c: f"{V[c[0]]} passed junction {c[1]} at least once" if c[2] else f"{V[c[0]]} did NOT pass junction {c[1]}"  # noqa: E731
        holds = lambda x, c: any(j == c[1] and 0 < t <= T for j, t in x[c[0]][1:]) == c[2]  # noqa: E731
        found2 = next(((a, b) for a, b in itertools.islice(itertools.combinations(pool, 2), 3000)
                       if a[0] != b[0] and feas(z3.And(lit(a), lit(b))) == z3.unsat), None)
        found3, n3 = None, 0
        for a, b, c in itertools.combinations(pool, 3):
            if len({a[:2], b[:2], c[:2]}) < 3:
                continue
            n3 += 1
            if n3 > 1500:
                break
            if feas(z3.And(lit(a), lit(b), lit(c))) == z3.unsat and all(
                    feas(z3.And(lit(x), lit(y))) == z3.sat for x, y in ((a, b), (a, c), (b, c))):
                found3 = (a, b, c)
                break
        for name, conds in (("JF2", found2), ("JF3", found3)):
            if not conds:
                continue
            keys = [f"c{i + 1}" for i in range(len(conds))]
            pairs = [f"c{i + 1}c{k + 1}" for i, k in itertools.combinations(range(len(conds)), 2)]
            allowed = {k: "possible" for k in keys}
            for (i, k), pk in zip(itertools.combinations(range(len(conds)), 2), pairs):
                allowed[pk] = "possible" if feas(z3.And(lit(conds[i]), lit(conds[k]))) == z3.sat else "impossible"
            allowed["all"] = "impossible"
            q = dict(fam=name, form="jf", params=dict(conds=[list(c) for c in conds]), junctions=[],
                     text=" ".join(f"Condition {i + 1}: {txt(c)} during 0 < t <= 80 s." for i, c in enumerate(conds))
                     + " (The first plate sighting at t = 0 is not a pass.) For each condition, for each pair of "
                       "conditions, and for all conditions together: is it possible, i.e. true in at least one world "
                       "consistent with all the evidence?")
            out.append(item(scn, q, "E2", ev, sorted(set(km) - set(ev)), {"note": "jointly infeasible by selection"},
                            allowed, w, dict(truth={k: holds(w, c) for k, c in zip(keys, conds)},
                                             jf_keys=keys + pairs + ["all"])))
    return out


def build_dec():
    rep = {x["item_id"]: x for x in json.loads((P.SETS / "rep/items.json").read_text())}
    out = []
    for k, hint in (("T32D80_170004-FS-E2", " Work in steps: (1) determine the range of the time of the first pass "
                                             "of T1b, (2) the range of the time of the second pass, taking into account "
                                             "how the two are linked by the routes and records, (3) only then the range "
                                             "of their difference."),
                    ("T32D80_170004-YX-E2", " Work in steps: (1) determine when the first pass of N2b can happen (or "
                                             "whether it can be missing), (2) which passes of T1b are possible before "
                                             "and after it, (3) only then the possible counts.")):
        it = copy.deepcopy(rep[k])
        it.update(item_id=k + "-DEC", qid=k + "-DEC", fam="DEC-" + it["fam"], question=it["question"] + hint,
                  condition="E2-decomposed")
        out.append(it)
    return out


def main():
    seeds = scenes()
    with ProcessPoolExecutor(4) as ex:
        res = list(ex.map(build_scene, seeds))
    scns = [r["scn"] for r in res]
    items = [it for r in res for it in r["items"]]
    t0 = time.time()
    items += build_id(scns)
    print("ID", round(time.time() - t0), "s", flush=True)
    t0 = time.time()
    items += build_jf(scns, [x for x in items if x["fam"] == "IR"])
    print("JF", round(time.time() - t0), "s", flush=True)
    items += build_dec()
    OUT.mkdir(parents=True, exist_ok=True)
    for scn in scns:
        d = OUT / "scenarios" / scn["scenario_id"]
        d.mkdir(parents=True, exist_ok=True)
        for k in ("context", "initial_observations", "queryable_observations", "ground_truth"):
            (d / f"{k}.json").write_text(json.dumps(scn[k], indent=1) + "\n")
    for it in items:
        ps = it.pop("_prompt_scn", None)
        if ps is not None:
            d = OUT / "scenarios" / it["scenario_id"]
            d.mkdir(parents=True, exist_ok=True)
            for k in ("context", "initial_observations", "queryable_observations", "ground_truth"):
                (d / f"{k}.json").write_text(json.dumps(ps[k], indent=1) + "\n")
    shutil.copytree(P.SETS / "rep/scenarios/T32D80_170004", OUT / "scenarios/T32D80_170004",
                    dirs_exist_ok=True)
    (OUT / "items.json").write_text(json.dumps(items, indent=1, default=str) + "\n")
    (OUT / "build_log.json").write_text(json.dumps({"seeds": seeds, "scene_seconds": [r["seconds"] for r in res]}) + "\n")
    for it in items:
        print(it["item_id"], json.dumps(it["params"])[:80], "truth", json.dumps(it["truth"])[:60], "allowed",
              json.dumps(it["allowed"])[:150], "wit", it["witness_checks_ok"])


if __name__ == "__main__":
    sys.exit(main())
