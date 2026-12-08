"""Base prompt texts of the QA task: sensor capability texts, motion assumptions, answer formats, record lines.

  * record ids are opaque (R- + sha256(scenario|sensor|time)[:8]); records are grouped by sensor, time-sorted;
  * the model sees only fields the reference solver uses: plate, colour, vehicle type, entry/exit direction,
    not_observed, junction, time;
  * one answer format per form (count / segment / choice: possible_values; vehicle set: must / may; range: min / max /
    may_not_happen).
prompt() is the 80 s version; grayagent/agent/prompt.py generalises it to the scene's t_now (identical at 80 s).
"""
from __future__ import annotations

import hashlib
import json

KEEP = ("plate", "color", "vehicle_type", "entry_direction", "exit_direction")

CAPABILITY = {
    "lpr_rgb": "licence-plate camera: every passage of any vehicle gives one record with time, plate, colour, "
               "vehicle type, entry and exit direction. The plate identifies the vehicle.",
    "appearance_rgb": "appearance camera (no plate): every passage gives one record with time, colour, vehicle type, "
                      "entry and exit direction. Colour and type are not unique to a vehicle.",
    "event_camera": "event camera: every passage gives one record with time, entry and exit direction (no identity, "
                    "no appearance).",
    "radar": "radar: every passage gives one record with time, entry and exit direction (no identity, no appearance; "
             "speed readings are not provided in this task).",
    "presence": "presence detector: every passage gives one record with the time only (anonymous).",
}

ASSUMPTIONS = [
    "Every road is two-way: X>Y and Y>X are separate directed segments with the listed lengths.",
    "Closed world: the listed vehicles are the only vehicles, and they stay inside the listed map for the whole period.",
    "Vehicles are points moving along directed segments; junctions are crossed in zero time. U-turns are not allowed "
    "(a vehicle never traverses X>Y immediately followed by Y>X).",
    "No stopping: on every segment a vehicle moves at between {vmin} and {vmax} m/s, so a segment of length L takes "
    "between L/{vmax} and L/{vmin} seconds. Speed may vary within a segment.",
    "Sensors sit at junctions and are noise-free: every passage of any vehicle through a sensor's junction produces "
    "exactly one record with the exact passage time.",
    "A log marked complete for a window lists every passage at that junction in the window. A sensor whose log is not "
    "provided tells nothing (passages there may or may not have happened). Junctions without a sensor are unobserved.",
    "A record identifies a vehicle only through a plate. Colour and type of every vehicle are public but not unique. "
    "entry_direction / exit_direction name the neighbouring junction the vehicle came from / went to; a field listed "
    "in not_observed was not observed for that passage.",
    "Each vehicle is tracked from its first plate record (its position at t = 0); that record is not a 'pass'. A "
    "'pass' of junction J is an arrival at J with 0 < t <= 80 s. Times are seconds on a shared clock; now = 80 s.",
]

FORMAT = {
    "count": 'Give the set of values consistent with the evidence: {"possible_values": [list of integers]}. '
             "If the evidence fixes the value, the list has one element.",
    "segment_set": 'Give the set of segments consistent with the evidence: {"possible_values": ["P>Q", ...]}. '
                   "If the evidence fixes it, the list has one element.",
    "choice": 'Give the set of values consistent with the evidence: {"possible_values": [...]} using only the value '
              "names defined in the question. If the evidence fixes it, the list has one element.",
    "vehicle_set": 'Answer {"must": [...], "may": [...]} with vehicle letters: "must" = vehicles for which the '
                   'statement is true in every world consistent with the evidence; "may" = vehicles for which it is '
                   "true in some consistent worlds and false in others. Vehicles in neither list are those for which "
                   "it is false in every consistent world.",
    "pair_set": 'Answer {"must": [...], "may": [...]} with pair names "AB", "AC", "BC": "must" = pairs for which the '
                'statement is true in every world consistent with the evidence; "may" = pairs for which it is true in '
                "some consistent worlds and false in others. Pairs in neither list are those for which it is false in "
                "every consistent world.",
    "junction_set": 'Answer {"must": [...], "may": [...]} with junction names: "must" = junctions for which the '
                    'statement is true in every world consistent with the evidence; "may" = junctions for which it is '
                    "true in some consistent worlds and false in others. Junctions in neither list are those for which "
                    "it is false in every consistent world.",
    "jf": 'Answer {"c1": "possible" or "impossible", "c2": "possible" or "impossible", "both": "possible" or '
          '"impossible"}: c1 / c2 = whether each condition holds in at least one world consistent with the evidence; '
          'both = whether one consistent world satisfies both conditions at once.',
    "po": 'Answer {"e1-e2": [...], "e1-e3": [...], "e2-e3": [...]}: for each pair the list of relations that are '
          'possible in worlds consistent with the evidence, using only "before", "after", "not_both".',
    "range": 'Answer {"min": x, "max": y, "may_not_happen": true/false} in seconds: min / max = the smallest / largest '
             "value over all worlds consistent with the evidence in which the event happens; may_not_happen = true "
             "if some consistent world has the event not happening (by t = 80 s). If the event cannot happen in any "
             'consistent world, answer {"min": null, "max": null, "may_not_happen": true}.',
}

SYSTEM = ("You answer questions about vehicles on a road network from sensor records. Reason only from the map, the "
          "stated assumptions and the records given; consider every world consistent with them. Report exactly what "
          "the evidence allows: neither more certain nor less certain than it is. End your reply with the answer as "
          "one JSON object on the last line.")


def rid(sid, sensor, t):
    return "R-" + hashlib.sha256(f"{sid}|{sensor}|{t}".encode()).hexdigest()[:8]


def rec_line(sid, r):
    f = {k: r[k] for k in KEEP if k in r}
    if r.get("not_observed"):
        f["not_observed"] = r["not_observed"]
    return f"  {rid(sid, r['sensor_id'], r['time'])}  t={r['time']:g}  " + json.dumps(f, separators=(",", ":"))


def prompt(item, scn):
    sid, ctx = item["scenario_id"], scn["context"]
    ma = ctx["motion_assumptions"]
    L = ["# Map", "Junctions: " + ", ".join(sorted(ctx["map"]["junctions"])),
         "Directed segments (from>to: length m):"]
    segs = [f"{s['from']}>{s['to']}:{s['length_m']}" for s in ctx["map"]["segments"]]
    L += ["  " + "  ".join(segs[i:i + 8]) for i in range(0, len(segs), 8)]
    rn = ctx["map"].get("road_nodes")
    if rn:         # 2026-11-20: auxiliary road nodes are points on a road, not junctions
        L += ["Road nodes (points in the middle of a road, NOT junctions; no sensor; arriving there is not a pass of a "
              "junction and they are never junction candidates): " + ", ".join(rn)]
    mov = ctx["map"].get("movements")
    if mov:        # full-map support (2026-11-19): one-way segments and allowed movements are listed explicitly
        L += ["Allowed movements at each junction (arriving from X, leaving to Y written X>Y); no other turn is possible:"]
        L += [f"  {j}: " + " ".join(f"{a}>{o}" for a, o in mov[j]) for j in sorted(mov)]
    L += ["", "# Vehicles"] + [f"  {v}: plate {x['plate']}, {x['color']} {x['vehicle_type']}"
                               for v, x in sorted(ctx["vehicles"].items())]
    asm = ASSUMPTIONS if not mov else [
        "Roads may be one-way: only the listed directed segments exist, each with its length."] + ASSUMPTIONS[1:]
    L += ["", "# Assumptions"] + [f"- {a.format(vmin=ma['v_min_mps_while_moving'], vmax=ma['v_max_mps'])}"
                                  for a in asm]
    inc = set(item["sensors_included"])
    L += ["", "# Sensors (junction, type; whether its log is provided)"]
    for s in sorted(ctx["sensors"], key=lambda s: s["sensor_id"]):
        cap = CAPABILITY[s["profile"]] if "fields_hq" not in s else (
            "sensor: every passage of any vehicle gives one record with time"
            + "".join(f", {f.replace('_', ' ')}" for f in s["fields_hq"]) + " (other fields are not provided in this task).")
        part = set(item.get("partial_sensors") or [])
        L.append(f"  {s['sensor_id']} at {s['junction']}: {cap} "
                 + ("Log provided, complete for [0, 80] s." if s["sensor_id"] in inc else
                    "Some records provided, but the log is NOT complete: passages may have gone unrecorded."
                    if s["sensor_id"] in part else "Log NOT provided."))
    L += ["", "# Initial plate records (t = 0)"]
    L += [rec_line(sid, r) + f"  sensor={r['sensor_id']} junction={r['junction']}"
          for r in sorted(scn["initial_observations"], key=lambda r: (r["time"], r["sensor_id"]))]
    L += ["", "# Sensor logs (complete for [0, 80] s: every passage with 0 < t <= 80 is listed; the t = 0 plate records "
          "above are not repeated here)"]
    by = {}
    for r in scn["queryable_observations"]:
        by.setdefault(r["sensor_id"], []).append(r)
    for s in sorted(inc):
        rs = sorted((r for r in by.get(s, []) if 0 < r["time"] <= 80), key=lambda r: r["time"])
        jn = next(x["junction"] for x in ctx["sensors"] if x["sensor_id"] == s)
        L.append(f"{s} (junction {jn}): {len(rs)} record(s)" + ("" if rs else " - no passage in (0, 80] s"))
        L += [rec_line(sid, r) for r in rs]
    for s in sorted(item.get("partial_sensors") or []):
        rs = sorted((r for r in by.get(s, []) if 0 < r["time"] <= 80), key=lambda r: r["time"])
        jn = next(x["junction"] for x in ctx["sensors"] if x["sensor_id"] == s)
        L.append(f"{s} (junction {jn}): {len(rs)} record(s) WITHOUT completeness guarantee (other passages at this "
                 "junction may exist)")
        L += [rec_line(sid, r) for r in rs]
    fmt = FORMAT[item["form"]]
    if item["form"] == "jf" and item.get("jf_keys"):
        fmt = ("Answer one JSON object with exactly these keys: " + ", ".join(item["jf_keys"]) + '. Each value is '
               '"possible" or "impossible". c1, c2, ... = each single condition; c1c2 etc. = that pair of conditions '
               'holding together in one consistent world; all = all conditions together.')
    L += ["", "# Question", item["question"], "", "# Answer format", fmt]
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "\n".join(L)}]
