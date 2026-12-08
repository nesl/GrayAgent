#!/usr/bin/env bash
# CPU-only smoke test: no GPU, no real model, no network except a local mock server on a free port.
#   bash scripts/smoke_test.sh
# Optional:
#   PYTHON=/path/to/python            interpreter (default: python)
#   SMOKE_TMP=/some/dir               scratch directory (default: a fresh mktemp -d); nothing is written inside the repo
#   SMOKE_RUNS_SRC=/path/to/runs      a runs directory holding the chapter's Qwen3.6 runs core_qwen36_native_seed0,
#                                     core_qwen36_lqp-k3_seed0, ext_qwen36_native_seed0 and ext_qwen36_lqp-k3_seed0
#                                     (results.jsonl [+ scores.json]). Step 4 copies them, checks the LQP ordering and
#                                     re-scores them (expected Joint 70 / 102 / 35). Skipped when unset.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python}
T=${SMOKE_TMP:-$(mktemp -d)}
mkdir -p "$T"
export PYTHONPATH=$PWD PYTHONHASHSEED=0 GRAYAGENT_WORK=$T/work GRAYAGENT_RUNS=$T/runs_help
ok(){ echo "[PASS] $*"; }
echo "scratch: $T"

# 1. imports and --help of every entry point
$PY - <<'EOF'
import importlib, pkgutil, grayagent
skip = {"grayagent.analysis.final_rows", "grayagent.analysis.evclass_report", "grayagent.analysis.figures",
        "grayagent.agent.mcp_server"}   # scripts that run on import / need a job dir (covered by --help below)
n = 0
for m in pkgutil.walk_packages(grayagent.__path__, "grayagent."):
    if m.name not in skip:
        importlib.import_module(m.name)
        n += 1
print(f"  {n} modules imported")
EOF
ok "import every module"
for m in agent.active_run scoring.active_score scoring.score11 methods.policy_search methods.induce_formal \
         methods.select_strategy methods.make_strategy_pack benchmark.build benchmark.ext.gen_test_pool \
         benchmark.ext.make_test11 benchmark.make_test_manifest benchmark.evcond benchmark.evcond_c benchmark.evcond_mp \
         benchmark.make_pool benchmark.make_dev_subset benchmark.make_diag_manifest analysis.final_rows \
         analysis.evclass_report analysis.failure_decomp analysis.diag_report; do
  $PY -m grayagent.$m --help > /dev/null
done
if $PY -c "import matplotlib" 2>/dev/null; then $PY -m grayagent.analysis.figures --help > /dev/null; fi
ok "--help of every entry point"

# 2. prompt construction (no model call): byte-identical to the prompts of the chapter's runs (sha256 below were
#    computed with the original runner; L36 / L38 = L with the Qwen3.6 / Qwen3.8 config)
C=T-MT_BB_190100_T80-DJ-E1-B
E=T11-v11-JFI-MT_T05_198800_T80-P_J1070_at_28.1_40.0-AB-D3-A
cat > $T/prompt_sha.txt <<'REF'
core Native 98611a96105d72e5738b1f0471177921cae85f00708ca3e774dda4b08503e819
core L36 13e8f8251d489c5eef63da7eadf3bd0bbdba762ed6666757ebf6ffa6ac823948
core L38 4115c60e552447fcf836658be51cb1acbffac3e5ec5f6aadf766047d4cfdc41b
core TQP b8ae6ba275a8f803e3295999d51d72346c469af5ba3c56d5b25b46b9f65daef3
core HS1 d5453bc57abfe3a49f9fa64189a9a1bec19766e1968a60dbee4160b86f5b07c0
core AH1 71c9db9d6e0485c1f27200a11d72b156b8c455b087f480c6cdebc18673f14748
core LQP-K3 de3a612caeab880a4c3bd4bd86cd17d17e83b470ffad85ea1bdae25b03812fb2
core LQP-K5 18aa23b9d081651bca6aee27894c4eb48f67fae9d62e8751a30bebe18cb84b4b
ext Native 2f6a1c83737bd089f9df37142bc0036d02d75622f7d3ee1e5001b92fdb72e887
ext L36 0af7590aeaa97fc0e20eb8724957c16ae664294f8e8f472ff7bbde59dc2f7f1b
ext L38 f7fca9afb1909d07a1888afdcc6d76b9a9cb7ff2f1a61535bf92ceb9d071f749
ext TQP 22cf15a0005bafadd44a630db6650f1698b000d7f212e015be373b42e31ecca7
ext HS1 bc9265e7b4d4b8f361bf2f2801373070e8ee7fe3ffa47c239e94a29071d66c4c
ext AH1 ee81910eb93fc6d3d6cad39e6510ed46aba3ea703f6bd3f563ad09418fb4916f
ext LQP-K3 ada380a53d405da17409e7bfcb8357edd8ccecc3697a9c1715b9473fa388d923
ext LQP-K5 67578494a5194aab7ef62e3bd30abd86b15e417df1670988bff904bbf9639e08
REF
while read set meth want; do
  [ $set = core ] && args="--manifest core_manifest.json --show $C" || args="--manifest extension_manifest.json --show $E"
  case $meth in L36) m="--method L --config configs/qwen36.json";; L38) m="--method L --config configs/qwen38.json";; *) m="--method $meth";; esac
  $PY -m grayagent.agent.active_run $args $m > $T/p.txt
  if head -1 $T/p.txt | grep -q '^\[prefetched: '; then tail -n +3 $T/p.txt > $T/p2.txt; else cp $T/p.txt $T/p2.txt; fi
  got=$(sha256sum < $T/p2.txt | cut -d' ' -f1)
  [ "$got" = "$want" ] || { echo "[FAIL] prompt $set $meth differs from the original"; exit 1; }
done < $T/prompt_sha.txt
ok "prompts byte-identical to the original runs: Native, L (both models), TQP, LQP-K3, LQP-K5, HS1, AH1 x Core / Extension input"

$PY - <<'PYEOF'
from grayagent.methods import induce_formal as I
for m, c in (("qwen36", "L_qwen36_c2"), ("qwen38", "L_qwen38_c3")):
    p, _ = I.build_prompt(m)
    assert p == open(f"strategies/L/{c}.prompt.txt").read(), c
PYEOF
sha256sum -c --quiet strategies/FROZEN.sha256
$PY - <<'PYEOF'
import hashlib, json
sha = lambda f: hashlib.sha256(open(f, "rb").read()).hexdigest()
e = json.load(open("data/manifests/extension_manifest.json"))
assert e["rule_doc_sha256"] == sha(e["rule_doc"]) and e["script_sha256"] == sha("grayagent/benchmark/ext/make_test11.py")
for m in ("core_manifest.json", "extension_manifest.json"):
    for x in json.load(open(f"data/manifests/{m}"))["items"]:
        ls = x["label_source"]
        assert "sha256" not in ls or ls["sha256"] == sha(ls["file"]), (m, ls)
PYEOF
ok "L induction prompts rebuilt from strategies/learning_pack equal the recorded ones; frozen strategy, rule and label-file checksums OK"

# 3. LQP prefetch ordering offline (first inputs of each set; full check against a run in step 4)
$PY - <<'EOF'
import json
from grayagent import paths as P
from grayagent.agent import active_run as AR
from grayagent.methods import prefetch as XP
for man in ("core_manifest.json", "extension_manifest.json"):
    for x in json.load(open(P.MANIFESTS / man))["items"][:5]:
        scn = AR.scene_of(x)
        k5 = XP.choose(x, scn, 5)
        held = {w[0] for w in x.get("start_windows") or []}
        n_free = sum(s["sensor_id"] not in held for s in scn["context"]["sensors"])
        assert len(k5) == min(5, n_free) and XP.choose(x, scn, 3) == k5[:3], x["input_id"]
        assert not set(k5) & held and set(k5) <= {s["sensor_id"] for s in scn["context"]["sensors"]}
        print(" ", x["input_id"], "->", k5[:3])
EOF
$PY -m grayagent.methods.policy_search --totals | awk -F'\t' '$1=="O2"{print "  O2 coverage", $2; if ($2!="50/66") exit 1}'
ok "LQP prefetch ordering (and training coverage of the selected ordering = 50/66)"

# 4. scoring + analysis on copies of existing runs (outside the repo).
if [ -n "${SMOKE_RUNS_SRC:-}" ]; then
  R=$T/runs; mkdir -p $R
  for t in core_qwen36_native_seed0 core_qwen36_lqp-k3_seed0 ext_qwen36_native_seed0 ext_qwen36_lqp-k3_seed0; do
    cp -r "$SMOKE_RUNS_SRC/$t" $R/$t
  done
  for t in core_qwen36_native_seed0 core_qwen36_lqp-k3_seed0 ext_qwen36_native_seed0; do
    [ -f $R/$t/scores.json ] && mv $R/$t/scores.json $R/$t/scores.orig.json
  done
  export GRAYAGENT_RUNS=$R
  $PY - <<'PYEOF'
import json, os
from grayagent import paths as P
from grayagent.agent import active_run as AR
from grayagent.methods import prefetch as XP
R = os.environ["GRAYAGENT_RUNS"]
for man, run, k in (("core_manifest.json", "core_qwen36_lqp-k3_seed0", 3), ("extension_manifest.json", "ext_qwen36_lqp-k3_seed0", 3)):
    xs = {x["input_id"]: x for x in json.load(open(P.MANIFESTS / man))["items"]}
    rows = {r["input_id"]: r for r in map(json.loads, open(f"{R}/{run}/results.jsonl")) if r.get("status") == "done"}
    same = sum(XP.choose(xs[i], AR.scene_of(xs[i]), k) == r["prefetched"] for i, r in rows.items())
    print(f"  {run}: prefetched sensors identical {same}/{len(rows)}")
    assert same == len(rows) == len(xs)
PYEOF
  $PY -m grayagent.scoring.active_score jobs core_qwen36_native_seed0 core_qwen36_lqp-k3_seed0 | tail -2
  $PY -m grayagent.scoring.score11 jobs ext_qwen36_native_seed0 | tail -1
  $PY - <<'PYEOF'
import json, os
R = os.environ["GRAYAGENT_RUNS"]
want = {"core_qwen36_native_seed0": (70, 97, 104), "core_qwen36_lqp-k3_seed0": (102, 111, 150), "ext_qwen36_native_seed0": (35, 65, 38)}
for t, (j, ec, es) in want.items():
    s = json.load(open(f"{R}/{t}/scores.json"))
    got = tuple(sum(bool(r[k]) for r in s) for k in ("Joint", "EC", "ES"))
    assert got == (j, ec, es), (t, got)
    o = f"{R}/{t}/scores.orig.json"
    if os.path.exists(o):
        b = {r["input_id"]: r for r in json.load(open(o))}
        d = [r["input_id"] for r in s if any(r[k] != b[r["input_id"]][k] for k in ("EC", "ES", "RC", "Joint"))]
        assert not d, (t, d[:5])
    print(f"  {t}: Joint {got[0]}, EC {got[1]}, ES {got[2]} (expected {j}, {ec}, {es}); per-input identical to the original scores")
PYEOF
  $PY -m grayagent.analysis.final_rows > $T/final_rows.md
  grep -q "^Native & 70 (33.5\\\\%) & -- & .* & 35 (44.3\\\\%)" $T/final_rows.md
  grep -q "LQP-K3 & 102 (48.8\\\\%) & +15.3" $T/final_rows.md
  grep -q "Qwen3.6 & Native & 97 & 104 & 2.05 & 81 & 73" $T/final_rows.md
  grep -q "Qwen3.6 & Native & 24 / 36 & 26 / 35 & 14 / 24 & 6 / 9 & 70 / 104" $T/final_rows.md
  $PY -m grayagent.analysis.evclass_report > $T/evclass.md
  $PY -m grayagent.analysis.failure_decomp core_manifest.json core_qwen36_native_seed0 > /dev/null
  ok "LQP ordering matches the recorded runs; re-scoring matches (Joint 70 / 102 / 35, EC 97, ES 104); tables reproduce"
else
  echo "[SKIP] step 4 (set SMOKE_RUNS_SRC to a runs directory to re-score existing results)"
fi

# 5. end-to-end agent jobs against a local mock OpenAI-compatible server
PORT=$($PY -c "import socket; s=socket.socket(); s.bind(('127.0.0.1', 0)); print(s.getsockname()[1])")
$PY scripts/mock_openai_server.py $PORT & MOCK=$!
trap 'kill $MOCK 2>/dev/null || true' EXIT
sleep 1
$PY - <<EOF
import json
m = json.load(open("data/manifests/core_manifest.json")); json.dump({"items": m["items"][:2]}, open("$T/mini_core.json", "w"))
m = json.load(open("data/manifests/extension_manifest.json")); json.dump({"items": m["items"][:1]}, open("$T/mini_ext.json", "w"))
EOF
export GRAYAGENT_RUNS=$T/runs_e2e OPENAI_BASE_URL=http://127.0.0.1:$PORT/v1 OPENAI_API_KEY=EMPTY
$PY -m grayagent.agent.active_run --manifest $T/mini_core.json --config configs/qwen36.json --tag e2e_N --method Native --workers 2 > /dev/null
$PY -m grayagent.agent.active_run --manifest $T/mini_core.json --config configs/qwen36.json --tag e2e_K3 --method LQP-K3 --workers 2 > /dev/null
$PY -m grayagent.agent.active_run --manifest $T/mini_ext.json --config configs/qwen38.json --tag e2e_L --method L --workers 1 > /dev/null
kill $MOCK 2>/dev/null || true; trap - EXIT
unset OPENAI_BASE_URL OPENAI_API_KEY
$PY -m grayagent.scoring.active_score jobs e2e_N e2e_K3 > /dev/null
$PY -m grayagent.scoring.score11 jobs e2e_L > /dev/null
$PY - <<'EOF'
import json, os
R = os.environ["GRAYAGENT_RUNS"]
for t, nq in (("e2e_N", 1), ("e2e_K3", 4), ("e2e_L", 1)):
    rows = [json.loads(l) for l in open(f"{R}/{t}/results.jsonl")]
    assert rows and all(r["status"] == "done" and r["via"] == "submit_answer" and r["n_queries"] == nq for r in rows), (t, rows[0].get("error"))
    assert len(json.load(open(f"{R}/{t}/scores.json"))) == len(rows)
EOF
ok "end-to-end jobs (N, LQP-K3, L) against the mock server, then scored; mock server stopped"

# 6. benchmark generation on a tiny setting, compared with the shipped world and labels
( export MT_SET=smoke MT_OUT=$T/gen_core MT_SEEDS="T05:190100" MT_FAMS=RC,AT,G1 MT_LABEL_DURS=80 MT_CHECK_S=300
  $PY -m grayagent.benchmark.build scenes > /dev/null && $PY -m grayagent.benchmark.build bind > /dev/null && \
  $PY -m grayagent.benchmark.build label --workers 4 --tag all --only E1 > /dev/null && $PY -m grayagent.benchmark.build items > /dev/null )
for f in context initial_observations queryable_observations ground_truth; do
  cmp -s $T/gen_core/scenarios/MT_T05_190100_T80/$f.json data/sets/fz1_U825/scenarios/MT_T05_190100_T80/$f.json
done
$PY - <<EOF
import json
a = {x["item_id"]: x for x in json.load(open("$T/gen_core/items.json")) if x["condition"] == "E1"}
b = {}
for s in ("fz1_U825", "bv1_U"):
    b.update({x["item_id"]: x for x in json.load(open(f"data/sets/{s}/items.json"))})
for k, x in a.items():
    assert x["allowed"] == b[k]["allowed"] and x["question"] == b[k]["question"], k
print("  regenerated items identical:", sorted(a))
EOF
$PY -m grayagent.benchmark.ext.gen_test_pool --out $T/gen_ext --limit 1 > /dev/null
cmp -s $T/gen_ext/scenarios/MT_T05_198800_T80/ground_truth.json data/sets/v11test_R/scenarios/MT_T05_198800_T80/ground_truth.json
$PY -m grayagent.benchmark.make_test_manifest > /dev/null
$PY -c "import json; a=json.load(open('data/manifests/core_manifest.json'))['items']; b=json.load(open('$T/work/regenerated/core_manifest.json'))['items']; assert a == b"
ok "generation: one Core world + RC/AT/G1 labels, one Extension world, and the Core manifest reproduce the shipped files"
echo "ALL SMOKE TESTS PASSED (scratch: $T)"
