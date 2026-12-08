"""TQP / LQP policy search (TRAINING-TIME ORACLE): offline search over a small grammar of generic, id-free query orderings, scored per
question type on the TRAIN pool by whether the first k sensors of the ordering contain the minimal sufficient set M.
The result table (no ids) plus one example question per type is given to the model, which writes the policy.
  python -m grayagent.methods.policy_search            # prints the table
  python -m grayagent.methods.policy_search --induce NAME --seed S
"""
import argparse
import collections
import hashlib
import json
import re
import time
from pathlib import Path

from grayagent.methods import oracle_feat as F

from grayagent import paths as P

B = P.MANIFESTS
ANON = {"event_camera": 0, "presence": 1, "radar": 2, "appearance_rgb": 3, "lpr_rgb": 4}


def dist(e, named, anchor):
    hn = e["hops_named"] if e["hops_named"] is not None else 99
    hv = e["hops_vehicle"] if e["hops_vehicle"] is not None else 99
    if anchor == "named":
        return hn if named else hv
    if anchor == "vehicle":
        return hv
    return min(hn, hv)


POLICIES = {}
for anchor, aname in (("named", "nearest to the junctions named in the question (if none is named: nearest along the "
                                "asked vehicle's heading at t = 0)"),
                      ("vehicle", "nearest along the asked vehicle's heading at t = 0"),
                      ("both", "nearest to either a named junction or the asked vehicle's heading")):
    for kp, kname in (("any", "any sensor kind"), ("anon", "anonymous / appearance sensors before plate cameras at equal distance"),
                      ("plate", "plate cameras before other kinds at equal distance")):
        POLICIES[f"{aname}; {kname}"] = (anchor, kp)
POLICIES["plate cameras first anywhere, then by distance to named junctions"] = ("platefirst", "plate")


def order(x, pol):
    anchor, kp = pol
    c, named, vs, t0, sens = F.item_info(x)
    d = {e["sensor"]: e for e in F.describe(x, list(sens))}

    def key(s):
        e = d[s]
        k = ANON[e["kind"]] if kp == "anon" else (-ANON[e["kind"]] if kp == "plate" else 0)
        if anchor == "platefirst":
            return (e["kind"] != "lpr_rgb", dist(e, named, "named"))
        return (dist(e, named, anchor), k)
    return sorted(d, key=key)


def table(manifest="train_manifest.json", k=5):
    xs = [x for x in json.loads((B / manifest).read_text())["items"] if x.get("min_sufficient_set")]
    by = collections.defaultdict(list)
    for x in xs:
        by[x["fam"]].append(x)
    out = []
    for fam, its in sorted(by.items()):
        row = {"fam": fam, "n": len(its), "example": its[0]["question"], "mean_M": sum(len(x["min_sufficient_set"]) for x in its) / len(its),
               "named_in_q": sum(bool(F.item_info(x)[1]) for x in its), "cov": {}}
        for p, pol in POLICIES.items():
            row["cov"][p] = sum({w[0] for w in x["min_sufficient_set"]} <= set(order(x, pol)[:k]) for x in its)
        out.append(row)
    return out


def render(rows):
    code = {p: f"O{i}" for i, p in enumerate(POLICIES, 1)}
    L = ["Query orderings tested (each takes sensors in this order, full windows):"] + [f"  {c}: {p}" for p, c in code.items()] + [""]
    for i, r in enumerate(rows, 1):
        best = max(r["cov"].values())
        ex = re.sub(r"\bJ\d+\b", "J?", r["example"])
        L.append(f"### Question type {i} ({r['n']} training questions; a junction is named in {r['named_in_q']} of them; "
                 f"the deciding set has {r['mean_M']:.1f} sensors on average)\nExample wording (junction names hidden): {ex}\n"
                 "Fraction of training questions where the first 5 sensors of each query ordering include a full deciding set:")
        lv = collections.defaultdict(list)
        for p, v in r["cov"].items():
            lv[v].append(p)
        for v in sorted(lv, reverse=True)[:3]:
            L.append(f"  {v}/{r['n']}{' (best)' if v == best else ''}: " + " ".join(code[p] for p in lv[v]))
    return "\n".join(L)


PROMPT = """You are improving your own approach to a task you have practised: answering questions about vehicles on a road network from sensor records, with at most 5 calls of query_observations(sensor_id, start_time, end_time) per question.

{task}

An offline analysis of many training questions (TRAINING-ONLY: it used hidden data that you will NOT have when answering) found, for each question, a small "deciding set" of sensors whose complete [0, now] logs fix the answer as precisely as all logs would. It then tested simple query orderings that use only information visible in the question and the map, and counted how often the first 5 sensors of each ordering contain a full deciding set. In your own unguided attempts on these training questions you stopped without any query in {f1} of {n} questions, and {pq}% of your queries went to plate cameras, while {pm}% of deciding sensors are event cameras, presence detectors, radars or appearance cameras at or next to the junctions named in the question.

{table}

# Your task
Write a compact query-and-stop policy for future questions of this task. Structure it by kind of question, each kind identified only by the wording of the question. For each kind say in one or two short lines which sensors to query first (by their position relative to the question and the map, and by kind) and when to stop. Merge kinds that share the same rule. End with general rules: always query full windows [0, now]; before answering, list the alternatives the held evidence still allows and, if queries remain, query a sensor that could decide between them. Do not name specific junctions, sensors, vehicles or worlds. At most 400 words, plain text. Reply with the policy only, between a line BEGIN STRATEGY and a line END STRATEGY.
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--induce", help="verbalise the search result into a textual query policy (TQP) named NAME")
    ap.add_argument("--config", default=str(P.CONFIGS / "qwen36.json"), help="model config for --induce")
    ap.add_argument("--native-tag", default="train_qwen36_native_seed0", help="native run on the training pool (query statistics)")
    ap.add_argument("--prompt-only", action="store_true", help="with --induce: print the verbalisation prompt, no model call")
    ap.add_argument("--totals", action="store_true", help="print the training coverage of every ordering (appendix table)")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    rows = table()
    if a.totals:
        n = sum(r["n"] for r in rows)
        for i, p in enumerate(POLICIES, 1):
            print(f"O{i}\t{sum(r['cov'][p] for r in rows)}/{n}\t{p}")
        return
    txt = render(rows)
    if not a.induce:
        print(txt)
        return
    from grayagent.methods.select_strategy import content_ok, counts
    from grayagent.agent.llm import Client, load_config
    out = P.STRATEGIES / "TQP"
    assert a.prompt_only or not (out / f"{a.induce}.meta.json").exists()
    task = (P.STRATEGIES / "learning_pack/task.md").read_text()
    xs = {x["input_id"]: x for x in json.loads((B / "train_manifest.json").read_text())["items"]}
    rs = [json.loads(l) for l in (P.RUNS / a.native_tag / "results.jsonl").read_text().splitlines()]
    rs = [r for r in rs if r.get("status") == "done" and r["input_id"] in xs]
    kq = [e["kind"] for r in rs for e in F.describe(xs[r["input_id"]], [q["sensor_id"] for q in r["queries"] if q.get("ran")])]
    km = [e["kind"] for x in xs.values() for e in F.describe(x, [w[0] for w in x["min_sufficient_set"]])]
    prompt = PROMPT.format(task=task, table=txt, f1=sum(not r.get("n_queries") for r in rs), n=len(rs),
                           pq=round(100 * kq.count("lpr_rgb") / len(kq)), pm=round(100 - 100 * km.count("lpr_rgb") / len(km)))
    if a.prompt_only:
        print(prompt, end="")
        return
    cfg = load_config(Path(a.config))
    cfg.seed = a.seed
    cl = Client(cfg)
    cl.close_truncated = True
    t0 = time.time()
    r = cl.chat([{"role": "user", "content": prompt}])
    m = re.search(r"BEGIN STRATEGY\s*(.*?)\s*END STRATEGY", r.get("content") or "", re.S)
    strat = (m.group(1) if m else "").strip()
    ok, why = content_ok(strat)
    valid = bool(m) and 0 < len(strat.split()) <= 500 and ok
    (out / f"{a.induce}.prompt.txt").write_text(prompt)
    (out / f"{a.induce}.raw.json").write_text(json.dumps(r, indent=1, default=str))
    (out / f"{a.induce}.txt").write_text(strat + "\n")
    meta = {"name": a.induce, "method": "TQP: offline policy search (training-time oracle) + model verbalisation",
            "seed": a.seed, **counts(strat), "valid": valid, "content_check": why,
            "strategy_sha256": hashlib.sha256((strat + "\n").encode()).hexdigest(), "usage": r.get("usage"),
            "seconds": round(time.time() - t0, 1), "search_table": rows}
    (out / f"{a.induce}.meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    print(json.dumps({k: meta[k] for k in ("name", "valid", "words", "content_check")}))
    print(strat)


if __name__ == "__main__":
    main()
