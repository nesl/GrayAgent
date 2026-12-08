"""SMT labeller prototype for route_passage questions (internal design notes). Needs z3 (4.15.4 is installed in the
qwen36_vllm_ga environment; nothing was installed for this). The unchanged enumerative solver stays the reference.

Same semantics as hetero solver_ext.SolverExt over stqa.world.Solver, encoded once per evidence set:
  vehicles     every vehicle has an anchor (its earliest plate record); a vehicle without one is not supported here
               (the reference handles it only partially) -> status 'unsupported'
  walk         positions 0..n, position 0 = anchor junction at the anchor time; consecutive positions joined by a
               directed segment; traversal time in [L / v_max, L / v_min]; no U-turn (x_k != x_{k-2});
               positions 1..n-1 arrive at or before t_now, the last one (segment in progress) at or after t_now
  records      every detection record is assigned to exactly one (vehicle, position): position 0 holds the vehicle's
               anchor; positions 1..n-1 may hold one record whose plate / colour / type fit the vehicle, at the
               record's junction and exact time, with its entry direction = previous junction and exit direction =
               next junction; the last position holds none. An entry direction on an anchor record is not checkable
               (history before the anchor is not modelled) and is listed in 'solver_unsupported', as in the reference
  coverage     a position without a record must lie outside every complete-log window of its junction, shrunk by
               1 ms at each edge (stqa.world.complement)
  bound        n is at most K + 1, where K is the largest k such that the shortest k-step no-U-turn walk from the
               anchor is no longer than (t_now - t_anchor) * v_max (dynamic programme): no feasible walk is cut off
  question     yes: some position of v at a junction of J with arrival in [t0, t1]; no: every such position arrives
               at or before t0 - 1e-6 or at or after t1 + 1e-6 (stqa.world.Solver.visits)
Per question two satisfiability checks (a world with 'yes', a world with 'no'): this is the per-question
counterexample search. Each check first asks for a witness whose boundary-sensitive times (coverage edges, question
window) keep a 10 ms margin, so that it passes verify_ext (TOL 2 ms); only if that is unsatisfiable is the exact
semantics (margin 0) checked, and only the exact check can conclude that a value is impossible. Each model is turned into a concrete world and re-checked by verify_ext (independent of both
solvers). Status: exact (both checks decided, every witness verified), unassessed (a check returned unknown, e.g.
the time limit, or a witness failed), inconsistent (neither value satisfiable). A timeout is never an answer.
"""
from __future__ import annotations

import itertools
import time
from fractions import Fraction

import z3

from grayagent.benchmark.hetero import solver_ext as SX
from grayagent.benchmark.hetero import verify_ext as VX

EPS = 1e-6
GAP = 1e-3
MARGIN = 0.01        # witness search first keeps every boundary-sensitive time 10 ms clear (verify_ext TOL = 2 ms);
                     # only if that is unsatisfiable is the exact semantics (margin 0) checked


def R(x) -> z3.ArithRef:
    return z3.RealVal(Fraction(str(x)))


def turn_rule(ctx, jid, x, k):
    """Allowed movements (2026-11-19, full-map support): if the map lists movements {J: [[from, to], ...]}, the walk
    may only pass J arriving from `from` and leaving to `to`. Maps without the key (T32 and all earlier maps) keep
    the no-U-turn rule alone, so their labels are unchanged."""
    mov = ctx["map"].get("movements")
    if not mov:
        return None
    return z3.And([z3.Implies(x[k - 1] == jid[j], z3.Or([z3.And(x[k - 2] == jid[a], x[k] == jid[o]) for a, o in lst]))
                   for j, lst in mov.items()])


class Unsupported(Exception):
    pass


def max_positions(seg_out, start, budget_m):
    """Largest k such that some k-step no-U-turn walk from start has length <= budget_m."""
    best = {(None, start): 0.0}
    k = 0
    while True:
        nxt = {}
        for (prev, cur), d in best.items():
            for b, L in seg_out.get(cur, []):
                if b == prev or d + L > budget_m + 1e-9:
                    continue
                key = (cur, b)
                if d + L < nxt.get(key, float("inf")):
                    nxt[key] = d + L
        if not nxt:
            return k
        best, k = nxt, k + 1


class RouteSMT:
    def __init__(self, scn: dict, obs: list, timeout_ms: int = 600000):
        ctx = scn["context"]
        self.ctx, self.obs, self.t_now = ctx, obs, float(ctx["t_now"])
        ma = ctx["motion_assumptions"]
        if ma.get("stopping_allowed") or ma.get("u_turns_allowed"):
            raise Unsupported("stopping or U-turns allowed")
        self.vmax, self.vmin = float(ma["v_max_mps"]), float(ma["v_min_mps_while_moving"])
        self.reg = ctx["vehicles"]
        ev = SX.EvidenceExt(obs, {v: d["plate"] for v, d in self.reg.items()}, self.reg)
        self.dets = ev.detections()
        self.windows = {}
        for c in ev.coverage():
            self.windows.setdefault(c["junction"], []).append((float(c["start"]), float(c["end"])))
        self.anchor = {v: ev.anchor(v) for v in self.reg}
        free = [v for v, a in self.anchor.items() if a is None]
        if free:
            raise Unsupported(f"vehicle without a plate record: {free}")
        self.unsupported = sorted({f"{a['obs_id']}: entry_direction on an anchor record cannot be checked (history "
                                   f"before the anchor is not modelled)" for a in self.anchor.values()
                                   if a.get("entry_direction") is not None})
        juncs = sorted(ctx["map"]["junctions"])
        self.jid = {j: i for i, j in enumerate(juncs)}
        self.jname = juncs
        segs = [(s["from"], s["to"], float(s["length_m"])) for s in ctx["map"]["segments"]]
        seg_out = {}
        for a, b, L in segs:
            seg_out.setdefault(a, []).append((b, L))
        self.s = z3.Solver()
        self.s.set("timeout", int(timeout_ms))
        s = self.s
        self.d = z3.Real("margin")            # 0 = exact semantics; MARGIN = witness search with room for TOL
        s.add(self.d >= 0)
        self.x, self.t, self.act, self.N = {}, {}, {}, {}
        for v, a in self.anchor.items():
            N = max_positions(seg_out, a["junction"], (self.t_now - float(a["time"])) * self.vmax) + 1
            self.N[v] = N
            x = [z3.Int(f"x_{v}_{k}") for k in range(N + 1)]
            t = [z3.Real(f"t_{v}_{k}") for k in range(N + 1)]
            act = [z3.Bool(f"a_{v}_{k}") for k in range(N + 1)]
            self.x[v], self.t[v], self.act[v] = x, t, act
            s.add(act[0], act[1], x[0] == self.jid[a["junction"]], t[0] == R(a["time"]))
            for k in range(1, N + 1):
                s.add(z3.Implies(act[k], z3.Or([z3.And(x[k - 1] == self.jid[p], x[k] == self.jid[q],
                                                        t[k] - t[k - 1] >= R(L) / R(self.vmax),
                                                        t[k] - t[k - 1] <= R(L) / R(self.vmin))
                                                for p, q, L in segs])))
                if k >= 2:
                    s.add(z3.Implies(act[k], x[k] != x[k - 2]))
                    tr = turn_rule(ctx, self.jid, x, k)
                    if tr is not None:
                        s.add(z3.Implies(act[k], tr))
                if k < N:
                    s.add(z3.Implies(act[k + 1], act[k]))
                    s.add(z3.Implies(z3.And(act[k], act[k + 1]), t[k] <= R(self.t_now)))
                    s.add(z3.Implies(z3.And(act[k], z3.Not(act[k + 1])), t[k] >= R(self.t_now)))
                else:
                    s.add(z3.Implies(act[k], t[k] >= R(self.t_now)))
        # record assignment
        self.asg = {}
        pos_recs = {}
        for r in self.dets:
            lits = []
            for v in self.reg:
                if not SX.attr_ok(r, v, self.reg):
                    continue
                if r["obs_id"] == self.anchor[v]["obs_id"]:
                    lits.append(z3.BoolVal(True))
                    self._dir(v, 0, r)
                    continue
                for k in range(1, self.N[v]):
                    b = z3.Bool(f"r_{r['obs_id']}_{v}_{k}")
                    self.asg[(r["obs_id"], v, k)] = b
                    pos_recs.setdefault((v, k), []).append(b)
                    cond = [self.act[v][k], self.act[v][k + 1], self.x[v][k] == self.jid[r["junction"]],
                            self.t[v][k] == R(r["time"])]
                    if r.get("entry_direction") is not None:
                        cond.append(self.x[v][k - 1] == self.jid[r["entry_direction"]])
                    if r.get("exit_direction") is not None:
                        cond.append(self.x[v][k + 1] == self.jid[r["exit_direction"]])
                    s.add(z3.Implies(b, z3.And(cond)))
                    lits.append(b)
            if not lits:
                s.add(z3.BoolVal(False))
            elif any(z3.is_true(l) for l in lits):
                s.add(*[z3.Not(l) for l in lits if not z3.is_true(l)])
            else:
                s.add(z3.PbEq([(l, 1) for l in lits], 1))
        for v in self.reg:
            for k in range(1, self.N[v] + 1):
                bs = pos_recs.get((v, k), [])
                if len(bs) > 1:
                    s.add(z3.PbLe([(b, 1) for b in bs], 1))
                assigned = z3.Or(bs) if bs else z3.BoolVal(False)
                for j, wins in self.windows.items():
                    out = z3.And([z3.Or(self.t[v][k] <= R(lo) - R(GAP) - self.d,
                                        self.t[v][k] >= R(hi) + R(GAP) + self.d) for lo, hi in wins])
                    s.add(z3.Implies(z3.And(self.act[v][k], self.x[v][k] == self.jid[j], z3.Not(assigned)), out))
            # anchor at position 0 also must not take another record (it holds the anchor)

    def _dir(self, v, k, r):
        if r.get("exit_direction") is not None:
            self.s.add(self.x[v][k + 1] == self.jid[r["exit_direction"]])

    def world(self, m) -> dict:
        out = {}
        for v in self.reg:
            arr = []
            for k in range(self.N[v] + 1):
                if not z3.is_true(m.eval(self.act[v][k], model_completion=True)):
                    break
                j = self.jname[m.eval(self.x[v][k], model_completion=True).as_long()]
                tv = m.eval(self.t[v][k], model_completion=True)
                arr.append((j, float(Fraction(tv.numerator_as_long(), tv.denominator_as_long()))))
            out[v] = arr
        return out

    def route_values(self, q: dict) -> dict:
        p = q["params"]
        v, js, t0, t1 = p["vehicle"], set(p["junctions"]), float(p["t0"]), float(p["t1"])
        at = [z3.And(self.act[v][k], z3.Or([self.x[v][k] == self.jid[j] for j in js]))
              for k in range(self.N[v] + 1)]
        yes = z3.Or([z3.And(a, self.t[v][k] >= R(t0) + self.d, self.t[v][k] <= R(t1) - self.d)
                     for k, a in enumerate(at)])
        no = z3.And([z3.Implies(a, z3.Or(self.t[v][k] <= R(t0) - R(EPS) - self.d,
                                          self.t[v][k] >= R(t1) + R(EPS) + self.d)) for k, a in enumerate(at)])
        res, worlds, secs, phase = {}, {}, {}, {}
        for val, e in (("yes", yes), ("no", no)):
            t = time.time()
            for margin in (MARGIN, 0):
                self.s.push()
                self.s.add(e, self.d == R(margin))
                r = self.s.check()
                if r == z3.sat:
                    worlds[val] = self.world(self.s.model())
                self.s.pop()
                res[val], phase[val] = str(r), margin
                if r != z3.unsat:          # sat: witness found; unknown: not decided (never an answer)
                    break
            secs[val] = round(time.time() - t, 2)
        return {"checks": res, "worlds": worlds, "seconds": secs, "phase": phase}


def solve(q: dict, scn: dict, obs: list, timeout_ms: int = 600000) -> dict:
    """annotate_ho.solve-like result for a route_passage question."""
    if q["category"] != "route_passage":
        return {"status": "unsupported", "error": f"category {q['category']}"}
    t = time.time()
    try:
        m = RouteSMT(scn, obs, timeout_ms)
    except Unsupported as e:
        return {"status": "unsupported", "error": str(e)}
    build = round(time.time() - t, 2)
    return evaluate(m, q, obs) | {"build_seconds": build}


def evaluate(m: RouteSMT, q: dict, obs: list) -> dict:
    """Values of one route question on an already built model (the model is reusable across questions)."""
    return _finish(m, q, obs, m.route_values(q))


def determinate(q, scn, obs, timeout_ms: int = 600000):
    r = solve(q, scn, obs, timeout_ms)
    return None if r["status"] != "exact" else r["answerability"] == "determinate"


class WorldSMT:
    """One reusable model per world (reuse optimisation, internal design notes.

    Every query the caller may need is registered up front as a key (sensor_id, lo, hi) with its own activation literal
    q_k. The initial records are always present. A query record exists iff some active key returned it (records are
    deduplicated by obs_id exactly as stqa.agent.evidence_after does); an existing record is assigned exactly once, a
    non-existing one never; a coverage window constrains unassigned passages only while its key is active. An evidence
    set is selected per check by assumptions (every key literal true or false), and each question is added inside
    push/pop, so nothing from one evidence set or question remains in the next. Supported only when every vehicle's
    anchor is an initial record that no query can precede (true for grayagent.benchmark.gen worlds: t = 0 anchors); otherwise
    Unsupported is raised and callers use a fresh RouteSMT per evidence set.
    """
    PER_SENSOR_MATCH = False   # True only in grayagent/benchmark/hq_pair.py (co-located sensors); default keeps the original encoding


    def __init__(self, scn: dict, keys: list, timeout_ms: int = 600000):
        from grayagent.benchmark.hetero.tools_ext import QueryToolExt
        ctx = scn["context"]
        self.scn, self.ctx, self.t_now = scn, ctx, float(ctx["t_now"])
        ma = ctx["motion_assumptions"]
        if ma.get("stopping_allowed") or ma.get("u_turns_allowed"):
            raise Unsupported("stopping or U-turns allowed")
        self.vmax, self.vmin = float(ma["v_max_mps"]), float(ma["v_min_mps_while_moving"])
        self.reg = ctx["vehicles"]
        init = scn["initial_observations"]
        tool = QueryToolExt(scn)
        self.keys = sorted(set(tuple(k) for k in keys))
        self.results = {k: tool(*k) for k in self.keys}
        ev0 = SX.EvidenceExt(init, {v: d["plate"] for v, d in self.reg.items()}, self.reg)
        self.anchor = {v: ev0.anchor(v) for v in self.reg}
        if any(a is None for a in self.anchor.values()):
            raise Unsupported("vehicle without an initial plate record")
        init_ids = {o["obs_id"] for o in init}
        recs, src = {o["obs_id"]: o for o in ev0.detections()}, {}
        cov = []                                         # (key, junction, lo, hi)
        for k, res in self.results.items():
            for o in res.get("records", []):
                if o["type"] == "log_coverage":
                    cov.append((k, o["junction"], float(o["start"]), float(o["end"])))
                elif o["obs_id"] not in init_ids:
                    recs.setdefault(o["obs_id"], o)
                    src.setdefault(o["obs_id"], set()).add(k)
        for o in recs.values():
            for v, a in self.anchor.items():
                if o.get("plate") == a["plate"] and o["time"] < a["time"] - 1e-9:
                    raise Unsupported("a query record precedes an anchor")
        if any(o["type"] == "log_coverage" for o in init):
            for o in init:
                if o["type"] == "log_coverage":
                    cov.append((None, o["junction"], float(o["start"]), float(o["end"])))
        self.unsupported = sorted({f"{a['obs_id']}: entry_direction on an anchor record cannot be checked (history "
                                   f"before the anchor is not modelled)" for a in self.anchor.values()
                                   if a.get("entry_direction") is not None})
        juncs = sorted(ctx["map"]["junctions"])
        self.jid, self.jname = {j: i for i, j in enumerate(juncs)}, juncs
        segs = [(s["from"], s["to"], float(s["length_m"])) for s in ctx["map"]["segments"]]
        seg_out = {}
        for a, b, L in segs:
            seg_out.setdefault(a, []).append((b, L))
        s = self.s = z3.Solver()
        s.set("timeout", int(timeout_ms))
        self.d = z3.Real("margin")
        s.add(self.d >= 0)
        self.q = {k: z3.Bool(f"q_{i}") for i, k in enumerate(self.keys)}
        self.x, self.t, self.act, self.N = {}, {}, {}, {}
        for v, a in self.anchor.items():
            N = max_positions(seg_out, a["junction"], (self.t_now - float(a["time"])) * self.vmax) + 1
            self.N[v] = N
            x = [z3.Int(f"x_{v}_{k}") for k in range(N + 1)]
            t = [z3.Real(f"t_{v}_{k}") for k in range(N + 1)]
            act = [z3.Bool(f"a_{v}_{k}") for k in range(N + 1)]
            self.x[v], self.t[v], self.act[v] = x, t, act
            s.add(act[0], act[1], x[0] == self.jid[a["junction"]], t[0] == R(a["time"]))
            for k in range(1, N + 1):
                s.add(z3.Implies(act[k], z3.Or([z3.And(x[k - 1] == self.jid[p], x[k] == self.jid[qq],
                                                        t[k] - t[k - 1] >= R(L) / R(self.vmax),
                                                        t[k] - t[k - 1] <= R(L) / R(self.vmin))
                                                for p, qq, L in segs])))
                if k >= 2:
                    s.add(z3.Implies(act[k], x[k] != x[k - 2]))
                    tr = turn_rule(ctx, self.jid, x, k)
                    if tr is not None:
                        s.add(z3.Implies(act[k], tr))
                if k < N:
                    s.add(z3.Implies(act[k + 1], act[k]))
                    s.add(z3.Implies(z3.And(act[k], act[k + 1]), t[k] <= R(self.t_now)))
                    s.add(z3.Implies(z3.And(act[k], z3.Not(act[k + 1])), t[k] >= R(self.t_now)))
                else:
                    s.add(z3.Implies(act[k], t[k] >= R(self.t_now)))
            if a.get("exit_direction") is not None:
                s.add(x[1] == self.jid[a["exit_direction"]])
        pos_recs, pos_src = {}, {}
        anchor_ids = {a["obs_id"] for a in self.anchor.values()}
        for oid, r in recs.items():
            if oid in anchor_ids:
                continue
            exists = z3.BoolVal(True) if oid in init_ids else z3.Or([self.q[k] for k in sorted(src[oid])])
            lits = []
            for v in self.reg:
                if not SX.attr_ok(r, v, self.reg):
                    continue
                for k in range(1, self.N[v]):
                    b = z3.Bool(f"r_{oid}_{v}_{k}")
                    pos_recs.setdefault((v, k), []).append(b)
                    pos_src.setdefault((v, k, r.get("sensor_id")), []).append(b)
                    cond = [self.act[v][k], self.act[v][k + 1], self.x[v][k] == self.jid[r["junction"]],
                            self.t[v][k] == R(r["time"])]
                    if r.get("entry_direction") is not None:
                        cond.append(self.x[v][k - 1] == self.jid[r["entry_direction"]])
                    if r.get("exit_direction") is not None:
                        cond.append(self.x[v][k + 1] == self.jid[r["exit_direction"]])
                    s.add(z3.Implies(b, z3.And(cond)))
                    lits.append(b)
            if not lits:
                s.add(z3.Not(exists))
            else:
                s.add(z3.Implies(exists, z3.PbEq([(l, 1) for l in lits], 1)))
                s.add(z3.Implies(z3.Not(exists), z3.And([z3.Not(l) for l in lits])))
        by_j = {}
        for k, j, lo, hi in cov:
            by_j.setdefault(j, []).append((k, lo, hi))
        for v in self.reg:
            for kk in range(1, self.N[v] + 1):
                bs = pos_recs.get((v, kk), [])
                if self.PER_SENSOR_MATCH:      # one passage may be recorded once by EACH sensor (co-located sensors)
                    for (vv, kq, _), bsq in pos_src.items():
                        if vv == v and kq == kk and len(bsq) > 1:
                            s.add(z3.PbLe([(b, 1) for b in bsq], 1))
                elif len(bs) > 1:
                    s.add(z3.PbLe([(b, 1) for b in bs], 1))
                assigned = z3.Or(bs) if bs else z3.BoolVal(False)
                for j, wins in by_j.items():
                    for key, lo, hi in wins:
                        on = z3.BoolVal(True) if key is None else self.q[key]
                        out = z3.Or(self.t[v][kk] <= R(lo) - R(GAP) - self.d, self.t[v][kk] >= R(hi) + R(GAP) + self.d)
                        s.add(z3.Implies(z3.And(on, self.act[v][kk], self.x[v][kk] == self.jid[j], z3.Not(assigned)), out))

    world = RouteSMT.world

    def evidence(self, active) -> list:
        from grayagent.agent.query_tool import evidence_after
        return evidence_after(self.scn["initial_observations"], [self.results[tuple(k)] for k in sorted(active)])

    def route_values(self, q: dict, active) -> dict:
        active = {tuple(k) for k in active}
        assert active <= set(self.keys), "query not registered"
        assume = [self.q[k] if k in active else z3.Not(self.q[k]) for k in self.keys]
        p = q["params"]
        v, js, t0, t1 = p["vehicle"], set(p["junctions"]), float(p["t0"]), float(p["t1"])
        at = [z3.And(self.act[v][k], z3.Or([self.x[v][k] == self.jid[j] for j in js])) for k in range(self.N[v] + 1)]
        yes = z3.Or([z3.And(a, self.t[v][k] >= R(t0) + self.d, self.t[v][k] <= R(t1) - self.d) for k, a in enumerate(at)])
        no = z3.And([z3.Implies(a, z3.Or(self.t[v][k] <= R(t0) - R(EPS) - self.d,
                                          self.t[v][k] >= R(t1) + R(EPS) + self.d)) for k, a in enumerate(at)])
        res, worlds, secs, phase = {}, {}, {}, {}
        for val, e in (("yes", yes), ("no", no)):
            t = time.time()
            for margin in (MARGIN, 0):
                self.s.push()
                self.s.add(e, self.d == R(margin))
                r = self.s.check(*assume)
                if r == z3.sat:
                    worlds[val] = self.world(self.s.model())
                self.s.pop()
                res[val], phase[val] = str(r), margin
                if r != z3.unsat:
                    break
            secs[val] = round(time.time() - t, 2)
        return {"checks": res, "worlds": worlds, "seconds": secs, "phase": phase}

    def label(self, q: dict, active) -> dict:
        """evaluate() on this model for the evidence set `active` (witnesses checked against that evidence)."""
        obs = self.evidence(active)
        r = self.route_values(q, active)
        return _finish(self, q, obs, r)


def _finish(m, q, obs, r) -> dict:
    out = {"check_seconds": r["seconds"], "checks": r["checks"], "phase": r["phase"],
           "solver_unsupported": m.unsupported, "max_positions": m.N}
    if "unknown" in r["checks"].values():
        return out | {"status": "unassessed", "error": "z3 returned unknown (time limit or incompleteness)",
                      "values": [], "answer": None}
    vals = sorted(r["worlds"])
    if not vals:
        return out | {"status": "inconsistent", "values": [], "answer": None}
    checks, ok = {}, True
    for val, w in r["worlds"].items():
        notes: list = []
        bad = VX.check_world_ext(m.ctx, obs, w, m.t_now, notes)
        got = VX.value_in_world(q, m.ctx, w, obs, m.t_now)
        good = not bad and got == val
        checks[val] = "verified" if good else f"FAILED: {bad[:3]} value={got}"
        ok = ok and good
    return out | {"status": "exact" if ok else "unassessed", "values": vals,
                  "answer": vals[0] if len(vals) == 1 else "cannot_determine",
                  "answerability": "determinate" if len(vals) == 1 else "indeterminate",
                  "witness_checks": checks, "witnesses": r["worlds"]}
