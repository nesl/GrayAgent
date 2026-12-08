#!/usr/bin/env bash
# Print (default) or run (RUN=1) every agent run of the chapter, named as the table / figure builders expect
# (grayagent/run_names.py: <set>_<model>_<method>[_seed<k>]).
# Needs the model endpoints: set OPENAI_BASE_URL / OPENAI_API_KEY for the model being run (one vLLM server per model).
#   bash scripts/run_chapter.sh                     # print every command
#   RUN=1 MODEL=qwen36 bash scripts/run_chapter.sh  # run the Qwen3.6 rows (its server on OPENAI_BASE_URL)
set -euo pipefail
cd "$(dirname "$0")/.."
R="python -m grayagent.agent.active_run"
W=${WORKERS:-24}
do_(){ if [ "${RUN:-0}" = 1 ]; then echo "+ $*"; eval "$@"; else echo "$*"; fi; }
METHODS="Native:native L:l TQP:tqp LQP-K3:lqp-k3 LQP-K5:lqp-k5 HS1:hs1 AH1:ah1"
for m in ${MODEL:-qwen36 qwen38}; do
  case $m in qwen36|qwen38) ;; *) continue ;; esac
  for set in core:core_manifest.json ext:extension_manifest.json; do
    for mm in $METHODS; do
      do_ $R --manifest ${set#*:} --config configs/$m.json --workers $W --method ${mm%%:*} --tag ${set%%:*}_${m}_${mm#*:}_seed0
    done
  done
done
if [[ " ${MODEL:-qwen36 qwen38} " == *" qwen36 "* ]]; then
  # robustness: Qwen3.6, Core Benchmark, seed configurations 1 and 2 (Native, L, LQP-K3)
  for s in 1 2; do for mm in Native:native L:l LQP-K3:lqp-k3; do
    do_ $R --manifest core_manifest.json --config configs/qwen36_seed$s.json --workers $W --method ${mm%%:*} --tag core_qwen36_${mm#*:}_seed$s
  done; done
  # Native Qwen3.6 on the 66 training questions (TQP statistics, sensor-type figure) and the oracle diagnosis
  do_ $R --manifest train_manifest.json --config configs/qwen36.json --workers $W --tag train_qwen36_native_seed0
  do_ $R --manifest diag_native_manifest.json --config configs/qwen36.json --workers $W --tag diag_qwen36_native_seed0
  do_ $R --manifest diag_oracle_source_manifest.json --config configs/qwen36.json --workers $W --tag diag_qwen36_oracle-source_seed0
  do_ $R --manifest diag_oracle_evidence_manifest.json --config configs/qwen36.json --workers $W --tag diag_qwen36_oracle-evidence_seed0
fi
if [ -z "${MODEL:-}" ]; then
  # closed models, Native only (GPT: OpenAI-compatible endpoint; Claude: Claude Code CLI with MCP tools)
  for g in gpt6luna gpt62sol; do for set in core:core_manifest.json ext:extension_manifest.json; do
    do_ $R --manifest ${set#*:} --config configs/$g.json --workers 8 --tag ${set%%:*}_${g}_native
  done; done
  for c in haiku55 opus55 fable52; do for set in core:core_manifest.json ext:extension_manifest.json; do
    do_ $R --manifest ${set#*:} --config configs/claude_$c.json --workers 8 --interface mcp --tag ${set%%:*}_claude-${c}_native
  done; done
fi
