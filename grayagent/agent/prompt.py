"""Benchmark prompt: grayagent/agent/hq_run.prompt with its 80 s window replaced by the scene's t_now (byte-identical
at t_now = 80).
"""
from __future__ import annotations

import json

from grayagent.agent import hq_run as H

def rec_line(sid, r):
    line = H.rec_line(sid, r)
    if "section_avg_speed_mps" in r:      # the speed field after the KEEP fields (round 14 prototype)
        head, js = line.rsplit("  ", 1)
        d = json.loads(js)
        d["section_avg_speed_mps"] = r["section_avg_speed_mps"]
        line = head + "  " + json.dumps(d, separators=(",", ":"))
    return line


def _assumptions(T):
    a = list(H.ASSUMPTIONS)
    a[-1] = a[-1].replace("0 < t <= 80 s", f"0 < t <= {T:g} s").replace("now = 80 s", f"now = {T:g} s")
    return a


def prompt(item, scn):
    T = float(scn["context"]["t_now"])
    sid, ctx = item["scenario_id"], scn["context"]
    ma = ctx["motion_assumptions"]
    L = ["# Map", "Junctions: " + ", ".join(sorted(ctx["map"]["junctions"])),
         "Directed segments (from>to: length m):"]
    segs = [f"{s['from']}>{s['to']}:{s['length_m']}" for s in ctx["map"]["segments"]]
    L += ["  " + "  ".join(segs[i:i + 8]) for i in range(0, len(segs), 8)]
    rn = ctx["map"].get("road_nodes")
    if rn:
        L += ["Road nodes (points in the middle of a road, NOT junctions; no sensor; arriving there is not a pass of a "
              "junction and they are never junction candidates): " + ", ".join(rn)]
    mov = ctx["map"].get("movements")
    if mov:
        L += ["Allowed movements at each junction (arriving from X, leaving to Y written X>Y); no other turn is possible:"]
        L += [f"  {j}: " + " ".join(f"{a}>{o}" for a, o in mov[j]) for j in sorted(mov)]
    L += ["", "# Vehicles"] + [f"  {v}: plate {x['plate']}, {x['color']} {x['vehicle_type']}"
                               for v, x in sorted(ctx["vehicles"].items())]
    A = _assumptions(T)
    asm = A if not mov else ["Roads may be one-way: only the listed directed segments exist, each with its length."] + A[1:]
    L += ["", "# Assumptions"] + [f"- {a.format(vmin=ma['v_min_mps_while_moving'], vmax=ma['v_max_mps'])}" for a in asm]
    inc = set(item["sensors_included"])
    L += ["", "# Sensors (junction, type; whether its log is provided)"]
    for s in sorted(ctx["sensors"], key=lambda s: s["sensor_id"]):
        cap = H.CAPABILITY[s["profile"]]
        L.append(f"  {s['sensor_id']} at {s['junction']}: {cap} "
                 + (f"Log provided, complete for [0, {T:g}] s." if s["sensor_id"] in inc else "Log NOT provided."))
    L += ["", "# Initial plate records (t = 0)"]
    L += [H.rec_line(sid, r) + f"  sensor={r['sensor_id']} junction={r['junction']}"
          for r in sorted(scn["initial_observations"], key=lambda r: (r["time"], r["sensor_id"]))]
    L += ["", f"# Sensor logs (complete for [0, {T:g}] s: every passage with 0 < t <= {T:g} is listed; the t = 0 plate "
          "records above are not repeated here)"]
    by = {}
    for r in scn["queryable_observations"]:
        by.setdefault(r["sensor_id"], []).append(r)
    for s in sorted(inc):
        rs = sorted((r for r in by.get(s, []) if 0 < r["time"] <= T), key=lambda r: r["time"])
        jn = next(x["junction"] for x in ctx["sensors"] if x["sensor_id"] == s)
        L.append(f"{s} (junction {jn}): {len(rs)} record(s)" + ("" if rs else f" - no passage in (0, {T:g}] s"))
        L += [rec_line(sid, r) for r in rs]
    L += ["", "# Question", item["question"], "", "# Answer format", H.FORMAT[item["form"]].replace("(by t = 80 s)", f"(by t = {T:g} s)")]
    return [{"role": "system", "content": H.SYSTEM}, {"role": "user", "content": "\n".join(L)}]
