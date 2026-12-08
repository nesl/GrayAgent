"""Three-layer map view (area / road / sensor) of one scenario, built only from its public context.

Input: context["map"] (junctions, directed segments), context["sensors"] (metadata) and context["motion_assumptions"].
Nothing else is read: no observation record, vehicle, trajectory, log or answer, so no layer can reveal one. The
layers are computed deterministically from the map (no language model, no sampling): the same context always gives
the same areas, ids, ordering and map version.

    area layer    areas (junction membership, counts), directed area links with their gateway segments
    road layer    junctions with coordinates, directed segments with length and travel-time bounds, legal turns
                  (every continuation except the U-turn), boundary segments leaving the view
    sensor layer  sensor id, junction, position, profile, exposed fields, field of view, retention window

Areas are a navigation aid for the map view only. They are not the question regions of a scenario (e.g. R_a).
"""
from __future__ import annotations

import hashlib
import json
import math

AREA_RULE = ("x-columns: junctions whose x coordinates are within 30 m of the previous junction (sorted by x) form "
             "one column; each column is an area, numbered west to east; a column with a single junction joins the "
             "neighbouring column whose mean x is closer")
COLUMN_GAP_M = 30.0
DETAIL = ("junctions", "roads", "roads+turns")
ATTRS_STAGE_A = {"camera": ["passage_time", "junction", "plate"], "motion": ["passage_time", "junction"]}


def partition(junctions: dict) -> dict:
    """Deterministic area partition (AREA_RULE). junctions: {id: {"x", "y"}} -> {area_id: [junction ids]}."""
    order = sorted(junctions, key=lambda j: (junctions[j]["x"], j))
    cols, cur = [], [order[0]]
    for a, b in zip(order, order[1:]):
        if junctions[b]["x"] - junctions[a]["x"] < COLUMN_GAP_M:
            cur.append(b)
        else:
            cols.append(cur)
            cur = [b]
    cols.append(cur)
    mean = lambda c: sum(junctions[j]["x"] for j in c) / len(c)  # noqa: E731
    while len(cols) > 1 and any(len(c) == 1 for c in cols):
        i = next(k for k, c in enumerate(cols) if len(c) == 1)
        nb = [k for k in (i - 1, i + 1) if 0 <= k < len(cols)]
        k = min(nb, key=lambda k: (abs(mean(cols[k]) - mean(cols[i])), k))
        cols[k] = cols[k] + cols[i]
        del cols[i]
    return {f"AR{i}": sorted(c) for i, c in enumerate(cols, 1)}


class HierMap:
    def __init__(self, map_: dict, sensors: list, motion: dict, areas: dict | None = None, name: str = "map"):
        self.J = {j: (float(p["x"]), float(p["y"])) for j, p in map_["junctions"].items()}
        self.S = {(s["from"], s["to"]): float(s["length_m"]) for s in map_["segments"]}
        self.out = {j: sorted(b for (a, b) in self.S if a == j) for j in self.J}
        self.inc = {j: sorted(a for (a, b) in self.S if b == j) for j in self.J}
        self.sensors = sorted(sensors, key=lambda s: s["sensor_id"])
        self.vmax = float(motion["v_max_mps"])
        self.vmin = None if motion.get("stopping_allowed") else float(motion["v_min_mps_while_moving"])
        self.areas = areas or partition(map_["junctions"])
        self.area_of = {j: a for a, js in self.areas.items() for j in js}
        assert set(self.area_of) == set(self.J), "every junction must be in exactly one area"
        canon = json.dumps({"junctions": sorted((j, x, y) for j, (x, y) in self.J.items()),
                            "segments": sorted((a, b, L) for (a, b), L in self.S.items()),
                            "areas": self.areas, "sensors": [self._sensor_row(s) for s in self.sensors]},
                           sort_keys=True)
        self.version = f"{name}@{hashlib.sha256(canon.encode()).hexdigest()[:10]}"

    # ------------------------------------------------------------------ helpers
    def _times(self, L: float) -> dict:
        return {"min_s": round(L / self.vmax, 2),
                "max_s": "unbounded (stopping allowed)" if self.vmin is None else round(L / self.vmin, 2)}

    @staticmethod
    def _sensor_row(s: dict) -> dict:
        prof = s.get("profile")
        if prof:
            from grayagent.benchmark.hetero import obsgen as OG
            exposed, fov = ["time", "zone"] + OG.exposed(prof), OG.fov(prof)
        else:
            exposed, fov = ATTRS_STAGE_A[s["kind"]], {"approach_m": 0, "departure_m": 0}
        return {"sensor_id": s["sensor_id"], "junction": s["junction"], "position": s["position"],
                "profile": prof or s["kind"], "exposed_fields": exposed, "fov_m": fov,
                "queryable_time_range": s["queryable_time_range"]}

    def _seg(self, a: str, b: str) -> dict:
        L = self.S[(a, b)]
        return {"segment_id": f"{a}>{b}", "from": a, "to": b, "length_m": L, "travel_time_s": self._times(L)}

    # ------------------------------------------------------------------ area layer
    def area_links(self) -> list:
        links = {}
        for (a, b) in sorted(self.S):
            fa, fb = self.area_of[a], self.area_of[b]
            if fa != fb:
                links.setdefault((fa, fb), []).append(f"{a}>{b}")
        return [{"from_area": fa, "to_area": fb, "gateway_segments": segs} for (fa, fb), segs in sorted(links.items())]

    def overview(self) -> dict:
        areas = []
        for aid, js in self.areas.items():
            xs, ys = [self.J[j][0] for j in js], [self.J[j][1] for j in js]
            prof = {}
            for s in self.sensors:
                if self.area_of[s["junction"]] == aid:
                    p = s.get("profile") or s["kind"]
                    prof[p] = prof.get(p, 0) + 1
            areas.append({"area_id": aid, "junctions": js, "n_junctions": len(js),
                          "n_internal_segments": sum(1 for (a, b) in self.S if a in js and b in js),
                          "n_sensors_by_profile": dict(sorted(prof.items())),
                          "x_range_m": [round(min(xs)), round(max(xs))], "y_range_m": [round(min(ys)), round(max(ys))]})
        return {"map_version": self.version, "layer": "area", "area_rule": AREA_RULE, "areas": areas,
                "area_links": self.area_links(),
                "complete": {"area_layer": True, "road_layer": False, "sensor_layer": False},
                "omitted": ["junction coordinates", "segments inside areas and all segment lengths",
                            "legal turns", "sensor ids, positions, exposed fields, fields of view and retention windows"],
                "how_to_expand": "get_local_road_graph(area_id=..., detail_level='junctions'|'roads'|'roads+turns', "
                                 "include_sensors=true|false); find_sensors(region={'area_id': ...})",
                "scope": ["Built from the map and sensor metadata only: it contains no observation record, vehicle or "
                          "answer.",
                          "An area link lists the directed boundary segments from one area into another. It does not "
                          "mean that every entry of an area connects to every exit inside it, nor that a crossing fits "
                          "any time window; expand the areas to check routes and travel times.",
                          "Areas are a map-navigation aid. They are not the question regions of the scenario."]}

    # ------------------------------------------------------------------ road + sensor layers
    def view(self, junctions: set, detail: str, include_sensors: bool, complete: bool, request: dict) -> dict:
        if detail not in DETAIL:
            raise ValueError(f"detail_level must be one of {list(DETAIL)}")
        js = sorted(junctions)
        out = {"map_version": self.version, "request": request,
               "coverage": {"areas": sorted({self.area_of[j] for j in js}), "junctions": js},
               "complete": complete, "truncated": False,
               "junctions": [{"junction": j, "x": self.J[j][0], "y": self.J[j][1], "area": self.area_of[j]}
                             for j in js]}
        omitted = []
        if detail in ("roads", "roads+turns"):
            out["segments_inside"] = [self._seg(a, b) for (a, b) in sorted(self.S) if a in junctions and b in junctions]
            out["boundary_segments"] = [
                dict(self._seg(a, b), direction="leaving" if a in junctions else "entering",
                     outside_end=b if a in junctions else a, outside_area=self.area_of[b if a in junctions else a])
                for (a, b) in sorted(self.S) if (a in junctions) != (b in junctions)]
        else:
            omitted.append("segments and lengths (detail_level='roads')")
        if detail == "roads+turns":
            out["legal_turns"] = [{"arriving_on": f"{p}>{j}", "may_continue_on": [f"{j}>{k}" for k in self.out[j] if k != p]}
                                  for j in js for p in self.inc[j]]
        else:
            omitted.append("legal turns (detail_level='roads+turns'; rule: any continuation except a U-turn)")
        if include_sensors:
            out["sensors"] = [self._sensor_row(s) for s in self.sensors if s["junction"] in junctions]
            out["junctions_without_sensor"] = [j for j in js if not any(s["junction"] == j for s in self.sensors)]
        else:
            omitted.append("sensors (include_sensors=true)")
        out["omitted"] = omitted
        out["scope"] = ((["The view lists every junction of the requested areas; segments are not shown at this "
                          "detail level (see omitted)."] if detail == "junctions" else
                         ["The view lists every junction and segment of the requested areas at this detail level. "
                          "Roads outside these areas are shown only as boundary segments."]) if complete else
                        ["Only junctions within the requested radius are listed. Roads and junctions beyond it are not "
                         "shown; their absence here does not mean they do not exist."]) + [
            "Map and sensor metadata only: no observation record, vehicle or answer."]
        return out

    def area_view(self, area_ids, detail: str = "roads", include_sensors: bool = False) -> dict:
        ids = [area_ids] if isinstance(area_ids, str) else list(area_ids)
        bad = [a for a in ids if a not in self.areas]
        if bad:
            raise ValueError(f"unknown area_id {bad}; areas: {sorted(self.areas)}")
        js = {j for a in ids for j in self.areas[a]}
        return self.view(js, detail, include_sensors, True,
                         {"area_id": ids, "detail_level": detail, "include_sensors": include_sensors})

    def radius_view(self, center: str, radius_m: float, detail: str, include_sensors: bool) -> dict:
        cx, cy = self.J[center]
        js = {j for j, (x, y) in self.J.items() if math.hypot(x - cx, y - cy) <= radius_m + 1e-6}
        complete = js == {j for a in {self.area_of[j] for j in js} for j in self.areas[a]}
        return self.view(js, detail, include_sensors, complete,
                         {"location": center, "radius_m": radius_m, "detail_level": detail,
                          "include_sensors": include_sensors})
