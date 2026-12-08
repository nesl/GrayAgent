"""Capability Extension scorer (5.1 head-on meeting MS80, 6.4 joint feasibility JFI). CPU only, offline.

  python -m grayagent.scoring.score11 jobs TAG [TAG ...]     # runs/<tag>/results.jsonl -> runs/<tag>/scores.json

Reads runs written by grayagent.agent.active_run on data/manifests/extension_manifest.json. Per finished job:
  held evidence = the t = 0 records + the item's start_windows + every query that ran (clipped as in the Core
  scorer), deployment = the item's removed_sensors; held label = relabel11.relabel (subprocess, 300 s per check,
  900 s wall, cache $GRAYAGENT_CACHE/ext). A held relabel that does not finish gives held_label None and
  EC / ES / Joint None (counted as not correct).
  EC  answer exact under the held label        ES  held label == label_ref
  RC  answer exact under label_ref             Joint = EC and ES
Exact matching = grayagent.scoring.hq_score.score (form 'choice': the answer's possible_values set equals the label
set), via active_score.exact. Writes runs/<tag>/scores.json with the Core row schema.
"""
from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from grayagent import paths as P
from grayagent.scoring import relabel11 as R

RUNS = P.RUNS
MANIFESTS = ("extension_manifest.json",)       # Capability Extension (data/manifests)


def manifests():
    out = {}
    for p in [P.MANIFESTS / m for m in MANIFESTS]:
        for x in json.loads(p.read_text())["items"]:
            assert out.get(x["input_id"], x) == x, f"input_id {x['input_id']} differs between v1.1 manifests"
            out[x["input_id"]] = x
    return out


def held_windows(x, r):
    return [list(w) for w in (x.get("start_windows") or [])] + \
        [[w["sensor_id"], w["start_time"], w["end_time"]] for w in r.get("queries", []) if w.get("ran")]


def score_row(tag, x, r):
    from grayagent.scoring.active_score import exact
    from grayagent.scoring.hq_active_score import same
    res = R.relabel(R.qspec(x), held_windows(x, r))
    held = res.get("allowed") if res.get("status") == "ok" else None
    ans = r.get("answer")
    ref = x["label_ref"]
    c1 = exact(x, held, ans) if held is not None else None
    c2a = None if held is None else same(held, ref)
    c2b = exact(x, ref, ans)
    return {"tag": tag, "input_id": r["input_id"], "fam": x["fam"], "attempt": r["attempt"], "answered": ans is not None,
            "via": r.get("via"), "n_queries": r.get("n_queries"), "n_rounds": r.get("n_rounds"),
            "prompt_tokens": r.get("prompt_tokens"), "completion_tokens": r.get("completion_tokens"),
            "truncations": r.get("truncations"), "seconds": r.get("seconds"), "held_status": res.get("status"),
            "held_label": held, "EC": c1, "ES": c2a, "RC": c2b, "Joint": None if c1 is None else (c1 and c2a),
            "answer": ans}


def jobs(tags, workers=16, runs=RUNS):
    mans = manifests()
    todo = []
    for tag in tags:
        for l in (Path(runs) / tag / "results.jsonl").read_text().splitlines():
            r = json.loads(l)
            if r.get("status") == "done":
                todo.append((tag, r))
    with ThreadPoolExecutor(workers) as ex:
        rows = list(ex.map(lambda tr: score_row(tr[0], mans[tr[1]["input_id"]], tr[1]), todo))
    for tag in tags:
        rr = [r for r in rows if r["tag"] == tag]
        (Path(runs) / tag / "scores.json").write_text(json.dumps(rr, indent=1, default=str))
        print(tag, len(rr), "scored; EC", sum(bool(r["EC"]) for r in rr), "ES", sum(bool(r["ES"]) for r in rr), "RC",
              sum(bool(r["RC"]) for r in rr), "Joint", sum(bool(r["Joint"]) for r in rr),
              "held unlabelled", sum(r["held_status"] != "ok" for r in rr), flush=True)
    return rows


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[1] != "jobs":
        print(__doc__)
        sys.exit(0 if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help") else 2)
    jobs(sys.argv[2:])
