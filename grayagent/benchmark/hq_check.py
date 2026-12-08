"""Evidence-sufficiency checks for the higher-level question prototypes (grayagent/benchmark/hq.py, grayagent/benchmark/hq_smt.py).
Development only (worked cases for the advisor note); not a question set.

Every value is checked separately against the reusable world model (grayagent/benchmark/smt.py WorldSMT) for one evidence set
(initial records + the full logs of chosen sensors). Status of a value:
  robust      a consistent world with this value exists in which every time the question depends on is at least
              10 ms away from every threshold (question constants, the other vehicle's times, tau), and coverage
              edges keep the labeller's 10 ms margin;
  boundary    such a world exists only with some time exactly on a threshold (the definitions are closed, so the
              value is possible, but only at the boundary);
  infeasible  no consistent world has this value (exact semantics, margin 0);
  timeout     the solver did not decide within the per-check limit: recorded as NOT FINISHED, never as
              "cannot be determined".
Witness re-check (independent of z3): the witness world is rebuilt with exact rationals and the plain-Python value
(grayagent/benchmark/hq.py) must equal the claimed value; verify_ext checks the world against the evidence (floats, TOL 2 ms).

Answer forms:
  bool / int  the feasible values; an int question also gets min / max bounds (bisection on >= / <=), so "bounds"
              and "exact feasible set" are reported separately;
  set         all values of a discrete expression (e.g. the segment at time tau) by enumeration with blocking;
  range       inf / sup of a real quantity (bisection, 0.05 s), plus whether the event can be missing; this is the
              hull of the feasible values, gaps inside it are not checked;
  order       for two events, which of '<', '>' are feasible, and whether either can be missing.
'Necessary' = the only feasible value; 'possible' = feasible; probabilities come only from sampling methods
(GrayTrack paths), never from this module.
"""
from __future__ import annotations

import time
from fractions import Fraction

import z3

from grayagent.benchmark.hetero import verify_ext as VX
from grayagent.benchmark import smt as SM

R = SM.R
MARGIN = SM.MARGIN
EDGE_GAP = 0.006            # > 2 x verify_ext TOL


def world_exact(m, md):
    out = {}
    for v in m.reg:
        arr = []
        for k in range(m.N[v] + 1):
            if not z3.is_true(md.eval(m.act[v][k], model_completion=True)):
                break
            j = m.jname[md.eval(m.x[v][k], model_completion=True).as_long()]
            tv = md.eval(m.t[v][k], model_completion=True)
            arr.append((j, Fraction(tv.numerator_as_long(), tv.denominator_as_long())))
        out[v] = arr
    return out


def robust_terms(m, vehicles, consts=(), offsets=(0,)):
    """Times that must stay MARGIN away from thresholds: t - c for question constants, and cross-vehicle differences
    t_a - t_b - o for the offsets the question compares with (0 for order, +-tau for close passes)."""
    # position 0 is the vehicle's anchor (its initial plate record, a fixed time): no margin is needed or possible
    terms = []
    for v in vehicles:
        for k in range(1, m.N[v] + 1):
            terms += [m.t[v][k] - R(c) for c in consts]
    vs = list(vehicles)
    for i, a in enumerate(vs):
        for b in vs[i + 1:]:
            for k in range(1, m.N[a] + 1):
                for l in range(1, m.N[b] + 1):
                    terms += [m.t[a][k] - m.t[b][l] - R(o) for o in offsets]
    return [z3.Or(x >= R(MARGIN), x <= -R(MARGIN)) for x in terms]


class Checker:
    def __init__(self, m, keymap, sensors, timeout_s=120):
        self.m, self.sensors = m, list(sensors)
        act = {keymap[s] for s in sensors}
        self.assume = [m.q[k] if k in act else z3.Not(m.q[k]) for k in m.keys]
        self.ev = m.evidence(act)
        self.timeout_ms = int(timeout_s * 1000)
        self.log = []

    def _check(self, cons):
        self.m.s.set("timeout", self.timeout_ms)
        t0 = time.time()
        r = self.m.s.check(*self.assume)
        self.log.append(round(time.time() - t0, 2))
        return r

    def status(self, cons, robust):
        """(status, model) for 'some consistent world satisfies cons'."""
        m = self.m
        m.s.push()
        m.s.add(cons, m.d == R(MARGIN), *robust)
        r = self._check(cons)
        md = m.s.model() if r == z3.sat else None
        m.s.pop()
        if r == z3.sat:
            return "robust", md
        m.s.push()
        m.s.add(cons, m.d == 0)
        r2 = self._check(cons)
        md = m.s.model() if r2 == z3.sat else None
        if r2 == z3.sat:
            # same status; prefer a witness with no arrival in (t_now, t_now + EDGE_GAP): verify_ext counts passages up
            # to t_now + 2 ms as inside the logs' [0, t_now] window, so an exact-semantics witness arriving at
            # t_now + 1 ms would fail its re-check on tolerance alone (two OR items of the 2026-11-18 HQ build)
            gap = [z3.Implies(m.act[v][k], z3.Or(m.t[v][k] <= R(m.t_now), m.t[v][k] >= R(m.t_now + EDGE_GAP)))
                   for v in m.reg for k in range(1, m.N[v] + 1)]
            m.s.push()
            m.s.add(*gap)
            if self._check(cons) == z3.sat:
                md = m.s.model()
            m.s.pop()
        m.s.pop()
        if r2 == z3.sat:
            return "boundary", md
        if r2 == z3.unsat:
            return "infeasible", None
        return "timeout", None

    def witness(self, md, pyval, claimed):
        if md is None:
            return None
        we, wf = world_exact(self.m, md), self.m.world(md)
        got = pyval(we)
        bad = VX.check_world_ext(self.m.ctx, self.ev, wf, self.m.t_now, [])
        return {"python_value": got, "matches": got == claimed, "verify_ext": "ok" if not bad else f"{bad[:1]}"}

    # ----------------------------------------------------------------- answer forms
    def values(self, expr, cands, pyval, robust, enc=lambda e, v: e == v):
        out = {}
        for v in cands:
            st, md = self.status(enc(expr, v), robust)
            out[v] = {"status": st, "witness": self.witness(md, pyval, v)}
        return out

    def bool_q(self, expr, pyval, robust):
        return self.values(expr, ["yes", "no"], pyval, robust,
                           enc=lambda e, v: e if v == "yes" else z3.Not(e))

    def int_q(self, expr, pyval, robust, cap):
        """Bounds by bisection (each step a feasibility check), then every integer inside checked."""
        def feasible(c):
            st, _ = self.status(c, robust)
            return st
        bounds = {}
        for name, mk in (("max", lambda k: expr >= k), ("min", lambda k: expr <= k)):
            lo, hi, timeouts = 0, cap, 0
            # max: largest k with expr >= k feasible; min: smallest k with expr <= k feasible
            while lo < hi:
                mid = (lo + hi + 1) // 2 if name == "max" else (lo + hi) // 2
                st = feasible(mk(mid))
                if st == "timeout":
                    timeouts += 1
                    break
                ok = st in ("robust", "boundary")
                if name == "max":
                    lo, hi = (mid, hi) if ok else (lo, mid - 1)
                else:
                    lo, hi = (lo, mid) if ok else (mid + 1, hi)
            bounds[name] = None if timeouts else lo
        cands = range(bounds["min"] if bounds["min"] is not None else 0,
                      (bounds["max"] if bounds["max"] is not None else cap) + 1)
        vals = self.values(expr, list(cands), pyval, robust)
        return {"bounds": bounds, "values": vals}

    def set_q(self, pair_vars, cond, pyval, robust, fmt, max_items=20):
        """Enumerate the values of a tuple of z3 Ints (e.g. segment endpoints) under cond."""
        m, found, status = self.m, {}, "complete"
        m.s.push()
        m.s.add(cond)
        for _ in range(max_items):
            m.s.set("timeout", self.timeout_ms)
            r = m.s.check(*self.assume)
            if r == z3.unsat:
                break
            if r == z3.unknown:
                status = "timeout"
                break
            md = m.s.model()
            val = tuple(md.eval(x, model_completion=True).as_long() for x in pair_vars)
            found[val] = None
            m.s.add(z3.Or([x != vv for x, vv in zip(pair_vars, val)]))
        else:
            status = "stopped at max_items"
        m.s.pop()
        out = {}
        for val in found:
            label = fmt(val)
            st, md = self.status(z3.And(cond, *[x == vv for x, vv in zip(pair_vars, val)]), robust)
            out[label] = {"status": st, "witness": self.witness(md, pyval, label)}
        return {"enumeration": status, "values": out}

    def range_q(self, has, val, pyval, robust, lo=0.0, hi=200.0, step=0.05):
        m, res = self.m, {}
        st, md = self.status(z3.Not(has), robust)
        res["missing"] = {"status": st, "witness": self.witness(md, pyval, None)}
        ends = {}
        for name in ("min", "max"):
            a, b, witness, unfinished = lo, hi, None, False
            while b - a > step:
                mid = round((a + b) / 2, 4)
                c = z3.And(has, val <= R(mid)) if name == "min" else z3.And(has, val >= R(mid))
                st, md = self.status(c, [])
                if st == "timeout":
                    unfinished = True
                    break
                ok = st in ("robust", "boundary")
                if ok:
                    witness = md
                if name == "min":
                    a, b = (a, mid) if ok else (mid, b)
                else:
                    a, b = (mid, b) if ok else (a, mid)
            ends[name] = {"bound": None if unfinished else (b if name == "min" else a),
                          "witness_value": None if witness is None else pyval(world_exact(m, witness)),
                          "verify_ext": None if witness is None else
                          ("ok" if not VX.check_world_ext(m.ctx, self.ev, m.world(witness), m.t_now, []) else "fail")}
        res["range"] = ends
        return res
