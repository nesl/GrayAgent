"""MS natural-random batch v11ms_R. CPU only, no model.

  ... v11ms.py gen      # generate seeds 198600-198659 on T05 and OSM_BackBay (80 s scenes) + audit.json
  ... v11ms.py label    # MS candidates (true meetings, near misses, fallback) x deployments E1 / D3

python -m grayagent.benchmark.ext.v11ms gen|label
"""
from __future__ import annotations

from grayagent import paths as P

import collections
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

B = P.WORK / "v11ms"   # outputs of this module's own gen / label commands (development batch; not shipped)
from grayagent.benchmark.ext import v11_feasibility as F  # noqa: E402
from grayagent.benchmark.ext import v11_validate as V  # noqa: E402

ROOT = F.ROOT
OUT = B / "worlds" / "v11ms_R"
SETREL = "../bench_v1/v11/worlds/v11ms_R"        # relative to data/sets (F.scene joins H / set)
SEEDS = range(198600, 198660)
MAPS = ("T05", "OSM_BackBay")
T = 80.0


def sg(a):
    return [(x[0], y[0], float(x[1]), float(y[1])) for x, y in zip(a, a[1:])]


def gen():
    from grayagent.benchmark import build as BLD
    BLD.register()
    from grayagent.benchmark.stqa.stage_a import gt_world
    (OUT / "scenarios").mkdir(parents=True, exist_ok=True)
    audit = []
    t0 = time.time()
    for mp in MAPS:
        for s in SEEDS:
            w80, why80 = BLD.world(mp, s, 80.0)
            w300, why300 = BLD.world(mp, s, 300.0)
            rec = {"map": mp, "seed": s, "sid": BLD.sid_of(mp, s, 80.0)}
            if w80 is None or w300 is None:
                rec.update(ok=False, why=f"80 s: {why80}; 300 s: {why300}")
                audit.append(rec)
                continue
            d = OUT / "scenarios" / rec["sid"]
            d.mkdir(parents=True, exist_ok=True)
            for k in ("context", "initial_observations", "queryable_observations", "ground_truth"):
                (d / f"{k}.json").write_text(json.dumps(w80["scn"][k], indent=1) + "\n")
            gw = gt_world(w80["scn"])
            meet = {}
            for U, W in (("A", "B"), ("A", "C"), ("B", "C")):
                meet[U + W] = [(x, y, round(min(a2, b2), 2)) for x, y, a1, a2 in sg(gw[U]) for u, v, b1, b2 in sg(gw[W])
                               if (u, v) == (y, x) and a1 < b2 and b1 < a2 and min(a2, b2) <= T]
            rec.update(ok=True, meetings=meet, n_meetings=sum(len(v) for v in meet.values()))
            audit.append(rec)
    (OUT / "audit.json").write_text(json.dumps({"plan": "development batch of the Capability Extension", "seconds": round(time.time() - t0, 1),
                                                "worlds": audit}, indent=1))
    ok = [a for a in audit if a["ok"]]
    print("generated", len(ok), "of", len(audit), "with a meeting", sum(1 for a in ok if a["n_meetings"]),
          "meetings", sum(a["n_meetings"] for a in ok), round(time.time() - t0, 1), "s")


def candidates():
    audit = json.loads((OUT / "audit.json").read_text())["worlds"]
    out = []
    for a in audit:
        if not a["ok"]:
            continue
        gw = F.gtw(F.scene(SETREL, a["sid"]))
        for U, W in (("A", "B"), ("A", "C"), ("B", "C")):
            su, sw = sg(gw[U]), sg(gw[W])
            seen, n = set(), 0
            for x, y, a1, a2 in su:                     # rule 1 (true meetings) and rule 2 (near misses)
                if a1 >= T:
                    continue
                for u, v, b1, b2 in sw:
                    if (u, v) != (y, x) or b1 >= T:
                        continue
                    met = a1 < b2 and b1 < a2 and min(a2, b2) <= T
                    k = frozenset((x, y))
                    if k in seen:
                        if met:
                            for c in out:
                                if c["sid"] == a["sid"] and c["U"] == U and c["W"] == W and frozenset((c["X"], c["Y"])) == k:
                                    c["truth_met"], c["rule"] = True, "meeting"
                        continue
                    seen.add(k)
                    out.append(dict(kind="MS", set=SETREL, sid=a["sid"], src=f"{U}{W} {x}-{y}", qj=[x, y], U=U, W=W,
                                    X=x, Y=y, truth_met=met, rule="meeting" if met else "near_miss"))
                    n += 1
            if n == 0:                                     # rule 3 (fallback, as round 1)
                c1 = [(x, y) for x, y, a1, a2 in su if a1 < T]
                rev = {(x, y) for x, y, b1, b2 in sw if b1 < T}
                if not c1:
                    continue
                x, y = next(((x, y) for x, y in c1 if (y, x) in rev), c1[0])
                out.append(dict(kind="MS", set=SETREL, sid=a["sid"], src=f"{U}{W} {x}-{y}", qj=[x, y], U=U, W=W,
                                X=x, Y=y, truth_met=False, rule="fallback"))
    return out


def deployment(c, dep):
    if dep == "E1":
        scn = F.scene(c["set"], c["sid"])
        S = sorted(s["sensor_id"] for s in scn["context"]["sensors"])
        cnt = collections.Counter(o["sensor_id"] for o in scn["queryable_observations"] if o.get("time", 0) <= T)
        ctx, qj = scn["context"], set(c["qj"])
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
        jn = {s["sensor_id"]: s["junction"] for s in ctx["sensors"]}
        order = sorted(S, key=lambda x: (dist.get(jn[x], 99), -cnt[x], x))
        ev = {"REF": S, "E0": [], "P2": sorted(S, key=lambda x: (-cnt[x], x))[:2]}
        for k in range(1, 6):
            ev[f"M{k}"] = order[:k]
        return S, ev
    return V.deployment(c, dep)


def label():
    cs = candidates()
    print(len(cs), "candidates", collections.Counter((c["rule"], c["truth_met"]) for c in cs), flush=True)
    jobs = []
    for c in cs:
        for d in ("E1", "D3"):
            S, ev = deployment(c, d)
            if S:
                jobs.append(dict(c, dep=d, S=S, ev=ev))
            else:
                jobs.append(None)
    jobs = [j for j in jobs if j]
    print(len(jobs), "jobs", flush=True)
    t0 = time.time()
    with ThreadPoolExecutor(16) as ex:
        rows = list(ex.map(V.runjob, jobs))
    (B / "v11ms_labels.json").write_text(json.dumps({"candidates": cs, "rows": rows}, indent=1, default=str))
    print("wall total", round(time.time() - t0, 1))


if __name__ == "__main__":
    {"gen": gen, "label": label}[sys.argv[1]]()
