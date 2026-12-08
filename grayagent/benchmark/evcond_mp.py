"""Evidence-condition class of the MP (meeting, possible / impossible) test questions. CPU only, no model call.
Held-out meeting test worlds of core_test_worlds.json only; labels from the committed frozen-rule sets.

Fixed, bounded rule, written before running:
  E0  = relabel with t = 0 records only;  H1 = the 5 sensors with most records in [0, t_now], full windows
  A   (start evidence already sufficient)   E0 finished and E0 == E1
  B  (start insufficient, completable)     E0 finished, E0 != E1, H1 finished and H1 == E1 (5 logs <= budget 5)
  excluded                                  E0 or H1 a solver unknown (never read as real uncertainty), or H1 != E1
                                            (completion within budget not shown); reason recorded
Same relabel path and cache as evcond.py (active_score.relabel_sub, 900 s wall, 300 s per check).
Writes core_evidence_classes_meeting.json.   python -m grayagent.benchmark.evcond_mp
All 4 questions were excluded (none is in the Core Benchmark); their world sets (fz1_I, bv1_Ix) are not shipped, so this
script only documents the rule; the result is data/labels/core_evidence_classes_meeting.json.
"""
from __future__ import annotations

from grayagent import paths as P

import json
from concurrent.futures import ThreadPoolExecutor

from grayagent.benchmark import evcond as EV

SRC = [("fz1_I", "items_v11.json"), ("bv1_Ix", "items.json")]


def pool():
    tw = json.loads((P.LABELS / "core_test_worlds.json").read_text())["meeting"]
    out = {}
    for st, f in SRC:
        for x in json.loads((EV.H / st / f).read_text()):
            w = f"MT|{'T05' if x['map'] == 'T05' else 'BB'}|{x['seed']}"
            if x["fam"] == "MP" and x["condition"] == "E1" and x["in_run"] and x["allowed"] is not None and w in tw:
                out.setdefault(x["item_id"], dict(x, _set=st, _file=f"data/sets/{st}/{f}", _world=w))
    return list(out.values())


def main():
    assert EV.SPLIT == "test"
    from grayagent.scoring.hq_active_score import same

    def f(x):
        e1 = x["allowed"]
        rec = {"item_id": x["item_id"], "fam": "MP", "world": x["_world"], "scenario_id": x["scenario_id"],
               "label_source": {"set": x["_set"], "file": x["_file"]}, "E1": e1, "e1_non_unique": False}
        e0, s0 = EV.lab(x, [], "mp_e0")
        rec.update(E0=e0, E0_status=s0)
        if e0 is None:
            rec.update(conditions=[], excluded=f"E0 relabel solver unknown ({s0})")
            return rec
        if same(e0, e1):
            rec.update(conditions=["A:E0"], minimal=[])
            return rec
        h = EV.h1(x)
        l, s = EV.lab(x, h, "mp_h1")
        rec.update(H1=h, H1_label=l, H1_status=s)
        if l is None:
            rec.update(conditions=[], excluded=f"H1 relabel solver unknown ({s})")
        elif same(l, e1):
            rec.update(conditions=["B:E0"], sufficient_source="H1")
        else:
            rec.update(conditions=[], excluded="H1 label != E1: completion within budget not shown")
        return rec
    xs = pool()
    with ThreadPoolExecutor(8) as ex:
        rows = list(ex.map(f, xs))
    EV.B.mkdir(parents=True, exist_ok=True)
    (EV.B / "core_evidence_classes_meeting.json").write_text(json.dumps(rows, indent=1, default=str))
    for r in rows:
        print(r["world"], r["conditions"], r.get("excluded", ""), r["E0_status"], r.get("H1_status"))


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main()
