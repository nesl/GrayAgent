"""Core Benchmark scorer (EC / ES / RC / Joint). CPU only, offline; no model call.

  python -m grayagent.scoring.active_score jobs TAG [TAG ...]   # score runs/<tag>/results.jsonl -> runs/<tag>/scores.json
  python -m grayagent.scoring.active_score steps TAG [TAG ...]  # learning feedback: label after each query prefix
  python -m grayagent.scoring.active_score e0 MANIFEST          # label of the initial evidence only (query need)

Held evidence of a job = the t = 0 plate records + the input's start logs + every query window that ran (prefetched
LQP logs included), clipped to the sensor's queryable range (hq_active_score.keys_of). The question is re-labelled
under exactly that evidence by the reference solver with the SAME labelling path as its full-log label
(grayagent/benchmark/build.one; hq_smt.Model over the held (sensor, lo, hi) keys), in a subprocess with a 900 s wall
cap (a relabel that does not finish counts as not correct).
  EC  answer exact under the held label (Evidence-Conditioned Correctness)
  ES  held label == full-log label (label_ref / label_E1) (Evidence Sufficiency)
  RC  answer exact under the full-log label (Reference Correctness)      Joint = EC and ES
Relabels are cached in $GRAYAGENT_CACHE/core (default runs/_score_cache/core), keyed by item and held windows.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from grayagent import paths as P

ROOT = P.REPO
H = P.SETS
WALL = 900          # per-relabel wall cap (s)
CACHE = P.CACHE / "core"
EXT_MANIFESTS = ("extension_manifest.json",)      # scored by grayagent.scoring.score11


def binding(x):
    st = x["label_source"]["set"]
    mp, seed = x["scenario_id"].split("_")[1], x["scenario_id"].split("_")[2]
    key = f"{'T05' if mp == 'T05' else 'OSM_BackBay'}|{seed}"
    b = next(b for b in json.loads((H / st / "bindings.json").read_text())[key] if b["fam"] == x["fam"])
    return st, (b.get("q") or b["params"])


def relabel_sub(st, sid, fam, q, windows, out):
    """one subprocess: patch hq_smt.model_for to the held keys, then the unchanged build.one."""
    env = P.subprocess_env(MT_SET=st, MT_CHECK_S="300")
    cmd = [sys.executable, "-m", "grayagent.scoring.active_score", "one", st, sid, fam, json.dumps(q), json.dumps(windows), str(out)]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, env=env, timeout=WALL, capture_output=True, text=True)
        if p.returncode != 0 or not Path(out).exists():
            return {"status": "error", "err": p.stderr[-600:], "wall": round(time.time() - t0, 1)}
        r = json.loads(Path(out).read_text())
        Path(out).unlink(missing_ok=True)
    except subprocess.TimeoutExpired:
        return {"status": "wall_timeout", "wall": WALL}
    r["wall"] = round(time.time() - t0, 1)
    return r


def one(st, sid, fam, qj, wj, out):
    from grayagent.benchmark import build as BLD
    from grayagent.benchmark import hq_smt as HS
    from grayagent.scoring import hq_active_score as AS
    windows = json.loads(wj)
    d = H / st / "scenarios" / sid
    scn = {k: json.loads((d / f"{k}.json").read_text()) for k in ("context", "initial_observations", "queryable_observations",
                                                                  "ground_truth")}
    ks = AS.keys_of(scn, [], [tuple(w) for w in windows])

    def model_for(s):
        km = {f"{k[0]}@{k[1]:g}-{k[2]:g}": k for k in ks}
        return HS.Model(s, list(ks)), km
    HS.model_for = model_for
    BLD.one(sid, fam, qj, "E1", "[]", out)


def same(a, b):
    from grayagent.scoring.hq_active_score import same as S
    return S(a, b)


def exact(x, label, ans):
    if label is None or ans is None:
        return False
    from grayagent.scoring import hq_score as SC
    try:
        r = SC.score(dict(x, allowed=label, condition=x.get("condition", "E1")), ans)
    except (KeyError, TypeError, ValueError, AttributeError):   # malformed ANSWER only (item fields are complete)
        return False
    return r["outcome"] == "correct"


def cached(key, fn):
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / (hashlib.sha256(key.encode()).hexdigest()[:32] + ".json")
    if p.exists():
        d = json.loads(p.read_text())
        if d.get("key") == key and d["res"].get("status") in ("ok", "wall_timeout", "z3_timeout", "unlabelled"):
            return d["res"]      # an unfinished relabel under the same evidence and caps is not re-run (deterministic caps)
    res = fn()
    p.write_text(json.dumps({"key": key, "res": res}, default=str))
    return res


def core_manifests():
    """input_id -> item over every Core / learning / development manifest in data/manifests."""
    mans = {}
    for p in sorted(P.MANIFESTS.glob("*_manifest.json")):
        if p.name in EXT_MANIFESTS:
            continue
        for x in json.loads(p.read_text())["items"]:
            mans[x["input_id"]] = x
    return mans


def e0(manifest, workers=16):
    man = json.loads(P.manifest(manifest).read_text())

    def f(x):
        st, q = binding(x)
        k = json.dumps([x["item_id"], "E0"])
        r = cached(k, lambda: relabel_sub(st, x["scenario_id"], x["fam"], q, [], CACHE / "tmp_e0.json".replace(
            "tmp_e0", "tmp_" + x["item_id"])))
        return x, r
    rows = []
    with ThreadPoolExecutor(workers) as ex:
        for x, r in ex.map(f, man["items"]):
            a0, a1 = r.get("allowed"), x["label_E1"]
            multi = (len(a1) > 1 if isinstance(a1, list) else any(v == "either" for v in a1.values())
                     if isinstance(a1, dict) and "min" not in a1 else (a1["min"] is None and a1["may_not_happen"] and not a1.get("never"))
                     or (a1.get("min") is not None and (a1["max"] - a1["min"] > 0.5 or a1["may_not_happen"])))
            cls = None if a0 is None else ["initial at full-log level"] if same(a0, a1) else ["needs evidence"]
            if cls is not None and multi:
                cls = cls + ["full logs still non-unique"]
            rows.append({"input_id": x["input_id"], "fam": x["fam"], "E0": a0, "E1": a1, "e0_status": r.get("status"),
                         "query_need": cls, "e0_wall": r.get("wall")})
            print(x["input_id"], r.get("status"), cls, flush=True)
    P.WORK.mkdir(parents=True, exist_ok=True)
    p = P.WORK / f"query_need_{Path(manifest).stem}.json"
    p.write_text(json.dumps(rows, indent=1, default=str))


def jobs(tags, workers=24):
    mans = core_manifests()
    todo = []
    for tag in tags:
        for l in (P.RUNS / tag / "results.jsonl").read_text().splitlines():
            r = json.loads(l)
            if r.get("status") == "done":
                todo.append((tag, r))

    def f(tr):
        tag, r = tr
        x = mans[r["input_id"]]
        st, q = binding(x)
        # v2: held evidence = the start logs given in the prompt + every query that ran; reference = label_ref
        wins = [list(w) for w in (x.get("start_windows") or [])] + \
            [[w["sensor_id"], w["start_time"], w["end_time"]] for w in r.get("queries", []) if w.get("ran")]
        k = json.dumps([x["item_id"], sorted(map(tuple, ((str(a), float(b), float(c)) for a, b, c in wins)))]) if wins \
            else json.dumps([x["item_id"], []])
        res = cached(k, lambda: relabel_sub(st, x["scenario_id"], x["fam"], q, wins, CACHE / f"tmp_{tag}_{r['input_id']}.json"))
        held = res.get("allowed") if res.get("status") == "ok" else None
        ans = r.get("answer")
        ref = x.get("label_ref", x["label_E1"])
        c1 = exact(x, held, ans) if held is not None else None
        c2a = None if held is None else same(held, ref)
        c2b = exact(x, ref, ans)
        return {"tag": tag, "input_id": r["input_id"], "fam": x["fam"], "attempt": r["attempt"], "answered": ans is not None,
                "via": r.get("via"), "n_queries": r.get("n_queries"), "n_rounds": r.get("n_rounds"),
                "prompt_tokens": r.get("prompt_tokens"), "completion_tokens": r.get("completion_tokens"),
                "truncations": r.get("truncations"), "seconds": r.get("seconds"), "held_status": res.get("status"),
                "held_label": held, "EC": c1, "ES": c2a, "RC": c2b, "Joint": None if c1 is None else (c1 and c2a),
                "answer": ans}
    rows = []
    with ThreadPoolExecutor(workers) as ex:
        rows = list(ex.map(f, todo))
    for tag in tags:
        rr = [r for r in rows if r["tag"] == tag]
        (P.RUNS / tag / "scores.json").write_text(json.dumps(rr, indent=1, default=str))
        n = len(rr)
        print(tag, n, "scored; EC", sum(bool(r["EC"]) for r in rr), "ES", sum(bool(r["ES"]) for r in rr), "RC",
              sum(bool(r["RC"]) for r in rr), "Joint", sum(bool(r["Joint"]) for r in rr),
              "held unlabelled", sum(r["held_status"] != "ok" for r in rr), flush=True)


def steps(tags, workers=24):
    """Learning feedback only: label after each query prefix (prefix 0 = E0); step i 'narrowed' = its label differs
    from the label before it. Writes runs/<tag>/steps.json. Uses the same cache as jobs()."""
    mans = core_manifests()
    todo = []
    for tag in tags:
        for l in (P.RUNS / tag / "results.jsonl").read_text().splitlines():
            r = json.loads(l)
            if r.get("status") == "done":
                wins = [[w["sensor_id"], w["start_time"], w["end_time"]] for w in r.get("queries", []) if w.get("ran")]
                for i in range(len(wins) + 1):
                    todo.append((tag, r["input_id"], wins[:i]))

    def f(t):
        tag, iid, w = t
        x = mans[iid]
        st, q = binding(x)
        k = json.dumps([x["item_id"], sorted(map(tuple, ((str(a), float(b), float(c)) for a, b, c in w)))])
        r = cached(k, lambda: relabel_sub(st, x["scenario_id"], x["fam"], q, w, CACHE / f"tmp_st_{tag}_{iid}_{len(w)}.json"))
        return tag, iid, len(w), (r.get("allowed") if r.get("status") == "ok" else None), r.get("status")
    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(f, todo))
    for tag in tags:
        out = {}
        for t, iid, i, lab, stt in res:
            if t == tag:
                out.setdefault(iid, {})[i] = (lab, stt)
        rows = {}
        for iid, d in out.items():
            st_ = []
            for i in range(1, len(d)):
                a0, a1 = d[i - 1][0], d[i][0]
                st_.append({"query": i, "narrowed": None if a0 is None or a1 is None else not same(a0, a1),
                            "label_after": a1})
            rows[iid] = {"steps": st_, "label_E0": d[0][0]}
        (P.RUNS / tag / "steps.json").write_text(json.dumps(rows, indent=1, default=str))
        print(tag, len(rows), "jobs with step labels", flush=True)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        sys.exit(0)
    if sys.argv[1] == "steps":
        steps(sys.argv[2:])
        sys.exit(0)
    if sys.argv[1] == "one":
        one(*sys.argv[2:8])
    elif sys.argv[1] == "e0":
        e0(sys.argv[2])
    else:
        jobs(sys.argv[2:])
