"""Round-6 robust question rules (2026-11-20). Ground truth structure only; never labels of other items, never models.

Replaces the module-level rules of hq_build (RC SQ IV DU PS AT OR) and hq_rep (FS YX RS DJ), which hard-coded a
vehicle and a k-th pass and made the WHOLE module raise when one template could not be built. Here every template is
built on its own; when it cannot be built only that template is skipped and the reason recorded. Wording is the same
as the old modules (texts below are copied from them); when the old rule applies, the same parameters are chosen, so
old maps give the same default questions whenever the old function did not raise.

Road nodes (map 'road_nodes', e.g. T05 R36_37: a point in the middle of a road that keeps a second road between the
same junctions) are never a junction parameter, are not counted as junction passes, not candidates of junction sets,
and carry no sensor (gen.world).

Fallbacks (only where the old rule would raise), structure-based, in this order:
  SQ seq2   first vehicle (A, B, C) with >= 4 junction passes: passes 2 and 4; else >= 2 passes: passes 1 and 2
  IV        first vehicle with >= 3 passes: (pass 1, pass 3, Z = pass 2)
  DU        C if it has >= 4 passes (old rule), else first of A, B with >= 4, else first vehicle with >= 2 passes
            (X = pass 1, Y = last pass)
  AT        A's 4th pass (old rule), else first vehicle with >= 4 passes, else the last pass of the first vehicle with a pass
  OR        skipped if no two first passes of different vehicles are >= 1 s apart among the first 5 passes
  FS / YX   the old rule needs a repeated pass; without one: FS = (first vehicle with a pass, its first junction), so the
            second pass may not happen; YX = (V, X = its first junction, Y = its second junction), count after Y
  RS / DJ   vehicle with most repeated junctions (old rule; may be 0 -> RS answer may be the empty set)
"""
from __future__ import annotations

from grayagent.benchmark import hq_build as HB

T = 80.0
VEH = "ABC"
NOTE = ("A pass is an arrival with 0 < t <= 80 s; the first plate sighting at t = 0 is not a pass. 'First' and "
        "'second' are in time order.")


def veh_text(scn):
    c = scn["context"]["vehicles"]
    return {v: f"vehicle {v} (plate {c[v]['plate']}, {c[v]['color']} {c[v]['vehicle_type']})" for v in VEH}


def road_nodes(scn):
    return set(scn["context"]["map"].get("road_nodes", ()))


def jpath(w, v, road):
    """Junction passes (j, t) of v in (0, 80], road nodes removed."""
    return [(j, t) for j, t in w[v][1:] if t <= T and j not in road]


# ---------------------------------------------------------------- text builders (wording of the old modules)
def q_rc(V, J, veh):
    return dict(fam="RC", form="count", params=dict(V=V, J=J), junctions=[J],
                text=f"How many times did {veh[V]} pass through junction {J} during 0 < t <= 80 s? "
                     f"(Every arrival at {J} in that window counts once; the first plate sighting at t = 0 does not count.)")


def q_sq(X, Y, kind):
    if kind == "seq3":
        return dict(fam="SQ", form="vehicle_set", kind="seq3", params=dict(X=X, Y=Y), junctions=[X, Y],
                    text=f"Which vehicles, during 0 < t <= 80 s, passed junction {X}, later passed junction {Y}, "
                         f"and after that passed junction {X} again?")
    return dict(fam="SQ", form="vehicle_set", kind="seq2", params=dict(X=X, Y=Y), junctions=[X, Y],
                text=f"Which vehicles, during 0 < t <= 80 s, passed junction {X} and later passed junction {Y}?")


def q_iv(V, X, Y, Z, veh):
    others = [u for u in VEH if u != V]
    return dict(fam="IV", form="vehicle_set", params=dict(V=V, X=X, Y=Y, Z=Z, others=others), junctions=[X, Y, Z],
                text=f"Consider the time interval from the first time {veh[V]} passed junction {X} (0 < t <= 80 s) "
                     f"to the first time after that it passed junction {Y}. Which of the other vehicles "
                     f"({', '.join(others)}) passed junction {Z} strictly inside that interval?")


def q_du(V, X, Y, veh):
    return dict(fam="DU", form="range", params=dict(V=V, X=X, Y=Y), junctions=[X, Y],
                text=f"How many seconds did {veh[V]} take from its first pass through junction {X} "
                     f"(0 < t <= 80 s) to its first pass through junction {Y} after that (also by t = 80 s)?")


def q_ps(V, seg, veh):
    return dict(fam="PS", form="segment_set", params=dict(V=V, tau=HB.TAU_PS), junctions=seg.split(">"),
                text=f"On which directed road segments could {veh[V]} be at time t = {HB.TAU_PS:g} s? "
                     f"(A vehicle is on segment P>Q between its arrival at P and its next arrival at Q.)")


def q_at(V, J, veh):
    return dict(fam="AT", form="range", params=dict(V=V, J=J), junctions=[J],
                text=f"At what time did {veh[V]} first pass through junction {J} during 0 < t <= 80 s?")


def q_or(U, J1, W, J2, veh):
    return dict(fam="OR", form="choice", params=dict(U=U, J1=J1, W=W, J2=J2), junctions=sorted({J1, J2}),
                text=f"Event 1 = the first time {veh[U]} passed junction {J1}; event 2 = the first time {veh[W]} "
                     f"passed junction {J2} (both counted only within 0 < t <= 80 s). Which happened first? "
                     "Possible values: \"first_event\" (event 1 strictly earlier), \"second_event\" (event 2 "
                     "strictly earlier), \"not_both\" (at least one of the two events did not happen by 80 s).")


def q_fs(V, J, veh):
    return dict(fam="FS", form="range", params=dict(V=V, J=J), junctions=[J],
                text=f"How many seconds passed between the first and the second time {veh[V]} passed junction {J}? {NOTE} "
                     f"If the second pass did not happen by 80 s, the event did not happen (use may_not_happen).")


def q_yx(V, X, Y, veh):
    return dict(fam="YX", form="count", params=dict(V=V, X=X, Y=Y), junctions=[X, Y],
                text=f"After the first time {veh[V]} passed junction {Y}, how many times did it pass junction {X} "
                     f"(passes at times strictly after that first pass of {Y}, up to 80 s)? {NOTE} If it never passed "
                     f"{Y} by 80 s, the answer is 0.")


def q_rs(V, rj, veh):
    return dict(fam="RS", form="junction_set", params=dict(V=V), junctions=rj,
                text=f"Which junctions did {veh[V]} pass at least twice during 0 < t <= 80 s? {NOTE} Every junction of "
                     f"the map is a candidate.")


def q_dj(V, rj, veh):
    return dict(fam="DJ", form="count", params=dict(V=V), junctions=rj,
                text=f"How many different junctions did {veh[V]} pass at least once during 0 < t <= 80 s? {NOTE} "
                     f"(A junction passed several times counts once.)")


# ---------------------------------------------------------------- default rules, one template at a time
def first_with(P, n, order=VEH):
    return next((v for v in order if len(P[v]) >= n), None)


def rules(scn, w):
    veh, road = veh_text(scn), road_nodes(scn)
    P = {v: jpath(w, v, road) for v in VEH}
    first = lambda v, j, after=0: HB._first([x for x in w[v] if x[0] not in road], j, after)  # noqa: E731
    out, notes = [], []

    def rc():
        c = sorted(((sum(1 for j2, _ in P[v] if j2 == j), v, j) for v in VEH for j in {j for j, _ in P[v]}),
                   key=lambda x: (-x[0], x[1], x[2]))
        if not c:
            raise LookupError("no junction pass in (0, 80]")
        return q_rc(c[0][1], c[0][2], veh)

    def sq():
        for v in VEH:
            arr = P[v]
            for i in range(len(arr)):
                for j in range(i + 1, len(arr)):
                    if arr[j][0] != arr[i][0] and any(arr[k][0] == arr[i][0] for k in range(j + 1, len(arr))):
                        return q_sq(arr[i][0], arr[j][0], "seq3")
        v = first_with(P, 4)
        if v:
            return q_sq(P[v][1][0], P[v][3][0], "seq2")
        v = first_with(P, 2)
        if v and P[v][0][0] != P[v][1][0]:
            return q_sq(P[v][0][0], P[v][1][0], "seq2")
        raise LookupError("no vehicle with two junction passes")

    def iv():
        for V in VEH:
            arr = P[V]
            for i in range(len(arr) - 2):
                X, Y = arr[i][0], arr[i + 2][0]
                s = first(V, X)
                e = first(V, Y, s) if s is not None else None
                if s is None or e is None or e - s < 10:
                    continue
                ev = sorted((t, j, u) for u in VEH if u != V for j, t in P[u] if s < t < e)
                if ev:
                    return q_iv(V, X, Y, ev[0][1], veh)
        V = "A" if len(P["A"]) >= 3 else first_with(P, 3)
        if V:
            return q_iv(V, P[V][0][0], P[V][2][0], P[V][1][0], veh)
        raise LookupError("no vehicle with three junction passes")

    def du():
        V = first_with(P, 4, "CAB")
        if V:
            X, Y = P[V][1][0], P[V][3][0]
            if X == Y:
                X, Y = P[V][0][0], P[V][3][0]
            return q_du(V, X, Y, veh)
        V = first_with(P, 2, "CAB")
        if V and P[V][0][0] != P[V][-1][0]:
            return q_du(V, P[V][0][0], P[V][-1][0], veh)
        raise LookupError("no vehicle with two different junction passes")

    def ps():
        return q_ps("B", HB.py_ps(w, "B"), veh)

    def at():
        V = "A" if len(P["A"]) >= 4 else first_with(P, 4)
        if V:
            return q_at(V, P[V][3][0], veh)
        V = first_with(P, 1)
        if V:
            return q_at(V, P[V][-1][0], veh)
        raise LookupError("no junction pass in (0, 80]")

    def or_():
        ev = [(v, j, t) for v in VEH for j, t in P[v][:5] if first(v, j) == t]
        pairs = sorted(((abs(a[2] - b[2]), a, b) for a in ev for b in ev if a[0] < b[0] and abs(a[2] - b[2]) >= 1.0),
                       key=lambda x: (x[0], x[1][:2], x[2][:2]))
        if not pairs:
            raise LookupError("no two first passes of different vehicles >= 1 s apart")
        _, (U, J1, _), (W, J2, _) = pairs[0]
        return q_or(U, J1, W, J2, veh)

    def rep_pick():
        rep = []
        for v in VEH:
            for j in sorted({j for j, _ in P[v]}):
                ts = sorted(t for jj, t in P[v] if jj == j)
                if len(ts) >= 2:
                    rep.append((ts[1], v, j))
        return sorted(rep)[0] if rep else None

    def fs():
        r = rep_pick()
        if r:
            return q_fs(r[1], r[2], veh)
        V = first_with(P, 1)
        if V:
            return q_fs(V, P[V][0][0], veh)
        raise LookupError("no junction pass in (0, 80]")

    def yx():
        r = rep_pick()
        if r:
            _, V, J = r
            a, b = sorted(t for j, t in P[V] if j == J)[:2]
            Y = next((j for j, t in P[V] if a < t < b and j != J), None)
            if Y:
                return q_yx(V, J, Y, veh)
        V = first_with(P, 2)
        if V and P[V][0][0] != P[V][1][0]:
            return q_yx(V, P[V][0][0], P[V][1][0], veh)
        raise LookupError("no vehicle with two different junction passes")

    def rs_dj():
        nrep = {v: sum(1 for j in {j for j, _ in P[v]} if sum(1 for j2, _ in P[v] if j2 == j) >= 2) for v in VEH}
        V2 = sorted(VEH, key=lambda v: (-nrep[v], v))[0]
        rj = sorted(j for j in {j for j, _ in P[V2]} if sum(1 for j2, _ in P[V2] if j2 == j) >= 2)
        return [q_rs(V2, rj, veh), q_dj(V2, rj, veh)]

    for name, f in (("RC", rc), ("SQ", sq), ("IV", iv), ("DU", du), ("PS", ps), ("AT", at), ("OR", or_),
                    ("FS", fs), ("YX", yx), ("RS/DJ", rs_dj)):
        try:
            r = f()
            for q in (r if isinstance(r, list) else [r]):
                q["module"] = "dev" if q["fam"] in ("RC", "SQ", "IV", "DU", "PS", "AT", "OR") else "rep"
                out.append(q)
        except LookupError as e:
            notes.append(f"{name}: skipped ({e})")
    return out, notes
