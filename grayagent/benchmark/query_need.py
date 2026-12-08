"""multi(label): whether a full-log label leaves several answer values (used for the evidence classes AC / BC)."""
from __future__ import annotations


def multi(a1):
    if isinstance(a1, list):
        return len(a1) > 1
    if isinstance(a1, dict) and "min" in a1 and "may_not_happen" in a1:
        if a1["min"] is None:
            return bool(a1["may_not_happen"]) and not a1.get("never")
        return a1["max"] - a1["min"] > 0.5 or bool(a1["may_not_happen"])
    if isinstance(a1, dict):
        return any(v == "either" or (isinstance(v, list) and len(v) > 1) for v in a1.values())
    return False
