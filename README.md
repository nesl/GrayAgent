# GrayAgent: strategy design for evidence-acquiring spatiotemporal QA agents

This repository holds the code and data for the GrayAgent dissertation chapter. An LLM agent answers questions about
vehicles on a road network, using subgraphs of CARLA Town05 and an OpenStreetMap extract of Boston's Back Bay, from
heterogeneous sensor records.

* The agent starts with the t = 0 plate sightings and may query complete sensor logs with `query_observations`: at
  most 5 queries and 8 rounds. It then answers with `submit_answer`.
* Every question asks for all answer values the held evidence allows.
* A reference solver (z3) computes that answer set under any evidence.

What the repository contains:

* **Benchmark.** The **Core Benchmark** (209 inputs, 19 reasoning tasks, 8 held-out scenarios) and the **Capability
  Extension** (79 inputs, 2 tasks, 46 scenarios), with the evidence classes **A / B / AC / BC**, the worlds, the labels
  and the generators.
* **Agent and strategy designs.** The **Native** agent (N) and the strategy designs **L** (learned textual
  strategy), **TQP** (Textual Query Policy), **LQP-K3 / LQP-K5** (Learned Query Planner), **HS1** (Human-Designed
  Strategy, "HS" in the chapter's tables) and **AH1** (Agent-Refined Human Strategy, "AH").
* **Scoring and analysis.** The scorer for **EC** (Evidence-Conditioned Correctness), **ES** (Evidence
  Sufficiency), **RC** (Reference Correctness) and **Joint** = EC and ES, plus the builders of the chapter's tables and
  figures.

Evidence classes:

* **A**: the initial evidence is sufficient and the answer is unique.
* **B**: more evidence is needed, and it can be acquired within the five-query budget.
* **AC** / **BC**: as A / B, but the answer remains ambiguous even with all available evidence.

## Layout

```
grayagent/
  paths.py              repository paths; outputs go to GRAYAGENT_RUNS / GRAYAGENT_CACHE / GRAYAGENT_WORK
  run_names.py          run names <set>_<model>_<method>[_seed<k>] (e.g. core_qwen36_lqp-k3_seed0)
  agent/                QA loop and runner
    active_run.py         entry point: run one method on a manifest (resumable)
    hq_active.py          the loop: tools, 5-query budget, 8 rounds, answer extraction
    hq_run.py, prompt.py  prompt texts (map, vehicles, assumptions, sensors, records, question, answer format)
    query_tool.py         query_observations over the public scene (no ground truth)
    llm.py                OpenAI-compatible client (vLLM or another endpoint)
    mcp_run.py, mcp_server.py   Claude models through the Claude Code CLI with native MCP tools (--interface mcp)
  methods/              strategy design
    make_strategy_pack.py, induce_formal.py, select_strategy.py   L: learning pack, candidates, selection on 53 dev inputs
    policy_search.py      TQP / LQP: offline search over sensor orderings on 66 training questions; TQP verbalisation
    catalog.py, oracle_feat.py, prefetch.py   the learned ordering and the LQP-K planner
  scoring/              active_score.py (Core), score11.py + relabel11.py (Extension), hq_score.py, hq_active_score.py
  benchmark/            worlds, question templates, reference solver, labels, manifests
    build.py              world + question + label generator (scenes / bind / label / items)
    gen.py, hq_*.py, smt.py, hq_smt.py, hq_check.py, newcombo.py, texts_g.py, stqa/, hetero/, hiermap/
    evcond*.py, make_test_manifest.py, make_pool.py, make_dev_subset.py, make_diag_manifest.py
    ext/                  Capability Extension: world pool, templates (5.1 MS80, 6.4 JFI), test-set rule
  analysis/             final_rows.py (tables), evclass_report.py, failure_decomp.py (F1 / F2-E / F2-B / F3),
                        diag_report.py (oracle diagnosis), figures.py + ga_common.py (figures, generated tables)
data/
  maps/                 Town05 and Back Bay road graphs
  sets/<set>/           worlds (scenarios/<id>/{context,initial_observations,queryable_observations,ground_truth}.json),
                        bindings.json (question parameters), items.json (full-log labels):
                          bv1_U, fz1_U825 = Core Benchmark worlds; v11test_R = Capability Extension worlds;
                          bv1_S, fz1_S = development / training worlds; bv1L_S, bv1L_I = learning worlds
  manifests/            core_manifest.json (209), extension_manifest.json (79), learning_manifest.json (23),
                        dev_manifest.json (53), train_manifest.json (66, with minimal sufficient sets),
                        diag_{native,oracle_source,oracle_evidence}_manifest.json, dev_pool_manifest.json
  labels/               evidence-class labels used to rebuild the manifests; Extension labels, audit and test rule
strategies/             L/ (L_qwen36.txt, L_qwen38.txt, candidates, selection), TQP/TQP.txt, human/HS1.txt, human/AH1.txt,
                        learning_pack/ (input of the L induction), FROZEN.sha256
configs/                model configs (Qwen3.6, Qwen3.8 on vLLM; GPT / Claude examples)
scripts/                smoke_test.sh, mock_openai_server.py, run_chapter.sh, build_benchmark.sh
```

## Setup

```bash
cd <repository root>
python3.11 -m venv .venv && . .venv/bin/activate     # or any Python 3.11 environment
pip install -r requirements.txt
export PYTHONPATH=$PWD                                 # run every command from the repository root
bash scripts/smoke_test.sh                             # CPU only, no model (see "Smoke test")
```

Outputs are written outside version control:

* runs: `runs/` (override with `GRAYAGENT_RUNS`);
* scorer cache: `runs/_score_cache` (`GRAYAGENT_CACHE`);
* scratch files and regenerated manifests: `work/` (`GRAYAGENT_WORK`);
* figures: `work/figures` (`GRAYAGENT_FIGURES`).

Scoring, generation and analysis are CPU only.

### Model endpoints

**Open models.** Qwen3.6-35B-A3B and Qwen3.8-27B (bf16, thinking on) are served with vLLM's OpenAI-compatible
server, with a reasoning parser and tool calling:

```bash
conda activate <env with vllm==0.26.0>   # ninja and the env's packages must be on PATH (FlashInfer JIT-compiles kernels)
export PATH=/usr/local/cuda-12.8/bin:$PATH   # nvcc >= 12.8 (an older nvcc fails the FlashInfer build)
vllm serve Qwen/Qwen3.6-35B-A3B --revision 345d467b117d1fd5eda9b879a5988de9ae5f47a7 \
     --served-model-name qwen3.6-35b-a3b --host 127.0.0.1 --port 8000 --dtype bfloat16 \
     --gpu-memory-utilization 0.83 --max-model-len 131072 --max-num-seqs 32 \
     --reasoning-parser qwen3 --enable-auto-tool-choice --tool-call-parser qwen3_coder
export OPENAI_BASE_URL=http://127.0.0.1:8000/v1 OPENAI_API_KEY=EMPTY
```

For Qwen3.8 use `Qwen/Qwen3.8-27B --revision 37561816e66b5b9153b1b64c10968c18c1e6f4a0 --served-model-name qwen3.8-27b`
with the same flags. The chapter's runs used one H100 NVL (94 GB) per model; Qwen3.6 needs about 66 GiB for weights.

* `configs/qwen36.json` and `configs/qwen38.json` hold the chapter's settings: temperature 1.0, top-p 0.95,
  top-k 20, max output 32,768 / 65,536 tokens, seed 0.
* `configs/qwen36_seed{1,2}.json` hold the two robustness seed configurations of Qwen3.6 (identical to seed 0 except
  `seed`).
* `OPENAI_BASE_URL` / `OPENAI_API_KEY` override `base_url` / `api_key` of any config, so no endpoint or key needs to
  be written into a file.
* **Run-to-run variation.** The `seed` is sent with every request, but it fixes only the sampler's random numbers.
  As is common for LLM serving, results are not exactly reproducible even with the same server, model and seed:
  vLLM batches concurrent requests dynamically, so batch composition and the order of floating-point reductions
  change between runs, and with sampling at temperature 1.0 over long reasoning traces a small numerical difference
  can lead to a different trajectory. Expect aggregate scores close to those reported, not identical per-input
  results. The main results are single runs (seed configuration 0); the robustness table repeats Native, L and LQP-K3
  with Qwen3.6 on the Core Benchmark for three seed configurations (Joint 69-72, 77-80 and 102-104).

**Closed models.** GPT-6 Luna, GPT-6.2-sol (`configs/gpt6luna.json`, `gpt62sol.json`) and Claude Haiku 5.5, Opus 5.5
and Fable 5.2 (`configs/claude_*.json`, run with `--interface mcp`) are **examples**.

* The chapter's runs went through local OpenAI-compatible wrappers for these models' APIs. The wrappers offered no
  control of temperature, seed or max_tokens, so the configs omit those parameters (`omit_params`).
* Their numbers are therefore **not exactly reproducible**.
* The GPT configs work with any OpenAI-compatible endpoint (set `OPENAI_BASE_URL` / `OPENAI_API_KEY`).
* With `--interface mcp`, each Claude job runs one Claude Code CLI session (`claude -p`, the CLI's own login, or
  `CC_CONFIG_DIR`), and `grayagent/agent/mcp_server.py` serves the two tools.

## Methods and runner flags

```bash
python -m grayagent.agent.active_run --manifest core_manifest.json --config configs/qwen36.json \
       --method LQP-K3 --tag core_qwen36_lqp-k3_seed0
```

| Method | `--method` | Equivalent low-level flags |
|---|---|---|
| Native (N) | `Native` (default) | none |
| L | `L` | `--strategy strategies/L/L_qwen36.txt` (Qwen3.6) or `L_qwen38.txt` (Qwen3.8) `--wrapper neutral` |
| TQP | `TQP` | `--strategy strategies/TQP/TQP.txt --wrapper neutral` (both models) |
| LQP-K3 / LQP-K5 | `LQP-K3` / `LQP-K5` | `--prefetch 3` / `--prefetch 5` (the prefetched logs count toward the 5-query budget) |
| HS1 (HS) | `HS1` | `--strategy strategies/human/HS1.txt --wrapper neutral` |
| AH1 (AH) | `AH1` | `--strategy strategies/human/AH1.txt --wrapper neutral` |

`--show INPUT_ID` prints the exact prompt of one input without calling a model. With LQP it includes the prefetched
logs. `--workers` sets the number of parallel jobs. Runs are resumable: finished jobs are skipped and failed ones are
retried up to `--max-attempts`.

## Reproducing the chapter

1. **Run every condition.** `bash scripts/run_chapter.sh` prints every run of the chapter; `RUN=1 MODEL=qwen36 bash
   scripts/run_chapter.sh` runs one model's rows. Runs are named `<set>_<model>_<method>[_seed<k>]`
   (`grayagent/run_names.py`). For example, `core_qwen36_lqp-k3_seed0` is "Qwen3.6 + LQP-K3 on the Core Benchmark,
   seed configuration 0", and `ext_claude-opus55_native` is "Claude Opus 5.5, Native, on the Capability Extension".
2. **Score and analyse:**

```bash
python -m grayagent.scoring.active_score jobs core_qwen36_native_seed0 ...   # Core runs -> runs/<run>/scores.json
python -m grayagent.scoring.score11 jobs ext_qwen36_native_seed0 ...         # Capability Extension runs
python -m grayagent.analysis.final_rows     > work/FINAL_ROWS.md             # tables (LaTeX rows)
python -m grayagent.analysis.evclass_report > work/EVCLASS_REPORT.md         # Joint / EC / ES by evidence class
python -m grayagent.analysis.failure_decomp core_manifest.json core_qwen36_native_seed0 ...   # F1 / F2-E / F2-B / F3
python -m grayagent.analysis.figures                                         # work/figures/fig_*.pdf + generated/*.tex
```

| Chapter item | Runs | Produced by |
|---|---|---|
| Native capabilities table, failure-mode figure, capability heat map | Native, all 7 models, both sets | `final_rows` (Qwen rows), `figures` |
| Strategy comparison table, behaviour / cost table | Qwen3.6 and Qwen3.8 x Native, L, TQP, LQP-K3, LQP-K5, HS1, AH1, both sets | `final_rows` |
| Evidence-class table (appendix) | as above, Core Benchmark | `final_rows`, `evclass_report` |
| Robustness table (appendix) | Qwen3.6, Core, Native / L / LQP-K3, seed configurations 0, 1, 2 | `final_rows` |
| Sensor-type figure | Native Qwen3.6 on the 66 training questions | `figures` |
| Candidate-ordering coverage table (appendix) | none | `python -m grayagent.methods.policy_search --totals` |
| Oracle source guidance / oracle evidence (60 dev inputs) | Native Qwen3.6, oracle-source and oracle-evidence diagnostic runs | score, then `python -m grayagent.analysis.diag_report` |
| Capability matrix, benchmark details table | none (manifests only) | `figures` |

Metrics:

* A held-evidence relabel that does not finish within 900 s counts as not correct.
* Scoring one Core run from scratch takes a few minutes on a many-core CPU.

### Re-deriving the strategies (optional; the frozen texts are in `strategies/`)

* **L.**
  1. Run Native on `learning_manifest.json` (runs `learn_qwen36_native_seed0`, `learn_qwen38_native_seed0`) and score
     it with `active_score jobs` and `active_score steps`.
  2. Build the pack with `methods.make_strategy_pack`.
  3. Generate candidates with `methods.induce_formal --config configs/qwen36.json --model-tag qwen36 --cand k`
     (k = 1..3, seed k - 1).
  4. Run each candidate on `dev_manifest.json` with `--strategy strategies/L/L_qwen36_ck.txt --wrapper neutral`
     (run `dev_qwen36_l-ck_seed0`) and score it.
  5. Select with `methods.select_strategy L_qwen36 L_qwen36_c1:dev_qwen36_l-c1_seed0 ...`.
* **TQP.** Run Native Qwen3.6 on `train_manifest.json` (run `train_qwen36_native_seed0`). Then
  `methods.policy_search --induce TQP --config configs/qwen36.json --seed 0` builds the verbalisation prompt from the
  search table and the native query statistics; `--prompt-only` prints it, and it reproduces
  `strategies/TQP/TQP.prompt.txt`.
* **LQP.** The ordering selected by the policy search ranks sensors by hop distance to the junctions named in the
  question, or along the queried vehicle's initial heading, with anonymous sensors first at equal distance. It is
  `methods/catalog.rank`; `--method LQP-K3 / LQP-K5` applies it at test time.
* **HS1 / AH1.** See `strategies/human/*.PROVENANCE.md`. Checksums of every frozen strategy are in
  `strategies/FROZEN.sha256`.

### Rebuilding the benchmark (optional; CPU, hours for the full sets)

`scripts/build_benchmark.sh` lists the generator settings of every world set and writes to `work/sets/`. Then:

```bash
BV1_EV_SPLIT=test python -m grayagent.benchmark.evcond     # evidence classes (also evcond_c, evcond_mp)
python -m grayagent.benchmark.make_test_manifest           # -> work/regenerated/core_manifest.json
python -m grayagent.benchmark.ext.gen_test_pool            # Capability Extension worlds -> work/sets/v11test_R
python -m grayagent.benchmark.ext.make_test11 build data/sets/v11test_R   # -> work/regenerated/extension_*.json
```

* The worlds and labels are deterministic given the seeds.
* `make_test_manifest` rebuilds `data/manifests/core_manifest.json` exactly from `data/labels/`.
* The Capability Extension was built with the pre-registered rule in `data/labels/EXTENSION_TEST_RULE.md`.

## Smoke test

`bash scripts/smoke_test.sh` runs on CPU only and takes about 10 minutes, almost all of it re-scoring. Set `PYTHON`
to choose the interpreter. Set `SMOKE_RUNS_SRC` to enable step 4. It checks the following:

1. Every module imports and every entry point answers `--help`.
2. The prompts of a Core and an Extension input for every method are byte-identical to the chapter's runs (sha256).
   The L induction prompts rebuild exactly, and the frozen strategy checksums match.
3. The LQP prefetch ordering is consistent, and the selected ordering covers 50/66 training questions.
4. With `SMOKE_RUNS_SRC` pointing at a runs directory with the chapter's Qwen3.6 Native and LQP-K3 runs
   (`core_qwen36_native_seed0`, `core_qwen36_lqp-k3_seed0`, `ext_qwen36_native_seed0`, `ext_qwen36_lqp-k3_seed0`): the
   prefetch ordering matches the recorded LQP-K3 runs (209/209, 79/79). Re-scoring gives Joint 70 / 102 / 35 and EC 97 /
   ES 104 for Native Qwen3.6, per input identical to the original scores, and `final_rows` reproduces the table rows.
5. End-to-end Native, LQP-K3 and L jobs run against `scripts/mock_openai_server.py` on a free local port and are
   scored.
6. One world, its RC / AT / G1 labels, one Extension world and the Core manifest regenerate identically.

## License

The code is released under the MIT license (`LICENSE`). The data in `data/` is derived from CARLA Town05 (CC BY 4.0)
and from OpenStreetMap (© OpenStreetMap contributors, ODbL 1.0: attribution, and share-alike for derived databases).
See `THIRD_PARTY_NOTICES.md`.
