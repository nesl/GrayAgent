"""Agent failure decomposition. CPU only; reads runs/<tag>/results.jsonl + scores.json.

Every finished job is placed on two axes that the scorer already measures:
  evidence axis  ES: did the HELD evidence (start logs + queries that ran) reach the full-log label of the deployment?
  answer axis    EC : is the answer exactly what the held evidence allows (faithful to what the agent actually saw)?
and the start condition (A: start sufficient; B: start insufficient). Categories (mutually exclusive, in this order):
  OK            ES and EC                                    joint success
  F1 zero-query premature stop   B-type start, 0 queries, ES false
  F2 insufficient acquisition    B-type start, >= 1 query, ES false   (split: F2-E stopped with budget left / F2-B used all 5)
  F3 synthesis error with sufficient evidence   ES true, EC false   (wrong although the held evidence fixes the answer)
  run error / no answer / UNKNOWN (held relabel unfinished) kept apart ('no answer' includes a job that kept calling
  tools until the 8-round cap and never submitted: a non-stopping failure, counted apart from F1-F3).
F4 unnecessary queries is an orthogonal behaviour / cost flag that OVERLAPS the categories above, not a failure class: A-type start and >= 1 query (the start already
was at full-log level). It is reported with whether the job still ended OK.
Within F1 / F2 the answer axis is reported too: 'faithful' (answer = what the held evidence allows; the failure is only
missing evidence) vs 'unfaithful' (also over- or under-certain relative to the held evidence). Over- / under-certain is
hq_score's outcome against the held label: incorrect (excludes an allowed value: over-certain or excludes truth) vs
incomplete (allows a value the held evidence rules out: under-certain).
  python -m grayagent.analysis.failure_decomp MANIFEST TAG [TAG ...]
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

from grayagent import paths as P

B = P.RUNS


def held_outcome(x, held, ans):
    from grayagent.scoring import hq_score as SC
    try:
        return SC.score(dict(x, allowed=held, condition=x.get("condition", "E1")), ans)["outcome"]
    except Exception:  # noqa: BLE001
        return "unparsed"


def classify(man, tag):
    items = {x["input_id"]: x for x in json.loads(P.manifest(man).read_text())["items"]}
    res = {}
    for l in (P.RUNS / tag / "results.jsonl").read_text().splitlines():
        r = json.loads(l)
        if r["input_id"] in items:
            res[r["input_id"]] = r
    sc = {s["input_id"]: s for s in json.loads((P.RUNS / tag / "scores.json").read_text())}
    rows = []
    for iid, x in items.items():
        r, s = res.get(iid), sc.get(iid)
        a_start = x["ev_class"].startswith("A")
        row = {"input_id": iid, "fam": x["fam"], "cls": x["ev_class"], "item_id": x["item_id"],
               "held": bool(x.get("start_windows")), "condition": x["condition"]}
        if r is None or r.get("status") != "done":
            row["cat"] = "run error"
        elif r.get("answer") is None or s is None:
            row["cat"] = "no answer"
        elif s.get("held_status") != "ok":
            row["cat"] = "UNKNOWN"
        else:
            nq = r.get("n_queries") or 0
            row.update(nq=nq, EC=bool(s["EC"]), ES=bool(s["ES"]), RC=bool(s["RC"]))
            if s["ES"] and s["EC"]:
                row["cat"] = "OK"
            elif s["ES"]:
                row["cat"] = "F3"
            elif nq == 0:
                row["cat"] = "F1"
            else:
                row["cat"] = "F2-B" if nq >= 5 else "F2-E"
            if not s["EC"]:
                row["held_outcome"] = held_outcome(x, s["held_label"], r["answer"])
            row["F4"] = a_start and nq > 0
        rows.append(row)
    return rows


def table(rows, title):
    L = [f"### {title}", "", "| start | n | OK | F1 zero-query stop | F2-E queried, stopped with budget left | F2-B queried, budget used up | "
         "F3 sufficient evidence, wrong answer | run error / no answer / UNKNOWN | F4 unnecessary queries (still OK) |",
         "|---|---|---|---|---|---|---|---|---|"]
    for name, sel in (("A, AC (start sufficient)", lambda r: r["cls"].startswith("A")),
                      ("B, BC (start insufficient)", lambda r: r["cls"] in ("B", "BC")), ("all", lambda r: True)):
        rr = [r for r in rows if sel(r)]
        c = collections.Counter(r["cat"] for r in rr)
        f4 = [r for r in rr if r.get("F4")]
        L.append(f"| {name} | {len(rr)} | {c['OK']} | {c['F1']} | {c['F2-E']} | {c['F2-B']} | {c['F3']} | "
                 f"{c['run error'] + c['no answer'] + c['UNKNOWN']} | {len(f4)} ({sum(r['cat'] == 'OK' for r in f4)}) |")
    ff = [r for r in rows if r["cat"] in ("F1", "F2-E", "F2-B")]
    fa = collections.Counter((r["cat"][:2], "faithful" if r["EC"] else r.get("held_outcome", "?")) for r in ff)
    L += ["", "Answer axis inside F1 / F2 (faithful = the answer is exactly what the held evidence allows; incorrect = "
          "over-certain or excludes an allowed value; incomplete = under-certain):", ""]
    for k in sorted(fa):
        L.append(f"- {k[0]} {k[1]}: {fa[k]}")
    L += ["", "By template (OK / F1 / F2 / F3):", "", "| template | n | OK | F1 | F2 | F3 |", "|---|---|---|---|---|---|"]
    for f in sorted({r["fam"] for r in rows}):
        c = collections.Counter(r["cat"] for r in rows if r["fam"] == f)
        L.append(f"| {f} | {sum(c.values())} | {c['OK']} | {c['F1']} | {c['F2-E'] + c['F2-B']} | {c['F3']} |")
    return L


def main(man, tags):
    out = ["# Failure decomposition", "", "Categories as defined in failure_decomp.py (evidence axis = ES, answer axis = EC).", ""]
    for t in tags:
        rows = classify(man, t)
        (P.RUNS / t / "failure_decomp.json").write_text(json.dumps(rows, indent=1) + "\n")
        out += table(rows, f"{t} ({Path(man).name})") + [""]
    text = "\n".join(out) + "\n"
    (P.RUNS / f"FAILURE_DECOMP_{'_'.join(tags)}.md").write_text(text)
    print(text)


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main(sys.argv[1], sys.argv[2:])
