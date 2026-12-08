"""Larger maps for the hierarchical-map experiment: SYNTHETIC stitched road networks (not original CARLA maps).

    python3 -m grayagent.benchmark.hiermap.bigmap        # from Exploring_QA/ -> data/hiermap_exp/maps/{T32,T64}.json + legality report

No single map in the available road data has more than 22 usable junctions (Town05 16 in the ext subregion,
Town03 22). To reach about 32 and 64 junctions the 16-junction CARLA Town05 subregion (hetero.gen.scale_map("ext"),
real junction coordinates and road lengths) is copied 2 or 4 times on a grid and the copies are joined by a few
synthetic two-way connector roads. Everything inside a copy is the real Town05 subregion; only the connectors and
the offsets are invented, and the map description says so.

    T32  copies a | b side by side (dx = 430 m); connectors M4a-MWb, N3a-N0b, S3a-S0b
    T64  copies a b / c d on a 2 x 2 grid (dx = 430 m, dy = -400 m); a|b and c|d joined as in T32, a/c and b/d by
         B1-T1, S2-N2, S0-N0 (upper copy -> lower copy)

Junction ids carry the copy letter (N0a, N0b, ...). Connector length = straight-line distance rounded to 1 m (a
lower bound for a real road; stated as synthetic). Areas: the existing x-column rule (hiermap.layers.partition)
applied inside each copy, numbered copy by copy (a: AR1-AR4, b: AR5-AR8, ...).
"""
from __future__ import annotations

from grayagent import paths as P

import heapq
import json
import math
from pathlib import Path

from grayagent.benchmark.hetero.gen import scale_map

from .layers import partition

ROOT = P.REPO
OUT = ROOT / "data" / "hiermap_exp" / "maps"
DX, DY = 430.0, -400.0
H_LINKS = [("M4", "MW"), ("N3", "N0"), ("S3", "S0")]          # west copy -> east copy
V_LINKS = [("B1", "T1"), ("S2", "N2"), ("S0", "N0")]          # upper copy -> lower copy
LAYOUT = {"T32": {"a": (0, 0), "b": (1, 0)},
          "T64": {"a": (0, 0), "b": (1, 0), "c": (0, 1), "d": (1, 1)}}


def build(name: str) -> dict:
    base = scale_map("ext")
    lay = LAYOUT[name]
    J, S, areas, connectors = {}, [], {}, []
    k = 0
    for tile, (cx, cy) in lay.items():
        tj = {}
        for j, p in base["junctions"].items():
            tj[j + tile] = {"x": round(p["x"] + cx * DX, 1), "y": round(p["y"] + cy * DY, 1)}
        J.update(tj)
        for s in base["segments"]:
            a, b = s["from"] + tile, s["to"] + tile
            S.append({"segment_id": f"{a}>{b}", "from": a, "to": b, "length_m": s["length_m"]})
        for _, js in partition(tj).items():
            k += 1
            areas[f"AR{k}"] = js
    pairs = []
    for t1, (x1, y1) in lay.items():
        for t2, (x2, y2) in lay.items():
            if y1 == y2 and x2 == x1 + 1:
                pairs += [(u + t1, v + t2) for u, v in H_LINKS]
            if x1 == x2 and y2 == y1 + 1:
                pairs += [(u + t1, v + t2) for u, v in V_LINKS]
    for a, b in pairs:
        L = round(math.hypot(J[a]["x"] - J[b]["x"], J[a]["y"] - J[b]["y"]))
        connectors.append({"between": [a, b], "length_m": L})
        for u, v in ((a, b), (b, a)):
            S.append({"segment_id": f"{u}>{v}", "from": u, "to": v, "length_m": L})
    S.sort(key=lambda s: s["segment_id"])
    desc = (f"Synthetic stitched map, not an original CARLA map: {len(lay)} copies of a 16-junction CARLA Town05 "
            f"subregion joined by {len(connectors)} synthetic two-way connector roads; x = east, y = north (metres).")
    return {"name": name, "description": desc, "junctions": J, "segments": S, "areas": areas,
            "provenance": {"base": "hetero.gen.scale_map('ext') (CARLA Town05, 16 junctions, real lengths)",
                           "copies": {t: {"dx_m": cx * DX, "dy_m": cy * DY} for t, (cx, cy) in lay.items()},
                           "connectors": connectors,
                           "connector_length_rule": "straight-line distance rounded to 1 m (synthetic)",
                           "area_rule": "x-column rule of hiermap.layers.partition inside each copy"}}


def legality(m: dict) -> dict:
    """Structural checks: ids, two-way pairs, positive lengths, no U-turn-free dead ends, strong connectivity
    under the no-U-turn rule (every junction reaches every other), area partition covers every junction once."""
    J, S = m["junctions"], m["segments"]
    ids = [s["segment_id"] for s in S]
    pairs = {(s["from"], s["to"]) for s in S}
    out = {"junctions": len(J), "segments": len(S), "areas": len(m["areas"]),
           "duplicate_segment_ids": len(ids) - len(set(ids)),
           "unknown_endpoints": sum(s["from"] not in J or s["to"] not in J for s in S),
           "not_two_way": sum((b, a) not in pairs for a, b in pairs),
           "non_positive_length": sum(s["length_m"] <= 0 for s in S),
           "self_loops": sum(s["from"] == s["to"] for s in S)}
    outd = {j: [s for s in S if s["from"] == j] for j in J}
    out["min_out_degree"] = min(len(v) for v in outd.values())
    # no-U-turn reachability on the directed segment graph (state = arriving segment)
    nxt = {s["segment_id"]: [t["segment_id"] for t in outd[s["to"]] if t["to"] != s["from"]] for s in S}
    bad = 0
    for j in J:
        seen, todo = set(), [s["segment_id"] for s in outd[j]]
        while todo:
            x = todo.pop()
            if x in seen:
                continue
            seen.add(x)
            todo += nxt[x]
        reached = {sid.split(">")[1] for sid in seen} | {j}
        bad += len(J) - len(reached)
    out["unreachable_pairs_no_uturn"] = bad
    cover = [j for js in m["areas"].values() for j in js]
    out["area_cover_ok"] = sorted(cover) == sorted(J) and len(cover) == len(set(cover))
    out["area_sizes"] = sorted(len(js) for js in m["areas"].values())
    lens = sorted(s["length_m"] for s in S)
    out["length_m_min_median_max"] = [lens[0], lens[len(lens) // 2], lens[-1]]
    out["ok"] = (not out["duplicate_segment_ids"] and not out["unknown_endpoints"] and not out["not_two_way"]
                 and not out["non_positive_length"] and not out["self_loops"] and out["min_out_degree"] >= 2
                 and not out["unreachable_pairs_no_uturn"] and out["area_cover_ok"])
    return out


def as_scale_map(m: dict) -> dict:
    """The {'junctions', 'segments'} form the route generator and obsgen.assemble take."""
    return {"junctions": m["junctions"], "segments": m["segments"]}


def load(name: str) -> dict:
    return json.loads((OUT / f"{name}.json").read_text())


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rep = {}
    for name in LAYOUT:
        m = build(name)
        rep[name] = legality(m)
        (OUT / f"{name}.json").write_text(json.dumps(m, indent=1) + "\n")
        print(name, rep[name])
    (OUT / "legality.json").write_text(json.dumps(rep, indent=1) + "\n")


if __name__ == "__main__":
    main()
