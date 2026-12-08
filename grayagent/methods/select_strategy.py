"""Candidate content check and pre-registered dev selection (protocol fixed 2026-11-21 BEFORE any
candidate is generated or evaluated).

Content check (every class): <= 500 words (hard cap; longer = invalid, never cut); no world / scenario id, sensor id, junction id or 6-digit seed
(regex MT_ | [A-Z]_J[0-9]+ | J[0-9]+ | 1[0-9]{5}).
Selection, per (class, model) group of valid candidates (at most 3), each evaluated ONCE on dev_manifest.json
(53 development inputs) with the neutral wrapper, seed 0, frozen tools / budget / runner / scorer v1:
  metric      Joint count (EC and ES), all 53 inputs
  tie-break   1) more ES correct;  2) fewer premature stops (F1 + F2-E, failure_decomp.py);  3) lower mean number of
              queries;  4) fewer words;  5) lower candidate index
Groups: L_qwen36 selected on Qwen3.6, L_qwen38 on Qwen3.8; H and AH (model-agnostic) selected on Qwen3.6; the selected H / AH
text is then used unchanged for both models. Authors never see these numbers before all their candidates are fixed.
  python -m grayagent.methods.select_strategy GROUP CAND_NAME:TAG [CAND_NAME:TAG ...]
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from grayagent import paths as P

B = P.MANIFESTS
PAT = re.compile(r"MT_|[A-Z]_J[0-9]+|\bJ[0-9]+|\b1[0-9]{5}\b")
WORDS = 500                     # hard cap for H / AH / L / T (user decision 2026-11-21; was 250)


# Token counts are informational (recorded in the selection file; not part of the rule). Set QWEN36_TOKENIZER /
# QWEN38_TOKENIZER to a local snapshot directory or a hub id (e.g. Qwen/Qwen3.6-35B-A3B); unset = counts omitted.
TOKENIZERS = {"qwen3.6": os.environ.get("QWEN36_TOKENIZER"), "qwen3.8": os.environ.get("QWEN38_TOKENIZER")}


def counts(text):
    """word count (whitespace split) and, when a tokenizer is configured, token count under each model's tokenizer."""
    out = {"words": len(text.split())}
    for k, p in TOKENIZERS.items():
        if not p:
            continue
        from transformers import AutoTokenizer
        out[f"tokens_{k}"] = len(AutoTokenizer.from_pretrained(p)(text)["input_ids"])
    return out


def content_ok(text):
    hits = PAT.findall(text)
    if hits:
        return False, f"specific ids: {sorted(set(hits))[:5]}"
    if len(text.split()) > WORDS:
        return False, f"{len(text.split())} words > {WORDS}"
    return True, "ok"


def stats(tag):
    from grayagent.analysis import failure_decomp as FD
    rows = FD.classify(str(B / "dev_manifest.json"), tag)
    dec = [r for r in rows if "EC" in r]
    return {"n": len(rows), "joint": sum(r["cat"] == "OK" for r in rows), "c2a": sum(r["ES"] for r in dec),
            "premature": sum(r["cat"] in ("F1", "F2-E") for r in rows),
            "mean_q": sum(r.get("nq", 0) for r in dec) / max(1, len(dec))}


def main(group, cands):
    out = []
    for c in cands:
        name, tag = c.split(":")
        txt = next(p for p in (P.STRATEGIES / "L" / f"{name}.txt", P.STRATEGIES / "L" / name) if p.exists()).read_text()
        ok, why = content_ok(txt)
        s = stats(tag) if ok else None
        out.append({"name": name, "tag": tag, "valid": ok, "check": why, **counts(txt), **(s or {})})
    valid = [o for o in out if o["valid"]]
    valid.sort(key=lambda o: (-o["joint"], -o["c2a"], o["premature"], o["mean_q"], o["words"], o["name"]))
    rec = {"group": group, "rule": __doc__.split("Selection")[1].split("Groups")[0].strip(), "candidates": out,
           "selected": valid[0]["name"] if valid else None}
    p = P.STRATEGIES / "L" / f"SELECTION_{group}.json"
    assert not p.exists(), "a selection is recorded once"
    p.write_text(json.dumps(rec, indent=1) + "\n")
    print(json.dumps(rec, indent=1))


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main(sys.argv[1], sys.argv[2:])
