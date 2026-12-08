"""Fixed development subset for fast iteration (dev_manifest.json). CPU only; reads only
dev_pool_manifest.json (375 development instances, 6 development worlds); never any test file or model result.

Rule (mirrors the test construction of make_test_manifest.py, proposed 2026-11-21 and approved by the user):
  kinds: t0   = E1 deployment, start from the t = 0 records only (class A or B, +C when the E1 label is non-unique)
         held = E1 deployment, start with the minimal sufficient logs M held (class A / AC)
         C    = E2 deployment, start from the t = 0 records only (class AC or BC)
  B1 instances are not used (not in the v1.0 test design).
  For each template x kind: all instances of the FIRST development world, in the fixed order
  T05 190000, T05 190002, T05 190003, BB 190000, BB 190001, BB 190002, that has an instance of that kind.
The full 375-instance development set (dev_pool_manifest.json) is kept unchanged for detailed diagnosis.
  python -m grayagent.benchmark.make_dev_subset
"""
from __future__ import annotations

from grayagent import paths as P

import collections
import json
from pathlib import Path

W = ["MT|T05|190000", "MT|T05|190002", "MT|T05|190003", "MT|BB|190000", "MT|BB|190001", "MT|BB|190002"]


def kind(x):
    if x["ev_class"].startswith("B1"):
        return None
    if x["condition"] == "E2":
        return "C" if not x["start_windows"] else None
    return "held" if x["start_windows"] else "t0"


def main():
    d = json.loads((P.MANIFESTS / "dev_pool_manifest.json").read_text())["items"]
    sel = []
    for f in sorted({x["fam"] for x in d}):
        for k in ("t0", "held", "C"):
            rr = sorted([x for x in d if x["fam"] == f and kind(x) == k], key=lambda x: (W.index(x["world"]), x["input_id"]))
            if rr:
                sel += [dict(x, subset_kind=k) for x in rr if x["world"] == rr[0]["world"]]
    sel.sort(key=lambda x: x["input_id"])
    (P.WORK / "regenerated").mkdir(parents=True, exist_ok=True)
    (P.WORK / "regenerated" / "dev_manifest.json").write_text(json.dumps({"rule": __doc__, "items": sel}, indent=1, default=str) + "\n")
    print(len(sel), dict(collections.Counter(x["ev_class"] for x in sel)), "templates", len({x["fam"] for x in sel}),
          "worlds", len({x["world"] for x in sel}))


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main()
