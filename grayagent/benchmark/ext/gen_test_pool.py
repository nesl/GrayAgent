"""v1.1 held-out test pool v11test_R. CPU only, no model.

Generation + validity-only audit + load check + registry file. No meeting / trajectory / label statistics are computed.

python -m grayagent.benchmark.ext.gen_test_pool [--out DIR] [--limit N]
"""
from __future__ import annotations

from grayagent import paths as P

import json
import sys
import time
from pathlib import Path

ROOT = P.REPO
OUT = P.WORK / "sets" / "v11test_R"        # --out; the shipped pool is data/sets/v11test_R
PLAN = [("T05", range(198800, 198880)), ("OSM_BackBay", range(198800, 198820))]
FILES = ("context", "initial_observations", "queryable_observations", "ground_truth")


def gen():
    from grayagent.benchmark import build as BLD
    BLD.register()
    (OUT / "scenarios").mkdir(parents=True, exist_ok=True)
    audit, t0 = [], time.time()
    for mp, seeds in PLAN:
        for s in seeds:
            w80, why80 = BLD.world(mp, s, 80.0)
            w300, why300 = BLD.world(mp, s, 300.0)
            rec = {"map": mp, "seed": s, "sid": BLD.sid_of(mp, s, 80.0)}
            if w80 is None or w300 is None:
                rec.update(ok=False, why=f"80 s: {why80}; 300 s: {why300}")
            else:
                d = OUT / "scenarios" / rec["sid"]
                d.mkdir(parents=True, exist_ok=True)
                for k in FILES:
                    (d / f"{k}.json").write_text(json.dumps(w80["scn"][k], indent=1) + "\n")
                rec.update(ok=True)
            audit.append(rec)
    return audit, round(time.time() - t0, 1)


def load_check(audit):
    """Files exist and parse, >= 1 sensor, directory name = sid. Nothing is printed from the contents."""
    for a in audit:
        if not a["ok"]:
            continue
        d = OUT / "scenarios" / a["sid"]
        try:
            scn = {k: json.loads((d / f"{k}.json").read_text()) for k in FILES}
            a["load_ok"] = bool(scn["context"].get("sensors")) and d.name == a["sid"]
        except Exception as e:  # noqa: BLE001
            a["load_ok"] = False
            a["load_error"] = type(e).__name__
    return audit


def main():
    audit, secs = gen()
    audit = load_check(audit)
    (OUT / "audit.json").write_text(json.dumps({"plan": "data/labels/EXTENSION_TEST_RULE.md", "set": "v11test_R",
                                                "status": "test-candidate (v1.1 held-out)", "seconds": secs,
                                                "content": "validity only (no meeting / trajectory / label statistics)",
                                                "worlds": audit}, indent=1) + "\n")
    reg = {}
    for a in audit:
        if a["ok"] and a.get("load_ok"):
            mp = "BB" if a["map"] == "OSM_BackBay" else a["map"]
            reg[f"MT|{mp}|{a['seed']}"] = {"model_run": False, "strategy_induction": False, "label_dev_use": False,
                                          "page_exposure": False, "status": "test-candidate (v1.1 held-out)",
                                          "sets": ["v11test_R"], "sid": a["sid"]}
    (OUT / "WORLD_STATUS_v11test.json").write_text(json.dumps(
        {"plan": "data/labels/EXTENSION_TEST_RULE.md", "note": "exposure flags must be set true on any exposure; only "
         "v11ext/make_test11.py may read these worlds", "worlds": reg}, indent=1) + "\n")
    for mp, seeds in PLAN:
        r = [a for a in audit if a["map"] == mp]
        print(mp, "candidates", len(r), "ok", sum(a["ok"] for a in r), "failed", sum(not a["ok"] for a in r),
              "load_ok", sum(bool(a.get("load_ok")) for a in r))
    print("registered", len(reg), "seconds", secs)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Generate the Capability Extension world pool (80 s worlds).")
    ap.add_argument("--out", default=str(OUT), help="output set directory (default work/sets/v11test_R)")
    ap.add_argument("--limit", type=int, help="first N seeds per map only (smoke test)")
    a = ap.parse_args()
    OUT = Path(a.out).resolve()
    if a.limit:
        PLAN = [(mp, list(seeds)[:a.limit]) for mp, seeds in PLAN]
    main()
