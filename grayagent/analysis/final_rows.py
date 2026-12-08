"""Chapter tables from scored runs: main comparison (Joint, delta vs Native), behaviour and cost (EC, ES, avg queries,
zero-query answers, plate-camera share, tokens), evidence-class appendix table (Joint / ES per class), and the
Qwen3.6 multi-seed robustness table. Reads $GRAYAGENT_RUNS/<tag>/{results.jsonl,scores.json} only.

  python -m grayagent.analysis.final_rows > FINAL_ROWS.md
Run tags are the ones used in the chapter (see README, "Run tags"); a missing run is shown as pending.
"""
import sys as _sys
if __name__ == "__main__" and any(a in ("-h", "--help") for a in _sys.argv[1:]):
    print(__doc__.strip())
    _sys.exit(0)

import collections
import json
import os

from grayagent import paths as P

RUNS = str(P.RUNS)
MAN = {"core": {x["input_id"]: x for x in json.load(open(P.MANIFESTS / "core_manifest.json"))["items"]},
       "ext": {x["input_id"]: x for x in json.load(open(P.MANIFESTS / "extension_manifest.json"))["items"]}}
N = {"core": 209, "ext": 79}
TAGS = {("core", "qwen36"): [("Native", "core_qwen36_native_seed0"), ("L", "core_qwen36_l_seed0"), ("TQP", "core_qwen36_tqp_seed0"), ("LQP-K3", "core_qwen36_lqp-k3_seed0"), ("LQP-K5", "core_qwen36_lqp-k5_seed0"), ("HS", "core_qwen36_hs1_seed0"), ("AH", "core_qwen36_ah1_seed0")],
        ("core", "qwen38"): [("Native", "core_qwen38_native_seed0"), ("L", "core_qwen38_l_seed0"), ("TQP", "core_qwen38_tqp_seed0"), ("LQP-K3", "core_qwen38_lqp-k3_seed0"), ("LQP-K5", "core_qwen38_lqp-k5_seed0"), ("HS", "core_qwen38_hs1_seed0"), ("AH", "core_qwen38_ah1_seed0")],
        ("ext", "qwen36"): [("Native", "ext_qwen36_native_seed0"), ("L", "ext_qwen36_l_seed0"), ("TQP", "ext_qwen36_tqp_seed0"), ("LQP-K3", "ext_qwen36_lqp-k3_seed0"), ("LQP-K5", "ext_qwen36_lqp-k5_seed0"), ("HS", "ext_qwen36_hs1_seed0"), ("AH", "ext_qwen36_ah1_seed0")],
        ("ext", "qwen38"): [("Native", "ext_qwen38_native_seed0"), ("L", "ext_qwen38_l_seed0"), ("TQP", "ext_qwen38_tqp_seed0"), ("LQP-K3", "ext_qwen38_lqp-k3_seed0"), ("LQP-K5", "ext_qwen38_lqp-k5_seed0"), ("HS", "ext_qwen38_hs1_seed0"), ("AH", "ext_qwen38_ah1_seed0")]}

def status(tag, n):
    if not os.path.exists(f"{RUNS}/{tag}/results.jsonl"):
        return "not started", 0, 0
    r = {}
    for l in open(f"{RUNS}/{tag}/results.jsonl"):
        x = json.loads(l); r[x["input_id"]] = x["status"]
    done = sum(v == "done" for v in r.values()); err = sum(v != "done" for v in r.values())
    if done == n: return "complete", done, err
    return ("errors (timeouts)" if done + err == n else "running"), done, err

def load(tag):
    sc = {s["input_id"]: s for s in json.load(open(f"{RUNS}/{tag}/scores.json"))} if os.path.exists(f"{RUNS}/{tag}/scores.json") else {}
    res = {}
    if os.path.exists(f"{RUNS}/{tag}/results.jsonl"):
        for l in open(f"{RUNS}/{tag}/results.jsonl"):
            x = json.loads(l); res[x["input_id"]] = x
    return sc, res

out = ["# Final numbers and LaTeX rows (seed-0 config, single runs; recomputed from scores.json)", ""]
out.append("Joint counts errors/unfinished inputs as failures (denominator always the full set). Status per run below.\n")
out.append("## Run status\n")
for (s, m), rows in TAGS.items():
    for lab, tag in rows:
        st, d, e = status(tag, N[s])
        if st != "complete": out.append(f"- {s} {m} {lab} ({tag}): {st}, {d}/{N[s]} done, {e} errors")
out.append("- all other main runs: complete\n")
# 1. main table cells
out.append("## 1. Main comparison (Joint, %, Δ vs Native in pp)\n")
J = {}
for (s, m), rows in TAGS.items():
    for lab, tag in rows:
        sc, _ = load(tag); J[(s, m, lab)] = sum(x["Joint"] for x in sc.values()) if sc else None
lines = []
for lab in ["Native", "L", "TQP", "LQP-K3", "LQP-K5", "HS", "AH"]:
    cells = []
    for s, m in [("core", "qwen36"), ("core", "qwen38"), ("ext", "qwen36"), ("ext", "qwen38")]:
        j, b = J[(s, m, lab)], J[(s, m, "Native")]
        if j is None: cells += ["\\gaPend", ""]; continue
        p = 100 * j / N[s]; d = 100 * (j - b) / N[s]
        cells += [f"{j} ({p:.1f}\\%)".replace("(100.0\\%)", "(100\\%)"), "--" if lab == "Native" else (f"+{d:.1f}" if d >= 0 else f"$-{-d:.1f}$")]
    lines.append(f"{lab} & " + " & ".join(cells) + " \\\\")
out += ["```latex"] + lines + ["```", ""]
# 2. behaviour table (Core)
out.append("## 2. Behaviour and cost, Core (EC, ES, avg queries, zero-query answers, plate share, avg input/output tokens)\n")
lines = []
for m, model in [("qwen36", "Qwen3.6"), ("qwen38", "Qwen3.8")]:
    for k, (lab, tag) in enumerate(TAGS[("core", m)]):
        sc, res = load(tag)
        if not sc: lines.append(f"{model if k == 0 else ''} & {lab} & \\gaPend & & & & & \\\\"); continue
        n = N["core"]
        qs = [q for r in res.values() for q in r.get("queries", []) if q.get("ran")]
        plate = 100 * sum(q["sensor_id"].startswith("L_") for q in qs) / max(len(qs), 1)
        zero = sum(1 for r in res.values() if not r.get("n_queries"))
        tin = sum(x["prompt_tokens"] or 0 for x in sc.values()) / len(sc) / 1e3; tout = sum(x["completion_tokens"] or 0 for x in sc.values()) / len(sc) / 1e3
        lines.append(f"{model if k == 0 else '':8s}& {lab} & {sum(x['EC'] for x in sc.values())} & {sum(x['ES'] for x in sc.values())} & {len(qs) / n:.2f} & {zero} & {plate:.0f}\\% & {tin:.1f}k / {tout:.1f}k \\\\")
    if m == "qwen36": lines.append("\\midrule")
out += ["```latex"] + lines + ["```", ""]
# 3. evidence class, Core: Joint and ES per class
out.append("## 3. Evidence class, Core (Joint / ES per class)\n")
CL = [("A", "A"), ("B", "B"), ("AC", "AC"), ("BC", "BC")]
lines = ["Model & Method & A (36) & B (102) & AC (24) & BC (47) & All (209) \\\\", "\\midrule"]
for m, model in [("qwen36", "Qwen3.6"), ("qwen38", "Qwen3.8")]:
    for k, (lab, tag) in enumerate(TAGS[("core", m)]):
        sc, _ = load(tag)
        if not sc: lines.append(f"{model if k == 0 else ''} & {lab} & " + " & ".join(["\\gaPend"] * 5) + " \\\\"); continue
        jj, ee = collections.Counter(), collections.Counter()
        for i, x in sc.items():
            c = MAN["core"][i]["ev_class"]; jj[c] += x["Joint"]; ee[c] += x["ES"]
        lines.append(f"{model if k == 0 else ''} & {lab} & " + " & ".join(f"{jj[v]} / {ee[v]}" for _, v in CL) + f" & {sum(jj.values())} / {sum(ee.values())} \\\\")
    if m == "qwen36": lines.append("\\midrule")
out += ["```latex"] + lines + ["```", ""]
# 4. multi-seed and replication
out.append("## 4. Multi-seed robustness (Core, Qwen3.6, seed configurations 0 / 1 / 2)\n")
MS = {"Qwen3.6": {"N": ["core_qwen36_native_seed0", "core_qwen36_native_seed1", "core_qwen36_native_seed2"], "L": ["core_qwen36_l_seed0", "core_qwen36_l_seed1", "core_qwen36_l_seed2"], "LQP-K3": ["core_qwen36_lqp-k3_seed0", "core_qwen36_lqp-k3_seed1", "core_qwen36_lqp-k3_seed2"]}}
for model, d in MS.items():
    for meth, tags in d.items():
        vals = []
        for t in tags:
            st, dn, e = status(t, 209); sc, _ = load(t)
            vals.append(f"{t}: {sum(x['Joint'] for x in sc.values()) if sc and st == 'complete' else st + f' ({dn} done, {e} err)'}")
        done = [sum(x["Joint"] for x in load(t)[0].values()) for t in tags if status(t, 209)[0] == "complete"]
        extra = f" — mean {sum(done) / len(done):.1f}, range {min(done)}–{max(done)} over {len(done)} complete runs" if len(done) > 1 else ""
        out.append(f"- {model} {meth}: " + "; ".join(vals) + extra)
print("\n".join(out))
