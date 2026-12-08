"""Core Benchmark manifest (internal name v1.0; data/manifests/core_manifest.json). CPU only; reads only labels (core_evidence_classes.json, core_evidence_classes_ambiguous.json,
core_evidence_classes_meeting.json, all from held-out test worlds) and never any model result.

Fixed input rule (frozen 2026-11-21; classes are taken from the labels, not assumed):
  base   every accepted single-vehicle E1 question: ONE input starting from the t = 0 records only. Its evidence class
         is what the labels say: A (E0 == full-log label), B (E0 != full-log label, minimal sufficient logs M with
         |M| <= 5 queries), AC / BC when the full-log label itself is non-unique. Neither shown -> excluded (reason).
  A-held for each single-vehicle template, the questions of the first 2 test worlds (fixed order of core_test_worlds.json)
         whose E0 is insufficient and which have M: start_windows = M (start already at full-log level; class A).
  C      E2 deployment (E1 minus the e2_removed sensors, which are not queryable) with a non-unique E2 label: for each
         template the first 2 test worlds in the same fixed order with a classified instance; one input from the t = 0
         records; class AC or BC from the labels; records whether the start was sufficient and how much querying
         narrows the answer (width of the E0 label vs the E2 label).
  MP     the 4 meeting test questions, class from core_evidence_classes_meeting.json (A / B / excluded).
Every candidate gets an audit row (included / excluded with reason / not selected by the fixed world-order quota).
label_ref = full-log label of the input's deployment; label_source carries the sha256 of the committed label file.
The 'frozen' block fixes tool interface, budget, runner, scorer version and file hashes.
  python -m grayagent.benchmark.make_test_manifest
"""
from __future__ import annotations

from grayagent import paths as P

import collections
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = P.REPO
H = P.SETS


def sha(rel):
    return hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()


def width(l):
    from grayagent.benchmark.evcond import width as w
    return w(l)


def main():
    tw = json.loads((P.LABELS / "core_test_worlds.json").read_text())
    order = {w: i for i, w in enumerate(tw["single_vehicle"])}
    files = {}

    def item(rec):
        f = rec["label_source"]["file"]
        if f not in files:
            files[f] = {x["item_id"]: x for x in json.loads((ROOT / f).read_text())}
        return files[f][rec["item_id"]]

    items, audit = [], []

    def add(rec, cls, sw, dep, extra=None):
        x = item(rec)
        st, T = rec["label_source"]["set"], float(x["t_now"])
        assert rec["world"] in tw["single_vehicle"] + tw["meeting"], rec["world"]
        tag = cls
        base = {"input_id": f"T-{rec['item_id']}-{tag}" + ("-held" if sw else ""), "item_id": rec["item_id"],
                "fam": rec["fam"], "world": rec["world"], "scenario_id": x["scenario_id"],
                "store_path": f"data/sets/{st}/scenarios/{x['scenario_id']}", "t_now": T,
                "question": x["question"], "form": x["form"], "params": x["params"], "truth": x["truth"],
                "condition": dep, "split": "test", "ev_class": cls,
                "label_E1": x["allowed"], "label_ref": x["allowed"],
                "removed_sensors": rec.get("removed", []) if dep == "E2" else [],
                "start_windows": [[w[0], 0.0, T] for w in (sw or [])],
                "label_source": {"set": st, "file": rec["label_source"]["file"], "sha256": sha(rec["label_source"]["file"])}}
        base.update(extra or {})
        items.append(base)
        return base["input_id"]

    def cls_of(conds, prefix):
        for c in conds:
            if c.startswith(prefix):
                return c
        return None

    def reason(r):
        if r.get("unknowns") and r.get("minimal") is None:
            return "solver unknown before a sufficient set was shown: " + "; ".join(r["unknowns"][:3])
        if r.get("minimal") is None:
            return "no sufficient set within 5 full logs found (greedy search): completion within budget not shown"
        return "no condition: " + "; ".join(r.get("unknowns", [])[:3])

    # base (E1, single vehicle)
    ev = json.loads((P.LABELS / "core_evidence_classes.json").read_text())
    for r in sorted(ev, key=lambda r: r["item_id"]):
        c = cls_of(r["conditions"], "A:E0") or cls_of(r["conditions"], "B:E0")
        if c is None:
            audit.append({"candidate": f"{r['item_id']}|base", "fam": r["fam"], "world": r["world"], "status": "excluded",
                          "reason": reason(r)})
            continue
        cls = c.split(":")[0] + ("C" if c.endswith("+C") else "")
        iid = add(r, cls, [], "E1", {"E0_sufficient": cls.startswith("A"), "minimal_size": len(r.get("minimal") or []),
                                     "width_E0": width(r["E0"]), "width_ref": width(r["E1"])})
        audit.append({"candidate": f"{r['item_id']}|base", "fam": r["fam"], "world": r["world"], "status": "included",
                      "input_id": iid, "class": cls})
    # A-held (first 2 worlds per template in fixed order)
    per = collections.defaultdict(list)
    for r in ev:
        if cls_of(r["conditions"], "A:M"):
            per[r["fam"]].append(r)
    for fm, rr in sorted(per.items()):
        rr.sort(key=lambda r: (order[r["world"]], r["item_id"]))
        ws = []
        for r in rr:
            if r["world"] not in ws:
                ws.append(r["world"])
        for r in rr:
            cand = f"{r['item_id']}|A-held"
            if r["world"] in ws[:2]:
                c = cls_of(r["conditions"], "A:M")
                cls = "A" + ("C" if c.endswith("+C") else "")
                iid = add(r, cls, r["minimal"], "E1", {"E0_sufficient": False, "minimal_size": len(r["minimal"]),
                                                       "width_E0": width(r["E0"]), "width_ref": width(r["E1"])})
                audit.append({"candidate": cand, "fam": fm, "world": r["world"], "status": "included", "input_id": iid, "class": cls})
            else:
                audit.append({"candidate": cand, "fam": fm, "world": r["world"], "status": "not selected",
                              "reason": "fixed quota: first 2 test worlds per template"})
    # C (E2 deployment)
    evc = json.loads((P.LABELS / "core_evidence_classes_ambiguous.json").read_text())
    per = collections.defaultdict(list)
    for r in evc:
        c = cls_of(r["conditions"], "A:E0") or cls_of(r["conditions"], "B:E0")
        if c is None:
            audit.append({"candidate": f"{r['item_id']}|C", "fam": r["fam"], "world": r["world"], "status": "excluded",
                          "reason": reason(r)})
        else:
            per[r["fam"]].append((r, c))
    for fm, rr in sorted(per.items()):
        rr.sort(key=lambda t: (order[t[0]["world"]], t[0]["item_id"]))
        ws = []
        for r, _ in rr:
            if r["world"] not in ws:
                ws.append(r["world"])
        for r, c in rr:
            cand = f"{r['item_id']}|C"
            if r["world"] in ws[:2]:
                cls = c.split(":")[0] + "C"
                w0, wr = width(r["E0"]), width(r["ref_label"])
                iid = add(r, cls, [], "E2", {"E0_sufficient": cls.startswith("A"), "minimal_size": len(r.get("minimal") or []),
                                             "width_E0": w0, "width_ref": wr,
                                             "query_gain": "none (start already at full-log level)" if cls.startswith("A")
                                             else "narrows, still non-unique"})
                audit.append({"candidate": cand, "fam": fm, "world": r["world"], "status": "included", "input_id": iid, "class": cls})
            else:
                audit.append({"candidate": cand, "fam": fm, "world": r["world"], "status": "not selected",
                              "reason": "fixed quota: first 2 test worlds per template"})
    # MP
    for r in json.loads((P.LABELS / "core_evidence_classes_meeting.json").read_text()):
        if not r["conditions"]:
            audit.append({"candidate": f"{r['item_id']}|base", "fam": "MP", "world": r["world"], "status": "excluded",
                          "reason": r.get("excluded")})
            continue
        cls = r["conditions"][0].split(":")[0]
        iid = add(r, cls, [], "E1", {"E0_sufficient": cls == "A", "width_E0": width(r["E0"]), "width_ref": width(r["E1"])})
        audit.append({"candidate": f"{r['item_id']}|base", "fam": "MP", "world": r["world"], "status": "included",
                      "input_id": iid, "class": cls})
    items.sort(key=lambda x: x["input_id"])
    assert len({x["input_id"] for x in items}) == len(items)

    ha = (ROOT / "grayagent/agent/hq_active.py").read_text()
    mq, mr = map(int, re.search(r"^MAX_QUERIES, MAX_ROUNDS\s*=\s*(\d+),\s*(\d+)", ha, re.M).groups())
    code = ["grayagent/agent/active_run.py", "grayagent/scoring/active_score.py", "grayagent/agent/hq_active.py",
            "grayagent/scoring/hq_active_score.py", "grayagent/benchmark/build.py", "grayagent/agent/prompt.py", "grayagent/benchmark/hq_check.py",
            "grayagent/benchmark/hq_smt.py", "grayagent/benchmark/hq_build.py", "grayagent/benchmark/hq_meet.py"]
    frozen = {
        "benchmark": "GrayAgent Core Benchmark v1.0", "split": "test",
        "tool_interface": "v2: query_observations(sensor_id, start_time, end_time) and submit_answer; start = t = 0 plate "
                          "records plus start_windows (full held logs); removed_sensors are not queryable",
        "budget": {"max_queries": mq, "max_rounds": mr},
        "runner": "python -m grayagent.agent.active_run --manifest core_manifest.json --config <model config> "
                  "--tag <run name> [--method Native|L|TQP|LQP-K3|LQP-K5|HS1|AH1]",
        "scorer": {"version": "v1", "command": "python -m grayagent.scoring.active_score jobs <run name>", "wall_cap_s": 900,
                   "per_check_s": 300,
                   "metrics": "EC exact vs held-evidence label, ES held label == label_ref, RC exact vs label_ref, Joint = EC and ES; "
                              "an unfinished relabel counts as not correct"},
        "code_sha256": {c: sha(c) for c in code if (ROOT / c).exists()},
        "test_worlds": "data/labels/core_test_worlds.json",
    }
    OUTD = P.WORK / "regenerated"
    OUTD.mkdir(parents=True, exist_ok=True)
    (OUTD / "core_manifest.json").write_text(json.dumps({"rule": __doc__, "frozen": frozen, "items": items}, indent=1, default=str) + "\n")
    (OUTD / "core_audit.json").write_text(json.dumps(audit, indent=1, default=str) + "\n")
    c = collections.Counter(x["ev_class"] for x in items)
    print(len(items), "inputs", dict(c), "| audit", collections.Counter(a["status"] for a in audit))


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main()
