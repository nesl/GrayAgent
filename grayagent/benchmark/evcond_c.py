"""Condition C ('full logs still non-unique') development instances from the E2 deployments of the development worlds.
CPU only, no model call; same worlds, relabel path, cache and rules as evcond.py.

E2 = the E1 deployment minus the sensors listed in the item's e2_removed (the question-junction ring). For an E2 item
whose E2 label leaves several values, the agent's world is the E2 deployment: 'all logs' = every E2 sensor, the
reference label = the E2 label. A / B instances are built exactly as in evcond.py, but every candidate start set and
query set is drawn from E2 sensors only (removed sensors are never queryable). Solver unknowns are dropped and listed.
Writes dev_evidence_classes_ambiguous.json and appends a section to the evidence-class report (work/regenerated).

  python -m grayagent.benchmark.evcond_c
"""
from __future__ import annotations

from grayagent import paths as P

import collections
import json
from concurrent.futures import ThreadPoolExecutor

from grayagent.benchmark import evcond as EV
from grayagent.benchmark.query_need import multi

B, H, BUDGET = EV.B, EV.H, EV.BUDGET


def pool():
    out = {}
    worlds = EV.DEV_WORLDS if EV.SPLIT == "dev" else EV.TEST_WORLDS
    for st, f in EV.SOURCES:
        for x in json.loads((H / st / f).read_text()):
            if x["condition"] == "E2" and x["t_now"] == 80 and (x["map"], x["seed"]) in worlds \
                    and x["fam"] not in EV.MEET and x["allowed"] is not None and multi(x["allowed"]):
                rem = x["e2_removed"]
                rem = json.loads(rem.replace("'", '"')) if isinstance(rem, str) else rem
                out.setdefault(x["item_id"], dict(x, _set=st, _file=f"data/sets/{st}/{f}", _removed=sorted(rem)))
    return list(out.values())


def main():
    from grayagent.scoring.hq_active_score import same
    xs = pool()

    def f(x):
        ref, T = x["allowed"], float(x["t_now"])
        d = H / x["_set"] / "scenarios" / x["scenario_id"]
        ctx = json.loads((d / "context.json").read_text())
        qo = json.loads((d / "queryable_observations.json").read_text())
        rem = set(x["_removed"])
        cnt = collections.Counter(o["sensor_id"] for o in qo if o.get("time", 0) <= T and o["sensor_id"] not in rem)
        rec = {"item_id": x["item_id"], "fam": x["fam"], "world": f"MT|{'T05' if x['map'] == 'T05' else 'BB'}|{x['seed']}",
               "deployment": "E2", "removed": x["_removed"], "label_source": {"set": x["_set"], "file": x["_file"]},
               "ref_label": ref, "unknowns": []}
        # E0 relabel: the t = 0 records do not depend on the deployment's logs (same cache entry as evcond)
        e0, s0 = EV.lab(x, [], "e0")
        rec["E0"], rec["E0_status"] = e0, s0
        if e0 is None:
            rec["unknowns"].append(f"E0 relabel {s0}")
        h1 = [[s, 0.0, T] for s, _ in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[:BUDGET]]
        S, src = None, None
        l, s_ = EV.lab(x, h1, "c_h1")
        if l is None:
            rec["unknowns"].append(f"H1 relabel {s_}")
        elif same(l, ref):
            S, src = h1, "H1"
        if S is None:
            pool_s = sorted(s["sensor_id"] for s in ctx["sensors"] if s["sensor_id"] not in rem) if x["map"] == "T05" \
                else sorted(cnt)
            cur = []
            for _ in range(BUDGET):
                best = None
                for sid in pool_s:
                    if any(w[0] == sid for w in cur):
                        continue
                    w = sorted(cur + [[sid, 0.0, T]])
                    l, s_ = EV.lab(x, w, "c_greedy")
                    if l is None:
                        continue
                    if same(l, ref):
                        best = (-1, sid, w)
                        break
                    sc = EV.width(l)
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
            rec["minimal"], rec["conditions"] = None, []
            return rec
        M = sorted(S)
        i = 0
        while i < len(M):
            trial = M[:i] + M[i + 1:]
            l, s_ = EV.lab(x, trial, "c_min") if trial else (e0, s0)
            if l is None:
                rec["unknowns"].append(f"minimise relabel {s_}")
                i += 1
            elif same(l, ref):
                M = trial
            else:
                i += 1
        rec["minimal"] = M
        cls = []
        if e0 is not None and same(e0, ref):
            cls.append("A:E0+C")
        else:
            cls.append("A:M+C")
            if e0 is not None and len(M) <= BUDGET:
                cls.append("B:E0+C")
            if len(M) >= 2:
                l, s_ = EV.lab(x, M[:-1], "c_b1")
                if l is not None and not same(l, ref):
                    cls.append("B1:M-1+C")
        rec["conditions"] = cls
        return rec
    with ThreadPoolExecutor(48) as ex:
        rows = list(ex.map(f, xs))
    B.mkdir(parents=True, exist_ok=True)
    (B / ("dev_evidence_classes_ambiguous.json" if EV.SPLIT == "dev" else "core_evidence_classes_ambiguous.json")).write_text(json.dumps(rows, indent=1, default=str))
    md = ["", "## Ambiguous classes (AC / BC: the answer remains ambiguous with all logs): E2 deployments", "",
          "The agent's world is the E2 deployment (sensors near the question's junctions removed, not queryable); "
          "'all logs' = all E2 sensors, reference label = the E2 label. A / B are built as in the table above, with every "
          "candidate set restricted to E2 sensors.", "",
          "| template | E2 questions not unique | sufficient set found | AC | BC | B1C (|M| >= 2) | not proven | with solver unknowns |", "|---|---|---|---|---|---|---|---|"]
    for fm in sorted({r["fam"] for r in rows}):
        rr = [r for r in rows if r["fam"] == fm]
        cnt = lambda p: sum(1 for r in rr if any(c.startswith(p) for c in r["conditions"]))  # noqa: E731
        md.append(f"| {fm} | {len(rr)} | {sum(1 for r in rr if r['minimal'] is not None)} | {cnt('A')} | {cnt('B:')} | {cnt('B1')} | "
                  f"{sum(1 for r in rr if r['minimal'] is None)} | {sum(1 for r in rr if r['unknowns'])} |")
    tot = collections.Counter(c.split(":")[0] for r in rows for c in r["conditions"])
    md.append(f"\nTotal {len(rows)} questions: AC {tot.get('A', 0)}, BC {tot.get('B', 0)}, B1C {tot.get('B1', 0)}, "
              f"not proven {sum(1 for r in rows if r['minimal'] is None)}.")
    with open(B / EV.OUT_MD, "a") as fh:
        fh.write("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main()
