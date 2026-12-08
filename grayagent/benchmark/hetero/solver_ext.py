"""Exact feasibility solver for heterogeneous records: a subclass of the unchanged stqa.world.Solver.

What the new fields do:
* plate: a record with a plate can only be produced by that vehicle (identity; the earliest one is the anchor).
* colour / vehicle_type: a record without a plate can only be produced by a vehicle whose public colour and type
  match the fields the record carries (attribute-filtered anonymous record; still explained exactly once jointly).
* entry_direction X: the passage it is assigned to must be reached from X (previous junction of the walk);
  exit_direction Y: the next junction of the walk must be Y. The history before a vehicle's anchor is not modelled,
  so an entry direction on an anchor record cannot be checked: it is recorded in `unsupported` (never silently used).
* complete logs are per sensor: every passage inside a covered window must match a record of THAT sensor at that time
  whose plate / colour / type fit the vehicle; its direction fields must fit the walk (checked at assignment).
* speeds: not used for feasibility (under the public motion assumptions a local speed does not constrain the segment
  traversal time); see speed_values() for the record-level speed comparison and verify_ext for the range check.
Scope: at most one sensor per junction (as in Stage A); no vehicle without a plate-bearing record (free vehicles
are handled only for attribute-compatible anonymous records).
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Optional

from grayagent.benchmark.stqa import stage_a as SA
from grayagent.benchmark.stqa.world import EPS; from grayagent.benchmark.stqa.world import INF; from grayagent.benchmark.stqa.world import Evidence; from grayagent.benchmark.stqa.world import FreeVehicle; from grayagent.benchmark.stqa.world import SearchTruncated; from grayagent.benchmark.stqa.world import Solver; from grayagent.benchmark.stqa.world import VehicleHyp; from grayagent.benchmark.stqa.world import _Stop; from grayagent.benchmark.stqa.world import complement; from grayagent.benchmark.stqa.world import ge; from grayagent.benchmark.stqa.world import inter; from grayagent.benchmark.stqa.world import le; from grayagent.benchmark.stqa.world import norm

DET_TYPES = ("detection", "camera_detection", "motion_detection")


@dataclass
class EvidenceExt(Evidence):
    registry: dict = field(default_factory=dict)        # vehicle -> {plate, color, vehicle_type}

    def detections(self) -> list[dict]:
        return [o for o in self.observations if o["type"] in DET_TYPES]

    def anchor(self, vehicle: str) -> Optional[dict]:
        plate = self.vehicles[vehicle]
        recs = [o for o in self.detections() if o.get("plate") == plate]
        return min(recs, key=lambda o: (o["time"], o["obs_id"])) if recs else None


def attr_ok(o: dict, v: str, registry: dict) -> bool:
    reg = registry[v]
    if "plate" in o and o["plate"] != reg["plate"]:
        return False
    return all(o[k] == reg[k] for k in ("color", "vehicle_type") if k in o)


class SolverExt(Solver):
    def __init__(self, gmap, motion, evidence: EvidenceExt, t_now: float, sensors: dict,
                 limits: Optional[dict] = None) -> None:
        self.unsupported: list[str] = []
        super().__init__(gmap, motion, evidence, t_now, sensors, limits)

    # ------------------------------------------------------------ constraints --
    def _build_constraints(self) -> None:
        det = self.ev.detections()
        self.det_by_id = {o["obs_id"]: o for o in det}
        self.windows = {}                    # (junction, sensor_id) -> covered windows
        for c in self.ev.coverage():
            self.windows.setdefault((c["junction"], c["sensor_id"]), []).append((c["start"], c["end"]))
        self.motion_ids = frozenset(o["obs_id"] for o in det if "plate" not in o)
        per_j = {}
        for s, d in self.sensors.items():
            per_j.setdefault(d["junction"], []).append(s)
        assert all(len(v) == 1 for v in per_j.values()), "scope: at most one sensor per junction"

    def _records_at(self, j: str, vehicle: str) -> list[dict]:
        out = [o for o in self.det_by_id.values() if o["junction"] == j and attr_ok(o, vehicle, self.ev.registry)
               and self._time_ok(j, vehicle, o["time"], exclude=o)]
        return sorted(out, key=lambda o: (o["time"], o["obs_id"]))

    def _time_ok(self, j: str, vehicle: str, t: float, exclude: dict) -> bool:
        for (jj, sid), wins in self.windows.items():
            if jj != j:
                continue
            for lo, hi in wins:
                if lo - EPS <= t <= hi + EPS and not any(
                        o["sensor_id"] == sid and abs(o["time"] - t) < EPS and attr_ok(o, vehicle, self.ev.registry)
                        for o in self.det_by_id.values()):
                    return False
        return True

    def free_set(self, j: str):
        wins = [w for (jj, _), ws in self.windows.items() if jj == j for w in ws]
        return complement(wins)

    # ------------------------------------------------------------ enumeration --
    def _dir_ok(self, walk: tuple, k: int, o: Optional[dict]) -> bool:
        if o is None:
            return True
        e, x = o.get("entry_direction"), o.get("exit_direction")
        if e is not None:
            if k == 0:
                msg = f"{o['obs_id']}: entry_direction on an anchor record cannot be checked (history before the anchor is not modelled)"
                if msg not in self.unsupported:
                    self.unsupported.append(msg)
            elif walk[k - 1] != e:
                return False
        if x is not None and (k + 1 >= len(walk) or walk[k + 1] != x):
            return False
        return True

    def _enumerate(self, vehicle: str) -> list[VehicleHyp]:
        anchor = self.ev.anchor(vehicle)
        plate = self.ev.vehicles[vehicle]
        must = {o["obs_id"] for o in self.det_by_id.values() if o.get("plate") == plate}
        hyps = []
        try:
            self._enumerate_into(vehicle, anchor, must, hyps)
        except _Stop:
            pass
        return hyps

    def _enumerate_into(self, vehicle, anchor, must, hyps) -> None:
        """stqa.world.Solver._enumerate_into with direction-filtered record options."""
        for walk in self._walks(vehicle):
            if not self._dir_ok(walk, 0, anchor):
                continue
            base = self._walk_unary(vehicle, walk)
            if self._fb(walk, base) is None:
                continue
            options = [[anchor]]
            for k in range(1, len(walk) - 1):
                recs = [o for o in self._records_at(walk[k], vehicle) if self._dir_ok(walk, k, o)]
                options.append([None] + recs)
            options.append([None])
            for choice in itertools.product(*options):
                ids = [c["obs_id"] for c in choice if c is not None]
                if len(ids) != len(set(ids)) or not must <= set(ids):
                    continue
                un = []
                for k, c in enumerate(choice):
                    if c is None:
                        un.append(inter(base[k], self.free_set(walk[k])))
                    else:
                        un.append(inter(base[k], ((c["time"], c["time"]),)))
                doms = self._fb(walk, un)
                if doms is None:
                    continue
                assign = {k: c["obs_id"] for k, c in enumerate(choice) if c is not None}
                self._tick("hyp")
                hyps.append(VehicleHyp(vehicle, walk, assign, doms, frozenset(set(ids) & self.motion_ids)))

    def _joint(self) -> None:
        """stqa.world.Solver._joint; a vehicle without any plate record may explain only anonymous records whose
        colour/type fit it (its route is otherwise unconstrained)."""
        vs = list(self.ev.vehicles)
        comp = {v: sorted(i for i in self.motion_ids if attr_ok(self.det_by_id[i], v, self.ev.registry)) for v in vs}
        keys = {}
        for v in vs:
            if v in self.free:
                keys[v] = [frozenset(c) for r in range(len(comp[v]) + 1) for c in itertools.combinations(comp[v], r)]
            else:
                keys[v] = sorted({h.motion_ids for h in self.hyps[v]}, key=sorted)
        self.joint_keys = []
        for combo in itertools.product(*(keys[v] for v in vs)):
            union: set = set()
            ok = True
            for k in combo:
                if union & k:
                    ok = False
                    break
                union |= k
            if ok and union == set(self.motion_ids):
                self.joint_keys.append(dict(zip(vs, combo)))
        if not self.joint_keys:
            if self.truncated:
                raise SearchTruncated("search limit reached; no joint hypothesis found")
            raise ValueError("evidence is inconsistent with the stated assumptions")
        valid = {v: {jk[v] for jk in self.joint_keys} for v in vs}
        for v in vs:
            self.hyps[v] = [h for h in self.hyps[v] if h.motion_ids in valid[v]]

    # --------------------------------------------------------------- queries --
    def first_passage_options(self, h: VehicleHyp, j: str, t0: float, t1: float):
        """(walk index of h's first passage through j in [t0, t1], or None if none, restriction)."""
        idx = [k for k, jj in enumerate(h.walk[:-1]) if jj == j]
        for k in idx:
            ex = {k: ((t0, t1),)}
            ex.update({kk: le(t0 - 1e-3) for kk in idx if kk < k})
            if self.restrict(h, ex) is not None:
                yield k, ex
        outside = norm([(-INF, t0 - 1e-3), (t1 + 1e-3, INF)])
        ex = {k: outside for k in idx}
        if self.restrict(h, ex) is not None:
            yield None, ex

    def speed_compare(self, a: str, b: str, j: str, t0: float, t1: float, field_name: str = "entry_speed") -> dict:
        """Values of 'which of a, b had the higher <field_name> at its first passage through j in [t0, t1]'
        ('a' / 'b' / 'equal' / 'not_both'), each with a witness. A passage that is not assigned to a held record
        carrying the field has an unknown speed anywhere in the motion range, so both orders stay possible."""
        if a in self.free or b in self.free:
            raise FreeVehicle(a if a in self.free else b)
        lo_v = self.mo.v_min if self.mo.v_min > 0 else 0.0
        vals: dict = {}

        def speed(h, k):
            if k is None:
                return None
            o = self.det_by_id.get(h.assign.get(k, ""))
            return o.get(field_name) if o is not None else None

        for jk in self.joint_keys:
            for ha in self.hyps_for_key(a, jk[a]):
                for ka, exa in self.first_passage_options(ha, j, t0, t1):
                    for hb in self.hyps_for_key(b, jk[b]):
                        for kb, exb in self.first_passage_options(hb, j, t0, t1):
                            if ka is None or kb is None:
                                cands = ["not_both"]
                            else:
                                sa, sb = speed(ha, ka), speed(hb, kb)
                                ra = (sa, sa) if sa is not None else (lo_v, self.mo.v_max)
                                rb = (sb, sb) if sb is not None else (lo_v, self.mo.v_max)
                                cands = []
                                if ra[1] > rb[0] + EPS:
                                    cands.append(a)
                                if rb[1] > ra[0] + EPS:
                                    cands.append(b)
                                if sa is not None and sb is not None and abs(sa - sb) <= EPS:
                                    cands.append("equal")
                            for val in cands:
                                if val not in vals:
                                    vals[val] = self._witness(jk, {a: (ha, exa), b: (hb, exb)})
        return vals


def make_solver(scn: dict, observations: list, limits: Optional[dict] = None) -> SolverExt:
    ctx = scn["context"]
    sensors = {s["sensor_id"]: {"kind": s["profile"], "junction": s["junction"]} for s in ctx["sensors"]}
    reg = {v: d for v, d in ctx["vehicles"].items()}
    ev = EvidenceExt(observations, {v: d["plate"] for v, d in reg.items()}, reg)
    return SolverExt(SA.gridmap(ctx["map"]), SA.motion_of(ctx), ev, ctx["t_now"], sensors, limits=limits)
