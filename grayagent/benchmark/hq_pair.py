"""HQ round 4: heterogeneous-information pairs, two composite families, sub-question diagnostics.

  python -m grayagent.benchmark.hq_pair

Every variant is a new input built from a dev scene; its labels are recomputed on that input (never copied).
  H-ID   noplate: 'plate' deleted from every log record (initial t = 0 records kept: they anchor the vehicles);
         noapp: also 'color' and 'vehicle_type' deleted.
  H-DIR  nodir: 'entry_direction', 'exit_direction', 'not_observed' deleted from every log record.
  H-CMP  nocmp: the question's junction sensors (its E2 removal set) give the same records but no completeness:
         for labelling the records become always-present evidence and the sensor's coverage key stays off; the
         prompt lists them under 'records without completeness guarantee'.
  H-DUP  dup: a second sensor at the RC question's junction J, with one record per true passage at J in (0, 80]
         (same times; presence fields if J's sensor exposes identity and directions, else event-camera directions);
         labelled with PER_SENSOR_MATCH (one passage may be recorded once by each sensor).
Selection inside each group (solver results, seed order): the first question whose allowed answer changes between the
richest and the poorest version, and the first whose answer does not change.
  CX  (CB both / CA only-U) for the pair with most common true junctions; per junction the conjunction is checked in
      one consistent world (never by intersecting may-sets). Scenes: first 2 (seed order) whose pair has >= 1 common
      and >= 1 U-only junction. E1 and E2 (E2: sensors at the common junctions).
  JF  conditions 'v passes j at least once in (0, 80]' that are possible-but-not-certain under the scene's IV-E2
      evidence; cross-vehicle pairs in sorted order: the first jointly infeasible pair and the first jointly feasible
      pair. Scenes 170000-170002.
  SUB sub-questions of 170004-YX-E2 and 170004-FS-E2 on the same evidence.
Output: data/sets/pair/.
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
from grayagent.benchmark import hq_build as HB
from grayagent.benchmark import hq_check as HC
from grayagent.benchmark import hq_rep as HR
from grayagent.benchmark import hq_smt as HS

ROOT = P.REPO
DEV = P.SETS / "dev"
OUT = P.SETS / "pair"
T, R = 80.0, HS.R
DEV_ITEMS = {x["item_id"]: x for x in json.loads((DEV / "items.json").read_text())} if (DEV / "items.json").exists() else {}  # legacy set (not shipped)


class PairModel(HS.Model):
    PER_SENSOR_MATCH = True


def load(sid):
    d = DEV / "scenarios" / sid
    scn = {k: json.loads((d / f"{k}.json").read_text()) for k in
           ("context", "initial_observations", "queryable_observations", "ground_truth")}
    scn["scenario_id"] = sid
    return scn


def model(scn):
    keys = [(s["sensor_id"], *s["queryable_time_range"]) for s in scn["context"]["sensors"]]
    return PairModel(scn, keys), {s["sensor_id"]: (s["sensor_id"], *s["queryable_time_range"]) for s in
                                  scn["context"]["sensors"]}


def strip(scn, keys):
    s = copy.deepcopy(scn)
    for r in s["queryable_observations"]:
        for k in keys:
            r.pop(k, None)
    return s


FIELDS = {"lpr_rgb": ["plate", "color", "vehicle_type", "entry_direction", "exit_direction"],
          "appearance_rgb": ["color", "vehicle_type", "entry_direction", "exit_direction"],
          "event_camera": ["entry_direction", "exit_direction"], "radar": ["entry_direction", "exit_direction"],
          "presence": []}


def relabel_fields(s, drop):
    """Prompt-side capability text follows the fields the records of this version actually carry."""
    for x in s["context"]["sensors"]:
        x["fields_hq"] = [f for f in FIELDS[x["profile"]] if f not in drop]
    return s


def variant(scn, kind, it):
    """(scn for the prompt, scn for labelling, active full-log sensors, partial sensors)."""
    allS = sorted(x["sensor_id"] for x in scn["context"]["sensors"])
    if kind == "full":
        return scn, scn, allS, []
    if kind == "noplate":
        s = relabel_fields(strip(scn, ["plate"]), ["plate"])
        return s, s, allS, []
    if kind == "noapp":
        s = relabel_fields(strip(scn, ["plate", "color", "vehicle_type"]), ["plate", "color", "vehicle_type"])
        return s, s, allS, []
    if kind == "nodir":
        s = relabel_fields(strip(scn, ["entry_direction", "exit_direction", "not_observed"]), ["entry_direction", "exit_direction", "not_observed"])
        return s, s, allS, []
    if kind == "nocmp":
        part = DEV_ITEMS[it["item_id"].replace("-E1", "-E2")]["sensors_removed"]
        lab = copy.deepcopy(scn)
        moved = [r for r in lab["queryable_observations"] if r["sensor_id"] in part]
        lab["queryable_observations"] = [r for r in lab["queryable_observations"] if r["sensor_id"] not in part]
        lab["initial_observations"] += moved
        return scn, lab, [x for x in allS if x not in part], part
    if kind == "dup":
        s = copy.deepcopy(scn)
        J = it["params"]["J"]
        orig = next(x for x in s["context"]["sensors"] if x["junction"] == J)
        rich = bool({"plate", "color"} & set(orig.get("exposed_attributes", [])))   # identity / appearance sensor
        prof = "presence" if rich else "event_camera"
        sid = ("P2_" if rich else "E2_") + J
        s["context"]["sensors"].append({"sensor_id": sid, "kind": prof, "profile": prof, "junction": J,
                                        "position": orig.get("position"), "capability": "",
                                        "exposed_attributes": [] if rich else ["entry_direction", "exit_direction"],
                                        "queryable_time_range": [0.0, 80.0]})
        w = gt_world(scn)
        n = 0
        for v, arr in w.items():
            for i, (j, t) in enumerate(arr):
                if j == J and 0 < t <= T:
                    rec = {"type": "detection", "sensor_id": sid, "profile": prof, "junction": J, "time": float(t),
                           "obs_id": f"{scn['scenario_id']}-DUP-{n}"}
                    if not rich:
                        rec["entry_direction"], rec["exit_direction"] = arr[i - 1][0], arr[i + 1][0]
                    s["queryable_observations"].append(rec)
                    n += 1
        return s, s, sorted(allS + [sid]), []
    raise ValueError(kind)


def dev_q(it):
    return dict(fam=it["fam"], params=it["params"], kind=it.get("kind"))


def label_variant(it, kind):
    scn = load(it["scenario_id"])
    ps, ls, act, part = variant(scn, kind, it)
    m, km = model(ls)
    t0 = time.time()
    lab = HB.label(m, km, dev_q(it), act)
    ok, nw = HB.witness_ok(lab)
    return {"base_item": it["item_id"], "variant": kind, "allowed": lab["allowed"], "label_raw": lab["raw"],
            "witness_checks_ok": ok, "n_witnesses": nw, "sensors_included": act, "partial_sensors": part,
            "label_seconds": round(time.time() - t0, 1), "_prompt_scn": ps}


GROUPS = {"H-ID": (["OR", "IV", "RC"], ["full", "noplate", "noapp"]),
          "H-DIR": (["PS", "SQ", "RC"], ["full", "nodir"]),
          "H-CMP": (["RC", "AT", "PS"], ["full", "nocmp"])}


def select(group):
    fams, kinds = GROUPS[group]
    cands = sorted((x for x in DEV_ITEMS.values() if x["condition"] == "E1" and x["fam"] in fams),
                   key=lambda x: (x["scenario_id"], fams.index(x["fam"])))
    changed = same = None
    log = []
    for it in cands:
        if changed and same:
            break
        r = label_variant(it, kinds[-1])
        diff = r["allowed"] != it["allowed"]
        log.append((it["item_id"], diff, r["label_seconds"]))
        if r["allowed"] is None:
            continue
        if diff and not changed:
            changed = (it, r)
        elif not diff and not same:
            same = (it, r)
    out = []
    for tag, pick in (("narrows", changed), ("redundant", same)):
        if not pick:
            continue
        it, last = pick
        for k in kinds:
            r = last if k == kinds[-1] else label_variant(it, k)
            out.append((group, tag, it, r))
    return out, log


def select_dup():
    out, log = [], []
    for want in ("rich", "poor"):
        for it in sorted((x for x in DEV_ITEMS.values() if x["condition"] == "E1" and x["fam"] == "RC"),
                         key=lambda x: x["scenario_id"]):
            scn = load(it["scenario_id"])
            sens = [s for s in scn["context"]["sensors"] if s["junction"] == it["params"]["J"]]
            if not sens:
                continue
            rich = bool({"plate", "color"} & set(sens[0].get("exposed_attributes", [])))
            if rich != (want == "rich"):
                continue
            rs = [label_variant(it, k) for k in ("full", "dup")]
            log.append((it["item_id"], want, rs[0]["allowed"], rs[1]["allowed"]))
            out += [("H-DUP", "redundant expected" if want == "rich" else "may narrow", it, r) for r in rs]
            break
    return out, log


# ----------------------------------------------------------------- CX, JF, SUB
def passes_any(m, v, j):
    return z3.Or([z3.And(HB.at(m, v, k, j), m.t[v][k] <= R(T)) for k in range(1, m.N[v] + 1)])


def build_cx():
    items = []
    for sid in json.loads((DEV / "build_log.json").read_text())["scenes"]:
        if len({x["scenario_id"] for x in items}) >= 2:
            break
        scn = load(sid)
        w = gt_world(scn)
        P = {v: {j for j, t in w[v][1:] if t <= T} for v in "ABC"}
        U, W = sorted(itertools.combinations("ABC", 2), key=lambda p: (-len(P[p[0]] & P[p[1]]), p))[0]
        if not (P[U] & P[W]) or not (P[U] - P[W]):
            continue
        m, km = model(scn)
        allS = sorted(km)
        common = sorted(P[U] & P[W])
        rem, rule = HB.removed_sensors(scn["context"], common)
        veh = {v: f"vehicle {v} (plate {scn['context']['vehicles'][v]['plate']})" for v in "ABC"}
        for fam, text, stmt in (
                ("CB", f"Which junctions did both {veh[U]} and {veh[W]} pass (each at least once during 0 < t <= 80 s)?",
                 lambda j: z3.And(passes_any(m, U, j), passes_any(m, W, j))),
                ("CA", f"Which junctions did {veh[U]} pass (at least once during 0 < t <= 80 s) that {veh[W]} did not "
                       f"pass during 0 < t <= 80 s?",
                 lambda j: z3.And(passes_any(m, U, j), z3.Not(passes_any(m, W, j))))):
            py = (lambda x, j: "yes" if j in {a for a, t in x[U][1:] if t <= T} and j in {a for a, t in x[W][1:] if t <= T}
                  else "no") if fam == "CB" else \
                 (lambda x, j: "yes" if j in {a for a, t in x[U][1:] if t <= T} and j not in {a for a, t in x[W][1:] if t <= T}
                  else "no")
            note = (" The first plate sighting at t = 0 is not a pass. Decide each junction jointly: 'must' = true in "
                    "every consistent world, 'may' = true in some consistent world but not all.")
            for cond, ss in (("E1", allS), ("E2", [s for s in allS if s not in rem])):
                C = HC.Checker(m, km, ss, timeout_s=60)
                rob = HC.robust_terms(m, [U, W], [T], [0])
                raw, out = {}, {}
                for j in sorted(m.jid):
                    r = C.bool_q(stmt(j), lambda x, j=j: py(x, j), rob)
                    raw[j] = r
                    st = {k: v["status"] for k, v in r.items()}
                    ok = sorted(k for k, s in st.items() if s in ("robust", "boundary"))
                    out[j] = None if "timeout" in st.values() else \
                        "yes" if ok == ["yes"] else "no" if ok == ["no"] else "either"
                okw, nw = HB.witness_ok({"raw": raw})
                items.append(dict(item_id=f"{sid}-{fam}-{cond}", qid=f"{sid}-{fam}", scenario_id=sid, fam=fam,
                                  form="junction_set", question=text + note, params=dict(U=U, W=W), condition=cond,
                                  in_run=True, sensors_included=ss, partial_sensors=[],
                                  sensors_removed=[] if cond == "E1" else rem,
                                  truth={j: py(w, j) for j in sorted(m.jid)},
                                  allowed=None if None in out.values() else out, witness_checks_ok=okw,
                                  n_witnesses=nw, label_raw=raw))
    return items


def build_jf():
    items = []
    for sid in ["T32D80_170000", "T32D80_170001", "T32D80_170002"]:
        scn = load(sid)
        w = gt_world(scn)
        m, km = model(scn)
        ev = DEV_ITEMS[f"{sid}-IV-E2"]["sensors_included"]
        C = HC.Checker(m, km, ev, timeout_s=60)

        def feas(c):
            m.s.push()
            m.s.add(c, m.d == 0)
            m.s.set("timeout", 60000)
            r = m.s.check(*C.assume)
            m.s.pop()
            return r

        unc = [(v, j) for v in "ABC" for j in sorted(m.jid)
               if feas(passes_any(m, v, j)) == z3.sat and feas(z3.Not(passes_any(m, v, j))) == z3.sat]
        pool = [(v, j, pos) for v, j in unc for pos in (True, False)]
        lit = lambda c: passes_any(m, c[0], c[1]) if c[2] else z3.Not(passes_any(m, c[0], c[1]))  # noqa: E731
        pairs = [(a, b) for a, b in itertools.combinations(pool, 2) if a[:2] != b[:2]]
        pairs.sort(key=lambda ab: (ab[0][0] == ab[1][0], not (ab[0][2] and ab[1][2])))   # cross-vehicle, positive first
        found = {}
        for a, b in pairs[:400]:
            r = feas(z3.And(lit(a), lit(b)))
            key = "jointly_infeasible" if r == z3.unsat else "jointly_feasible" if r == z3.sat else None
            if key and key not in found:
                found[key] = (a, b)
            if len(found) == 2:
                break
        veh = {v: f"vehicle {v} (plate {scn['context']['vehicles'][v]['plate']})" for v in "ABC"}
        rem = DEV_ITEMS[f"{sid}-IV-E2"]["sensors_removed"]
        for key, (a, b) in sorted(found.items()):
            st, md = C.status(z3.And(lit(a), lit(b)), HC.robust_terms(m, sorted({a[0], b[0]}), [T], [0]))
            holds = lambda x, c: any(jj == c[1] and 0 < t <= T for jj, t in x[c[0]][1:]) == c[2]  # noqa: E731
            gt = lambda c: holds(w, c)  # noqa: E731
            wit = C.witness(md, lambda x: "both" if holds(x, a) and holds(x, b) else "not both", "both") if md else None
            txt = lambda c: (f"{veh[c[0]]} passed junction {c[1]} at least once" if c[2] else  # noqa: E731
                             f"{veh[c[0]]} did NOT pass junction {c[1]}")
            items.append(dict(
                item_id=f"{sid}-JF-{key}", qid=f"{sid}-JF-{key}", scenario_id=sid, fam="JF", form="jf",
                question=(f"Condition 1: {txt(a)} during 0 < t <= 80 s. "
                          f"Condition 2: {txt(b)} during 0 < t <= 80 s. "
                          "(The first plate sighting at t = 0 is not a pass.) For each condition, is it possible, i.e. "
                          "true in at least one world consistent with all the evidence? And is it possible that BOTH "
                          "hold in the same consistent world?"),
                params=dict(c1=list(a), c2=list(b)), condition="E2", in_run=True, sensors_included=ev,
                partial_sensors=[], sensors_removed=rem,
                truth={"c1": gt(a), "c2": gt(b)},
                allowed={"c1": "possible", "c2": "possible", "both": "possible" if key == "jointly_feasible" else "impossible"},
                witness_checks_ok=(wit is None or (wit["matches"] and wit["verify_ext"] == "ok")),
                n_witnesses=int(wit is not None), label_raw={"joint_status": st, "witness": wit,
                                                           "uncertain_statements": len(unc), "selection": key}))
    return items


def build_sub():
    sid = "T32D80_170004"
    scn = load(sid)
    w = gt_world(scn)
    m, km = model(scn)
    veh = "vehicle C (plate XR-C)"
    note = " A pass is an arrival with 0 < t <= 80 s; the first plate sighting at t = 0 is not a pass."
    out = []
    yx = DEV_ITEMS.get(f"{sid}-YX-E2") or json.loads((P.SETS / "rep/items.json").read_text())
    rep = {x["item_id"]: x for x in json.loads((P.SETS / "rep/items.json").read_text())}
    ev_yx, ev_fs = rep[f"{sid}-YX-E2"]["sensors_included"], rep[f"{sid}-FS-E2"]["sensors_included"]

    def before_cnt(mm):
        tot = HB.z_rc(mm, "C", "T1b")
        for fs, ks in HB.chain(mm, "C", "N2b", 0):
            cnt = z3.Sum([z3.If(z3.And(HB.at(mm, "C", p, "T1b"), mm.t["C"][p] < mm.t["C"][ks]), 1, 0)
                          for p in range(1, mm.N["C"] + 1)])
            tot = z3.If(fs, cnt, tot)
        return tot

    def py_before(x):
        a = HB._first(x["C"], "N2b", 0)
        return sum(1 for j, t in x["C"][1:] if j == "T1b" and t <= T and (a is None or t < a))

    def second(mm):
        has, val = [], R(0)
        for f1, k1 in HB.chain(mm, "C", "T1b", 0):
            for f2, k2 in HB.chain(mm, "C", "T1b", k1):
                has.append(z3.And(f1, f2))
                val = z3.If(z3.And(f1, f2), mm.t["C"][k2], val)
        return (z3.Or(has) if has else z3.BoolVal(False)), val

    def py_second(x):
        a = HB._first(x["C"], "T1b", 0)
        return HB._first(x["C"], "T1b", a) if a is not None else None

    specs = [("SUB-YX-1", "170004-YX-E2", ev_yx, "range", f"At what time did {veh} first pass junction N2b?" + note,
              lambda: HB.z_at(m, "C", "N2b"), lambda x: HB.py_at(x, "C", "N2b")),
             ("SUB-YX-2", "170004-YX-E2", ev_yx, "count", f"How many times did {veh} pass junction T1b?" + note,
              lambda: HB.z_rc(m, "C", "T1b"), lambda x: HB.py_rc(x, "C", "T1b")),
             ("SUB-YX-3", "170004-YX-E2", ev_yx, "count",
              f"How many times did {veh} pass junction T1b strictly before its first pass of junction N2b? If it never "
              f"passed N2b by 80 s, count all its passes of T1b by 80 s." + note, lambda: before_cnt(m), py_before),
             ("SUB-FS-1", "170004-FS-E2", ev_fs, "range", f"At what time did {veh} first pass junction T1b?" + note,
              lambda: HB.z_at(m, "C", "T1b"), lambda x: HB.py_at(x, "C", "T1b")),
             ("SUB-FS-2", "170004-FS-E2", ev_fs, "range",
              f"At what time did {veh} pass junction T1b for the second time? If there was no second pass by 80 s, the "
              f"event did not happen (use may_not_happen)." + note, lambda: second(m), py_second)]
    for name, main, ev, form, text, zf, py in specs:
        C = HC.Checker(m, km, ev, timeout_s=60)
        if form == "count":
            r = C.int_q(zf(), py, HC.robust_terms(m, ["C"], [T], [0]), 8)
            allowed = HB._int_allowed(r)
        else:
            has, val = zf()
            r = C.range_q(has, val, py, [])
            mn, mx, ms = r["range"]["min"], r["range"]["max"], r["missing"]["status"]
            lo = None if mn["witness_value"] is None else float(mn["witness_value"])
            hi = None if mx["witness_value"] is None else float(mx["witness_value"])
            allowed = None if ms == "timeout" else {"min": lo, "max": hi, "may_not_happen": ms in ("robust", "boundary"),
                                                    "never": lo is None}
        okw, nw = HB.witness_ok({"raw": r})
        tv = py(w)
        out.append(dict(item_id=f"{sid}-{name}", qid=f"{sid}-{name}", scenario_id=sid, fam=name[:6], form=form,
                        question=text, params=dict(main=main), condition="E2", in_run=True, sensors_included=ev,
                        partial_sensors=[], sensors_removed=sorted(set(km) - set(ev)),
                        truth=None if tv is None else (float(tv) if form == "range" else tv), allowed=allowed,
                        witness_checks_ok=okw, n_witnesses=nw, label_raw=r))
    return out


def run(name):
    t0 = time.time()
    if name in GROUPS:
        res, log = select(name)
    elif name == "H-DUP":
        res, log = select_dup()
    else:
        return name, {"CX": build_cx, "JF": build_jf, "SUB": build_sub}[name](), [], round(time.time() - t0, 1)
    items = []
    for group, tag, it, r in res:
        vid = f"{it['scenario_id']}__{r['variant']}"
        items.append(dict(item_id=f"{it['item_id']}-{group}-{r['variant']}", qid=f"{it['qid']}-{group}",
                          scenario_id=vid, base_scenario=it["scenario_id"], fam=it["fam"], form=it["form"],
                          question=it["question"], params=it["params"], kind=it.get("kind"), condition=r["variant"],
                          group=group, pair_tag=tag, in_run=True, sensors_included=r["sensors_included"],
                          partial_sensors=r["partial_sensors"], sensors_removed=[], truth=it["truth"],
                          allowed=r["allowed"], witness_checks_ok=r["witness_checks_ok"], n_witnesses=r["n_witnesses"],
                          label_seconds=r["label_seconds"], label_raw=r["label_raw"], _prompt_scn=r["_prompt_scn"]))
    return name, items, log, round(time.time() - t0, 1)


def main():
    names = sys.argv[1:] or ["H-ID", "H-DIR", "H-CMP", "H-DUP", "CX", "JF", "SUB"]
    with ProcessPoolExecutor(len(names)) as ex:
        res = list(ex.map(run, names))
    OUT.mkdir(parents=True, exist_ok=True)
    keep = lambda x: (x.get("group") or x["fam"]) not in names and not (x["fam"] in ("CB", "CA") and "CX" in names) \
        and not (x["fam"].startswith("SUB") and "SUB" in names)  # noqa: E731
    items = [x for x in json.loads((OUT / "items.json").read_text()) if keep(x)] if sys.argv[1:] else []
    logs = json.loads((OUT / "build_log.json").read_text()) if sys.argv[1:] else {}
    for name, its, log, sec in res:
        logs[name] = {"selection_log": log, "seconds": sec}
        for it in its:
            ps = it.pop("_prompt_scn", None)
            d = OUT / "scenarios" / it["scenario_id"]
            if ps is not None:
                d.mkdir(parents=True, exist_ok=True)
                for k in ("context", "initial_observations", "queryable_observations", "ground_truth"):
                    (d / f"{k}.json").write_text(json.dumps(ps[k], indent=1) + "\n")
            elif not d.exists():
                shutil.copytree(DEV / "scenarios" / it["scenario_id"], d)
            items.append(it)
        print(name, len(its), "items", sec, "s", flush=True)
    (OUT / "items.json").write_text(json.dumps(items, indent=1, default=str) + "\n")
    (OUT / "build_log.json").write_text(json.dumps(logs, indent=1, default=str) + "\n")
    for it in items:
        a = it["allowed"]
        if it["form"] == "junction_set" and a:
            a = {k: v for k, v in a.items() if v != "no"}
        print(it["item_id"], it.get("pair_tag", ""), "allowed", json.dumps(a)[:160], "wit", it["witness_checks_ok"],
              it.get("label_seconds", ""))


if __name__ == "__main__":
    sys.exit(main())
