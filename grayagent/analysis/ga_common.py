"""Shared definitions for the GrayAgent chapter analyses (taxonomy IDs, capability rubric, run tags, loaders).

Read-only on the runs.  Regenerate with (matplotlib; no model, server or scorer is run):

    python -m grayagent.analysis.figures

Inputs:  data/manifests/core_manifest.json   (Core Benchmark, 209 inputs; internal name v1.0)
         data/manifests/extension_manifest.json      (Capability Extension, 79 inputs; internal name v1.1)
         $GRAYAGENT_RUNS/<tag>/scores.json        (one row per input: EC, ES, RC, Joint = EC and ES)
"""
from __future__ import annotations

import json
from pathlib import Path

import os

from grayagent import paths as P

FIG = Path(os.environ.get("GRAYAGENT_FIGURES", P.WORK / "figures")).resolve()   # fig_*.pdf
GEN = FIG / "generated"                                                          # generated/*.tex, summary.json

# ----------------------------------------------------------------------------------------------------------------
# Taxonomy: internal template code -> (ID, family, reasoning task, short semantics)
# Families follow the earlier thesis taxonomy; the two Capability Extension templates (MS = internal 'MS80',
# JFI) are placed in families 5 and 6.  DRAFT placement of G1 / G3 (internally a 'Compositions' group) in family 6.
# ----------------------------------------------------------------------------------------------------------------
FAMILIES = {
    1: "State and Events",
    2: "Time and Order",
    3: "Counts and Durations",
    4: "Spatial Sets and Coverage",
    5: "Cross-Vehicle Interaction",
    6: "Composite Events and Consistency",
}
TAX = [  # (code, id, family, task, semantics)
    ("PS", "1.1", 1, "State at a time", "Road segment(s) a vehicle could occupy at time $t$"),
    ("AT", "1.2", 1, "First-event timing", "Time of a vehicle's first pass of a junction"),
    ("SQ", "2.1", 2, "Sequence matching", "Vehicles whose passes match a sequence $X \\to Y\\,(\\to X)$"),
    ("IV", "2.2", 2, "Interval-constrained events", "Other vehicles passing $Z$ between $V$'s passes of $X$ and $Y$"),
    ("OR", "2.3", 2, "Pairwise event ordering", "Which of two first-pass events happened first"),
    ("FS", "2.4", 2, "Inter-event timing", "Time between a vehicle's first and second pass of $J$"),
    ("PO", "2.5", 2, "Multi-event ordering", "Possible orders of each pair of three events"),
    ("RC", "3.1", 3, "Event counting", "Number of passes of a junction"),
    ("YX", "3.2", 3, "Conditional event counting", "Passes of $X$ after the first pass of $Y$"),
    ("DJ", "3.3", 3, "Distinct-location counting", "Number of distinct junctions passed"),
    ("DU", "3.4", 3, "Event-to-event duration", "Time from first pass of $X$ to first pass of $Y$"),
    ("RT", "3.5", 3, "Regional time aggregation", "Total time spent inside a region"),
    ("AC", "3.6", 3, "Aggregate comparison", "Which of two vehicles spent longer in a region"),
    ("RS", "4.1", 4, "Repeated-visit set", "Junctions a vehicle passed at least twice"),
    ("CB", "4.2", 4, "Common-visit set", "Junctions passed by both of two vehicles"),
    ("CA", "4.3", 4, "Exclusive-visit set", "Junctions passed by one vehicle but not the other"),
    ("MS", "5.1", 5, "Segment head-on meeting", "Whether two vehicles met head-on on a given road segment"),
    ("IR", "6.1", 6, "Referent-conditioned event", "Did the first vehicle at $J$ later pass $K$"),
    ("G1", "6.2", 6, "Referent-conditioned counting", "Passes of $K$ by the first vehicle at $J$"),
    ("G3", "6.3", 6, "Event-bounded counting", "Passes of $X$ between the first and second pass of $Y$"),
    ("JFI", "6.4", 6, "Joint feasibility", "Whether two conditions can hold in one consistent world"),
]
CODE2ID = {t[0]: t[1] for t in TAX}
ID_ORDER = [t[1] for t in TAX]

# ----------------------------------------------------------------------------------------------------------------
# Capability rubric (DRAFT annotation, needs human review): code -> levels on six axes (0-3).
#   TEMP temporal | SET set/count | CROSS cross-vehicle | COMP compositional / event-referent |
#   CONS joint consistency / uncertainty | EVID evidence acquisition / sufficiency
# EVID uses the mean size of the minimal sufficient log set of insufficient-start inputs
# (overview_data.json 'mean_min_logs'; Extension from manifest field M) and whether the question names the location:
#   L1 < 1.5 logs at a named location; L2 1.5-2.5 logs; L3 > 2.5 logs or the deciding sensors lie along a route that the
#   question does not name (DJ, RS, CB, CA).  L0 = initial evidence always sufficient (no template).
# ----------------------------------------------------------------------------------------------------------------
AXES = [("TEMP", "Temporal"), ("SET", "Set/Count"), ("CROSS", "Cross-Vehicle"), ("COMP", "Composition"),
        ("CONS", "Consistency"), ("EVID", "Evidence Acq.")]
CAP = {
    #      TEMP SET CROSS COMP CONS EVID
    "PS":  (1, 2, 0, 0, 1, 1),
    "AT":  (1, 0, 0, 1, 1, 2),
    "SQ":  (2, 2, 2, 2, 2, 2),
    "IV":  (3, 2, 2, 2, 2, 2),
    "OR":  (2, 0, 1, 2, 2, 2),
    "FS":  (2, 0, 0, 2, 1, 2),
    "PO":  (3, 1, 1, 2, 2, 2),
    "RC":  (1, 1, 0, 1, 1, 2),
    "YX":  (2, 2, 0, 2, 1, 1),
    "DJ":  (0, 2, 0, 1, 1, 3),
    "DU":  (2, 0, 0, 2, 1, 2),
    "RT":  (2, 1, 0, 2, 1, 2),
    "AC":  (2, 1, 1, 2, 2, 2),
    "RS":  (0, 3, 0, 2, 2, 3),
    "CB":  (0, 3, 1, 1, 2, 3),
    "CA":  (0, 3, 1, 1, 2, 3),
    "MS":  (2, 0, 3, 2, 2, 1),
    "IR":  (2, 0, 2, 3, 2, 1),
    "G1":  (2, 1, 2, 3, 1, 2),
    "G3":  (3, 1, 0, 2, 1, 2),
    "JFI": (1, 0, 2, 2, 3, 2),
}

# ----------------------------------------------------------------------------------------------------------------
# Runs (tags).  Qwen: local vLLM; GPT: OpenAI-compatible API; Claude: Claude Code CLI with MCP-native tool calls.
# ----------------------------------------------------------------------------------------------------------------
MODELS = [  # display name, Core tag, Extension tag
    ("GPT-6 Luna", "core_gpt6luna_native", "ext_gpt6luna_native"),
    ("Qwen3.6", "core_qwen36_native_seed0", "ext_qwen36_native_seed0"),
    ("Claude Haiku 5.5", "core_claude-haiku55_native", "ext_claude-haiku55_native"),
    ("Qwen3.8", "core_qwen38_native_seed0", "ext_qwen38_native_seed0"),
    ("Claude Opus 5.5", "core_claude-opus55_native", "ext_claude-opus55_native"),
    ("GPT-6.2-sol", "core_gpt62sol_native", "ext_gpt62sol_native"),
    ("Claude Fable 5.2", "core_claude-fable52_native", "ext_claude-fable52_native"),
]
SHORT = {"GPT-6 Luna": "Luna", "Qwen3.6": "Q3.6", "Claude Haiku 5.5": "Haiku", "Qwen3.8": "Q3.8",
         "Claude Opus 5.5": "Opus", "GPT-6.2-sol": "Sol", "Claude Fable 5.2": "Fable"}
LQP_CORE = {"Qwen3.6": ("core_qwen36_native_seed0", "core_qwen36_lqp-k3_seed0"), "Qwen3.8": ("core_qwen38_native_seed0", "core_qwen38_lqp-k3_seed0")}
EXT_METHODS = {  # method -> (Qwen3.6 tag, Qwen3.8 tag); None = not run
    "Native": ("ext_qwen36_native_seed0", "ext_qwen38_native_seed0"),
    "L": ("ext_qwen36_l_seed0", "ext_qwen38_l_seed0"),
    "TQP": ("ext_qwen36_tqp_seed0", "ext_qwen38_tqp_seed0"),
    "LQP-K3": ("ext_qwen36_lqp-k3_seed0", "ext_qwen38_lqp-k3_seed0"),
    "LQP-K5": ("ext_qwen36_lqp-k5_seed0", "ext_qwen38_lqp-k5_seed0"),
}


def manifest(which):
    p = P.MANIFESTS / ("core_manifest.json" if which == "core" else "extension_manifest.json")
    items = json.loads(p.read_text())["items"]
    for x in items:
        x["code"] = "MS" if x["fam"] in ("MS", "MS80") else x["fam"]
        x["cls"] = x["ev_class"]   # A, B, AC, BC
    return {x["input_id"]: x for x in items}


def scores(tag, n_expected):
    """Score rows by input_id, or None when the run is missing or not completely scored."""
    p = P.RUNS / tag / "scores.json"
    if not p.exists():
        return None
    rows = {r["input_id"]: r for r in json.loads(p.read_text())}
    return rows if len(rows) == n_expected else None


def category(r):
    """Failure category as in failure_decomp.classify (scores.json carries n_queries and the answer)."""
    if r is None:
        return "run error"
    if r.get("answer") is None:
        return "no answer"
    if r.get("held_status") != "ok":
        return "UNKNOWN"
    nq = r.get("n_queries") or 0
    if r["ES"] and r["EC"]:
        return "OK"
    if r["ES"]:
        return "F3"
    if nq == 0:
        return "F1"
    return "F2-B" if nq >= 5 else "F2-E"
