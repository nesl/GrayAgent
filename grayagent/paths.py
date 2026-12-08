"""Repository paths. Everything is relative to the repository root; outputs can be redirected with env vars.

  GRAYAGENT_RUNS   run outputs (runs/<tag>/results.jsonl, status.jsonl, scores.json)   default <repo>/runs
  GRAYAGENT_CACHE  scorer relabel cache                                                default <runs>/_score_cache
  GRAYAGENT_WORK   scratch / build work directory (benchmark generation)              default <repo>/work
"""
from __future__ import annotations

import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data"
SETS = DATA / "sets"              # world sets: <set>/scenarios/<scenario_id>/*.json, bindings.json, items.json
MAPS = DATA / "maps"              # road networks (CARLA Town05, OSM Boston Back Bay)
MANIFESTS = DATA / "manifests"    # benchmark / learning / development input manifests
LABELS = DATA / "labels"          # evidence-class labels and audits used to (re)build the manifests
STRATEGIES = REPO / "strategies"  # frozen strategy texts and their provenance
CONFIGS = REPO / "configs"
RUNS = Path(os.environ.get("GRAYAGENT_RUNS", REPO / "runs")).resolve()
CACHE = Path(os.environ.get("GRAYAGENT_CACHE", RUNS / "_score_cache")).resolve()
WORK = Path(os.environ.get("GRAYAGENT_WORK", REPO / "work")).resolve()


def manifest(name: str) -> Path:
    """A manifest by file name or path (a bare name is looked up in data/manifests)."""
    p = Path(name)
    return p if p.exists() or p.parent != Path(".") else MANIFESTS / name


def subprocess_env(**extra) -> dict:
    """Environment for a child Python process that must import grayagent (repo root on PYTHONPATH)."""
    env = dict(os.environ, **extra)
    pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(REPO) + (os.pathsep + pp if pp else "")
    env.setdefault("PYTHONHASHSEED", "0")
    return env
