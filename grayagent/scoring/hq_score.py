"""Exact answer matching against an allowed answer set (used by active_score.exact for EC and RC).

Per item, against the set / interval the evidence allows (z3 labels in items.json):
  correct     the answer equals the allowed set (ranges: both ends within 0.5 s, may_not_happen flag equal);
  incorrect   the answer leaves out an allowed value (over-certain or wrong; ranges: an end more than 0.5 s inside
              the allowed interval, or may_not_happen false when the event may be missing);
  incomplete  the answer keeps every allowed value but adds impossible ones (too loose);
  unparsed    no usable JSON answer (counted as not correct, listed separately).
Also: unique_ok = the answer is a single value exactly when the allowed set is; has_truth = the true value is inside.
Automatic error tags for incorrect items: excludes_truth (the true value is not in the answer), over_certain (truth
kept but other allowed values dropped), endpoint (range only: every end error <= 2 s).
"""
from __future__ import annotations

import collections
import json

TOL = 0.5


def vstate(ans, v):
    must, may = set(ans.get("must") or []), set(ans.get("may") or [])
    return {"yes", "no"} if v in may else {"yes"} if v in must else {"no"}


def aset(state):
    return {"yes": {"yes"}, "no": {"no"}, "either": {"yes", "no"}}[state]


def norm(x):
    if isinstance(x, str):
        x = x.strip().replace(" ", "")
        try:
            return int(x)
        except ValueError:
            return x
    if isinstance(x, float) and x.is_integer():
        return int(x)
    return x


def score(it, ans):
    f, al, tr = it["form"], it["allowed"], it["truth"]
    r = {"item_id": it["item_id"], "fam": it["fam"], "condition": it["condition"]}
    if not isinstance(ans, dict):
        return {**r, "outcome": "unparsed"}
    try:
        if f in ("count", "segment_set", "choice"):
            A, S = {norm(x) for x in al}, {norm(x) for x in ans["possible_values"]}
            t = norm(tr)
            out = "correct" if S == A else "incorrect" if A - S else "incomplete"
            r.update(unique_ok=(len(S) == 1) == (len(A) == 1), has_truth=t in S)
            if out == "incorrect":
                r["tag"] = "excludes_truth" if t not in S else "over_certain"
        elif f == "po":
            miss = extra = excl = False
            for k, a in A_po.items() if (A_po := al) else []:
                sv = {norm(x) for x in (ans.get(k) or [])}
                miss |= bool(set(a) - sv)
                extra |= bool(sv - set(a))
                excl |= tr[k] not in sv
            out = "incorrect" if miss else "incomplete" if extra else "correct"
            r.update(unique_ok=all((len(a) == 1) == (len(ans.get(k) or []) == 1) for k, a in al.items()), has_truth=not excl)
            if miss:
                r["tag"] = "excludes_truth" if excl else "over_certain"
        elif f == "jf":
            bad = [k for k in A_ if ans.get(k) != A_[k]] if (A_ := al) else []
            out = "correct" if not bad else "incorrect"
            r.update(unique_ok=not bad, has_truth=None, jf_wrong_keys=bad)
            if bad:
                r["tag"] = "jf_" + "_".join(bad)
        elif f in ("vehicle_set", "pair_set", "junction_set"):
            per = {v: (aset(st), vstate(ans, v)) for v, st in al.items()}
            if any(a - s for a, s in per.values()):
                out = "incorrect"
            else:
                out = "correct" if all(a == s for a, s in per.values()) else "incomplete"
            r.update(unique_ok=all((len(s) == 1) == (len(a) == 1) for a, s in per.values()),
                     has_truth=all(tr[v] in s for v, (a, s) in per.items()))
            if out == "incorrect":
                r["tag"] = "excludes_truth" if not r["has_truth"] else "over_certain"
            r["per_vehicle"] = {v: [sorted(a), sorted(s)] for v, (a, s) in per.items()}
        elif f == "range":
            lo, hi, mnh = al["min"], al["max"], al["may_not_happen"]
            amin, amax, amnh = ans.get("min"), ans.get("max"), bool(ans.get("may_not_happen"))
            never = lo is None
            if never:
                out = "correct" if amin is None and amax is None and amnh else \
                      "incomplete" if amnh else "incorrect"
                has = amnh
            elif amin is None or amax is None:
                out, has = "incorrect", tr is None and amnh
            else:
                amin, amax = float(amin), float(amax)
                inside = amin > lo + TOL or amax < hi - TOL or (mnh and not amnh)
                exact = abs(amin - lo) <= TOL and abs(amax - hi) <= TOL and mnh == amnh
                out = "incorrect" if inside else "correct" if exact else "incomplete"
                has = (amnh if tr is None else amin - TOL <= tr <= amax + TOL)
                if out == "incorrect":
                    errs = [e for e in (amin - lo, hi - amax) if e > TOL]
                    r["tag"] = "excludes_truth" if not has else \
                        "endpoint" if errs and max(errs) <= 2 and not (mnh and not amnh) else "over_certain"
            det_a = (not never) and hi - lo <= TOL and not mnh
            det_s = amin is not None and amax is not None and float(amax) - float(amin) <= TOL and not amnh
            r.update(unique_ok=det_a == det_s, has_truth=has)
            if out == "incorrect" and "tag" not in r:
                r["tag"] = "excludes_truth" if not has else "over_certain"
        else:
            raise ValueError(f)
    except (KeyError, TypeError, ValueError) as e:
        return {**r, "outcome": "unparsed", "why": str(e)[:100]}
    le = lenient(it, ans)
    r["lenient_correct"] = (out == "correct") if le is None else le      # ranges: same as the main reading
    return {**r, "outcome": out}


def lenient(it, ans):
    """Secondary reading: values that are possible only with a time exactly on a threshold ('boundary') may be left
    out. Correct-lenient = every robustly possible value is in the answer and nothing outside the allowed set is.
    Ranges are not re-scored (None: the main reading is used)."""
    raw, f = it.get("label_raw"), it["form"]
    try:
        if f in ("count", "segment_set", "choice"):
            vals = raw["values"] if "values" in raw else raw
            rob = {norm(k) for k, v in vals.items() if v["status"] == "robust"}
            S = {norm(x) for x in ans["possible_values"]}
            return rob <= S <= {norm(x) for x in it["allowed"]}
        if f in ("vehicle_set", "pair_set", "junction_set"):
            out = True
            for v in it["allowed"]:
                rob = {k for k, x in raw[v].items() if x["status"] == "robust"}
                s = vstate(ans, v)
                out &= rob <= s <= aset(it["allowed"][v])
            return out
    except (KeyError, TypeError, AttributeError):
        return False
    return None


def table(rows, key):
    g = collections.defaultdict(list)
    for x in rows:
        g[key(x)].append(x)
    out = {}
    for k in sorted(g):
        xs = g[k]
        c = collections.Counter(x["outcome"] for x in xs)
        out[k] = {"n": len(xs), **{o: c[o] for o in ("correct", "incorrect", "incomplete", "unparsed")},
                  "lenient_correct": sum(bool(x.get("lenient_correct")) for x in xs),
                  "missed_feasible": c["incorrect"],          # left out at least one value the evidence allows
                  "excluded_truth": sum(x.get("tag") == "excludes_truth" for x in xs),   # ... and the true one among them
                  "unique_ok": sum(bool(x.get("unique_ok")) for x in xs),
                  "has_truth": sum(bool(x.get("has_truth")) for x in xs)}
    return out
