"""Joint / EC / ES by evidence class (A, B=B, AC=AC, BC=BC) from per-input scores (seed-0 config).

  python -m grayagent.analysis.evclass_report > EVCLASS_REPORT.md
"""
import sys as _sys
if __name__ == "__main__" and any(a in ("-h", "--help") for a in _sys.argv[1:]):
    print(__doc__.strip())
    _sys.exit(0)

import collections
import json
import os

from grayagent import paths as P
CLS = [("A", "A"), ("B", "B"), ("AC", "AC"), ("BC", "BC")]
SETS = [("Core Benchmark", str(P.MANIFESTS / "core_manifest.json"), {
            "Qwen3.6": [("Native", "core_qwen36_native_seed0"), ("L", "core_qwen36_l_seed0"), ("TQP", "core_qwen36_tqp_seed0"), ("LQP-K3", "core_qwen36_lqp-k3_seed0"), ("LQP-K5", "core_qwen36_lqp-k5_seed0"), ("HS", "core_qwen36_hs1_seed0"), ("AH", "core_qwen36_ah1_seed0")],
            "Qwen3.8": [("Native", "core_qwen38_native_seed0"), ("L", "core_qwen38_l_seed0"), ("TQP", "core_qwen38_tqp_seed0"), ("LQP-K3", "core_qwen38_lqp-k3_seed0"), ("LQP-K5", "core_qwen38_lqp-k5_seed0"), ("HS", "core_qwen38_hs1_seed0"), ("AH", "core_qwen38_ah1_seed0")]}),
        ("Capability Extension", str(P.MANIFESTS / "extension_manifest.json"), {
            "Qwen3.6": [("Native", "ext_qwen36_native_seed0"), ("L", "ext_qwen36_l_seed0"), ("TQP", "ext_qwen36_tqp_seed0"), ("LQP-K3", "ext_qwen36_lqp-k3_seed0"), ("LQP-K5", "ext_qwen36_lqp-k5_seed0"), ("HS", "ext_qwen36_hs1_seed0"), ("AH", "ext_qwen36_ah1_seed0")],
            "Qwen3.8": [("Native", "ext_qwen38_native_seed0"), ("L", "ext_qwen38_l_seed0"), ("TQP", "ext_qwen38_tqp_seed0"), ("LQP-K3", "ext_qwen38_lqp-k3_seed0"), ("LQP-K5", "ext_qwen38_lqp-k5_seed0"), ("HS", "ext_qwen38_hs1_seed0"), ("AH", "ext_qwen38_ah1_seed0")]})]
print("# Performance by evidence class (seed-0 config, one run each)\n")
print("Evidence classes are the benchmark's own reference-solver labels (manifest field ev_class; not re-derived), as defined "
      "in the dissertation: A = initial evidence already determines the answer as well as all logs would, single answer; "
      "B (=B) = acquisition needed, at most five queries reach a determinate answer; AC / BC = the same but INHERENTLY "
      "AMBIGUOUS: more than one answer value remains possible even with all available logs (checked: all 71 Core and 4 "
      "Extension C inputs have a multi-valued all-log label, no A/B input does). Cells: Joint % (count/n); EC and ES "
      "tables below. 'pending' = run not finished. Explanations of class differences are not established by this table.\n")
for title, man, models in SETS:
    cls = {x["input_id"]: x["ev_class"] for x in json.load(open(man))["items"]}
    n = collections.Counter(cls.values())
    present = [(k, v) for k, v in CLS if n[v]]
    for metric, key in (("Joint", "Joint"), ("EC", "EC"), ("ES", "ES")):
        print(f"## {title} — {metric} by evidence class\n")
        print("| Model | Method | " + " | ".join(f"{k} ({n[v]})" for k, v in present) + f" | all ({sum(n.values())}) |")
        print("|" + "---|" * (len(present) + 3))
        for model, rows in models.items():
            for i, (lab, tag) in enumerate(rows):
                f = f"{P.RUNS}/{tag}/scores.json"
                if not os.path.exists(f):
                    print(f"| {model if i == 0 else ''} | {lab} | " + " | ".join("pending" for _ in present) + " | pending |"); continue
                sc = json.load(open(f))
                by = collections.defaultdict(list)
                for s in sc:
                    by[cls[s["input_id"]]].append(bool(s[key]))
                cells = [f"{100 * sum(by[v]) / len(by[v]):.1f}% ({sum(by[v])})" for k, v in present]
                tot = sum(bool(s[key]) for s in sc)
                print(f"| {model if i == 0 else ''} | {lab} | " + " | ".join(cells) + f" | {100 * tot / len(sc):.1f}% ({tot}) |")
        print()
