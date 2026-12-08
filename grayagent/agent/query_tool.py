"""Historical-observation query tool (query_observations).

The only tool is ``query_observations(sensor_id, start_time, end_time)``. It
reads the scenario's stored sensor records (initial + queryable) and returns
those in the window plus a ``log_coverage`` record for the window. It never
touches ground truth trajectories.
"""

from __future__ import annotations

import math



class QueryTool:
    def __init__(self, scn: dict) -> None:
        self.scn = scn
        self.prefix = scn["scenario_id"].split("_")[0]
        self.sensors = {s["sensor_id"]: s for s in scn["context"]["sensors"]}
        self.records = [o for o in scn["initial_observations"] + scn["queryable_observations"]
                        if o["type"] != "log_coverage"]

    def __call__(self, sensor_id, start_time, end_time) -> dict:
        s = self.sensors.get(sensor_id)
        if s is None:
            return {"error": f"unknown sensor_id {sensor_id!r}", "records": []}
        try:
            t0, t1 = float(start_time), float(end_time)
        except (TypeError, ValueError):
            return {"error": "start_time and end_time must be numbers", "records": []}
        lo, hi = s["queryable_time_range"]
        t0, t1 = max(t0, lo), min(t1, hi)
        if not (math.isfinite(t0) and math.isfinite(t1)) or t0 > t1:
            return {"error": f"window outside queryable range {s['queryable_time_range']}",
                    "records": []}
        recs = sorted((o for o in self.records
                       if o["sensor_id"] == sensor_id and t0 <= o["time"] <= t1),
                      key=lambda o: o["time"])
        cov = {"obs_id": f"{self.prefix}-QC-{sensor_id}-{t0:g}-{t1:g}", "type": "log_coverage",
               "sensor_id": sensor_id, "junction": s["junction"], "start": t0, "end": t1,
               "detection_ids": [o["obs_id"] for o in recs],
               "statement": (f"{sensor_id} log is complete for [{t0:g}, {t1:g}] s: every vehicle "
                             f"passage through {s['junction']} in this window produced a detection "
                             f"record; there are {len(recs)} such record(s)"
                             + (f" ({', '.join(o['obs_id'] for o in recs)})." if recs else "."))}
        return {"records": [dict(o) for o in recs] + [cov]}


def evidence_after(initial: list[dict], results: list[dict]) -> list[dict]:
    """Initial observations plus every record returned by queries (deduplicated)."""
    obs, seen = list(initial), {o["obs_id"] for o in initial}
    for r in results:
        for o in r.get("records", []):
            if o["obs_id"] not in seen:
                seen.add(o["obs_id"])
                obs.append(o)
    return obs
