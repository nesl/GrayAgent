"""Exact evidence-feasibility solver for the junction-level study area.

Given a map, explicit motion assumptions and a list of *available*
observations, it enumerates every trajectory hypothesis consistent with them
and answers spatiotemporal predicates by checking which answer values are
attainable. This is what produces ``evidence_supported_answer`` — it never
reads ground truth.

Model (all stated to the LLM verbatim in the prompt, see ``scenarios.py``):

* A vehicle is a point moving along directed segments; junctions are points
  (zero traversal time). U-turns are not allowed (no J1>J2>J1).
* Speed on a segment is in [v_min, v_max]; v_min = 0 when stopping is allowed,
  so segment traversal time is in [L/v_max, L/v_min] (inf if v_min = 0).
* Each vehicle is analysed from its *anchor* — its earliest identity-resolved
  (camera) observation in the available evidence — up to ``t_now``.
* Closed world: the listed vehicles are the only vehicles in the study area,
  and they stay inside it.
* Sensors sit at junctions and register every passage (noise-free, exact
  timestamps). A camera reads the plate; a motion sensor reports only that
  some vehicle passed. A ``log_coverage`` observation states the sensor's log
  is complete over a window: every passage in it has a detection record.
  A single detection record without coverage says nothing about other times.

A trajectory hypothesis for one vehicle is a junction walk j0..j_{n+1} (the
last segment still in progress at t_now) plus an assignment of walk visits to
detection records. Arrival-time domains are unions of closed intervals,
propagated forward and backward along the chain; for chain-structured
difference constraints this gives exact marginals.
"""

from __future__ import annotations

import itertools
import math
import time
from dataclasses import dataclass, field
from typing import Iterable, Optional

INF = math.inf
EPS = 1e-6

# --------------------------------------------------------------- intervals --
Intervals = tuple  # tuple[tuple[float, float], ...], sorted, disjoint, closed


def norm(ivs: Iterable[tuple[float, float]]) -> Intervals:
    ivs = sorted((lo, hi) for lo, hi in ivs if lo <= hi + EPS)
    out: list[list[float]] = []
    for lo, hi in ivs:
        if out and lo <= out[-1][1] + EPS:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return tuple((a, b) for a, b in out)


def inter(a: Intervals, b: Intervals) -> Intervals:
    out = []
    for lo1, hi1 in a:
        for lo2, hi2 in b:
            lo, hi = max(lo1, lo2), min(hi1, hi2)
            if lo <= hi + EPS:
                out.append((lo, max(lo, hi)))
    return norm(out)


def shift(a: Intervals, dlo: float, dhi: float) -> Intervals:
    return norm((lo + dlo, hi + dhi) for lo, hi in a)


def complement(windows: Iterable[tuple[float, float]], gap: float = 1e-3) -> Intervals:
    """Complement of closed windows. The result is shrunk by `gap` at each
    window edge so that a passage exactly on a covered boundary counts as
    covered (it would have been logged)."""
    out, cur = [], -INF
    for lo, hi in norm(windows):
        if lo - gap > cur:
            out.append((cur, lo - gap))
        cur = max(cur, hi + gap)
    out.append((cur, INF))
    return norm(out)


ALL: Intervals = ((-INF, INF),)


def le(t: float) -> Intervals:
    return ((-INF, t),)


def ge(t: float) -> Intervals:
    return ((t, INF),)


# --------------------------------------------------------------------- map --
@dataclass
class GridMap:
    junctions: dict[str, tuple[float, float]]
    segments: dict[str, tuple[str, str, float]]  # id -> (from, to, length)

    @classmethod
    def from_json(cls, data: dict) -> "GridMap":
        return cls(
            {k: (v["x"], v["y"]) for k, v in data["junctions"].items()},
            {s["segment_id"]: (s["from"], s["to"], float(s["length_m"]))
             for s in data["segments"]},
        )

    def out(self, j: str) -> list[tuple[str, str, float]]:
        return sorted((sid, b, L) for sid, (a, b, L) in self.segments.items() if a == j)

    def seg_id(self, a: str, b: str) -> str:
        return f"{a}>{b}"

    def dist(self, a: str, b: str) -> float:
        (xa, ya), (xb, yb) = self.junctions[a], self.junctions[b]
        return math.hypot(xa - xb, ya - yb)


@dataclass
class Motion:
    v_max: float
    v_min: float  # 0 => stopping allowed
    allow_uturn: bool = False

    def bounds(self, L: float) -> tuple[float, float]:
        return L / self.v_max, (L / self.v_min if self.v_min > 0 else INF)


# -------------------------------------------------------------- evidence --
@dataclass
class Evidence:
    """Observations as plain dicts (the same records shown to the model)."""

    observations: list[dict]
    vehicles: dict[str, str]  # vehicle name -> plate

    def detections(self) -> list[dict]:
        return [o for o in self.observations
                if o["type"] in ("camera_detection", "motion_detection")]

    def coverage(self) -> list[dict]:
        return [o for o in self.observations if o["type"] == "log_coverage"]

    def anchor(self, vehicle: str) -> Optional[dict]:
        plate = self.vehicles[vehicle]
        cams = [o for o in self.detections()
                if o["type"] == "camera_detection" and o["plate"] == plate]
        return min(cams, key=lambda o: (o["time"], o["obs_id"])) if cams else None


class FreeVehicle(ValueError):
    """The question concerns a vehicle the evidence never identifies."""


class SearchTruncated(RuntimeError):
    """A search limit was reached before the joint feasible set could be
    established; this is NOT evidence that the records are inconsistent."""


class _Stop(Exception):
    """Internal: a search limit was reached (see Solver(limits=...))."""


@dataclass
class VehicleHyp:
    vehicle: str
    walk: tuple[str, ...]
    assign: dict[int, str]          # walk index -> obs_id explained
    doms: tuple[Intervals, ...]     # FB-consistent arrival domains
    motion_ids: frozenset = field(default_factory=frozenset)


class Solver:
    """`limits` (optional; Stage A): {"max_walks", "max_hyps", "max_seconds"}.
    When one is reached the enumeration stops early and `truncated` is set:
    the hypotheses found are still exact (each yields a valid witness), but
    the feasible set may be incomplete, so a truncated solver must never be
    used to claim that a value is impossible. Without limits the behaviour
    is unchanged."""

    def __init__(self, gmap: GridMap, motion: Motion, evidence: Evidence,
                 t_now: float, sensors: dict[str, dict], limits: Optional[dict] = None) -> None:
        self.m, self.mo, self.ev, self.t_now = gmap, motion, evidence, t_now
        self.sensors = sensors
        self.limits = limits or {}
        self.truncated = False
        self.n_walks = self.n_hyps = 0
        self._t0 = time.monotonic()
        self._build_constraints()
        self.hyps: dict[str, list[VehicleHyp]] = {}
        # A vehicle with no camera sighting in the evidence is unconstrained:
        # it may be anywhere and may explain any subset of motion records.
        self.free = {v for v in evidence.vehicles if evidence.anchor(v) is None}
        for v in evidence.vehicles:
            self.hyps[v] = [] if v in self.free else self._enumerate(v)
        self._joint()

    # ----------------------------------------------------- constraints --
    def _build_constraints(self) -> None:
        det = self.ev.detections()
        self.det_by_id = {o["obs_id"]: o for o in det}
        self.windows: dict[tuple[str, str], list[tuple[float, float]]] = {}
        # (junction, sensor kind) -> covered windows
        for c in self.ev.coverage():
            kind = self.sensors[c["sensor_id"]]["kind"]
            self.windows.setdefault((c["junction"], kind), []).append((c["start"], c["end"]))
        self.motion_ids = frozenset(o["obs_id"] for o in det if o["type"] == "motion_detection")

    def _records_at(self, j: str, vehicle: str) -> list[dict]:
        """Detection records at j that this vehicle could have produced."""
        plate = self.ev.vehicles[vehicle]
        out = []
        for o in self.det_by_id.values():
            if o["junction"] != j:
                continue
            if o["type"] == "camera_detection" and o["plate"] != plate:
                continue
            if not self._time_ok(j, vehicle, o["time"], exclude=o):
                continue
            out.append(o)
        return sorted(out, key=lambda o: (o["time"], o["obs_id"]))

    def _time_ok(self, j: str, vehicle: str, t: float, exclude: dict) -> bool:
        """Would a passage of `vehicle` at (j, t) be consistent with every
        complete log at j? It must appear in each covering sensor's records."""
        plate = self.ev.vehicles[vehicle]
        for kind in ("camera", "motion"):
            for lo, hi in self.windows.get((j, kind), []):
                if lo - EPS <= t <= hi + EPS:
                    if not any(
                        o["junction"] == j and abs(o["time"] - t) < EPS
                        and self.sensors[o["sensor_id"]]["kind"] == kind
                        and (kind == "motion" or o["plate"] == plate)
                        for o in self.det_by_id.values()
                    ):
                        return False
        return True

    def free_set(self, j: str) -> Intervals:
        """Times at j not covered by any complete log."""
        wins = self.windows.get((j, "camera"), []) + self.windows.get((j, "motion"), [])
        return complement(wins)

    def allowed_any(self, j: str) -> Intervals:
        pts = [(o["time"], o["time"]) for o in self.det_by_id.values() if o["junction"] == j]
        return norm(list(self.free_set(j)) + pts)

    def allowed(self, j: str, vehicle: str) -> Intervals:
        pts = [(o["time"], o["time"]) for o in self._records_at(j, vehicle)]
        return norm(list(self.free_set(j)) + pts)

    # ------------------------------------------------------ propagation --
    def _fb(self, walk: tuple[str, ...], unary: list[Intervals]) -> Optional[tuple]:
        n = len(walk)
        doms = list(unary)
        for k in range(1, n):
            lo, hi = self.mo.bounds(self.m.segments[self.m.seg_id(walk[k - 1], walk[k])][2])
            doms[k] = inter(doms[k], shift(doms[k - 1], lo, hi))
            if not doms[k]:
                return None
        for k in range(n - 2, -1, -1):
            lo, hi = self.mo.bounds(self.m.segments[self.m.seg_id(walk[k], walk[k + 1])][2])
            doms[k] = inter(doms[k], shift(doms[k + 1], -hi, -lo))
            if not doms[k]:
                return None
        return tuple(doms)

    def _walk_unary(self, vehicle: str, walk: tuple[str, ...]) -> list[Intervals]:
        a = self.ev.anchor(vehicle)
        un = [((a["time"], a["time"]),)]
        for k in range(1, len(walk)):
            dom = self.allowed(walk[k], vehicle)
            if k < len(walk) - 1:
                dom = inter(dom, le(self.t_now))
            else:
                dom = inter(dom, ge(self.t_now))  # last segment in progress at t_now
            un.append(dom)
        return un

    # ------------------------------------------------------ enumeration --
    def _tick(self, kind: str) -> None:
        """Count one walk / hypothesis; stop the search when a limit is hit."""
        if not self.limits:
            return
        lim = self.limits
        if kind == "walk":
            self.n_walks += 1
            over = self.n_walks > lim.get("max_walks", INF)
        else:
            self.n_hyps += 1
            over = self.n_hyps > lim.get("max_hyps", INF)
        if over or time.monotonic() - self._t0 > lim.get("max_seconds", INF):
            self.truncated = True
            raise _Stop

    def _walks(self, vehicle: str) -> list[tuple[str, ...]]:
        a = self.ev.anchor(vehicle)
        if a is None:
            raise ValueError(f"vehicle {vehicle} has no identity-resolved observation")
        out = []

        def rec(walk: tuple[str, ...], dom_last: Intervals) -> None:
            for sid, nxt, L in self.m.out(walk[-1]):
                if not self.mo.allow_uturn and len(walk) >= 2 and nxt == walk[-2]:
                    continue
                lo, hi = self.mo.bounds(L)
                reach = shift(dom_last, lo, hi)
                allow = self.allowed(nxt, vehicle)
                if inter(inter(reach, allow), ge(self.t_now)):
                    self._tick("walk")
                    out.append(walk + (nxt,))
                before = inter(inter(reach, allow), le(self.t_now))
                if before:
                    rec(walk + (nxt,), before)

        try:
            rec((a["junction"],), ((a["time"], a["time"]),))
        except _Stop:
            pass
        return out

    def _enumerate(self, vehicle: str) -> list[VehicleHyp]:
        anchor = self.ev.anchor(vehicle)
        plate = self.ev.vehicles[vehicle]
        must = {o["obs_id"] for o in self.det_by_id.values()
                if o["type"] == "camera_detection" and o["plate"] == plate}
        hyps = []
        try:
            self._enumerate_into(vehicle, anchor, must, hyps)
        except _Stop:
            pass
        return hyps

    def _enumerate_into(self, vehicle, anchor, must, hyps) -> None:
        for walk in self._walks(vehicle):
            base = self._walk_unary(vehicle, walk)
            if self._fb(walk, base) is None:
                continue
            options: list[list[Optional[dict]]] = [[anchor]]
            for k in range(1, len(walk) - 1):
                recs = self._records_at(walk[k], vehicle)
                options.append([None] + recs)
            options.append([None])
            for choice in itertools.product(*options):
                ids = [c["obs_id"] for c in choice if c is not None]
                if len(ids) != len(set(ids)):
                    continue
                if not must <= set(ids):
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
                hyps.append(VehicleHyp(vehicle, walk, assign, doms,
                                       frozenset(set(ids) & self.motion_ids)))

    def _joint(self) -> None:
        """Keep only per-vehicle hypotheses that combine into a joint
        hypothesis explaining every motion record exactly once."""
        vs = list(self.ev.vehicles)
        subsets = [frozenset(c) for r in range(len(self.motion_ids) + 1)
                   for c in itertools.combinations(sorted(self.motion_ids), r)]
        keys = {v: (subsets if v in self.free else
                    sorted({h.motion_ids for h in self.hyps[v]}, key=sorted)) for v in vs}
        self.joint_keys: list[dict[str, frozenset]] = []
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

    # --------------------------------------------------------- helpers --
    def restrict(self, h: VehicleHyp, extra: dict[int, Intervals]) -> Optional[tuple]:
        un = [inter(d, extra.get(k, ALL)) for k, d in enumerate(h.doms)]
        return self._fb(h.walk, un)

    def hyps_for_key(self, v: str, key: frozenset) -> list[VehicleHyp]:
        return [h for h in self.hyps[v] if h.motion_ids == key]

    # --------------------------------------------------------- queries --
    # Each query returns {answer value: witness}, where a witness is one
    # concrete joint trajectory (all vehicles) realising that value.
    def _witness(self, jk: dict, picks: dict[str, tuple]) -> dict:
        out = {}
        for v, key in jk.items():
            if v in self.free:
                out[v] = "unconstrained (no camera sighting in the evidence)"
                continue
            if v in picks:
                h, extra = picks[v]
            else:
                h, extra = self.hyps_for_key(v, key)[0], {}
            out[v] = self.concretize(h, extra)
        return out

    def _per_vehicle(self, v: str, fn) -> dict:
        """fn(h) -> iterable of (value, extra restriction); first witness wins."""
        if v in self.free:
            raise FreeVehicle(v)
        vals: dict = {}
        for jk in self.joint_keys:
            for h in self.hyps_for_key(v, jk[v]):
                for val, extra in fn(h):
                    if val not in vals:
                        vals[val] = self._witness(jk, {v: (h, extra)})
        return vals

    def segments_at(self, v: str, t: float) -> dict:
        def fn(h):
            for k in range(len(h.walk) - 1):
                ex = {k: le(t), k + 1: ge(t)}
                if self.restrict(h, ex) is not None:
                    yield self.m.seg_id(h.walk[k], h.walk[k + 1]), ex
        return self._per_vehicle(v, fn)

    def visits(self, v: str, junctions: set[str], t0: float, t1: float) -> dict:
        """Truth values of 'v is at a junction in `junctions` at some time in [t0, t1]'."""
        if v in self.free:
            # Unidentified vehicle: it may avoid the junctions; it may visit
            # them at any time not excluded by a complete log of other passages.
            jk = self.joint_keys[0]
            vals = {False: self._witness(jk, {})}
            for j in junctions:
                if inter(self.allowed_any(j), ((t0, t1),)):
                    vals[True] = self._witness(jk, {})
            return vals

        def fn(h):
            idx = [k for k, j in enumerate(h.walk) if j in junctions]
            for k in idx:
                ex = {k: ((t0, t1),)}
                if self.restrict(h, ex) is not None:
                    yield True, ex
                    break
            outside = norm([(-INF, t0 - EPS), (t1 + EPS, INF)])
            ex = {k: outside for k in idx}
            if self.restrict(h, ex) is not None:
                yield False, ex
        return self._per_vehicle(v, fn)

    def inside_at(self, v: str, region: set[str], t: float) -> dict:
        """Inside = on a segment whose both end junctions are in `region`."""
        def fn(h):
            for k in range(len(h.walk) - 1):
                ex = {k: le(t), k + 1: ge(t)}
                if self.restrict(h, ex) is not None:
                    yield (h.walk[k] in region and h.walk[k + 1] in region), ex
        return self._per_vehicle(v, fn)

    def attribution(self, obs_id: str, v: str) -> dict:
        """Truth values of 'record obs_id was produced by vehicle v'."""
        vals: dict = {}
        for jk in self.joint_keys:
            val = obs_id in jk[v]
            if val not in vals:
                vals[val] = self._witness(jk, {})
        return vals

    def first_entry(self, h: VehicleHyp, region: set[str]) -> Optional[tuple[int, Intervals]]:
        for k, j in enumerate(h.walk[:-1]):
            if j in region:
                return k, h.doms[k]
        return None

    def who_first(self, a: str, b: str, region: set[str]) -> dict:
        if a in self.free or b in self.free:
            raise FreeVehicle(a if a in self.free else b)
        vals: dict = {}
        for jk in self.joint_keys:
            for ha in self.hyps_for_key(a, jk[a]):
                ea = self.first_entry(ha, region)
                for hb in self.hyps_for_key(b, jk[b]):
                    eb = self.first_entry(hb, region)
                    if ea is None and eb is None:
                        cands = [("neither", {}, {})]
                    elif eb is None:
                        cands = [(a, {}, {})]
                    elif ea is None:
                        cands = [(b, {}, {})]
                    else:
                        (ka, da), (kb, db) = ea, eb
                        cands = []
                        # a strictly first: pick a's earliest, b after it
                        ta, tb = da[0][0], db[-1][1]
                        if ta < tb - EPS:
                            cut = (ta + min(tb, ta + 1.0)) / 2 if tb == INF else (ta + tb) / 2
                            cands.append((a, {ka: le(cut)}, {kb: ge(cut)}))
                        tb0, ta1 = db[0][0], da[-1][1]
                        if tb0 < ta1 - EPS:
                            cut = (tb0 + min(ta1, tb0 + 1.0)) / 2 if ta1 == INF else (tb0 + ta1) / 2
                            cands.append((b, {ka: ge(cut)}, {kb: le(cut)}))
                    for val, exa, exb in cands:
                        if val in vals:
                            continue
                        if self.restrict(ha, exa) is None or self.restrict(hb, exb) is None:
                            continue
                        vals[val] = self._witness(jk, {a: (ha, exa), b: (hb, exb)})
                if len(vals) == 3:
                    return vals
        return vals

    # -------------------------------------------------------- witnesses --
    def concretize(self, h: VehicleHyp, extra: Optional[dict[int, Intervals]] = None,
                   frac: float = 0.5) -> list[tuple[str, float]]:
        """One concrete timing (junction, arrival time) consistent with h;
        `frac` places each arrival within its feasible interval (0.5 = middle)."""
        doms = self.restrict(h, extra or {})
        if doms is None:
            raise ValueError("restriction infeasible")
        times: list[float] = []
        for k, d in enumerate(doms):
            if k > 0:
                lo, hi = self.mo.bounds(self.m.segments[self.m.seg_id(h.walk[k - 1], h.walk[k])][2])
                d = inter(d, ((times[-1] + lo, times[-1] + hi),))
            lo_, hi_ = d[0]
            if hi_ == INF:
                t = lo_ + 1.0 + 10.0 * frac if k == len(doms) - 1 else lo_ + 10.0 * frac
            else:
                t = lo_ + frac * (hi_ - lo_)
            times.append(t)
        return [(j, round(t, 3)) for j, t in zip(h.walk, times)]
