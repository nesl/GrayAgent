"""Development diagnosis report. CPU only; needs scored runs of the five conditions.

Conditions -> (manifest, tag): N0 = N seed 0, N1 = N seed 1, OE / OS = diagnostic oracles (they use hidden labels; NOT
deployable methods or fair baselines). Differences between conditions are performance gaps between conditions that
differ in what the model is given AND in how evidence is presented / obtained; they are not causal contributions of a
single module.
Per condition and set (D60 / A17): EC, ES, RC, Joint; failure categories (failure_decomp.py); queries (mean, zero-
query count, all 5 used); premature stop = insufficient start and stopped with ES false and budget left (F1 + F2-E);
answer width against the reference label (hq_score outcome vs label_ref: correct / incomplete = WIDER than the
reference / incorrect = excludes a reference value) and against the held label; tokens and job seconds.
Paired by base question (item) against N0: both / only N0 / only X / neither on joint and ES, sign test; N0 vs N1 gives
the run-to-run variation under one condition. Results are for the fixed development diagnosis subsets only; they are
not benchmark-level effects.
  python -m grayagent.analysis.diag_report [RUN_PREFIX=diag_qwen36]
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

from grayagent import paths as P

B = P.MANIFESTS
from grayagent.analysis import failure_decomp as FD  # noqa: E402
from grayagent.analysis.pair_compare import sign_p  # noqa: E402


def conds(pfx):
    return [("N0", "diag_native_manifest.json", f"{pfx}_native_seed0"), ("N1", "diag_native_manifest.json", f"{pfx}_native_seed1"),
            ("OE", "diag_oracle_evidence_manifest.json", f"{pfx}_oracle-evidence_seed0"),
            ("OS", "diag_oracle_source_manifest.json", f"{pfx}_oracle-source_seed0")]


def width(x, label, ans):
    from grayagent.scoring import hq_score as SC
    if ans is None or label is None:
        return "no answer"
    try:
        return SC.score(dict(x, allowed=label, condition=x.get("condition", "E1")), ans)["outcome"]
    except Exception:  # noqa: BLE001
        return "unparsed"


def load(man, tag):
    items = {x["input_id"]: x for x in json.loads((B / man).read_text())["items"]}
    rows = {r["input_id"]: r for r in FD.classify(str(B / man), tag)}
    res = {}
    for l in (P.RUNS / tag / "results.jsonl").read_text().splitlines():
        r = json.loads(l)
        res[r["input_id"]] = r
    sc = {s["input_id"]: s for s in json.loads((P.RUNS / tag / "scores.json").read_text())}
    out = {}
    for iid, x in items.items():
        r, s, row = res.get(iid, {}), sc.get(iid, {}), rows[iid]
        row.update(set=x.get("diag_set"), pt=r.get("prompt_tokens") or 0, ct=r.get("completion_tokens") or 0,
                   sec=r.get("seconds") or 0, w_ref=width(x, x["label_ref"], r.get("answer")),
                   w_held=width(x, s.get("held_label"), r.get("answer")) if s.get("held_status") == "ok" else "UNKNOWN")
        out[x["item_id"]] = row
    return out


def main(pfx):
    C = {name: load(man, tag) for name, man, tag in conds(pfx) if (P.RUNS / tag / "scores.json").exists()}
    L = [f"# Development diagnosis report ({pfx})", "",
         "OE and OS use hidden labels (diagnostic oracles), not deployable methods or fair baselines. Gaps between "
         "conditions also reflect differences in how evidence is presented and obtained; they are not single-module causal effects. "
         "Fixed development subsets (D60, A17) only.", ""]
    for st in ("D60", "A17"):
        L += [f"## {st}", "", "| condition | n | EC | ES | RC | Joint | F1 | F2-E | F2-B | F3 | no answer / error | F4 | mean queries | "
              "zero-query | all 5 used | premature stop (F1+F2-E) | vs reference: correct / wider / excludes | mean tokens in / out | median s |",
              "|" + "---|" * 20]
        for name, R in C.items():
            rr = [r for r in R.values() if r["set"] == st]
            if not rr:
                continue
            c = collections.Counter(r["cat"] for r in rr)
            dec = [r for r in rr if "EC" in r]
            nq = [r.get("nq", 0) for r in dec]
            w = collections.Counter(r["w_ref"] for r in rr)
            sec = sorted(r["sec"] for r in rr)
            L.append(f"| {name} | {len(rr)} | {sum(r['EC'] for r in dec)} | {sum(r['ES'] for r in dec)} | {sum(r['RC'] for r in dec)} | "
                     f"{c['OK']} | {c['F1']} | {c['F2-E']} | {c['F2-B']} | {c['F3']} | {c['no answer'] + c['run error'] + c['UNKNOWN']} | "
                     f"{sum(1 for r in rr if r.get('F4'))} | {sum(nq) / max(1, len(nq)):.2f} | {sum(1 for q in nq if q == 0)} | "
                     f"{sum(1 for q in nq if q >= 5)} | {c['F1'] + c['F2-E']} | {w['correct']} / {w['incomplete']} / {w['incorrect']} | "
                     f"{sum(r['pt'] for r in rr) / len(rr):,.0f} / {sum(r['ct'] for r in rr) / len(rr):,.0f} | {sec[len(sec) // 2]:.0f} |")
        L.append("")
        if "N0" in C:
            L += [f"### {st}: paired with N0 by base question", "", "| X | metric | both | only N0 | only X | neither | sign test p |", "|---|---|---|---|---|---|---|"]
            for name, R in C.items():
                if name == "N0":
                    continue
                ks = [k for k, r in C["N0"].items() if r["set"] == st and k in R]
                for m in ("Joint", "ES", "RC"):
                    f = (lambda r: r["cat"] == "OK") if m == "Joint" else (lambda r, m=m: bool(r.get(m)))
                    cc = collections.Counter((f(C["N0"][k]), f(R[k])) for k in ks)
                    L.append(f"| {name} | {m} | {cc[(True, True)]} | {cc[(True, False)]} | {cc[(False, True)]} | {cc[(False, False)]} | "
                             f"{sign_p(cc[(True, False)], cc[(False, True)]):.3f} |")
            L += ["", f"### {st}: failure category N0 -> X (rows N0, columns X)", ""]
            cats = ["OK", "F1", "F2-E", "F2-B", "F3", "no answer"]
            for name, R in C.items():
                if name == "N0":
                    continue
                ks = [k for k, r in C["N0"].items() if r["set"] == st and k in R]
                tr = collections.Counter((C["N0"][k]["cat"], R[k]["cat"]) for k in ks)
                L += [f"{name}:", "", "| N0 \\ " + name + " | " + " | ".join(cats) + " |", "|---" * (len(cats) + 1) + "|"]
                L += [f"| {a} | " + " | ".join(str(tr[(a, b)]) for b in cats) + " |" for a in cats if any(tr[(a, b)] for b in cats)]
                L.append("")
    # per-item table
    L += ["## Per base question (D60 + A17): category per condition", "", "| item | set | class | " + " | ".join(C) + " |", "|---|---|---|" + "---|" * len(C)]
    ref = C.get("N0") or next(iter(C.values()))
    for k in sorted(ref):
        L.append(f"| {k} | {ref[k]['set']} | {ref[k]['cls']} | " + " | ".join(f"{C[n][k]['cat']} ({C[n][k].get('nq', '-')}q)" if k in C[n] else "-" for n in C) + " |")
    text = "\n".join(L) + "\n"
    (P.RUNS / f"DIAG_REPORT_{pfx}.md").write_text(text)
    print(text[:6000])


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main(sys.argv[1] if len(sys.argv) > 1 else "diag_qwen36")
