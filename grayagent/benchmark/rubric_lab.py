"""Shared relabelling helpers for the rubric cases (internal design notes). CPU only, offline, no model calls.

Every call builds a FRESH z3 world model (hq_smt.Model) from the scene and the evidence version given (complete logs
of the listed sensors, as hq_active_score.keys_of / relabel), so no stored label is ever reused. Template questions are
labelled with hq_b6.label; derived questions (sub-programs that no template asks) with hq_check.Checker on a z3
expression plus a plain-Python value function, exactly as the template labellers do: every allowed value / range end
has a witness world re-checked by verify_ext (consistent with the evidence) and by the Python value.
"""
from __future__ import annotations

from grayagent import paths as P

import json
import time
from pathlib import Path

import z3

from grayagent.benchmark.stqa.stage_a import gt_world
from grayagent.scoring import hq_active_score as AS
from grayagent.benchmark import hq_b6 as B6
from grayagent.benchmark import hq_build as HB
from grayagent.benchmark import hq_check as HC
from grayagent.benchmark import hq_smt as HS

ROOT = P.REPO
ACT = P.SETS / "act8"
T, R = 80.0, HS.R
ITEMS = {x["item_id"]: x for x in json.loads((ACT / "inputs.json").read_text())} if (ACT / "inputs.json").exists() else {}  # legacy set (not shipped)


def load(sid):
    d = ACT / "scenarios" / sid
    scn = {k: json.loads((d / f"{k}.json").read_text()) for k in
           ("context", "initial_observations", "queryable_observations", "ground_truth")}
    scn["scenario_id"] = sid
    return scn


def all_sensors(scn):
    return sorted(s["sensor_id"] for s in scn["context"]["sensors"])


def evidence(scn, name, item=None):
    """E1 = complete [0, 80] logs of every sensor; E2 = the act8 item's own input (sensors at ITS question's junctions
    removed). The same sensor list is used for both versions of a pair, so only the question changes."""
    if name == "E1":
        return all_sensors(scn)
    if name == "E2":
        return list(item["sensors_included"])
    if name == "E0":
        return []
    raise ValueError(name)


def witness_summary(raw):
    n = bad = 0

    def walk(x):
        nonlocal n, bad
        if isinstance(x, dict):
            if isinstance(x.get("witness"), dict) and "verify_ext" in x["witness"]:
                n += 1
                bad += not (x["witness"].get("matches", True) and x["witness"]["verify_ext"] == "ok")
            if "witness_value" in x and x.get("verify_ext") is not None:
                n += 1
                bad += x["verify_ext"] != "ok"
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(raw)
    return {"witness_worlds_checked": n, "witness_checks_failed": bad}


def model(scn, sensors):
    ks = AS.keys_of(scn, sensors, [])
    m = HS.Model(scn, ks)
    km = {f"{k[0]}@{k[1]:g}-{k[2]:g}": k for k in ks}
    return m, km


def label_template(q, scn, sensors):
    """q: dict with fam, form, module, params, kind, question. Fresh model; hq_b6.label."""
    m, km = model(scn, sensors)
    t0 = time.time()
    raw, allowed = B6.label(m, km, dict(q, text=q.get("question", "")), list(km))
    return {"allowed": allowed, "label_seconds": round(time.time() - t0, 2), **witness_summary(raw),
            "truth": B6.truth(q, gt_world(scn), m)}, raw


def label_custom(kind, build, py, scn, sensors, robust_vs=("A", "B", "C"), cap=8, extra=None):
    """Derived sub-question. build(m) -> z3 expr (int / bool / (has, val) / {value: cond}); py(world) -> value.
    extra(m) -> list of z3 constraints added to this fresh model (a conditioning, e.g. fixed routes), or None."""
    m, km = model(scn, sensors)
    if extra is not None:
        m.s.add(*extra(m))
    C = HC.Checker(m, km, list(km), timeout_s=60)
    rob = HC.robust_terms(m, list(robust_vs), [T], [0])
    t0 = time.time()
    if kind == "int":
        raw = C.int_q(build(m), py, rob, cap)
        allowed = HB._int_allowed(raw)
    elif kind == "bool":
        raw = C.bool_q(build(m), py, rob)
        st = {k: v["status"] for k, v in raw.items()}
        allowed = None if "timeout" in st.values() else sorted(k for k, s in st.items() if s in ("robust", "boundary"))
    elif kind == "choice":
        enc = build(m)
        raw = C.values(None, list(enc), py, rob, enc=lambda e, v: enc[v])
        st = {k: v["status"] for k, v in raw.items()}
        allowed = None if "timeout" in st.values() else sorted(k for k, s in st.items() if s in ("robust", "boundary"))
    elif kind == "range":
        has, val = build(m)
        raw = C.range_q(has, val, py, [])
        mn, mx, ms = raw["range"]["min"], raw["range"]["max"], raw["missing"]["status"]
        lo = None if mn["witness_value"] is None else float(mn["witness_value"])
        hi = None if mx["witness_value"] is None else float(mx["witness_value"])
        allowed = None if ms == "timeout" else {"min": lo, "max": hi, "may_not_happen": ms in ("robust", "boundary"),
                                                 "never": lo is None}
    else:
        raise ValueError(kind)
    return {"allowed": allowed, "label_seconds": round(time.time() - t0, 2), **witness_summary(raw),
            "truth": py(gt_world(scn))}, raw


def tq(item, **kw):
    """A template question derived from an act8 item with some fields changed (fam / params / module / kind)."""
    q = {k: item[k] for k in ("fam", "form", "module", "params", "kind", "question")}
    q.update(kw)
    return q


def same(a, b):
    return AS.same(a, b)


def dumps(a):
    return json.dumps(a, sort_keys=True)
