"""Benchmark v1.1 extension: relabel an MS80 / JFI question under arbitrary held evidence. CPU only, offline.

Held evidence = the t = 0 plate records (always) + every held window (start_windows of the input + every query that
ran), each clipped to the sensor's queryable range exactly as grayagent/scoring/hq_active_score.keys_of clips it (the convention
of the v1.0 scorer active_score.py). Windows of a removed sensor (the deployment's removed_sensors) are dropped: such a
sensor is not deployed and the runner never runs a query on it.

One subprocess per (question, held key set): hq_smt.Model over exactly the held keys, hq_check.Checker with every key
active, 300 s per check; the label is the v11 label (templates11.checks / label_of). A check the solver does not decide
is 'unknown' (status z3_timeout, label None), a label taking > 900 s is not finished (status wall_timeout), and the
subprocess is killed at 900 s wall (status wall_timeout). Unknown is never reported as 'cannot be determined'.
Results are cached in v11ext/score_cache (its own directory; the v1.0 cache score_cache is never read
or written). A cached ok / unlabelled / z3_timeout / wall_timeout result is reused (deterministic caps); an error is
re-run.

  python -m grayagent.scoring.relabel11 one SPEC_JSON OUT      # the subprocess entry (internal)
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from grayagent import paths as P

ROOT = P.REPO

CHECK_S, LABEL_WALL, WALL = 300, 900, 900
CACHE = P.CACHE / "ext"
SCENE_FILES = ("context", "initial_observations", "queryable_observations", "ground_truth")


def load_scene(store_path, files=SCENE_FILES):
    d = ROOT / store_path
    return {k: json.loads((d / f"{k}.json").read_text()) for k in files}


def held_keys(ctx, windows, removed=()):
    """Canonical held keys: clip as hq_active_score.clip / keys_of (full_sensors = []), drop removed sensors."""
    from grayagent.scoring.hq_active_score import clip
    rm = set(removed or ())
    ks = set()
    for w in windows or ():
        if not isinstance(w, (list, tuple)) or len(w) != 3 or w[0] in rm:
            continue
        c = clip({"context": ctx}, *w)
        if c is not None:
            ks.add((str(c[0]), float(c[1]), float(c[2])))
    return sorted(ks)


def qspec(x):
    """The question part of a manifest item that determines its label (deployment included)."""
    return {"kind": x["fam"], "store_path": x["store_path"], "params": x["params"],
            "removed": sorted(x.get("removed_sensors") or [])}


def one(spec_json, out):
    spec = json.loads(spec_json)
    from grayagent.benchmark import build as BLD
    from grayagent.benchmark.stqa.stage_a import gt_world
    from grayagent.benchmark import hq_check as HC; from grayagent.benchmark import hq_smt as HS
    from grayagent.benchmark.ext import templates11 as TPL
    scn = load_scene(spec["store_path"])
    T = float(scn["context"]["t_now"])
    scn.update(scenario_id=Path(spec["store_path"]).name, t_now=T, never_observable=[], notes="")
    BLD.set_window(T)
    ks = [tuple(k) for k in spec["keys"]]
    t0 = time.time()
    m = HS.Model(scn, ks)
    t_model = time.time() - t0
    km = {f"{k[0]}@{k[1]:g}-{k[2]:g}": k for k in ks}
    C = HC.Checker(m, km, list(km), timeout_s=CHECK_S)
    t1 = time.time()
    st, wit, wbad = {}, 0, []
    for nm, e, pyv, claimed in TPL.checks(m, spec["kind"], spec["params"], T):
        s, md = C.status(e, [])
        st[nm] = "possible" if s in ("robust", "boundary") else "impossible" if s == "infeasible" else "unknown"
        if md is not None:
            wv = C.witness(md, pyv, claimed)
            wit += 1
            if not (wv["matches"] and wv["verify_ext"] == "ok"):
                wbad.append(nm)
    sec = time.time() - t1
    label = TPL.label_of(spec["kind"], st)
    status = "ok"
    if "unknown" in st.values():
        status, label = "z3_timeout", None
    elif sec > LABEL_WALL:
        status, label = "wall_timeout", None
    res = {"status": status, "allowed": label, "label_status": st, "truth": TPL.truth(spec["kind"], gt_world(scn),
                                                                                      spec["params"], T),
           "keys": [list(k) for k in ks], "N": dict(m.N), "n_witness": wit, "witness_bad": wbad,
           "label_seconds": round(sec, 2), "model_seconds": round(t_model, 2), "check_s": C.log}
    Path(out).write_text(json.dumps(res, default=str))


def relabel_sub(spec, out):
    """One subprocess (as active_score.relabel_sub): 900 s wall, errors returned as status 'error'."""
    cmd = ["nice", "-n", "15", sys.executable, "-m", "grayagent.scoring.relabel11", "one", json.dumps(spec), str(out)]
    env = P.subprocess_env()
    t0 = time.time()
    try:
        p = subprocess.run(cmd, env=env, timeout=WALL, capture_output=True, text=True)
        if p.returncode != 0 or not Path(out).exists():
            return {"status": "error", "err": p.stderr[-600:], "wall": round(time.time() - t0, 1)}
        r = json.loads(Path(out).read_text())
        Path(out).unlink()
    except subprocess.TimeoutExpired:
        return {"status": "wall_timeout", "wall": WALL}
    r["wall"] = round(time.time() - t0, 1)
    return r


def cache_key(q, keys):
    return json.dumps([q, [list(k) for k in keys]], sort_keys=True)


def relabel(q, windows, ctx=None):
    """q = qspec(item) (or the same dict); windows = held windows [[sensor, lo, hi], ...]. Cached."""
    ctx = ctx or load_scene(q["store_path"], ("context",))["context"]
    keys = held_keys(ctx, windows, q.get("removed"))
    key = cache_key(q, keys)
    h = hashlib.sha256(key.encode()).hexdigest()[:32]
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / f"{h}.json"
    if p.exists():
        d = json.loads(p.read_text())
        if d.get("key") == key and d["res"].get("status") in ("ok", "unlabelled", "z3_timeout", "wall_timeout"):
            return d["res"]
    res = relabel_sub(dict(q, keys=keys), CACHE / f"tmp_{h}_{uuid.uuid4().hex[:8]}.json")
    p.write_text(json.dumps({"key": key, "res": res}, default=str))
    return res


if __name__ == "__main__":
    if sys.argv[1] == "one":
        one(sys.argv[2], sys.argv[3])
