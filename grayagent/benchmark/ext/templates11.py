"""Benchmark v1.1 extension: question templates MS80 and JFI (text, answer form, label semantics). CPU only.

Both templates use the v1.0 answer form 'choice' (hq_run.FORMAT['choice'], hq_score exact set matching): the answer is
{"possible_values": [...]} and is correct iff it equals the set of values the held evidence allows.

MS80  "Did U and W meet head-on on segment X-Y during 0 < t <= T?"   values: "yes", "no"
      Meeting = grayagent/benchmark/hq_meet.py definition restricted to the road between X and Y (either direction): one vehicle
      traverses X>Y during [a1, a2], the other Y>X during [b1, b2], a1 < b2 and b1 < a2, and min(a2, b2) <= T. The
      traversal from the t = 0 anchor onwards counts. Label = sorted list of the values that some world consistent
      with the evidence has (['yes'], ['no'] or ['no', 'yes']); identical to v11/v11_validate.py one() (kind MS).
JFI   two conditions c1 = 'U passed J at least once during a < t <= b', c2 = same for W (same J and window; rule v2,
      v11/v11_jfi2.py). 3 feasibility checks (c1, c2, c1 and c2) -> exactly one category:
        jointly_possible           c1 and c2 hold together in some consistent world
        each_possible_not_jointly  c1 possible, c2 possible, never both in one world
        only_c1_possible / only_c2_possible / neither_possible
      Label = [category] (a one-element 'choice' list); identical to v11/v11_validate.py one() (kind JFI).
Encodings below are copied from v11/v11_validate.py one() (that file is not modified); the regression
(regress11.py) checks label equality on every development candidate.
"""
from __future__ import annotations

from fractions import Fraction

T80 = 80.0
MS_VALUES = ["yes", "no"]
JFI_VALUES = ["jointly_possible", "each_possible_not_jointly", "only_c1_possible", "only_c2_possible", "neither_possible"]
FORM = "choice"


def veh_text(ctx):
    """As grayagent/benchmark/hq_rules6.veh_text: 'vehicle A (plate XR-A, white sedan)'."""
    c = ctx["vehicles"]
    return {v: f"vehicle {v} (plate {c[v]['plate']}, {c[v]['color']} {c[v]['vehicle_type']})" for v in sorted(c)}


def g(x):
    return f"{float(x):g}"


def ms_text(ctx, U, W, X, Y, T=T80):
    veh = veh_text(ctx)
    return (f"Did {veh[U]} and {veh[W]} meet head-on on segment {X}-{Y} (the road between junctions {X} and {Y}, "
            f"in either direction) during 0 < t <= {g(T)} s? Definition: they meet head-on on segment {X}-{Y} when one "
            f"of them drives {X}>{Y} during [a1, a2] and the other drives {Y}>{X} during [b1, b2] with overlapping "
            f"intervals (a1 < b2 and b1 < a2). The meeting ends at min(a2, b2), when the first of the two traversals "
            f"ends; it counts only if it ended by {g(T)} s (min(a2, b2) <= {g(T)}). Vehicles may change speed within a "
            f"segment, so a meeting with both vehicles still on that road at {g(T)} s is not counted. Vehicles are on "
            f"the road from t = 0: a traversal that starts at the t = 0 plate sighting counts. Meetings on other "
            f'roads do not count. Possible values: "yes", "no".')


def jfi_text(ctx, U, W, J, a, b):
    veh = veh_text(ctx)
    win = f"{g(a)} < t <= {g(b)} s"
    return (f"Condition c1: {veh[U]} passed junction {J} at least once during {win}. "
            f"Condition c2: {veh[W]} passed junction {J} at least once during {win}. "
            "(A pass is an arrival at the junction; the first plate sighting at t = 0 is not a pass.) A condition is "
            "possible if it holds in at least one world consistent with all the evidence. Which one of the following "
            'describes the evidence? "jointly_possible" = some consistent world satisfies c1 and c2 at the same time; '
            '"each_possible_not_jointly" = c1 is possible and c2 is possible, but no consistent world satisfies both; '
            '"only_c1_possible" = c1 is possible and c2 is not; "only_c2_possible" = c2 is possible and c1 is not; '
            '"neither_possible" = neither condition is possible. Exactly one value applies, so the list has one '
            'element. Possible values: "jointly_possible", "each_possible_not_jointly", "only_c1_possible", '
            '"only_c2_possible", "neither_possible".')


def question(kind, ctx, p):
    if kind == "MS":
        return ms_text(ctx, p["U"], p["W"], p["X"], p["Y"], float(ctx["t_now"]))
    return jfi_text(ctx, p["c1"]["V"], p["c2"]["V"], p["c1"]["J"], p["c1"]["a"], p["c1"]["b"])


# ------------------------------------------------------------------ semantics (plain Python, hidden world)
def segs(a):
    return [(x[0], y[0], x[1], y[1]) for x, y in zip(a, a[1:])]


def py_ms(w, U, W, X, Y, T=T80):
    """v11_validate.one pym(): 'yes' iff a head-on meeting on {X, Y} ending by T."""
    return "yes" if any({x, y} == {X, Y} and (u, v) == (y, x) and a1 < b2 and b1 < a2 and min(a2, b2) <= T
                        for x, y, a1, a2 in segs(w[U]) for u, v, b1, b2 in segs(w[W])) else "no"


def py_pass(w, V, J, a, b):
    """v11_validate.one pyP(): V passes J at some position k >= 1 with a < t <= b (exact rationals)."""
    return any(j == J and Fraction(str(a)) < Fraction(t) <= Fraction(str(b)) for j, t in w[V][1:])


def jfi_category(s1, s2, both):
    """v11_validate.one JFI label from the three statuses ('possible' / 'impossible')."""
    return ("jointly_possible" if both == "possible" else "each_possible_not_jointly"
            if s1 == s2 == "possible" else "only_c1_possible" if s1 == "possible"
            else "only_c2_possible" if s2 == "possible" else "neither_possible")


def truth(kind, gw, p, T=T80):
    """Hidden-world value. MS: 'yes' / 'no'. JFI: the category under complete knowledge of the trajectories."""
    if kind == "MS":
        return py_ms(gw, p["U"], p["W"], p["X"], p["Y"], T)
    c1, c2 = p["c1"], p["c2"]
    f1 = py_pass(gw, c1["V"], c1["J"], c1["a"], c1["b"])
    f2 = py_pass(gw, c2["V"], c2["J"], c2["a"], c2["b"])
    st = lambda f: "possible" if f else "impossible"  # noqa: E731
    return jfi_category(st(f1), st(f2), st(f1 and f2))


# ------------------------------------------------------------------ z3 checks (as v11_validate.one)
def checks(m, kind, p, T=T80):
    """[(name, z3 expr, python value fn, claimed value)] over an hq_smt.Model m."""
    import z3
    from grayagent.benchmark import hq_build as HB; from grayagent.benchmark import hq_check as HC
    R = HC.R

    def P(V, J, a, b):
        return z3.Or([z3.And(HB.at(m, V, k, J), m.t[V][k] > R(a), m.t[V][k] <= R(b)) for k in range(1, m.N[V] + 1)]
                     or [z3.BoolVal(False)])

    if kind == "JFI":
        c1, c2 = p["c1"], p["c2"]
        e1, e2 = P(c1["V"], c1["J"], c1["a"], c1["b"]), P(c2["V"], c2["J"], c2["a"], c2["b"])
        f1 = lambda w: py_pass(w, c1["V"], c1["J"], c1["a"], c1["b"])  # noqa: E731
        f2 = lambda w: py_pass(w, c2["V"], c2["J"], c2["a"], c2["b"])  # noqa: E731
        return [("c1", e1, f1, True), ("c2", e2, f2, True), ("both", z3.And(e1, e2), lambda w: f1(w) and f2(w), True)]
    U, W, X, Y = p["U"], p["W"], p["X"], p["Y"]
    terms = [z3.And(m.act[U][k + 1], m.act[W][l + 1],
                    z3.Or(z3.And(m.x[U][k] == m.jid[X], m.x[U][k + 1] == m.jid[Y]),
                          z3.And(m.x[U][k] == m.jid[Y], m.x[U][k + 1] == m.jid[X])),
                    m.x[U][k] == m.x[W][l + 1], m.x[U][k + 1] == m.x[W][l],
                    m.t[U][k] < m.t[W][l + 1], m.t[W][l] < m.t[U][k + 1],
                    z3.Or(m.t[U][k + 1] <= R(T), m.t[W][l + 1] <= R(T)))
             for k in range(m.N[U]) for l in range(m.N[W])]
    met = z3.Or(terms) if terms else z3.BoolVal(False)
    pym = lambda w: py_ms(w, U, W, X, Y, T)  # noqa: E731
    return [("yes", met, pym, "yes"), ("no", z3.Not(met), pym, "no")]


def label_of(kind, st):
    """status dict -> label (None if any check is unknown). MS: sorted possible values; JFI: [category]."""
    if "unknown" in st.values():
        return None
    if kind == "JFI":
        return [jfi_category(st["c1"], st["c2"], st["both"])]
    return sorted(k for k, x in st.items() if x == "possible")
