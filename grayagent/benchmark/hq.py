"""Higher-level question prototypes over the world model (development only; no question set is built here).

A world is {vehicle: [(junction, arrival_time), ...]} from the vehicle's anchor (first plate record) onward; the last
entry is the arrival at the end of the segment the vehicle is on at t_now (time >= t_now). Junctions are points
crossed in zero time; a vehicle is on segment X>Y between consecutive arrivals (X, a1), (Y, a2).

Definitions (fixed here, before any case is evaluated):
  meet(A, B, t)        A and B drive the same road in opposite directions with overlapping intervals:
                       A on X>Y during [a1, a2], B on Y>X during [b1, b2], a1 < b2 and b1 < a2. On a two-way road
                       they must then pass each other; the meeting happens no later than min(a2, b2), so it counts as
                       having happened by t if min(a2, b2) <= t. Same-direction overlap (following) is not a meeting.
  meet_count(A, B, t)  number of such (A traversal, B traversal) pairs with min(a2, b2) <= t.
  close_pass(A, B, J, tau, t)
                       A and B pass junction J within tau seconds of each other (|ta - tb| <= tau, both <= t);
  close_count(A, B, tau, t)
                       number of such (junction, A arrival, B arrival) triples over all junctions.
  between(B, J, A, J1, J2, t)
                       B passes J strictly between A's first arrival at J1 and A's first arrival at J2 after it
                       (both A arrivals <= t; if either is missing the answer is no).
  returns(A, J1, J2, t)
                       A passes J1, later J2, and later J1 again, all <= t (a composite sequence with a repetition).
  passes(A, J, t)      number of A's arrivals at J with time <= t (repeated events).
  duration(A, J1, J2, t)
                       seconds from A's first arrival at J1 to its first arrival at J2 after that (None if missing).
"""
from __future__ import annotations


def segs(path):
    return [(a, b, ta, tb) for (a, ta), (b, tb) in zip(path, path[1:])]


def meet_count(w, A, B, t):
    n = 0
    for x, y, a1, a2 in segs(w[A]):
        for u, v, b1, b2 in segs(w[B]):
            if (u, v) == (y, x) and a1 < b2 and b1 < a2 and min(a2, b2) <= t:
                n += 1
    return n


def close_count(w, A, B, tau, t, junction=None):
    return sum(1 for ja, ta in w[A] for jb, tb in w[B]
               if ja == jb and (junction is None or ja == junction) and ta <= t and tb <= t and abs(ta - tb) <= tau)


def first_after(path, j, after, t):
    return min((tt for jj, tt in path if jj == j and after < tt <= t), default=None)


def between(w, B, J, A, J1, J2, t):
    s = first_after(w[A], J1, float("-inf"), t)
    e = first_after(w[A], J2, s, t) if s is not None else None
    if s is None or e is None:
        return "no"
    return "yes" if any(jj == J and s < tt < e for jj, tt in w[B]) else "no"


def returns(w, A, J1, J2, t):
    s = first_after(w[A], J1, float("-inf"), t)
    m = first_after(w[A], J2, s, t) if s is not None else None
    r = first_after(w[A], J1, m, t) if m is not None else None
    return "yes" if r is not None else "no"


def passes(w, A, J, t):
    return sum(1 for jj, tt in w[A] if jj == J and tt <= t)


def segment_at(w, A, tau):
    """The directed segment A is on at time tau (ta <= tau < tb between consecutive arrivals), or None."""
    for (a, ta), (b, tb) in zip(w[A], w[A][1:]):
        if ta <= tau < tb:
            return f"{a}>{b}"
    return None


def first_time(w, A, J, t):
    """A's first arrival time at J with time <= t, or None (event did not happen by t)."""
    return first_after(w[A], J, float("-inf"), t)


def order(w, e1, e2, t):
    """Order of two events (vehicle, junction) = first arrivals by t: '<', '>', '=' or None if either is missing."""
    a, b = first_time(w, *e1, t), first_time(w, *e2, t)
    if a is None or b is None:
        return None
    return "<" if a < b else ">" if a > b else "="


def duration(w, A, J1, J2, t):
    s = first_after(w[A], J1, float("-inf"), t)
    e = first_after(w[A], J2, s, t) if s is not None else None
    return None if e is None else round(e - s, 3)
