"""Development instances for the three evidence conditions. CPU only, no model call.
Development worlds only: the six single-vehicle pilot worlds (T05 190000 / 190002 / 190003, BB 190000 / 190001 /
190002; dev since tonight's runs); held-out and learning worlds are never read. Meeting templates are left out for now
.

Per accepted E1 question (80 s): every label below comes from the SAME relabel path as the scorer (active_score.
relabel_sub: held keys -> unchanged mt12/build.one, 900 s wall cap, cached). A relabel that does not finish ('wall_timeout',
'z3_timeout', 'unlabelled', 'error') is a SOLVER UNKNOWN: the instance it would define is dropped and listed, never
read as real uncertainty.
  E0                  t = 0 records only
  sufficient set S    first of: (a) the query windows of any night run whose held label == E1 with <= 5 queries,
                      (b) H1 = the 5 sensors with most records in [0, t_now], full windows, (c) greedy forward search:
                      up to 5 full logs, each step adding the sensor that leaves the fewest allowed values (T05: all
                      sensors; BB: sensors with records only); kept only if label(S) == E1. Not finding one is
                      'unproven', not 'infeasible'.
  minimal M           greedy removal over S in a fixed order (sensor id), keeping label == E1 (locally minimal)
Conditions (defined by labels only):
  A  'E0 sufficient'          start evidence S0 with label(S0) == label(E1): S0 = M given as held logs (or E0 itself
                              when E0 already equals E1)
  B  'E0 insufficient, completable'  label(S0) != label(E1) and E1 level is reachable within the 5-query budget:
                              B1: S0 = M minus one log (one query completes it);  B: S0 = E0 (|M| <= 5 queries complete it)
  C  'E1 non-unique'          label(E1) itself leaves several values; crossed with A / B
Writes dev_evidence_classes.json (or core_evidence_classes.json with BV1_EV_SPLIT=test) and a .md report.   python -m grayagent.benchmark.evcond
"""
from __future__ import annotations

from grayagent import paths as P

import collections
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from grayagent.scoring import active_score as AS
from grayagent.benchmark.query_need import multi

B = P.WORK / "regenerated"           # outputs (evcond_*.json, EVCOND*.md); the shipped copies are in data/labels
H = AS.H
import os
SPLIT = os.environ.get("BV1_EV_SPLIT", "dev")      # dev (default, unchanged) | test (held-out U worlds, CPU labels only)
TEST_WORLDS = {("T05", 190100), ("T05", 190101), ("T05", 190103), ("T05", 190104), ("OSM_BackBay", 190100),
               ("OSM_BackBay", 190101), ("OSM_BackBay", 190102), ("OSM_BackBay", 190103)}
SOURCES = [("fz1_S", "items_v11.json"), ("bv1_S", "items.json")] if SPLIT == "dev" else \
    [("fz1_U825", "items.json"), ("bv1_U", "items.json")]
OUT_JSON = "dev_evidence_classes.json" if SPLIT == "dev" else "core_evidence_classes.json"
OUT_MD = "dev_evidence_classes.md" if SPLIT == "dev" else "core_evidence_classes.md"
DEV_WORLDS = {("T05", 190000), ("T05", 190002), ("T05", 190003), ("OSM_BackBay", 190000), ("OSM_BackBay", 190001),
              ("OSM_BackBay", 190002)}
BUDGET = 5
MEET = {"MC", "MP", "MA", "MW", "M3"}


def pool():
    out = {}
    worlds = DEV_WORLDS if SPLIT == "dev" else TEST_WORLDS
    for st, f in SOURCES:
        for x in json.loads((H / st / f).read_text()):
            if x["condition"] == "E1" and x["t_now"] == 80 and x["in_run"] and (x["map"], x["seed"]) in worlds \
                    and x["fam"] not in MEET:
                out.setdefault(x["item_id"], dict(x, _set=st, _file=f"data/sets/{st}/{f}"))
    return list(out.values())


def lab(x, wins, tag):
    st = x["_set"]
    xx = {"label_source": {"set": st}, "scenario_id": x["scenario_id"], "fam": x["fam"]}
    _, q = AS.binding(xx)
    k = json.dumps([x["item_id"], "E0"]) if not wins else \
        json.dumps([x["item_id"], sorted(map(tuple, ((str(a), float(b), float(c)) for a, b, c in wins)))])
    r = AS.cached(k, lambda: AS.relabel_sub(st, x["scenario_id"], x["fam"], q, wins,
                                            AS.CACHE / f"tmp_ev_{tag}_{x['item_id']}_{len(wins)}.json"))
    return (r.get("allowed") if r.get("status") == "ok" else None), r.get("status")


def width(l):
    if isinstance(l, list):
        return len(l)
    if isinstance(l, dict) and "min" in l and "may_not_happen" in l:
        return (0 if l["min"] is None else (l["max"] - l["min"])) + (1 if l["may_not_happen"] else 0)
    if isinstance(l, dict):
        return sum(width(v) if isinstance(v, (list, dict)) else (1 if v == "either" else 0) for v in l.values())
    return 0


def observed_sets():
    obs = collections.defaultdict(list)
    if SPLIT != "dev":                     # no model run ever touched a test world (and none may be used)
        return obs
    for p in sorted(P.RUNS.glob("*/scores_final.json")):
        res = {}
        for l in (p.parent / "results.jsonl").read_text().splitlines():
            r = json.loads(l)
            if r.get("status") == "done":
                res[r["input_id"]] = r
        for s in json.loads(p.read_text()):
            r = res.get(s["input_id"])
            if s.get("ES") is True and r and (r.get("n_queries") or 0) <= BUDGET:
                w = [[q["sensor_id"], float(q["start_time"]), float(q["end_time"])] for q in r["queries"] if q.get("ran")]
                obs[s["input_id"]].append((p.parent.name, w))
    return obs


def h1(x):
    d = H / x["_set"] / "scenarios" / x["scenario_id"]
    q = json.loads((d / "queryable_observations.json").read_text())
    cnt = collections.Counter(o["sensor_id"] for o in q if o.get("time", 0) <= x["t_now"])
    return [[s, 0.0, float(x["t_now"])] for s, _ in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[:BUDGET]]


def main():
    from grayagent.scoring.hq_active_score import same
    xs = pool()
    obs = observed_sets()

    def f(x):
        e1 = x["allowed"]
        rec = {"item_id": x["item_id"], "fam": x["fam"], "world": f"MT|{'T05' if x['map'] == 'T05' else 'BB'}|{x['seed']}",
               "scenario_id": x["scenario_id"], "label_source": {"set": x["_set"], "file": x["_file"]}, "E1": e1,
               "e1_non_unique": multi(e1), "unknowns": []}
        e0, s0 = lab(x, [], "e0")
        rec["E0"], rec["E0_status"] = e0, s0
        if e0 is None:
            rec["unknowns"].append(f"E0 relabel {s0}")
        cands = [(f"observed:{t}", w) for t, w in obs.get(x["item_id"].replace("-E1", ""), [])] + [("H1", h1(x))]
        S, src = None, None
        seen = set()
        for name, w in cands:
            key = json.dumps(sorted(map(tuple, w)))
            if key in seen:
                continue
            seen.add(key)
            l, s = lab(x, w, "cand")
            if l is None:
                rec["unknowns"].append(f"{name} relabel {s}")
                continue
            if same(l, e1):
                S, src = w, name
                break
        if S is None:                              # greedy forward search (fixed rule): add the sensor whose full log
            ctx = json.loads((H / x["_set"] / "scenarios" / x["scenario_id"] / "context.json").read_text())
            qo = json.loads((H / x["_set"] / "scenarios" / x["scenario_id"] / "queryable_observations.json").read_text())
            withrec = sorted({o["sensor_id"] for o in qo if o.get("time", 0) <= x["t_now"]})
            pool_s = sorted(s_["sensor_id"] for s_ in ctx["sensors"]) if x["map"] == "T05" else withrec
            cur, T = [], float(x["t_now"])
            for _ in range(BUDGET):                # leaves the fewest allowed values; T05: all sensors (an empty log is
                best = None                        # evidence too), BB: sensors with records only (108 sensors)
                for sid in pool_s:
                    if any(w[0] == sid for w in cur):
                        continue
                    w = sorted(cur + [[sid, 0.0, T]])
                    l, s_ = lab(x, w, "greedy")
                    if l is None:
                        continue
                    if same(l, e1):
                        best = (-1, sid, w)
                        break
                    sc = width(l)
                    if best is None or sc < best[0]:
                        best = (sc, sid, w)
                if best is None:
                    break
                cur = best[2]
                if best[0] == -1:
                    S, src = cur, "greedy"
                    break
        rec["sufficient_source"] = src
        if S is None:
            rec["minimal"] = None
            return rec
        M = sorted(S, key=lambda w: (w[0], w[1]))
        i = 0
        while i < len(M):
            trial = M[:i] + M[i + 1:]
            l, s = lab(x, trial, "min") if trial else (e0, s0)
            if l is None:
                rec["unknowns"].append(f"minimise relabel {s}")
                i += 1
            elif same(l, e1):
                M = trial
            else:
                i += 1
        rec["minimal"] = M
        rec["minimal_size"] = len(M)
        # B1: M minus one log (the last in order); label must differ from E1 (true by minimality unless unknown)
        if M:
            b1 = M[:-1]
            l, s = lab(x, b1, "b1") if b1 else (e0, s0)
            rec["B1_start"], rec["B1_label"], rec["B1_status"] = b1, l, s
        return rec
    with ThreadPoolExecutor(48) as ex:
        rows = list(ex.map(f, xs))
    for r in rows:
        cls = []
        e0eq = r["E0"] is not None and same(r["E0"], r["E1"])
        if e0eq:
            cls.append("A:E0")                     # E0 itself already at full-log level
        elif r.get("minimal") is not None:
            cls.append("A:M")                      # start with the minimal sufficient logs held
            if r["E0"] is not None and len(r["minimal"]) <= BUDGET:
                cls.append("B:E0")
            if r.get("B1_label") is not None and not same(r["B1_label"], r["E1"]):
                cls.append("B1:M-1")
        if r["e1_non_unique"]:
            cls = [c + "+C" for c in cls] or []
        r["conditions"] = cls
    B.mkdir(parents=True, exist_ok=True)
    (B / OUT_JSON).write_text(json.dumps(rows, indent=1, default=str))
    fams = sorted({r["fam"] for r in rows})
    md = ["# Evidence classes: development instances (candidates; development worlds)" if SPLIT == "dev" else
          "# Evidence classes: held-out test worlds (CPU labels only; counts only, no labels)", "",
          "A = the initial evidence is already sufficient (E0 itself, or the minimal sufficient logs M given at the start); "
          "B = t = 0 records only, completable within the budget (|M| <= 5); B1 = M minus one log given, one query completes it; "
          "+C = the answer remains ambiguous even with all logs (AC / BC). Every label is computed by the scorer's labelling path; "
          "unfinished solver runs are dropped and listed, never treated as real uncertainty.", "",
          "| template | questions | E0 sufficient | minimal sufficient set M found | mean size of M | A | B | B1 | of which ambiguous (E1 not unique) | dropped / unknown |", "|---|---|---|---|---|---|---|---|---|---|"]
    for fm in fams:
        rr = [r for r in rows if r["fam"] == fm]
        has = [r for r in rr if r.get("minimal") is not None]
        cnt = lambda p: sum(1 for r in rr if any(c.startswith(p) for c in r["conditions"]))  # noqa: E731
        md.append(f"| {fm} | {len(rr)} | {cnt('A:E0')} | {len(has)} | "
                  f"{(sum(len(r['minimal']) for r in has) / len(has)) if has else 0:.1f} | {cnt('A')} | {cnt('B:')} | {cnt('B1')} | "
                  f"{sum(1 for r in rr if r['e1_non_unique'])} | {sum(1 for r in rr if not r['conditions'])} / {sum(1 for r in rr if r['unknowns'])} |")
    tot = collections.Counter(c.split(":")[0] for r in rows for c in r["conditions"])
    md += ["", f"Total: {len(rows)} questions; A {tot.get('A', 0)}, B {tot.get('B', 0)}, B1 {tot.get('B1', 0)}; "
           f"E1 not unique {sum(r['e1_non_unique'] for r in rows)}; with solver unknowns {sum(1 for r in rows if r['unknowns'])}."]
    (B / OUT_MD).write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main()
