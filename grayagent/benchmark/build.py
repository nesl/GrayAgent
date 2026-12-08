"""Round-12 map x duration set (internal design notes). CPU only, offline, no model calls.

  python -m grayagent.benchmark.build scenes
  ... build.py label [--only FILTER] [--workers 16]      # one subprocess per (scene, template, condition)
  ... build.py items                                     # items.json for hq_run / hq_score

Configurations (registered in-process, gen.py unchanged): routes drawn to 300 s (route_horizon) and cut at 80 s and
300 s, so the 80 s scene is a prefix of the 300 s scene (same vehicles, route prefix and sensor deployment).
Sensors: 3 start LPR cameras (anchor records need them) + 15 quota sensors (lpr 3, appearance 3, presence 5, event 3,
radar 1) uniformly on non-start, non-road junctions, drawn with random.Random("mt12-sensors-<map>-<seed>")
(independent of the routes). Questions RC / YX / MC bound on the 80 s scene (hq_rules6 rc / yx, hq_meet pair rule),
kept for 300 s; E2 = sensors at the question's junctions, else the first hop ring that holds a sensor.
Labels: hq_smt.Model + hq_check.Checker from scratch per version, window constants set to t_now in the worker, count
caps from the z3 position bounds (RC / YX: N[V]; MC: N[U] + N[W]) plus an exact 'count >= cap + 1' check.
No existing module is modified.
"""
from __future__ import annotations

from grayagent import paths as P

import argparse
import collections
import itertools
import json
import random
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = P.REPO
import os
# round 13: MT_SET = output set name (default mt12), MT_LEVEL = coverage level (default 0.825, the
# round-12 deployment; lower levels are nested per-type prefixes of it), MT_SEEDS = explicit seeds
# "T05:1,2;OSM_BackBay:3" (default: first valid seeds from SEED0), MT_BIND_T = duration the bindings are chosen on
# first (default 80), MT_FAMS = templates (default RC,YX,MC). Unset = round 12 exactly.
OUT = Path(os.environ["MT_OUT"]) if os.environ.get("MT_OUT") else P.SETS / os.environ.get("MT_SET", "mt12")  # MT_OUT: write a new set elsewhere
WORK = P.WORK / "build" / os.environ.get("MT_SET", "mt12")
LEVEL = float(os.environ.get("MT_LEVEL", "0.825"))
BIND_T = float(os.environ.get("MT_BIND_T", "80"))
MAPS = ("T05", "OSM_BackBay")
DURS = (80.0, 300.0)
SEED0, N_SEEDS = int(os.environ.get("MT_SEED0", "179000")), int(os.environ.get("MT_NSEEDS", "2"))
# 2026-11-20 amendment 1: coverage-matched deployment (~82.5% of real junctions, road nodes not
# counted; the 3 start LPR cameras are INSIDE the total and listed separately); the fixed 18-sensor version is kept in
# hq_sets/mt12_sparse18 (QUOTA18 below) as the sparse-coverage backup, not run this round.
QUOTA18 = (("lpr_rgb", 3), ("appearance_rgb", 3), ("presence", 5), ("event_camera", 3), ("radar", 1))
COVERAGE = 0.825
MIX = (("lpr_rgb", 0.15), ("appearance_rgb", 0.15), ("presence", 0.25), ("event_camera", 0.15), ("radar", 0.05))


def quota_for(n):
    """Largest-remainder split of n sensors in the MIX_BASE type proportions."""
    tot = sum(p for _, p in MIX)
    raw = [(k, n * p / tot) for k, p in MIX]
    base = {k: int(x) for k, x in raw}
    rest = n - sum(base.values())
    for k, _ in sorted(raw, key=lambda kx: (-(kx[1] - int(kx[1])), [m for m, _ in MIX].index(kx[0])))[:rest]:
        base[k] += 1
    return tuple((k, base[k]) for k, _ in MIX)
FAMS = tuple(os.environ.get("MT_FAMS", "RC,YX,MC").split(","))
WALL = 900
CHECK_TIMEOUT = 300


def register():
    from grayagent.benchmark import gen as G
    G.CONFIGS.setdefault("MT80", G.derived("D80", route_horizon=300.0))
    G.CONFIGS.setdefault("MT300", G.derived("D80", t_now=300.0, route_horizon=300.0))
    return G


def set_window(t_now: float):
    """The question modules' 80 s constants -> t_now in THIS process (identity at 80), as motion/pilot.py."""
    from grayagent.benchmark import hq_b6 as B6; from grayagent.benchmark import hq_build as HB; from grayagent.benchmark import hq_check as HC; from grayagent.benchmark import hq_inter as HI; from grayagent.benchmark import hq_meet as HM; from grayagent.benchmark import hq_pair as HP; from grayagent.benchmark import hq_r5 as H5; from grayagent.benchmark import hq_rep as HR; from grayagent.benchmark import hq_rules6 as R6
    from grayagent.benchmark import newcombo as NC     # bench v1: G1 / G3 compositions (module window constant)
    for mod in (B6, HB, HI, HM, HP, H5, HR, R6, NC):
        mod.T = float(t_now)
    HB.TAU_PS = float(t_now) / 2
    if t_now != 80.0 and not getattr(HC.Checker, "_mt12", False):
        orig = HC.Checker.range_q

        def range_q(self, has, val, pyval, robust, lo=0.0, hi=200.0, step=0.05):
            hi = float(t_now) if hi == 80.0 else max(hi, 2.5 * float(t_now))
            return orig(self, has, val, pyval, robust, lo=lo, hi=hi, step=step)
        HC.Checker.range_q = range_q
        HC.Checker._mt12 = True


def sid_of(mapname, seed, T):
    return f"MT_{'T05' if mapname == 'T05' else 'BB'}_{seed}_T{int(T)}"


def quota_sensors(M, mapname, seed, starts, t_now):
    from grayagent.benchmark.hetero import obsgen as OG
    road = set(M.get("road_nodes", ()))
    out = {f"{OG.PREFIX['lpr_rgb']}_{j}": {"profile": "lpr_rgb", "junction": j, "range": [0.0, t_now]} for j in starts}
    rng = random.Random(f"mt12c-sensors-{mapname}-{seed}")
    elig = sorted(j for j in M["junctions"] if j not in road and j not in starts)
    n_real = len([j for j in M["junctions"] if j not in road])
    QUOTA = quota_for(round(COVERAGE * n_real) - len(set(starts)))
    n = sum(k for _, k in QUOTA)
    js = sorted(rng.sample(elig, n))
    types = [p for p, k in QUOTA for _ in range(k)]
    rng.shuffle(types)
    full = list(zip(js, types))
    if LEVEL < COVERAGE:                 # nested level: per-type prefixes of a fixed per-type permutation
        q_lo = dict(quota_for(round(LEVEL * n_real) - len(set(starts))))
        q_hi = dict(QUOTA)
        assert all(q_lo[k] <= q_hi[k] for k in q_hi), (q_lo, q_hi)
        rng2 = random.Random(f"mt13-nest-{mapname}-{seed}")
        keep = []
        for prof, _ in MIX:
            jj = sorted(j for j, p in full if p == prof)
            rng2.shuffle(jj)
            keep += [(j, prof) for j in jj[: q_lo[prof]]]
        full = sorted(keep)
    for j, p in full:
        out[f"{OG.PREFIX[p]}_{j}"] = {"profile": p, "junction": j, "range": [0.0, t_now]}
    return dict(sorted(out.items()))


def world(mapname, seed, T):
    """(world, None) or (None, reason): gen.world (routes) + quota sensors + re-assembled scene."""
    G = register()
    from grayagent.benchmark.hetero import build_cases as BC
    from grayagent.benchmark.hetero import obsgen as OG
    cfg = "MT80" if T == 80.0 else "MT300"
    w0, why = G.world(cfg, mapname, seed)
    if w0 is None:
        return None, why
    routes, M, m = w0["routes"], w0["M"], w0["m"]
    starts = [routes[v][0][0] for v in sorted(routes)]
    sensors = quota_sensors(M, mapname, seed, starts, T)
    sights = BC.anchors(routes)
    C = G.CONFIGS[cfg]
    scn = OG.assemble(sid_of(mapname, seed, T), m, routes, T, sensors, C["registry"], lambda logs: (list(sights), []))
    scn["context"]["map"]["description"] = M["description"]
    if M.get("movements"):
        scn["context"]["map"]["movements"] = M["movements"]
    if M.get("road_nodes"):
        scn["context"]["map"]["road_nodes"] = sorted(M["road_nodes"])
    return dict(w0, sensors=sensors, sights=sights, scn=scn), None


# ------------------------------------------------------------------ scenes
def cmd_scenes():
    from grayagent.benchmark.stqa.stage_a import gt_world
    (OUT / "scenarios").mkdir(parents=True, exist_ok=True)
    log = {"seeds": {}, "skipped": [], "prefix_checks": [], "scenes": {}}
    for mp in MAPS:
        explicit = dict((kv.split(":")[0], [int(x) for x in kv.split(":")[1].split(",")])
                        for kv in os.environ["MT_SEEDS"].split(";")) if os.environ.get("MT_SEEDS") else None
        if explicit is not None and mp not in explicit:
            continue
        cand = iter(explicit[mp]) if explicit else itertools.count(SEED0)
        got = []
        for s in cand:
            if explicit is None and len(got) >= N_SEEDS:
                break
            ws = {T: world(mp, s, T) for T in DURS}
            bad = [f"{int(T)} s: {why}" for T, (w, why) in ws.items() if w is None]
            if bad:
                log["skipped"].append({"map": mp, "seed": s, "why": bad})
            else:
                got.append(s)
                log["prefix_checks"].append(prefix_check(ws[80.0][0], ws[300.0][0], mp, s))
                for T, (w, _) in ws.items():
                    sid = sid_of(mp, s, T)
                    d = OUT / "scenarios" / sid
                    d.mkdir(parents=True, exist_ok=True)
                    for k in ("context", "initial_observations", "queryable_observations", "ground_truth"):
                        (d / f"{k}.json").write_text(json.dumps(w["scn"][k], indent=1) + "\n")
                    log["scenes"][sid] = scene_stats(w, gt_world(w["scn"]), mp, s, T)
        log["seeds"][mp] = got
    (OUT / "scenes.json").write_text(json.dumps(log, indent=1))
    print(json.dumps(log["seeds"]), "skipped", len(log["skipped"]))
    print(json.dumps(log["prefix_checks"], indent=0))


def prefix_check(w80, w300, mp, s):
    r80, r300 = w80["routes"], w300["routes"]
    routes_prefix = all(r300[v][: len(r80[v]) - 1] == r80[v][:-1] and r80[v][-1] in r300[v] for v in r80)
    sens_same = {k: (x["profile"], x["junction"]) for k, x in w80["sensors"].items()} == \
                {k: (x["profile"], x["junction"]) for k, x in w300["sensors"].items()}
    key = lambda r: json.dumps({k: v for k, v in r.items() if k not in ("exit_time", "exit_direction", "tracklet_id", "not_observed")},  # noqa: E731
                               sort_keys=True)
    q80 = sorted(key(r) for r in w80["scn"]["queryable_observations"])
    q300 = sorted(key(r) for r in w300["scn"]["queryable_observations"] if r["time"] <= 80.0)
    ext80 = max((r["time"] for r in w80["scn"]["queryable_observations"]), default=0)
    return {"map": mp, "seed": s, "routes_prefix": routes_prefix, "sensors_same": sens_same,
            "records_le80_same_ignoring_exit_and_tracklet_token": q80 == q300, "n80": len(q80), "n300_le80": len(q300),
            "max_record_time_80": ext80,
            "records_80_exit_not_observed_because_exit_after_80": sum(
                1 for r in w80["scn"]["queryable_observations"] if "exit_direction" in (r.get("not_observed") or [])), "vehicles_same": w80["scn"]["context"]["vehicles"] == w300["scn"]["context"]["vehicles"]}


def scene_stats(w, gw, mp, s, T):
    scn = w["scn"]
    road = set(scn["context"]["map"].get("road_nodes", ()))
    seg = {(x["from"], x["to"]): float(x["length_m"]) for x in scn["context"]["map"]["segments"]}
    ev = {v: [(j, t) for j, t in arr[1:] if 0 < t <= T and j not in road] for v, arr in w["routes"].items()}
    plen = {v: round(sum(seg[(a[0], b[0])] for a, b in zip(arr, arr[1:]) if b[1] <= T), 1) for v, arr in w["routes"].items()}
    recs = scn["queryable_observations"]
    sens = {x["sensor_id"]: x for x in scn["context"]["sensors"]}
    ident = sum(1 for r in recs if sens[r["sensor_id"]]["profile"] == "lpr_rgb")
    n_j = len([j for j in scn["context"]["map"]["junctions"] if j not in road])
    passes = sum(len(x) for x in ev.values())
    observed = sum(1 for v, x in ev.items() for j, t in x if any(s_["junction"] == j for s_ in sens.values()))
    logs = scn["ground_truth"]["sensor_logs"]
    allr = [r for rs in logs.values() for r in rs if 0 < r["time"] <= T]
    per_v = {v: sum(1 for r in allr if r.get("true_vehicle") == v) for v in w["routes"]}
    comp = {"plate": sum(1 for r in recs if r.get("plate")), "appearance": sum(1 for r in recs if r.get("color")),
            "direction": sum(1 for r in recs if r.get("entry_direction") or r.get("exit_direction")),
            "anonymous_time_only": sum(1 for r in recs if not (r.get("plate") or r.get("color") or r.get("entry_direction")
                                                                or r.get("exit_direction")))}
    starts = sorted({arr[0][0] for arr in w["routes"].values()})
    density = {"junction_coverage": round(len({x["junction"] for x in sens.values()}) / n_j, 3),
               "start_lpr_sensors": len(starts), "quota_sensors": len(sens) - len(starts),
               "route_observation_coverage": round(observed / passes, 3) if passes else None,
               "later_records_per_vehicle": per_v, "vehicles_without_later_record": sum(1 for x in per_v.values() if x == 0),
               "record_composition": comp}
    return {"map": mp, "seed": s, "t_now": T, "junctions": n_j, "sensors": len(sens), "density": density,
            "sensor_coverage": round(len(sens) / n_j, 3),
            "profiles": dict(collections.Counter(x["profile"] for x in sens.values())),
            "passes_per_vehicle": {v: len(x) for v, x in ev.items()},
            "distinct_junctions_per_vehicle": {v: len({j for j, _ in x}) for v, x in ev.items()},
            "path_m": plen, "records": len(recs), "records_with_plate": ident,
            "identity_fraction": round(ident / len(recs), 3) if recs else None,
            "passes_observed": observed, "passes_total": passes}


# ------------------------------------------------------------------ questions (bound on the 80 s scene)
PH = {"A": "{{VA}}", "B": "{{VB}}", "C": "{{VC}}"}


def bind(mp, seed):
    """[(fam, params, junctions, text_template, bound_on, note)] for one world."""
    from grayagent.benchmark.stqa.stage_a import gt_world
    from grayagent.benchmark import hq_meet as HM; from grayagent.benchmark import hq_rules6 as R6
    out = []
    for fam in FAMS:
        for T in sorted(DURS, key=lambda d: d != BIND_T):   # BIND_T first (80 s in round 12); the other only as fallback
            set_window(T)
            w0, _ = world(mp, seed, T)
            scn = w0["scn"]
            gw = gt_world(scn)
            note = None
            try:
                if fam == "MC":
                    q = HM.questions(scn, gw)[0][0]
                elif fam in ("G1", "G3"):          # bench v1: newcombo selection rules (hidden world only), diag9 text
                    from grayagent.benchmark import newcombo as NC
                    from grayagent.benchmark import texts_g as D9
                    sel = NC.sel_g1(scn, gw) if fam == "G1" else NC.sel_g3(scn, gw)
                    if sel is None:
                        raise LookupError(f"{fam} rule found no question")
                    ctx = scn["context"]
                    if fam == "G1":
                        pr, js, tx = {"J": sel["J"], "K": sel["K"]}, [sel["J"], sel["K"]], D9.text_g1(ctx, sel["J"], sel["K"])
                    else:
                        pr, js, tx = dict(sel), [sel["X"], sel["Y"]], D9.text_g3(ctx, sel["V"], sel["X"], sel["Y"])
                    road = set(ctx["map"].get("road_nodes", ()))
                    if set(js) & road:             # as hq_b6.all_questions: a rule that picks a road node is skipped
                        raise LookupError(f"{fam}: skipped (its rule picked a road node {sorted(set(js) & road)})")
                    q = {"fam": fam, "form": "choice", "params": pr, "junctions": js, "text": tx}
                elif fam not in ("RC", "YX"):     # round 15: every other template via hq_b6.all_questions (unchanged rules)
                    from grayagent.benchmark import hq_b6 as B6; from grayagent.benchmark import hq_smt as HS
                    qs, notes = B6.all_questions(scn, gw, HS.model_for(scn)[0])
                    q = next((x for x in qs if x["fam"] == fam), None)
                    if q is None:
                        raise LookupError("; ".join(n for n in notes if fam in n) or "template not built by its rule")
                else:
                    qs, notes = R6.rules(scn, gw)
                    q = next((x for x in qs if x["fam"] == fam), None)
                    if q is None:
                        raise LookupError("; ".join(n for n in notes if n.startswith(fam)))
            except (LookupError, IndexError, ValueError, StopIteration) as e:
                note = f"{int(T)} s rule could not build: {e}"
                continue
            extra = {} if fam in ("RC", "YX", "MC") else {"q": {k: v for k, v in q.items() if k != "text"}, "text80": q["text"]}
            out.append(dict(fam=fam, params=q["params"], junctions=q["junctions"], bound_on=int(T), note=note, **extra))
            break
        else:
            out.append(dict(fam=fam, params=None, junctions=None, bound_on=None, note="no duration could build"))
    set_window(80.0)
    return out


def qtext_generic(text80, T):
    """Module texts hard-code the 80 s window; only numbers that follow a space, '(', '=' or '[' are window values
    (a junction name such as J80 is preceded by J and is left alone)."""
    import re
    return re.sub(r"(?<=[ (=\[])80(?!\d)", f"{int(T)}", text80)


def qtext(fam, params, T, veh):
    from grayagent.benchmark import hq_meet as HM; from grayagent.benchmark import hq_rules6 as R6
    ph = dict(PH)
    if fam == "RC":
        t = R6.q_rc(params["V"], params["J"], ph)["text"]
    elif fam == "YX":
        t = R6.q_yx(params["V"], params["X"], params["Y"], ph)["text"]
    else:
        t = f"How many times did {ph[params['U']]} and {ph[params['W']]} meet head-on by t = 80 s? {HM.DEF}"
    assert "{{" in t
    t = t.replace("80", f"{int(T)}")
    for v, p in PH.items():
        t = t.replace(p, veh[v])
    return t


def rings_removed(ctx, junctions):
    """E2 removal: sensors at the question's junctions, else the first undirected hop ring holding a sensor."""
    at_j = collections.defaultdict(list)
    for s in ctx["sensors"]:
        at_j[s["junction"]].append(s["sensor_id"])
    nb = collections.defaultdict(set)
    for s in ctx["map"]["segments"]:
        nb[s["from"]].add(s["to"])
        nb[s["to"]].add(s["from"])
    seen, ring, d = set(junctions), set(junctions), 0
    while ring:
        rem = sorted(sid for j in ring for sid in at_j.get(j, []))
        if rem:
            return rem, d
        ring = {n for j in ring for n in nb[j]} - seen
        seen |= ring
        d += 1
    return [], None


# ------------------------------------------------------------------ labelling (one subprocess per job)
def truth_in(form, allowed, truth):
    """Hidden truth inside the allowed answer (as the earlier motion pilot)."""
    if allowed is None:
        return None
    if form == "range":
        if truth is None:
            return bool(allowed.get("may_not_happen") or allowed.get("never"))
        return allowed["min"] is not None and allowed["min"] - 0.05 <= truth <= allowed["max"] + 0.05
    if isinstance(allowed, list):
        return truth in allowed
    if isinstance(allowed, dict) and isinstance(truth, dict):
        return all((a == "either" or a == truth.get(k)) if not isinstance(a, list) else truth.get(k) in a
                   for k, a in allowed.items())
    return None


def caps(m, fam, p):
    return m.N[p["V"]] if fam in ("RC", "YX") else m.N[p["U"]] + m.N[p["W"]]


def one(sid, fam, params_json, cond, removed_json, out):
    import z3  # noqa: F401
    from grayagent.benchmark.stqa.stage_a import gt_world
    from grayagent.benchmark import hq_build as HB; from grayagent.benchmark import hq_check as HC; from grayagent.benchmark import hq_meet as HM; from grayagent.benchmark import hq_rep as HR; from grayagent.benchmark import hq_smt as HS
    p = json.loads(params_json)
    if os.environ.get("MT_CHECK_S") and fam not in ("RC", "YX", "MC"):   # freeze v1.1: hq_b6 templates only (dev seeds only until a versioned rule adopts it)
        _init = HC.Checker.__init__
        HC.Checker.__init__ = lambda self, m, km, ss, timeout_s=120: _init(self, m, km, ss, float(os.environ["MT_CHECK_S"]))
    d = OUT / "scenarios" / sid
    scn = {k: json.loads((d / f"{k}.json").read_text()) for k in
           ("context", "initial_observations", "queryable_observations", "ground_truth")}
    T = float(scn["context"]["t_now"])
    scn.update(scenario_id=sid, t_now=T, never_observable=[], notes="")
    set_window(T)
    gw = gt_world(scn)
    t0 = time.time()
    m, km = HS.model_for(scn)
    t_model = time.time() - t0
    ss = sorted(km)
    if cond == "E2":
        rem = set(json.loads(removed_json))
        ss = [x for x in ss if x not in rem]
    if fam in ("G1", "G3"):                   # bench v1: compositions, newcombo encodings, count cap = z3 positions N
        from grayagent.benchmark import newcombo as NC
        pp = p["params"]
        C = HC.Checker(m, km, ss, timeout_s=float(os.environ.get("MT_CHECK_S", "60")))
        if fam == "G1":
            cap = max(m.N[v] for v in ("A", "B", "C"))
            enc, over = NC.g1_enc(m, pp["J"], pp["K"], cap)
            py, rob = (lambda x: NC.g1_py(x, pp["J"], pp["K"])), HC.robust_terms(m, ["A", "B", "C"], [T], [0])
        else:
            cap = m.N[pp["V"]]
            enc, over = NC.g3_enc(m, pp["V"], pp["X"], pp["Y"], cap)
            py, rob = (lambda x: NC.g3_py(x, pp["V"], pp["X"], pp["Y"])), HC.robust_terms(m, [pp["V"]], [T], [0])
        t1 = time.time()
        raw = C.values(None, list(enc), py, rob, enc=lambda e, v: enc[v])
        st = {k: v["status"] for k, v in raw.items()}
        allowed = None if "timeout" in st.values() else \
            sorted((k for k, x in st.items() if x in ("robust", "boundary")), key=lambda k: (isinstance(k, str), str(k).zfill(3)))
        st1, _ = C.status(over, [])
        if st1 != "infeasible":
            allowed = None
        sec = time.time() - t1
        ok, nw = HB.witness_ok({"raw": raw})
        truth = py(gw)
        res = dict(sid=sid, fam=fam, form="choice", params=pp, cond=cond, t_now=T, N=dict(m.N), cap=cap,
                   cap_plus_1_status=st1, status="ok" if allowed is not None else
                   ("z3_timeout" if "timeout" in st.values() or st1 == "timeout" else "unlabelled"),
                   allowed=allowed, label_raw={str(k): v for k, v in raw.items()}, truth=truth,
                   truth_in_allowed=allowed is not None and truth in allowed, witness_checks_ok=ok, n_witnesses=nw,
                   label_seconds=round(sec, 2), model_seconds=round(t_model, 2), n_sensors_used=len(ss))
        Path(out).write_text(json.dumps(res, default=str))
        return
    if fam not in ("RC", "YX", "MC"):         # round 15: generic templates, hq_b6.label unchanged (its own Checker)
        from grayagent.benchmark import hq_b6 as B6
        q = p
        road = set(scn["context"]["map"].get("road_nodes", ()))
        HR.CAP_DJ = len([j for j in scn["context"]["map"]["junctions"] if j not in road])   # DJ <= #junctions
        t1 = time.time()
        raw, allowed = B6.label(m, km, q, ss)
        sec = time.time() - t1
        ok, nw = HB.witness_ok({"raw": raw})
        truth = B6.truth(q, gw, m)
        rawj = json.dumps(raw, default=str)
        res = dict(sid=sid, fam=fam, form=q["form"], params=q["params"], cond=cond, t_now=T, N=dict(m.N),
                   cap=HR.CAP_DJ if fam == "DJ" else None, cap_plus_1_status="structural (DJ <= #junctions)" if fam == "DJ" else None,
                   status="ok" if allowed is not None else ("z3_timeout" if '"timeout"' in rawj else "unlabelled"),
                   allowed=allowed, label_raw=raw, truth=truth, truth_in_allowed=truth_in(q["form"], allowed, truth),
                   witness_checks_ok=ok, n_witnesses=nw, label_seconds=round(sec, 2), model_seconds=round(t_model, 2),
                   n_sensors_used=len(ss))
        Path(out).write_text(json.dumps(res, default=str))
        return
    p = p.get("params", p) if isinstance(p, dict) and "fam" in p else p
    C = HC.Checker(m, km, ss, timeout_s=CHECK_TIMEOUT)
    if fam == "RC":
        V, J = p["V"], p["J"]
        expr, py, rob = HB.z_rc(m, V, J), (lambda x: HB.py_rc(x, V, J)), HC.robust_terms(m, [V], [T], [0])
    elif fam == "YX":
        V, X, Y = p["V"], p["X"], p["Y"]
        expr, py, rob = HR.z_yx(m, V, X, Y), (lambda x: HR.py_yx(x, V, X, Y)), HC.robust_terms(m, [V], [T], [0])
    else:
        U, W = p["U"], p["W"]
        expr, py = HS.meet_count(m, U, W, T), (lambda x: len(HM.meetings(x, U, W)))
        rob = HC.robust_terms(m, [U, W], [T], [0])
    cap = caps(m, fam, p)
    t1 = time.time()
    r = C.int_q(expr, py, rob, cap)
    allowed = HB._int_allowed(r)
    st1, _ = C.status(expr >= cap + 1, rob)
    sec = time.time() - t1
    ok, nw = HB.witness_ok({"raw": r})
    truth = py(gw)
    rawj = json.dumps(r, default=str)
    res = dict(sid=sid, fam=fam, params=p, cond=cond, t_now=T, N=dict(m.N), cap=cap, cap_plus_1_status=st1,
               status="ok" if allowed is not None else ("z3_timeout" if '"timeout"' in rawj else "unlabelled"),
               allowed=allowed, label_raw=r, truth=truth, truth_in_allowed=(truth in allowed) if allowed else None,
               witness_checks_ok=ok, n_witnesses=nw, label_seconds=round(sec, 2), model_seconds=round(t_model, 2),
               n_sensors_used=len(ss))
    Path(out).write_text(json.dumps(res, default=str))


def jobs(only=None):
    B = json.loads((OUT / "bindings.json").read_text())
    J = []
    for key, bl in B.items():
        mp, seed = key.split("|")
        for b in bl:
            if b["params"] is None:
                continue
            for T in [d for d in DURS if str(int(d)) in os.environ.get("MT_LABEL_DURS", "80,300").split(",")]:
                for cond in ("E1", "E2"):
                    sid = sid_of(mp, int(seed), T)
                    if cond == "E2" and not b["junctions"]:     # freeze rules v1: E2 undefined without a junction
                        continue
                    ids = os.environ.get("MT_ONLY_IDS")      # freeze v1.1: relabel exactly the listed unfinished inputs
                    if ids and f"{sid}-{b['fam']}-{cond}" not in set(json.loads(Path(ids).read_text())):
                        continue
                    if only and not all(o in f"{sid}-{b['fam']}-{cond}" for o in only.split(",")):
                        continue
                    J.append((sid, b["fam"], json.dumps(b.get("q") or b["params"]), cond, json.dumps(b["removed"])))
    return J


def run_job(job, tmp):
    sid, fam, pj, cond, rj = job
    out = tmp / f"{sid}-{fam}-{cond}.json"
    t0 = time.time()
    cmd = [sys.executable, "-m", "grayagent.benchmark.build", "one", sid, fam, pj, cond, rj, str(out)]
    try:
        def _cap():                       # night 2026-11-21: per-labeller address-space cap (MT_MEM_GB, default 32)
            import resource
            g = int(os.environ.get("MT_MEM_GB", "32")) << 30
            resource.setrlimit(resource.RLIMIT_AS, (g, g))
        p = subprocess.run(cmd, timeout=WALL, capture_output=True, text=True, preexec_fn=_cap, env=P.subprocess_env())
        if p.returncode != 0 or not out.exists():
            return dict(sid=sid, fam=fam, cond=cond, status="error", returncode=p.returncode,
                        err=p.stderr[-1500:] or f"no message (return code {p.returncode}: killed by a signal or out of memory)",
                        wall=round(time.time() - t0, 1))
        r = json.loads(out.read_text())
    except subprocess.TimeoutExpired:
        return dict(sid=sid, fam=fam, cond=cond, status="wall_timeout", wall=WALL)
    r["wall"] = round(time.time() - t0, 1)
    return r


def cmd_bind():
    S = json.loads((OUT / "scenes.json").read_text())
    B = {}
    for mp, seeds in S["seeds"].items():
        for s in seeds:
            bl = bind(mp, s)
            ctx = json.loads((OUT / "scenarios" / sid_of(mp, s, 80.0) / "context.json").read_text())
            for b in bl:
                if b["params"] is not None:
                    b["removed"], b["ring"] = rings_removed(ctx, b["junctions"])
            B[f"{mp}|{s}"] = bl
    (OUT / "bindings.json").write_text(json.dumps(B, indent=1))
    for k, bl in B.items():
        for b in bl:
            print(k, b["fam"], b["params"], "junctions", b["junctions"], "bound_on", b["bound_on"], "E2 removes",
                  b.get("removed"), "ring", b.get("ring"), b["note"] or "")


def cmd_label(only, workers, tag):
    tmp = WORK / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    J = jobs(only)
    print(len(J), "jobs", flush=True)
    res = []
    t0 = time.time()
    with ThreadPoolExecutor(workers) as ex:
        for r in ex.map(lambda j: run_job(j, tmp), J):
            res.append(r)
            print(f"{r['sid']:24} {r['fam']} {r['cond']} {r['status']:12} wall {r.get('wall')} allowed {r.get('allowed')} "
                  f"truth {r.get('truth')} cap {r.get('cap')} cap+1 {r.get('cap_plus_1_status')} "
                  f"wit {r.get('witness_checks_ok')}/{r.get('n_witnesses')} {r.get('err', '')[-300:]}", flush=True)
    outp = WORK / f"labels_{tag}.json"
    old = json.loads(outp.read_text()) if outp.exists() else []
    keyf = lambda r: (r["sid"], r["fam"], r["cond"])  # noqa: E731
    new = {keyf(r): r for r in old}
    new.update({keyf(r): r for r in res})
    outp.write_text(json.dumps(list(new.values()), indent=1, default=str))
    print("wall total", round(time.time() - t0, 1))


def cmd_items(tag):
    from grayagent.benchmark import hq_rules6 as R6
    B = json.loads((OUT / "bindings.json").read_text())
    lab = {(r["sid"], r["fam"], r["cond"]): r for r in json.loads((WORK / f"labels_{tag}.json").read_text())}
    items, gaps = [], []
    for key, bl in B.items():
        mp, seed = key.split("|")
        for b in bl:
            for T in [d for d in DURS if str(int(d)) in os.environ.get("MT_LABEL_DURS", "80,300").split(",")]:
                sid = sid_of(mp, int(seed), T)
                ctx = json.loads((OUT / "scenarios" / sid / "context.json").read_text())
                veh = R6.veh_text({"context": ctx})
                for cond in ("E1", "E2"):
                    iid = f"{sid}-{b['fam']}-{cond}"
                    if cond == "E2" and b["params"] is not None and not b["junctions"]:
                        gaps.append({"item_id": iid, "why": "E2 undefined (the question has no junction)"})
                        continue
                    if b["params"] is None:
                        gaps.append({"item_id": iid, "why": b["note"]})
                        continue
                    r = lab.get((sid, b["fam"], cond))
                    ok = bool(r and r.get("status") == "ok" and r.get("witness_checks_ok") and r.get("truth_in_allowed")
                              and r.get("cap_plus_1_status") not in ("robust", "boundary"))
                    if not ok:
                        gaps.append({"item_id": iid, "why": (r or {}).get("status", "not labelled"),
                                     "cap_plus_1": (r or {}).get("cap_plus_1_status")})
                    sens = sorted(x["sensor_id"] for x in ctx["sensors"])
                    if cond == "E2":
                        sens = [x for x in sens if x not in set(b["removed"])]
                    items.append(dict(
                        item_id=iid, scenario_id=sid, base_scenario=sid_of(mp, int(seed), 300.0), group=f"{mp}|T{int(T)}",
                        map=mp, seed=int(seed), t_now=T, fam=b["fam"], form=(b.get("q") or {}).get("form", "count"),
                        question=qtext_generic(b["text80"], T) if b.get("text80") else qtext(b["fam"], b["params"], T, veh),
                        text_version="mt15-v1" if b.get("text80") else "mt12-v1", params=b["params"],
                        question_junctions=b["junctions"], bound_on=b["bound_on"], condition=cond, evidence_base=cond,
                        e2_removed=b["removed"] if cond == "E2" else [], e2_ring=b["ring"] if cond == "E2" else None,
                        in_run=ok, sensors_included=sens, partial_sensors=[],
                        truth=(r or {}).get("truth"), allowed=(r or {}).get("allowed"), label_raw=(r or {}).get("label_raw"),
                        truth_in_allowed=(r or {}).get("truth_in_allowed"),
                        cap_check={"cap": (r or {}).get("cap"), "cap_plus_1_status": (r or {}).get("cap_plus_1_status")},
                        z3_positions_N=(r or {}).get("N"), witness_worlds_checked=(r or {}).get("n_witnesses"),
                        witness_ok=(r or {}).get("witness_checks_ok"), label_seconds=(r or {}).get("label_seconds"),
                        label_wall=(r or {}).get("wall"), label_status=(r or {}).get("status")))
    suf = os.environ.get("MT_ITEMS_SUFFIX", "")          # freeze v1.1 writes items_v11.json / gaps_v11.json
    (OUT / f"items{suf}.json").write_text(json.dumps(items, indent=1, default=str))
    (OUT / f"gaps{suf}.json").write_text(json.dumps(gaps, indent=1))
    print(len(items), "items,", sum(x["in_run"] for x in items), "in run; gaps", len(gaps))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "one":
        one(*sys.argv[2:8])
        sys.exit(0)
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["scenes", "bind", "label", "items"])
    ap.add_argument("--only")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--tag", default="all")
    a = ap.parse_args()
    if a.cmd == "scenes":
        cmd_scenes()
    elif a.cmd == "bind":
        cmd_bind()
    elif a.cmd == "label":
        cmd_label(a.only, a.workers, a.tag)
    elif a.cmd == "items":
        cmd_items(a.tag)
