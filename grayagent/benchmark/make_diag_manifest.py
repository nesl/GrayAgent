"""Development diagnosis manifests. CPU only; reads only
dev_pool_manifest.json (development worlds). No test file, no model result is read.

Fixed selection rule:
  D60  t0 instances of class B / BC (start = t = 0 records only, insufficient) that have a held counterpart
       (the same item with start_windows = M); per template x deployment (E1, E2) the first 2 in the fixed world
       order T05 190000, 190002, 190003, BB 190000, 190001, 190002, then input_id.
  A17  every t0 instance of class A / AC without held logs (start already sufficient), all templates.
Conditions (all with the frozen tools, budget 5 queries / 8 rounds, scorer v1):
  N    diag_native_manifest.json (D60 + A17), seeds 0 and 1 (config qa36_gpu3_8036.json / _seed1.json)
  G    the same manifest with --strategy strategies/G_guided_v1.txt (fair: public information only)
  OE   diag_oracle_evidence_manifest.json: the held counterparts of D60 (start holding M)         diagnostic oracle (labels)
  OS   diag_oracle_source_manifest.json: D60 t0 inputs + a hint naming the sensors of M         diagnostic oracle (labels)
Writes the three manifests and diag_audit.json (every candidate: selected / not selected and why).
  python -m grayagent.benchmark.make_diag_manifest
"""
from __future__ import annotations

from grayagent import paths as P

import collections
import json
from pathlib import Path

W = ["MT|T05|190000", "MT|T05|190002", "MT|T05|190003", "MT|BB|190000", "MT|BB|190001", "MT|BB|190002"]
HINT = ("Diagnostic information for this question: the complete logs (from 0 to {T:g} s) of these sensors together are "
        "sufficient to determine the answer as precisely as all logs would: {S}. You still decide which queries to make "
        "and when to answer.")


def main():
    d = json.loads((P.MANIFESTS / "dev_pool_manifest.json").read_text())["items"]
    held = {x["item_id"]: x for x in d if x["ev_class"] in ("A", "AC") and x["start_windows"]}
    t0 = [x for x in d if x["ev_class"] in ("B", "BC") and not x["start_windows"]]
    audit, d60 = [], []
    for f in sorted({x["fam"] for x in t0}):
        for dep in ("E1", "E2"):
            rr = sorted([x for x in t0 if x["fam"] == f and x["condition"] == dep],
                        key=lambda x: (W.index(x["world"]), x["input_id"]))
            k = 0
            for x in rr:
                if x["item_id"] not in held:
                    audit.append({"input_id": x["input_id"], "set": "D60", "status": "not selected", "reason": "no held counterpart"})
                elif k < 2:
                    d60.append(x)
                    k += 1
                    audit.append({"input_id": x["input_id"], "set": "D60", "status": "selected"})
                else:
                    audit.append({"input_id": x["input_id"], "set": "D60", "status": "not selected",
                                  "reason": "fixed quota: first 2 per template x deployment"})
    a17 = sorted([x for x in d if x["ev_class"] in ("A", "AC") and not x["start_windows"]], key=lambda x: x["input_id"])
    audit += [{"input_id": x["input_id"], "set": "A17", "status": "selected"} for x in a17]
    tag = lambda x, s: dict(x, diag_set=s)  # noqa: E731
    t0m = [tag(x, "D60") for x in d60] + [tag(x, "A17") for x in a17]
    oe = [dict(held[x["item_id"]], diag_set="D60", diag_pair=x["input_id"]) for x in d60]
    os_ = []
    for x in d60:
        M = [w[0] for w in held[x["item_id"]]["start_windows"]]
        os_.append(dict(x, input_id=x["input_id"] + "-OS", diag_set="D60", diag_pair=x["input_id"],
                        hint=HINT.format(T=float(x["t_now"]), S=", ".join(M))))
    for name, xs in (("diag_native_manifest.json", t0m), ("diag_oracle_evidence_manifest.json", oe), ("diag_oracle_source_manifest.json", os_)):
        (P.WORK / "regenerated").mkdir(parents=True, exist_ok=True)
        (P.WORK / "regenerated" / name).write_text(json.dumps({"rule": __doc__, "items": xs}, indent=1, default=str) + "\n")
    (P.WORK / "regenerated" / "diag_audit.json").write_text(json.dumps(audit, indent=1) + "\n")
    print("D60", len(d60), collections.Counter(x["ev_class"] for x in d60), "templates", len({x["fam"] for x in d60}),
          "worlds", len({x["world"] for x in d60}), "| A17", len(a17), collections.Counter(x["ev_class"] for x in a17),
          "| OE", len(oe), "OS", len(os_))


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main()
