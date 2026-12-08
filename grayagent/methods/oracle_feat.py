"""TRAINING-TIME ONLY. Structural descriptors of sensors relative to a
question, used to describe the oracle minimal sufficient set M (from dev_evcond_manifest A-class start_windows) and
the agent's queries in generic, id-free terms. Never shown to the agent at evaluation time."""
from __future__ import annotations

import collections
import json
import re
from functools import lru_cache
from pathlib import Path

from grayagent import paths as P

ROOT = P.REPO


@lru_cache(None)
def ctx(store_path):
    return json.loads((ROOT / store_path / "context.json").read_text())


@lru_cache(None)
def init_obs(store_path):
    return json.loads((ROOT / store_path / "initial_observations.json").read_text())


def adj(c, removed=()):
    g = collections.defaultdict(set)
    for s in c["map"]["segments"]:
        g[s["from"]].add(s["to"])
        g[s["to"]].add(s["from"])
    return g


def hops(g, srcs):
    d = {s: 0 for s in srcs}
    q = list(srcs)
    while q:
        n = []
        for u in q:
            for v in g[u]:
                if v not in d:
                    d[v] = d[u] + 1
                    n.append(v)
        q = n
    return d


def dir_hops(c, srcs):
    g = collections.defaultdict(set)
    for s in c["map"]["segments"]:
        g[s["from"]].add(s["to"])
    d = {s: 0 for s in srcs}
    q = list(srcs)
    while q:
        n = []
        for u in q:
            for v in g[u]:
                if v not in d:
                    d[v] = d[u] + 1
                    n.append(v)
        q = n
    return d


def item_info(x):
    c = ctx(x["store_path"])
    q = x["question"]
    named = [j for j in re.findall(r"\b(J\d+)\b", q) if j in c["map"]["junctions"]]
    named = list(dict.fromkeys(named))
    vs = list(dict.fromkeys(re.findall(r"vehicle ([ABC])\b", q))) or ["A", "B", "C"]
    if re.search(r"\(A, B or C\)|among all vehicles|Which vehicles|other vehicles", q):
        vs = ["A", "B", "C"] if "other vehicles" not in q else ["A", "B", "C"]
    t0 = {}
    for o in init_obs(x["store_path"]):
        pl = o.get("plate", "")
        v = pl.split("-")[-1] if pl else None
        if v:
            t0[v] = (o["junction"], o.get("exit_direction"))
    sens = {s["sensor_id"]: s for s in c["sensors"] if s["sensor_id"] not in set(x.get("removed_sensors") or [])}
    return c, named, vs, t0, sens


def describe(x, sensor_ids):
    """generic descriptors for each sensor: kind, junction named in the question?, hops to nearest named junction,
    directed hops from the queried vehicles' t0 exit junction (earliest reachable)."""
    c, named, vs, t0, sens = item_info(x)
    g = adj(c)
    hn = hops(g, named) if named else {}
    starts = [t0[v][1] for v in vs if v in t0 and t0[v][1]]
    hv = dir_hops(c, starts) if starts else {}
    out = []
    for sid in sensor_ids:
        s = sens.get(sid)
        if s is None:
            out.append({"sensor": sid, "unknown": True})
            continue
        j = s["junction"]
        out.append({"sensor": sid, "kind": s["kind"], "named": j in named, "hops_named": hn.get(j),
                    "hops_vehicle": hv.get(j), "t0_junction": any(t0[v][0] == j for v in t0),
                    "t0_exit": any(t0[v][1] == j for v in t0)})
    return out


def kind_word(k):
    return {"lpr_rgb": "plate camera", "appearance_rgb": "appearance camera", "event_camera": "event camera",
            "presence": "presence detector", "radar": "radar"}.get(k, k)
