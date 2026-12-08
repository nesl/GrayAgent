"""Run names used by the runner scripts and the table / figure builders.

  <set>_<model>_<method>[_seed<k>]
  set     core (Core Benchmark), ext (Capability Extension), train (66 training questions), learn (23 learning
          questions), dev (53 development inputs), diag (60 + 17 development inputs, oracle diagnosis)
  model   qwen36, qwen38 (local vLLM; seed suffix = seed configuration), gpt6luna, gpt62sol, claude-haiku55,
          claude-opus55, claude-fable52 (no seed suffix)
  method  native, l, tqp, lqp-k3, lqp-k5, hs1, ah1 (diag also: oracle-source, oracle-evidence; dev also: l-c1 ...)
e.g. core_qwen36_lqp-k3_seed0 = Qwen3.6 + LQP-K3 on the Core Benchmark, seed configuration 0.
"""
from __future__ import annotations

OPEN_MODELS = {"qwen36": "Qwen3.6", "qwen38": "Qwen3.8"}
CLOSED_MODELS = {"gpt6luna": "GPT-6 Luna", "gpt62sol": "GPT-6.2-sol", "claude-haiku55": "Claude Haiku 5.5",
                 "claude-opus55": "Claude Opus 5.5", "claude-fable52": "Claude Fable 5.2"}
# method id -> label in the chapter's tables (HS1 / AH1 are reported as HS / AH)
METHODS = {"native": "Native", "l": "L", "tqp": "TQP", "lqp-k3": "LQP-K3", "lqp-k5": "LQP-K5", "hs1": "HS", "ah1": "AH"}


def tag(split: str, model: str, method: str, seed: int | None = 0) -> str:
    s = f"{split}_{model}_{method}"
    return s if model in CLOSED_MODELS or seed is None else f"{s}_seed{seed}"
