"""Stage B foundational tools: sensor discovery/capability (B1) and map/travel-time/
path-feasibility computation (B2).

Information boundary
--------------------
A ``ToolBox`` is built from the scenario CONTEXT only (map, regions, vehicles, motion
assumptions, sensor metadata, t_now) and is told which observation records the agent
has seen so far (initial records + records returned by its own queries). It never
receives ground truth, unretrieved logs, reference answers or solver output, so no tool
can reveal them. Event ids that are not among the seen records are rejected with the
same message whether or not such a record exists.

The tool names, argument style and result style follow the AgenticSpatialReasoning
prototype (asr/world/api.py, configs/tool_schemas.json); the computation is re-implemented
over the Stage A junction graph because the prototype works on a waypoint graph and its
feasibility check only tests the shortest route (it reports "infeasible" when a vehicle
would have to be slower than v_min on that route, although longer routes may fit).

Every result carries ``assumptions`` and ``scope``; searches that hit their limit return
``"unknown"``, never ``false``.
"""

from __future__ import annotations

import heapq
import math
import time
from typing import Any, Optional

TOOL_CALL_CAP = 8          # metadata + computation calls per question (all conditions use the same harness)
MAX_TURNS = 3 + TOOL_CALL_CAP + 3   # observation budget + tool cap + answer/retry slack
MAX_RADIUS_M = 400.0
DEFAULT_RADIUS_M = 150.0
MAX_ROUTES = 5
SEARCH_LIMIT = 200_000      # partial walks expanded by check_path_feasibility
EPS = 1e-6

B1_TOOLS = ("find_sensors", "get_sensor_capability")
B2_TOOLS = B1_TOOLS + ("get_local_road_graph", "estimate_min_max_travel_time", "check_path_feasibility")
CONDITION_TOOLS = {"A": (), "B1": B1_TOOLS, "B2": B2_TOOLS}

ATTRS = {"camera": ["plate", "passage_time", "junction"],
         "motion": ["passage_time", "junction"]}
NOT_OBSERVED = {"camera": ["direction of travel"],
                "motion": ["plate", "vehicle_identity", "direction of travel"]}
ATTR_ALIASES = {"plate": "plate", "licence_plate": "plate", "license_plate": "plate", "identity": "plate",
                "vehicle_identity": "plate", "time": "passage_time", "passage_time": "passage_time",
                "timestamp": "passage_time", "junction": "junction", "location": "junction"}


class ToolError(ValueError):
    pass


def _r(v: float, nd: int = 2) -> float:
    return round(float(v), nd)


class ToolBox:
    def __init__(self, context: dict, seen: Optional[list] = None) -> None:
        self.ctx = context
        m = context["map"]
        self.junctions = {j: (p["x"], p["y"]) for j, p in m["junctions"].items()}
        self.segments = {(s["from"], s["to"]): float(s["length_m"]) for s in m["segments"]}
        self.out: dict[str, list[tuple[str, float]]] = {j: [] for j in self.junctions}
        for (a, b), L in sorted(self.segments.items()):
            self.out[a].append((b, L))
        self.sensors = {s["sensor_id"]: s for s in context["sensors"]}
        mo = context["motion_assumptions"]
        self.vmax = float(mo["v_max_mps"])
        self.stopping = bool(mo["stopping_allowed"])
        self.vmin = None if self.stopping else float(mo["v_min_mps_while_moving"])
        self.t_now = float(context["t_now"])
        self.seen: dict[str, dict] = {}
        self.update_seen(seen or [])

    # ------------------------------------------------------------------ plumbing
    def update_seen(self, records: list) -> None:
        for o in records:
            self.seen[o["obs_id"]] = o

    def call(self, name: str, arguments: Any, allowed: tuple) -> dict:
        """Dispatch; returns {'result': ...} or {'error': ...} plus runtime."""
        t0 = time.perf_counter()
        try:
            if name not in allowed:
                raise ToolError(f"unknown tool {name!r}; available: {list(allowed) or 'none'}")
            if not isinstance(arguments, dict):
                raise ToolError("arguments must be a JSON object")
            out = {"result": getattr(self, name)(**arguments)}
        except TypeError as e:
            out = {"error": f"bad arguments for {name}: {e}"}
        except ToolError as e:
            out = {"error": str(e)}
        out["runtime_s"] = round(time.perf_counter() - t0, 4)
        return out

    def _motion(self) -> dict:
        return {"v_max_mps": self.vmax, "stopping_allowed": self.stopping,
                "v_min_mps_while_moving": self.vmin, "u_turns_allowed": False,
                "source": "the scenario's stated motion assumptions"}

    def _junction(self, loc: Any, what: str) -> tuple[str, Optional[str]]:
        """A location: junction id, {'junction'}, {'sensor_id'} or {'x','y'} (snapped)."""
        if isinstance(loc, str):
            loc = {"sensor_id": loc} if loc in self.sensors else {"junction": loc}
        if not isinstance(loc, dict):
            raise ToolError(f"{what}: give a junction id, {{'junction': id}}, {{'sensor_id': id}} or {{'x', 'y'}}")
        if "junction" in loc:
            j = str(loc["junction"])
            if j not in self.junctions:
                raise ToolError(f"{what}: unknown junction {j!r} (study-area junctions: {sorted(self.junctions)})")
            return j, None
        if "sensor_id" in loc:
            s = self.sensors.get(str(loc["sensor_id"]))
            if s is None:
                raise ToolError(f"{what}: unknown sensor {loc['sensor_id']!r}")
            return s["junction"], f"sensor {s['sensor_id']} is at junction {s['junction']}"
        if "x" in loc and "y" in loc:
            x, y = float(loc["x"]), float(loc["y"])
            j = min(self.junctions, key=lambda k: (math.hypot(self.junctions[k][0] - x, self.junctions[k][1] - y), k))
            d = math.hypot(self.junctions[j][0] - x, self.junctions[j][1] - y)
            return j, f"({x:g}, {y:g}) snapped to the nearest junction {j} ({d:.0f} m away)"
        raise ToolError(f"{what}: give a junction id, {{'junction': id}}, {{'sensor_id': id}} or {{'x', 'y'}}")

    def _junction_list(self, xs: Any, what: str) -> list[str]:
        if xs is None:
            return []
        if isinstance(xs, str):
            xs = [xs]
        return [self._junction(x, what)[0] for x in xs]

    def _event(self, ev: Any, what: str) -> dict:
        """A seen detection record (by obs id) or a hypothetical point {'junction', 'time'}."""
        if isinstance(ev, str):
            o = self.seen.get(ev)
            if o is None or o.get("type") not in ("camera_detection", "motion_detection"):
                raise ToolError(f"{what}: not a detection record among the records you have "
                                "(initial records and records your queries returned); you may instead give "
                                "a hypothetical point {'junction': id, 'time': seconds}")
            return {"label": ev, "junction": o["junction"], "time": float(o["time"]), "record": True}
        if isinstance(ev, dict) and "time" in ev:
            j, _ = self._junction({k: v for k, v in ev.items() if k != "time"} or {"junction": None}, what)
            return {"label": f"{j}@{float(ev['time']):g}", "junction": j, "time": float(ev["time"]), "record": False}
        raise ToolError(f"{what}: give a detection record id or {{'junction': id, 'time': seconds}}")

    def _retrieved_windows(self, sid: str) -> list[list[float]]:
        return sorted([_r(o["start"]), _r(o["end"])] for o in self.seen.values()
                      if o.get("type") == "log_coverage" and o["sensor_id"] == sid)

    @staticmethod
    def _uncovered(window: list, covered: list) -> list[list[float]]:
        lo, hi = window
        gaps, cur = [], lo
        for a, b in sorted(covered):
            if b < cur or a > hi:
                continue
            if a > cur + EPS:
                gaps.append([_r(cur), _r(min(a, hi))])
            cur = max(cur, b)
        if cur < hi - EPS:
            gaps.append([_r(cur), _r(hi)])
        return gaps

    # ------------------------------------------------------------------ B1
    def find_sensors(self, region: Any = None, time_window: Any = None, required_attributes: Any = None) -> dict:
        """Sensors by location / retention window / observable attributes (metadata only)."""
        if region is None:
            js, rdesc = set(self.junctions), "whole study area"
        elif isinstance(region, str) and region in self.ctx["regions"]:
            js, rdesc = set(self.ctx["regions"][region]["junctions"]), f"region {region}"
        elif isinstance(region, dict) and "region_id" in region:
            if region["region_id"] not in self.ctx["regions"]:
                raise ToolError(f"unknown region {region['region_id']!r}; regions: {sorted(self.ctx['regions'])}")
            js, rdesc = set(self.ctx["regions"][region["region_id"]]["junctions"]), f"region {region['region_id']}"
        elif isinstance(region, dict) and "junctions" in region:
            js = set(self._junction_list(region["junctions"], "region.junctions"))
            rdesc = "junctions " + ", ".join(sorted(js))
        elif isinstance(region, dict) and "center" in region:
            c, _ = self._junction(region["center"], "region.center")
            rad = float(region.get("radius_m", DEFAULT_RADIUS_M))
            cx, cy = self.junctions[c]
            js = {j for j, (x, y) in self.junctions.items() if math.hypot(x - cx, y - cy) <= rad + EPS}
            rdesc = f"junctions within {rad:g} m of {c}"
        elif isinstance(region, (str, list)):
            js = set(self._junction_list(region, "region"))
            rdesc = "junctions " + ", ".join(sorted(js))
        else:
            raise ToolError("region: a region id, {'region_id'}, {'junctions': [...]}, "
                            "{'center': location, 'radius_m'} or null for the whole area")
        win = None
        if time_window is not None:
            try:
                win = [float(time_window[0]), float(time_window[1])]
            except (TypeError, ValueError, IndexError):
                raise ToolError("time_window: [start_s, end_s]")
            if win[0] > win[1]:
                raise ToolError("time_window: start must not exceed end")
        req = []
        for a in required_attributes or []:
            k = ATTR_ALIASES.get(str(a).lower().replace(" ", "_"))
            if k is None:
                raise ToolError(f"required_attributes: unknown attribute {a!r}; known: plate, passage_time, junction")
            req.append(k)
        rows = []
        for sid, s in sorted(self.sensors.items()):
            if s["junction"] not in js or any(a not in ATTRS[s["kind"]] for a in req):
                continue
            lo, hi = s["queryable_time_range"]
            row = {"sensor_id": sid, "kind": s["kind"], "junction": s["junction"],
                   "observable_attributes": ATTRS[s["kind"]], "queryable_time_range": [lo, hi]}
            if win is not None:
                ov = [max(lo, win[0]), min(hi, win[1])]
                if ov[0] > ov[1]:
                    continue
                row["queryable_overlap"] = ov
                cov = self._retrieved_windows(sid)
                row["complete_log_already_held"] = cov
                row["not_yet_retrieved_within_overlap"] = self._uncovered(ov, cov)
            else:
                row["complete_log_already_held"] = self._retrieved_windows(sid)
            rows.append(row)
        unsensed = sorted(j for j in js if not any(s["junction"] == j for s in self.sensors.values()))
        return {"query": {"region": rdesc, "time_window": win, "required_attributes": req},
                "sensors": rows, "junctions_in_region_without_any_sensor": unsensed,
                "scope": ["Selection uses sensor metadata only (location, kind, retention window). It says "
                          "nothing about whether a sensor recorded any vehicle; only query_observations returns records.",
                          "A sensor observes passages through its own junction only.",
                          "complete_log_already_held lists windows covered by log_coverage records you already have."]}

    def get_sensor_capability(self, sensor_id: Any) -> dict:
        s = self.sensors.get(str(sensor_id))
        if s is None:
            raise ToolError(f"unknown sensor_id {sensor_id!r}")
        k = s["kind"]
        return {"sensor_id": s["sensor_id"], "kind": k, "junction": s["junction"],
                "position": s["position"], "description": s["capability"],
                "observable_attributes": ATTRS[k], "not_observable": NOT_OBSERVED[k],
                "queryable_time_range": s["queryable_time_range"],
                "noise": "noise-free under the scenario assumptions (exact times, no missed or false detections)",
                "log_semantics": "query_observations returns every passage through the junction in the queried "
                                 "window (clipped to the queryable range) plus a log_coverage record; an empty "
                                 "result means no vehicle passed in that window",
                "complete_log_already_held": self._retrieved_windows(s["sensor_id"]),
                "scope": ["Metadata only: this does not reveal any recorded event or whether the sensor "
                          "observed a particular vehicle."]}

    # ------------------------------------------------------------------ B2 helpers
    @staticmethod
    def _direction_note(prev: Optional[str], j: str) -> str:
        if prev is None:
            return (f"NOT GIVEN: the vehicle may leave {j} in any direction here, so the no-U-turn rule "
                    f"relative to how it reached {j} is NOT verified; pass arrived_from if you know it")
        return f"given: the vehicle reached {j} from {prev}; leaving {j} back towards {prev} (a U-turn) is excluded"

    def _seg_times(self, L: float) -> dict:
        return {"min_s": _r(L / self.vmax), "max_s": "unbounded (stopping allowed)" if self.stopping
                else _r(L / self.vmin)}

    def _shortest(self, src: str, dst: str, prev: Optional[str] = None, avoid: frozenset = frozenset(),
                  need_move: bool = False) -> Optional[tuple[float, list[str]]]:
        """Shortest directed walk without U-turns; state = (junction, previous junction)."""
        pq = [(0.0, src, prev, (src,))]
        best = {}
        while pq:
            d, j, p, path = heapq.heappop(pq)
            if j == dst and (len(path) > 1 or not need_move):
                return d, list(path)
            if best.get((j, p), math.inf) <= d - EPS:
                continue
            best[(j, p)] = d
            for k, L in self.out[j]:
                if k == p or (k in avoid and k != dst):
                    continue
                if best.get((k, j), math.inf) <= d + L:
                    continue
                heapq.heappush(pq, (d + L, k, j, path + (k,)))
        return None

    def _simple_routes(self, src: str, dst: str, k: int, avoid: frozenset) -> list[tuple[float, list[str]]]:
        """Loop-free routes src -> dst (no junction repeated, hence no U-turns), shortest first."""
        out = []
        if src == dst:
            return out

        def rec(path, d):
            if len(out) > 5000:
                return
            j = path[-1]
            if j == dst:
                out.append((d, list(path)))
                return
            for n, L in self.out[j]:
                if n in path or (n in avoid and n != dst):
                    continue
                rec(path + [n], d + L)
        rec([src], 0.0)
        out.sort(key=lambda r: (r[0], r[1]))
        return out[:k]

    # ------------------------------------------------------------------ B2
    def get_local_road_graph(self, location: Any, radius_m: Any = DEFAULT_RADIUS_M) -> dict:
        c, note = self._junction(location, "location")
        rad = float(radius_m)
        if not (0 < rad <= MAX_RADIUS_M):
            raise ToolError(f"radius_m must be in (0, {MAX_RADIUS_M:g}]")
        cx, cy = self.junctions[c]
        inside = {j for j, (x, y) in self.junctions.items() if math.hypot(x - cx, y - cy) <= rad + EPS}
        segs, boundary = [], []
        for (a, b), L in sorted(self.segments.items()):
            row = {"segment_id": f"{a}>{b}", "length_m": L, "travel_time_s": self._seg_times(L)}
            if a in inside and b in inside:
                segs.append(row)
            elif a in inside or b in inside:
                boundary.append(dict(row, outside_end=b if a in inside else a))
        out = {"center": c, "radius_m": rad,
               "junctions": [{"junction": j, "x": self.junctions[j][0], "y": self.junctions[j][1],
                              "sensors": sorted(s["sensor_id"] for s in self.sensors.values() if s["junction"] == j),
                              "regions": sorted(r for r, d in self.ctx["regions"].items() if j in d["junctions"])}
                             for j in sorted(inside)],
               "segments_inside": segs, "segments_crossing_boundary": boundary,
               "assumptions": self._motion(),
               "scope": [f"Only junctions within {rad:g} m (straight line) of {c} are listed. Roads and junctions "
                         "beyond this radius are not shown; their absence here does not mean they do not exist.",
                         "The study area as a whole is closed (stated assumption); this local view is not."]}
        if note:
            out["location_note"] = note
        return out

    def estimate_min_max_travel_time(self, source: Any, target: Any, arrived_from: Any = None,
                                     via_junctions: Any = None, avoid_junctions: Any = None,
                                     max_routes: Any = 3) -> dict:
        s, n1 = self._junction(source, "source")
        t, n2 = self._junction(target, "target")
        prev = self._junction(arrived_from, "arrived_from")[0] if arrived_from is not None else None
        if prev is not None and (prev, s) not in self.segments:
            raise ToolError(f"arrived_from: there is no segment {prev}>{s}")
        via = self._junction_list(via_junctions, "via_junctions")
        avoid = frozenset(self._junction_list(avoid_junctions, "avoid_junctions"))
        k = max(1, min(int(max_routes), MAX_ROUTES))
        # shortest walk through the via junctions in order, no U-turns
        legs, total, path, p = [s] + via + [t], 0.0, [s], prev
        for a, b in zip(legs, legs[1:]):
            r = self._shortest(a, b, p, avoid, need_move=True)
            if r is None:
                path = None
                break
            total += r[0]
            path += r[1][1:]
            p = r[1][-2]
        res = {"source": s, "target": t, "arrived_from": prev, "via_junctions": via,
               "avoid_junctions": sorted(avoid), "assumptions": self._motion(),
               "arrival_direction": self._direction_note(prev, s)}
        if path is None:
            res.update({"reachable": False,
                        "note": "no directed route without U-turns satisfies these constraints in the study area"})
        else:
            res.update({"reachable": True, "shortest_route": path, "shortest_route_length_m": _r(total, 1),
                        "min_travel_time_s": _r(total / self.vmax),
                        "max_travel_time_s": "unbounded",
                        "max_travel_time_reason": ("stopping is allowed, so a vehicle can take arbitrarily long"
                                                   if self.stopping else
                                                   "longer routes (including loops) exist, so there is no upper "
                                                   "bound over all routes; per-route maxima are listed below"),
                        "shortest_route_max_travel_time_s": ("unbounded (stopping allowed)" if self.stopping
                                                             else _r(total / self.vmin))})
            if not via:
                rs = self._simple_routes(s, t, k, avoid) if prev is None else []
                res["routes"] = [{"route": r, "length_m": _r(L, 1), "travel_time_s": self._seg_times(L)}
                                 for L, r in rs]
        res["scope"] = ["min_travel_time_s is the minimum over ALL routes (shortest route at v_max) under "
                        "the stated assumptions; it ignores other observations.",
                        "Without arrived_from, the vehicle may leave the source in any direction; if its "
                        "direction of arrival is known, pass arrived_from (no U-turns), otherwise the minimum "
                        "may be lower than the true one.",
                        f"'routes' lists at most {k} loop-free routes, shortest first; other routes exist "
                        "(omitted when arrived_from or via_junctions is given).",
                        "avoid_junctions excludes the junctions for the whole trip, not for a time window."]
        for key, nt in (("source_note", n1), ("target_note", n2)):
            if nt:
                res[key] = nt
        return res

    def check_path_feasibility(self, event_a: Any, event_b: Any, arrived_from: Any = None,
                               via_junctions: Any = None, avoid_junctions: Any = None) -> dict:
        ea, eb = self._event(event_a, "event_a"), self._event(event_b, "event_b")
        if ea["label"] == eb["label"]:
            raise ToolError("event_a and event_b must differ")
        first, second = (ea, eb) if ea["time"] <= eb["time"] else (eb, ea)
        dt = second["time"] - first["time"]
        prev = self._junction(arrived_from, "arrived_from")[0] if arrived_from is not None else None
        if prev is not None and (prev, first["junction"]) not in self.segments:
            raise ToolError(f"arrived_from: there is no segment {prev}>{first['junction']}")
        via = self._junction_list(via_junctions, "via_junctions")
        avoid = frozenset(self._junction_list(avoid_junctions, "avoid_junctions"))
        a, b = first["junction"], second["junction"]
        lmax = dt * self.vmax + EPS
        lmin = 0.0 if self.stopping else dt * self.vmin - EPS
        verdict, witness, reason, expanded, truncated = None, None, "", 0, False
        if a == b and dt <= EPS and not via:
            verdict, reason = True, "same junction at the same time (no movement needed)"
            witness = [a]
        else:
            # shortest-first over walks without U-turns, pruned by length <= dt * v_max
            stack = [(0.0, (a,), a, prev, 0)]
            while stack:
                d, path, j, p, vi = heapq.heappop(stack)
                expanded += 1
                if expanded > SEARCH_LIMIT:
                    truncated = True
                    break
                if j == b and len(path) > 1 and vi == len(via) and lmin <= d <= lmax:
                    verdict, witness = True, list(path)
                    break
                for k, L in self.out[j]:
                    if k == p or d + L > lmax or (k in avoid and k != b):
                        continue
                    nvi = vi + 1 if vi < len(via) and k == via[vi] else vi
                    heapq.heappush(stack, (d + L, path + (k,), k, j, nvi))
            if verdict is None:
                verdict = "unknown" if truncated else False
        out = {"earlier_event": first, "later_event": second, "elapsed_s": _r(dt),
               "arrived_from": prev, "via_junctions": via, "avoid_junctions": sorted(avoid),
               "feasible": verdict, "check_type": "pairwise (one hypothetical vehicle, these two events only); "
                                                   "not a joint consistency check over all vehicles and records",
               "arrival_direction": self._direction_note(prev, a),
               "assumptions": self._motion()}
        if verdict is True and witness and len(witness) > 1:
            L = sum(self.segments[(x, y)] for x, y in zip(witness, witness[1:]))
            out["example_route"] = witness
            out["example_route_length_m"] = _r(L, 1)
            out["reason"] = (f"route {'>'.join(witness)} ({L:.0f} m) fits {dt:.2f} s: average speed "
                             f"{L / dt:.2f} m/s, within the allowed " +
                             (f"0-{self.vmax:g} m/s (stopping allowed)" if self.stopping
                              else f"{self.vmin:g}-{self.vmax:g} m/s"))
        elif verdict is True:
            out["reason"] = reason
        elif verdict is False:
            out["reason"] = ("exhaustive search: no route without U-turns from {} to {} satisfying the "
                             "constraints has a length in [{:.0f}, {:.0f}] m (what {:.2f} s allows)"
                             .format(a, b, max(lmin, 0), lmax, dt))
        else:
            out["reason"] = f"search limit reached ({SEARCH_LIMIT} partial routes) before a decision: unknown, not infeasible"
        out["scope"] = ["Pairwise check of these two events (or points) under the motion assumptions and the "
                        "given via/avoid constraints only. Other records, including complete logs that show "
                        "no passage, are NOT taken into account; use avoid_junctions to exclude junctions whose "
                        "complete logs you hold show no relevant passage (it applies to the whole interval).",
                        "feasible=true does not mean both events belong to the same vehicle.",
                        "Without arrived_from the vehicle may leave the first junction in any direction."]
        out["search"] = {"partial_routes_expanded": expanded, "limit": SEARCH_LIMIT, "complete": not truncated}
        return out


# ---------------------------------------------------------------- prompt material
TOOL_DOCS = {
    "find_sensors": ('find_sensors(region=null, time_window=null, required_attributes=null): sensors located in a '
                     'region (a region id such as "R_a", {"junctions": [...]}, {"center": <location>, "radius_m": r}, '
                     'or null for the whole area) whose queryable range overlaps time_window [start, end], filtered by '
                     'observable attributes ("plate", "passage_time", "junction"). Metadata only; also shows which '
                     'windows you already hold complete logs for.'),
    "get_sensor_capability": ('get_sensor_capability(sensor_id): what a sensor observes and does not observe, its '
                              'queryable time range, and the complete-log windows you already hold for it.'),
    "get_local_road_graph": ('get_local_road_graph(location, radius_m=150): junctions within radius_m of a location '
                             '(junction id, {"sensor_id": ...} or {"x": .., "y": ..}), the directed segments among '
                             'them with travel-time bounds, and segments crossing the boundary.'),
    "estimate_min_max_travel_time": ('estimate_min_max_travel_time(source, target, arrived_from=null, '
                                     'via_junctions=null, avoid_junctions=null, max_routes=3): minimum travel time '
                                     'over all routes without U-turns, whether a maximum exists, and the shortest '
                                     'loop-free routes with per-route bounds.'),
    "check_path_feasibility": ('check_path_feasibility(event_a, event_b, arrived_from=null, via_junctions=null, '
                               'avoid_junctions=null): whether one vehicle could be at both events (detection record '
                               'ids you hold, or points {"junction": id, "time": s}) under the motion assumptions, '
                               'optionally passing via_junctions in order and never passing avoid_junctions; returns '
                               'true / false / "unknown" with an example route.'),
}


TOOLS_VERSION = 2    # v2 (dev diagnostic): explicit arrival-direction status and pairwise-scope fields;
                     # the computation is unchanged from v1 (runs/stage_b_v1).
PROMPT_VERSION = 2   # v1 (runs/stage_b_smoke): tool list appended after the answer format, which still said
                     # "either a query or your final answer"; the model never called a tool. v2 lists the
                     # tools beside query_observations and adds the tool action to the reply format.
QUERY_ANCHOR = "answer as soon as the evidence determines the answer or when no remaining query could help.\n"
REPLY_ANCHOR = "or your final answer:\n"


def tools_section(condition: str, tool_cap: int = TOOL_CALL_CAP) -> str:
    names = CONDITION_TOOLS[condition]
    if not names:
        return ""
    lines = ["Additional tools (they do not use the query budget; at most %d calls in total per question). "
             "They compute only over the map, the sensor metadata, the stated assumptions and the records you "
             "already have; they never return records you have not retrieved. Each result states its assumptions "
             "and scope." % tool_cap]
    lines += ["- " + TOOL_DOCS[n] for n in names]
    return "\n".join(lines) + "\n"


def system_with_tools(agent_system: str, condition: str, tool_cap: int = TOOL_CALL_CAP) -> str:
    """The Stage A agent system prompt plus, for B1/B2, the tool list (after the query tool) and the
    tool-call action (in the reply format). Nothing else changes."""
    if not CONDITION_TOOLS[condition]:
        return agent_system
    assert agent_system.count(QUERY_ANCHOR) == 1 and agent_system.count(REPLY_ANCHOR) == 1
    s = agent_system.replace(QUERY_ANCHOR, QUERY_ANCHOR + tools_section(condition, tool_cap))
    return s.replace(REPLY_ANCHOR, 'or a tool call:\n{"action": "tool", "tool": "<tool name>", "arguments": '
                                   '{<argument name>: <value>, ...}, "reason": "<what you want to learn>"}\n'
                     + REPLY_ANCHOR)


def tool_schemas(condition: str) -> list:
    return [{"name": n, "doc": TOOL_DOCS[n]} for n in CONDITION_TOOLS[condition]]
