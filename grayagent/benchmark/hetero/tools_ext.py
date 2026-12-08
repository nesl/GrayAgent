"""Agent-facing interfaces for heterogeneous records. Return types:

| interface                      | returns                                                                          |
|--------------------------------|----------------------------------------------------------------------------------|
| query_observations             | single-event attributes (time, zone, plate / colour / type) and local-track       |
|                                | attributes inside the FOV (directions, speeds, fov_interval, tracklet_id), only   |
|                                | the fields the sensor exposes; plus one log_coverage record for the window        |
| get_sensor_capability          | capability description: exposed fields, their meaning, what is NOT exposed, what  |
|                                | a missing field means, assumed conditions; never a recorded value                 |
| check_path_feasibility         | pairwise feasibility of two events for one hypothetical vehicle; uses the record  |
|                                | directions it can (earlier event: entry -> arrived_from, exit -> first step;      |
|                                | later event: entry -> last step) and lists every other field in                   |
|                                | unsupported_constraints (speeds, colour, type, plate, tracklet ids)               |
| estimate_min_max_travel_time   | pairwise bounds between junctions (unchanged; takes no record fields)             |
| joint judgement                | none: only the evaluation solver (solver_ext) combines all records and vehicles   |

The stqa tools are not modified; ToolBoxExt subclasses stqa.stage_b_tools.ToolBox.
"""
from __future__ import annotations

import heapq
from typing import Any

from grayagent.agent.query_tool import QueryTool
from grayagent.benchmark.stqa.stage_b_tools import EPS; from grayagent.benchmark.stqa.stage_b_tools import SEARCH_LIMIT; from grayagent.benchmark.stqa.stage_b_tools import ToolBox; from grayagent.benchmark.stqa.stage_b_tools import ToolError; from grayagent.benchmark.stqa.stage_b_tools import _r

from . import obsgen as OG

RETURN_TYPES = {"query_observations": "single-event + local-track attributes (exposed fields only) + log_coverage",
                "get_sensor_capability": "capability description (no recorded values)",
                "check_path_feasibility": "pairwise feasibility (one hypothetical vehicle, two events)",
                "estimate_min_max_travel_time": "pairwise travel-time bounds between junctions",
                "joint": "not offered as a tool; only the evaluation solver makes joint judgements"}
DIRECTION_FIELDS = ("entry_direction", "exit_direction")
OTHER_FIELDS = ("plate", "color", "vehicle_type", "entry_speed", "exit_speed", "avg_speed", "fov_interval",
                "tracklet_id")
FIELD_ALIASES = {"plate": "plate", "licence_plate": "plate", "license_plate": "plate", "identity": "plate",
                 "color": "color", "colour": "color", "vehicle_type": "vehicle_type", "type": "vehicle_type",
                 "entry_direction": "entry_direction", "exit_direction": "exit_direction",
                 "direction": "entry_direction", "entry_speed": "entry_speed", "exit_speed": "exit_speed",
                 "speed": "entry_speed", "avg_speed": "avg_speed", "average_speed": "avg_speed",
                 "fov_interval": "fov_interval", "tracklet_id": "tracklet_id", "time": "time",
                 "passage_time": "time", "zone": "zone", "junction": "zone", "location": "zone"}


class QueryToolExt(QueryTool):
    """stqa.agent.QueryTool on heterogeneous records; the coverage statement also says that a complete log does not
    identify vehicles."""

    def __call__(self, sensor_id, start_time, end_time) -> dict:
        res = super().__call__(sensor_id, start_time, end_time)
        for r in res.get("records", []):
            if r.get("type") == "log_coverage":
                r["statement"] = OG.coverage_statement(r["sensor_id"], r["junction"], r["start"], r["end"],
                                                       r["detection_ids"])
        return res


class ToolBoxExt(ToolBox):
    def _event(self, ev: Any, what: str) -> dict:
        if isinstance(ev, str):
            o = self.seen.get(ev)
            if o is None or o.get("type") not in ("detection", "camera_detection", "motion_detection"):
                raise ToolError(f"{what}: not a detection record among the records you have; you may instead give a "
                                "hypothetical point {'junction': id, 'time': seconds}")
            out = {"label": ev, "junction": o["junction"], "time": float(o["time"]), "record": True}
            out.update({k: o[k] for k in DIRECTION_FIELDS + OTHER_FIELDS if k in o})
            return out
        if isinstance(ev, dict) and "time" in ev:
            base = {k: v for k, v in ev.items() if k in ("junction", "sensor_id", "x", "y")}
            j, _ = self._junction(base or {"junction": None}, what)
            out = {"label": f"{j}@{float(ev['time']):g}", "junction": j, "time": float(ev["time"]), "record": False}
            out.update({k: ev[k] for k in DIRECTION_FIELDS + OTHER_FIELDS if k in ev})
            return out
        raise ToolError(f"{what}: give a detection record id or {{'junction': id, 'time': seconds}}")

    def find_sensors(self, region: Any = None, time_window: Any = None, required_attributes: Any = None) -> dict:
        """The stqa selection by region and retention window, filtered by EXPOSED fields of the profiles."""
        req = []
        for a in required_attributes or []:
            k = FIELD_ALIASES.get(str(a).lower().replace(" ", "_"))
            if k is None:
                raise ToolError(f"required_attributes: unknown field {a!r}; known: {sorted(set(FIELD_ALIASES.values()))}")
            req.append(k)
        saved = self.sensors
        self.sensors = {sid: dict(s, kind="motion") for sid, s in saved.items()}   # kind only feeds the old table
        try:
            out = ToolBox.find_sensors(self, region, time_window, None)
        finally:
            self.sensors = saved
        rows = []
        for row in out["sensors"]:
            s = saved[row["sensor_id"]]
            ex = ["time", "zone"] + OG.exposed(s["profile"])
            if any(a not in ex for a in req):
                continue
            rows.append(dict(row, kind=s["profile"], profile=s["profile"], observable_attributes=ex))
        out["sensors"] = rows
        out["query"]["required_attributes"] = req
        out["scope"].append("observable_attributes are the fields the profile EXPOSES to you; a device may sense more "
                            "(get_sensor_capability lists it) without giving it to you.")
        return out

    def get_sensor_capability(self, sensor_id: Any) -> dict:
        s = self.sensors.get(str(sensor_id))
        if s is None:
            raise ToolError(f"unknown sensor_id {sensor_id!r}")
        prof = s["profile"]
        pc = OG.PROFILES[prof]["physical_capabilities"]
        if isinstance(pc, str):
            pc = OG.PROFILES["lpr_rgb"]["physical_capabilities"]
        ex = OG.exposed(prof)
        return {"sensor_id": s["sensor_id"], "profile": prof, "junction": s["junction"],
                "description": OG.capability_text(prof), "exposed_attributes": ["time", "zone"] + ex,
                "sensed_but_not_exposed": sorted(k for k, v in pc.items()
                                                 if v["status"] in ("D", "C") and k not in ex
                                                 and k not in ("time", "zone", "coverage_completeness")),
                "missing_field_meaning": "a field listed in a record's not_observed was not observed for that "
                                         "passage; a field the profile does not expose is unknown, not absent",
                "queryable_time_range": s["queryable_time_range"],
                "complete_log_already_held": self._retrieved_windows(s["sensor_id"]),
                "return_type": RETURN_TYPES["query_observations"],
                "scope": ["Metadata only: this does not reveal any recorded event."]}

    def check_path_feasibility(self, event_a: Any, event_b: Any, arrived_from: Any = None,
                               via_junctions: Any = None, avoid_junctions: Any = None) -> dict:
        ea, eb = self._event(event_a, "event_a"), self._event(event_b, "event_b")
        if ea["label"] == eb["label"]:
            raise ToolError("event_a and event_b must differ")
        first, second = (ea, eb) if ea["time"] <= eb["time"] else (eb, ea)
        dt = second["time"] - first["time"]
        applied, unsupported = [], []
        prev = self._junction(arrived_from, "arrived_from")[0] if arrived_from is not None else None
        if first.get("entry_direction") is not None:
            if prev is not None and prev != first["entry_direction"]:
                raise ToolError("arrived_from contradicts the earlier event's entry_direction")
            prev = first["entry_direction"]
            applied.append(f"earlier event entered {first['junction']} from {prev} (no U-turn back to it)")
        step1 = first.get("exit_direction")
        if step1 is not None:
            applied.append(f"earlier event left {first['junction']} towards {step1} (first step fixed)")
        last = second.get("entry_direction")
        if last is not None:
            applied.append(f"later event entered {second['junction']} from {last} (last step fixed)")
        if second.get("exit_direction") is not None:
            unsupported.append("later event's exit_direction (it concerns the movement after the later event)")
        for e, nm in ((first, "earlier"), (second, "later")):
            for k in OTHER_FIELDS:
                if k in e:
                    unsupported.append(f"{nm} event's {k}")
        if prev is not None and (prev, first["junction"]) not in self.segments:
            raise ToolError(f"arrived_from: there is no segment {prev}>{first['junction']}")
        via = self._junction_list(via_junctions, "via_junctions")
        avoid = frozenset(self._junction_list(avoid_junctions, "avoid_junctions"))
        a, b = first["junction"], second["junction"]
        lmax = dt * self.vmax + EPS
        lmin = 0.0 if self.stopping else dt * self.vmin - EPS
        verdict, witness, expanded, truncated = None, None, 0, False
        if a == b and dt <= EPS and not via and step1 is None and last is None:
            verdict, witness = True, [a]
        else:
            stack = [(0.0, (a,), a, prev, 0)]
            while stack:
                d, path, j, p, vi = heapq.heappop(stack)
                expanded += 1
                if expanded > SEARCH_LIMIT:
                    truncated = True
                    break
                if (j == b and len(path) > 1 and vi == len(via) and lmin <= d <= lmax
                        and (last is None or path[-2] == last)):
                    verdict, witness = True, list(path)
                    break
                for k, L in self.out[j]:
                    if k == p or d + L > lmax or (k in avoid and k != b):
                        continue
                    if len(path) == 1 and step1 is not None and k != step1:
                        continue
                    nvi = vi + 1 if vi < len(via) and k == via[vi] else vi
                    heapq.heappush(stack, (d + L, path + (k,), k, j, nvi))
            if verdict is None:
                verdict = "unknown" if truncated else False
        out = {"earlier_event": first, "later_event": second, "elapsed_s": _r(dt), "feasible": verdict,
               "check_type": RETURN_TYPES["check_path_feasibility"] + "; not a joint check over all vehicles",
               "direction_constraints_applied": applied, "unsupported_constraints": unsupported,
               "assumptions": self._motion(), "via_junctions": via, "avoid_junctions": sorted(avoid)}
        if verdict is True and witness and len(witness) > 1:
            L = sum(self.segments[(x, y)] for x, y in zip(witness, witness[1:]))
            out["example_route"], out["example_route_length_m"] = witness, _r(L, 1)
        out["scope"] = ["Pairwise check under the motion assumptions and the listed direction constraints only; "
                        "the fields in unsupported_constraints were NOT used (speeds do not constrain the route under "
                        "the motion assumptions; colour, type and plate concern identity, not feasibility).",
                        "feasible=true does not mean both events belong to the same vehicle."]
        out["search"] = {"partial_routes_expanded": expanded, "limit": SEARCH_LIMIT, "complete": not truncated}
        return out
