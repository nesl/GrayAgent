"""z3 encodings of the grayagent/benchmark/hq.py prototype questions over the reusable world model (grayagent/benchmark/smt.py WorldSMT).
Development only: used for a few worked cases, not for a question set.

For an evidence set (initial records + full logs of chosen sensors) we enumerate every value the question can take in
a world consistent with that evidence (find a model, record the value, exclude it, repeat). Each witness world is
re-checked independently: verify_ext (consistent with the evidence) and the plain-Python value in grayagent/benchmark/hq.py.
Numeric durations are reported as an interval [min, max] found by bisection (0.05 s), plus witness checks at both ends.
Exact semantics (margin 0); a witness whose Python value differs (a boundary case) is reported, not hidden.
"""
from __future__ import annotations

import z3

from grayagent.benchmark.hetero import verify_ext as VX
from grayagent.benchmark import hq
from grayagent.benchmark import smt as SM

R = SM.R


class Model(SM.WorldSMT):
    pass


def model_for(scn):
    keys = [(s["sensor_id"], *s["queryable_time_range"]) for s in scn["context"]["sensors"]]
    return Model(scn, keys), {s["sensor_id"]: (s["sensor_id"], *s["queryable_time_range"]) for s in
                              scn["context"]["sensors"]}


def assume(m, keymap, sensors):
    act = {keymap[s] for s in sensors}
    return [m.q[k] if k in act else z3.Not(m.q[k]) for k in m.keys]


def pos(m, v):
    return [(m.act[v][k], m.x[v][k], m.t[v][k]) for k in range(m.N[v] + 1)]


def at(m, v, k, j):
    return z3.And(m.act[v][k], m.x[v][k] == m.jid[j])


# ------------------------------------------------------------------ expressions (z3 Int / Bool / Real + flag)
def meet_count(m, A, B, T):
    terms = []
    for k in range(m.N[A]):
        for l in range(m.N[B]):
            terms.append(z3.If(z3.And(m.act[A][k + 1], m.act[B][l + 1],
                                      m.x[A][k] == m.x[B][l + 1], m.x[A][k + 1] == m.x[B][l],
                                      m.t[A][k] < m.t[B][l + 1], m.t[B][l] < m.t[A][k + 1],
                                      z3.Or(m.t[A][k + 1] <= R(T), m.t[B][l + 1] <= R(T))), 1, 0))
    return z3.Sum(terms) if terms else z3.IntVal(0)


def close_count(m, A, B, tau, T):
    terms = [z3.If(z3.And(m.act[A][k], m.act[B][l], m.x[A][k] == m.x[B][l], m.t[A][k] <= R(T), m.t[B][l] <= R(T),
                          m.t[A][k] - m.t[B][l] <= R(tau), m.t[B][l] - m.t[A][k] <= R(tau)), 1, 0)
             for k in range(m.N[A] + 1) for l in range(m.N[B] + 1)]
    return z3.Sum(terms)


def passes(m, A, J, T):
    return z3.Sum([z3.If(z3.And(at(m, A, k, J), m.t[A][k] <= R(T)), 1, 0) for k in range(m.N[A] + 1)])


def first_idx_chain(m, A, J, T):
    """[(is_first_k, k)]: k is the first position of A at J with t <= T (positions are time-ordered)."""
    c = [z3.And(at(m, A, k, J), m.t[A][k] <= R(T)) for k in range(m.N[A] + 1)]
    return [(z3.And(c[k], *[z3.Not(c[i]) for i in range(k)]), k) for k in range(len(c))]


def first_after_chain(m, A, J, k0, T):
    c = [z3.And(at(m, A, k, J), m.t[A][k] <= R(T)) for k in range(k0 + 1, m.N[A] + 1)]
    ks = list(range(k0 + 1, m.N[A] + 1))
    return [(z3.And(c[i], *[z3.Not(c[h]) for h in range(i)]), ks[i]) for i in range(len(c))]


def returns(m, A, J1, J2, T):
    n = m.N[A] + 1
    return z3.Or([z3.And(at(m, A, i, J1), at(m, A, j, J2), at(m, A, k, J1), m.t[A][k] <= R(T))
                  for i in range(n) for j in range(i + 1, n) for k in range(j + 1, n)] or [z3.BoolVal(False)])


def between(m, B, J, A, J1, J2, T):
    opts = []
    for fs, ks in first_idx_chain(m, A, J1, T):
        for fe, ke in first_after_chain(m, A, J2, ks, T):
            inside = z3.Or([z3.And(at(m, B, l, J), m.t[B][l] > m.t[A][ks], m.t[B][l] < m.t[A][ke])
                            for l in range(m.N[B] + 1)])
            opts.append(z3.And(fs, fe, inside))
    return z3.Or(opts) if opts else z3.BoolVal(False)


def duration(m, A, J1, J2, T):
    """(has, dur): has = both first arrivals exist; dur = their difference."""
    has, dur = [], R(0)
    for fs, ks in first_idx_chain(m, A, J1, T):
        for fe, ke in first_after_chain(m, A, J2, ks, T):
            has.append(z3.And(fs, fe))
            dur = z3.If(z3.And(fs, fe), m.t[A][ke] - m.t[A][ks], dur)
    return (z3.Or(has) if has else z3.BoolVal(False)), dur


# ------------------------------------------------------------------ value sets
def _check_world(m, w, evidence, pyval, claimed):
    bad = VX.check_world_ext(m.ctx, evidence, w, m.t_now, [])
    got = pyval(w)
    return "verified" if not bad and got == claimed else f"FAILED: {bad[:2]} python={got}"


def value_set(m, keymap, sensors, expr, pyval, kind="int", max_values=12):
    """All values of expr under the evidence set, each with a verified witness world."""
    a = assume(m, keymap, sensors)
    ev = m.evidence({keymap[s] for s in sensors})
    out, checks = [], {}
    m.s.push()
    try:
        for _ in range(max_values):
            r = m.s.check(*a)
            if r != z3.sat:
                if r == z3.unknown:
                    checks["status"] = "unknown"
                break
            md = m.s.model()
            val = md.eval(expr, model_completion=True)
            val = val.as_long() if kind == "int" else ("yes" if z3.is_true(val) else "no")
            w = m.world(md)
            out.append(val)
            checks[val] = _check_world(m, w, ev, pyval, val)
            m.s.add(expr != (val if kind == "int" else (val == "yes")))
    finally:
        m.s.pop()
    return sorted(out, key=str), checks


def duration_range(m, keymap, sensors, has, dur, pyval, step=0.05):
    a = assume(m, keymap, sensors)
    ev = m.evidence({keymap[s] for s in sensors})
    res = {}
    m.s.push()
    m.s.add(z3.Not(has))
    res["missing_possible"] = m.s.check(*a) == z3.sat
    m.s.pop()
    m.s.push()
    m.s.add(has)
    if m.s.check(*a) != z3.sat:
        m.s.pop()
        return dict(res, range=None)
    ends = {}
    for name, sign in (("min", 1), ("max", -1)):
        lo, hi = 0.0, 200.0                          # bisection on the bound
        while hi - lo > step:
            mid = (lo + hi) / 2
            m.s.push()
            m.s.add(dur <= R(round(mid, 4)) if sign == 1 else dur >= R(round(mid, 4)))
            ok = m.s.check(*a) == z3.sat
            if ok:
                md = m.s.model()
                ends[name] = (mid, m.world(md))
            m.s.pop()
            if sign == 1:
                hi, lo = (mid, lo) if ok else (hi, mid)
            else:
                lo, hi = (mid, hi) if ok else (lo, mid)
    m.s.pop()
    out = {}
    for name in ("min", "max"):
        if name in ends:
            w = ends[name][1]
            out[name] = pyval(w)
            out[f"{name}_check"] = "verified" if not VX.check_world_ext(m.ctx, ev, w, m.t_now, []) else "FAILED"
    return dict(res, range=[out.get("min"), out.get("max")], **{k: v for k, v in out.items() if "check" in k})
