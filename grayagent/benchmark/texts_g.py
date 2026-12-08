"""Question texts of the composite templates G1 (6.2 referent-conditioned counting) and G3 (6.3 event-bounded
counting), as used by build.py for the benchmark questions."""
from __future__ import annotations

NOTE = "A pass is an arrival with 0 < t <= 80 s; the first plate sighting at t = 0 is not a pass."


def vd(ctx, v):
    c = ctx["vehicles"][v]
    return f"vehicle {v} (plate {c['plate']}, {c['color']} {c['vehicle_type']})"


def text_g1(ctx, J, K):
    return (f"Let X be the vehicle (A, B or C) whose first pass of junction {J} came earliest, counting only passes "
            f"with 0 < t <= 80 s. How many times did X pass junction {K} during 0 < t <= 80 s? Possible values: a "
            f"count (0, 1, 2, ...); \"tie\" if two or more vehicles have exactly the same earliest first-pass time at "
            f"{J} (X is then not defined and no count is given); \"no_vehicle\" if no vehicle passed {J} during "
            f"0 < t <= 80 s. Which vehicle X is may itself be uncertain: X and its count are determined in the same "
            f"world, and the answer set covers every consistent world. {NOTE}")


def text_g3(ctx, V, X, Y):
    return (f"How many times did {vd(ctx, V)} pass junction {X} strictly after its first pass of junction {Y} and "
            f"strictly before its second pass of {Y}? Both bounds are strict; the second pass of {Y} is its first pass "
            f"of {Y} strictly after the first one. If it did not pass {Y} at least twice during 0 < t <= 80 s, answer "
            f"\"not_twice\". Possible values: a count (0, 1, 2, ...) or \"not_twice\". {NOTE}")
