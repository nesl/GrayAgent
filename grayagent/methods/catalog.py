"""The learned sensor ordering used by LQP (grayagent/methods/prefetch.py): the ordering selected by the TRAINING-TIME offline search (policy_search.py: O2 = nearest to the junctions named in the question,
else nearest along the asked vehicles' heading at t = 0; anonymous / appearance sensors before plate cameras at equal
distance). Uses only the public map, the question
text and the t = 0 records (no label, no oracle set, no hidden data)."""
from __future__ import annotations

import re

from grayagent.methods import oracle_feat as F

ANON = {"event_camera": 0, "presence": 1, "radar": 2, "appearance_rgb": 3, "lpr_rgb": 4}


def rank(x, scn):
    """sensor_id -> (distance, kind order) using only public information."""
    c = scn["context"]
    named = [j for j in dict.fromkeys(re.findall(r"\b(J\d+)\b", x["question"])) if j in c["map"]["junctions"]]
    vs = list(dict.fromkeys(re.findall(r"vehicle ([ABC])\b", x["question"]))) or ["A", "B", "C"]
    t0 = {}
    for o in scn["initial_observations"]:
        pl = o.get("plate") or ""
        if pl:
            t0[pl.split("-")[-1]] = o.get("exit_direction")
    if named:
        d = F.hops(F.adj(c), named)
        how = "from a junction named in the question"
    else:
        d = F.dir_hops(c, [t0[v] for v in vs if t0.get(v)])
        how = "along the asked vehicle's heading at t = 0"
    out = {}
    for s in c["sensors"]:
        out[s["sensor_id"]] = (d.get(s["junction"], 99), ANON.get(s["kind"], 5), how)
    return out
