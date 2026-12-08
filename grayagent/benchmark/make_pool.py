"""Learning-exploration training pool.
CPU only; reads dev_pool_manifest.json, dev_evidence_classes.json, dev_evidence_classes_ambiguous.json and dev_manifest.json (ids only).

Rule (fixed before use):
  source          dev_pool_manifest.json (375 development inputs, 6 development worlds); no test file is read.
  confirmation    dev_manifest.json (53 inputs) is reserved for the final confirmation and never used for
  exclusion       training or method selection: (a) the whole world MT_T05_190000_T80 (46 of its 53 inputs) is excluded
                  (world-level separation), (b) every base question (scenario_id, template) of the other 7 dev-subset
                  inputs is excluded with all its inputs (E1 / E2, every evidence class).
  label status    inputs whose E0 or label status is not 'ok' or that have unknown keys are dropped.
  kinds           the same kinds as the dev subset: t0 (E1, class B / A with no held log), held (E1, class A with the
                  minimal sufficient logs M held), C (E2, class BC / AC with no held log). B1 inputs are not used.
  split by world  TRAIN worlds T05_190002, BB_190000, BB_190001   -> train_manifest.json: t0 B + C BC only
                  (start evidence insufficient: these carry the query-choice / sufficiency signal)
                  VAL worlds   T05_190003, BB_190002             -> val_manifest.json: t0 B, C BC, C AC (no
                  held log) and held A (every template), used only for screening candidate methods.
  oracle          for every B / BC input the minimal sufficient set M of its question (the start_windows of its
                  A / AC held counterpart, = 'minimal' in evcond_*.json) is attached as field 'min_sufficient_set'. TRAINING-
                  TIME ONLY: never in the agent prompt (the runner does not read unknown fields).
  python -m grayagent.benchmark.make_pool
"""
import collections
import json
from pathlib import Path

TRAIN_W = {"MT_T05_190002_T80", "MT_BB_190000_T80", "MT_BB_190001_T80"}
VAL_W = {"MT_T05_190003_T80", "MT_BB_190002_T80"}
RULE = __doc__


def main():
    ev = json.loads((P.MANIFESTS / "dev_pool_manifest.json").read_text())["items"]
    e1 = {d["item_id"]: d for d in json.loads((P.LABELS / "dev_evidence_classes.json").read_text())}
    e2 = {d["item_id"]: d for d in json.loads((P.LABELS / "dev_evidence_classes_ambiguous.json").read_text())}
    ds = json.loads((P.MANIFESTS / "dev_manifest.json").read_text())["items"]
    dk = {(x["scenario_id"], x["fam"]) for x in ds}
    dids = {x["input_id"] for x in ds}
    audit = collections.Counter()
    tr, va = [], []
    for x in ev:
        if x["scenario_id"] == "MT_T05_190000_T80":
            audit["excluded: confirmation world"] += 1
            continue
        if (x["scenario_id"], x["fam"]) in dk:
            audit["excluded: dev-subset base question"] += 1
            continue
        assert x["input_id"] not in dids
        d = (e2 if x["condition"] == "E2" else e1)[x["item_id"]]
        if d.get("E0_status") != "ok" or d.get("unknowns"):
            audit["dropped: label status"] += 1
            continue
        cls, held = x["ev_class"], bool(x["start_windows"])
        if cls.startswith("B1"):
            audit["not used: B1"] += 1
            continue
        if cls in ("B", "BC"):
            x = dict(x, min_sufficient_set=d["minimal"])
        kind = "held" if held else ("C" if x["condition"] == "E2" else "t0")
        if kind == "held" and x["condition"] == "E2":
            audit["not used: held E2"] += 1
            continue
        x = dict(x, subset_kind=kind)
        if x["scenario_id"] in TRAIN_W:
            if cls in ("B", "BC"):
                tr.append(x)
            else:
                audit["not used: train-world A"] += 1
        else:
            va.append(x)
    for name, xs in (("train_manifest.json", tr), ("val_manifest.json", va)):
        (P.WORK / "regenerated").mkdir(parents=True, exist_ok=True)
        (P.WORK / "regenerated" / name).write_text(json.dumps({"rule": RULE, "items": xs}, indent=1))
        print(name, len(xs), dict(collections.Counter((x["subset_kind"], x["ev_class"]) for x in xs)))
    print(dict(audit))


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main()
