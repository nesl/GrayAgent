"""Formal L induction. One model call per
candidate; candidate k (1..3) uses the model config with seed k - 1, otherwise unchanged. The prompt is built ONLY from
view L_<model> of strategies/learning_pack (task.md, tools.json, brief.md + the model's OWN learning_attempts_<model>.md;
sha256 checked against MANIFEST.json); never the other model's attempts. No human or Claude edit of the output: the text between BEGIN STRATEGY / END STRATEGY is the candidate.
A candidate is INVALID (recorded, not cut, not replaced) if the markers are missing, it exceeds 500 words, or the
content check (select_strategy.content_ok) fails. Saved: strategies/L/<name>.{txt,prompt.txt,raw.json,meta.json}.
  python -m grayagent.methods.induce_formal --config C.json --model-tag qwen36 --cand 1
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import re
import time
from pathlib import Path

from grayagent import paths as P

PACK = P.STRATEGIES / "learning_pack"
OUT = P.STRATEGIES / "L"
HEAD = ("You are improving your own approach to a task you have just practised. You are given the task text, the tool "
        "definitions, and your own practice attempts on a learning set, each with an offline check.\n\n")


def build_prompt(model_tag):
    """only the files of view L_<model_tag>: the model's OWN learning attempts (user decision 2026-11-21)."""
    man = json.loads((PACK / "MANIFEST.json").read_text())
    view = man["views"][f"L_{model_tag}"]
    files = {}
    for k in view["files"]:
        t = (PACK / k).read_text()
        assert hashlib.sha256(t.encode()).hexdigest() == man["files"][k], f"pack file changed: {k}"
        files[k] = t
    att = next(k for k in view["files"] if k.startswith("learning_attempts_"))
    p = (HEAD + files["task.md"] + "\n# Tool definitions\n\n" + files["tools.json"] + "\n" + files[att]
         + "\n# Your task\n\n" + files["brief.md"].strip()
         + " Reply with the notes only, between a line BEGIN STRATEGY and a line END STRATEGY.\n")
    return p, man


def main():
    from grayagent.methods.select_strategy import content_ok; from grayagent.methods.select_strategy import counts
    from grayagent.agent.llm import Client; from grayagent.agent.llm import load_config
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--model-tag", required=True)
    ap.add_argument("--cand", type=int, choices=[1, 2, 3], required=True)
    a = ap.parse_args()
    name = f"L_{a.model_tag}_c{a.cand}"
    OUT.mkdir(parents=True, exist_ok=True)
    assert not (OUT / f"{name}.meta.json").exists(), f"{name} already generated (candidates are never regenerated)"
    assert a.model_tag in ("qwen36", "qwen38")
    prompt, man = build_prompt(a.model_tag)
    cfg = load_config(Path(a.config))
    cfg = dataclasses.replace(cfg, seed=a.cand - 1) if dataclasses.is_dataclass(cfg) else cfg
    if not dataclasses.is_dataclass(cfg):
        cfg.seed = a.cand - 1
    cl = Client(cfg)
    cl.close_truncated = True
    t0 = time.time()
    r = cl.chat([{"role": "user", "content": prompt}])
    txt = r.get("content") or ""
    m = re.search(r"BEGIN STRATEGY\s*(.*?)\s*END STRATEGY", txt, re.S)
    strat = (m.group(1) if m else "").strip()
    n_words = len(strat.split())
    ok, why = content_ok(strat)
    valid = bool(m) and 0 < n_words <= man["words_limit"] and ok
    (OUT / f"{name}.prompt.txt").write_text(prompt)
    (OUT / f"{name}.raw.json").write_text(json.dumps(r, indent=1, default=str))
    (OUT / f"{name}.txt").write_text(strat + "\n")
    meta = {"name": name, "class": "L", "model": cfg.model, "config_file": a.config, "seed": a.cand - 1, "candidate": a.cand,
            "pack": man["version"], "view": f"L_{a.model_tag}", "view_sha256": man["views"][f"L_{a.model_tag}"]["sha256"],
            "view_files_sha256": {k: man["files"][k] for k in man["views"][f"L_{a.model_tag}"]["files"]},
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "strategy_sha256": hashlib.sha256((strat + "\n").encode()).hexdigest(), **counts(strat),
            "markers_found": bool(m), "content_check": why, "valid": valid,
            "invalid_reason": None if valid else ("no markers" if not m else f"{n_words} words" if n_words > man["words_limit"] or n_words == 0 else why),
            "finish_reason": r.get("finish_reason"), "usage": r.get("usage"), "seconds": round(time.time() - t0, 1),
            "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "source": f"induced by {cfg.model} (seed {a.cand - 1}) from view L_{a.model_tag} of {man['version']} (its own learning attempts) only; no edit"}
    (OUT / f"{name}.meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    print(json.dumps(meta, indent=1))
    print(strat)


if __name__ == "__main__":
    main()
