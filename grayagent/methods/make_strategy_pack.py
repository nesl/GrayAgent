"""Shared material pack for the formal strategy comparison (protocol fixed 2026-11-21 before any
candidate is generated). CPU only. Every author / inducer receives exactly the files of its view and nothing else:

  task.md               the agent's task text (system prompt + querying section, window written as [0, t_now]) and the
                        answer-format text per template family; identical to what the agent sees
  tools.json            the two tool definitions (query_observations, submit_answer) as given to the agent
  learning attempts     the learning-split practice attempts of the Native runs (Native Qwen3.6 / Qwen3.8 on learning_manifest.json; 23 questions each,
                        2 learning worlds T05 195000 / 195500), rendered with the same per-attempt block and offline check
                        as the night induction (block below). Three VIEWS (user decision 2026-11-21):
                          learning_attempts_AB.md   both runs, anonymised Agent A / Agent B      -> view H_AH (H and AH)
                          learning_attempts_qwen36.md  Qwen3.6's own 23 attempts ("your attempts")   -> view L_qwen36
                          learning_attempts_qwen38.md  Qwen3.8's own 23 attempts                     -> view L_qwen38
                        A model never sees the other model's attempts when inducing its own L.
  brief.md              the writing brief (same rules as the L induction tail: general rules only, <= 500 words, ...)
  MANIFEST.json         sha256 of each file, the agent mapping (kept out of the files given to authors), sources
Not included for anyone: development-world material and results (used only for the selection metric, which authors do
not see), and anything from the frozen v1.0 test (questions, labels, trajectories, aggregate results).
  python -m grayagent.methods.make_strategy_pack      (needs runs learn_qwen36_native_seed0 / learn_qwen38_native_seed0, scored with steps)
"""
from __future__ import annotations

import hashlib
import json

from grayagent import paths as P
from grayagent.agent import hq_run as HR

OUT = P.STRATEGIES / "learning_pack"
SETS = [("Agent A", "learn_qwen36_native_seed0"), ("Agent B", "learn_qwen38_native_seed0")]
WORDS = 500                     # hard cap (user decision 2026-11-21; was 250)
BRIEF = """Write strategy notes for future questions of this task: general rules on deciding whether to query, which sensors and time windows to query, when to stop, and how to state the answer set exactly. Base them on the task description, the tool definitions and the practice attempts provided. Do not name specific junctions, sensors, vehicles, worlds or practice questions. At most {w} words, plain text, numbered rules."""


def block(k, x, row, sc, st):
    T = float(x["t_now"])
    fmt = HR.FORMAT[x["form"]].replace("(by t = 80 s)", f"(by t = {T:g} s)")
    L = [f"### Practice {k} (template {x['fam']})", f"Question: {x['question']}", f"Answer format: {fmt}",
         "Evidence at the start: only the t = 0 plate records; every sensor's log was queryable"]
    ran = [q for q in row["queries"] if q.get("ran")]
    steps = {s["query"]: s for s in st.get("steps", [])}
    if ran:
        L.append("Your queries in order:")
        for i, q in enumerate(ran, 1):
            s = steps.get(i)
            nar = "unknown (solver unfinished)" if not s or s["narrowed"] is None else "narrowed" if s["narrowed"] else "unchanged"
            L.append(f"  {i}. {q['sensor_id']} [{q['start_time']}, {q['end_time']}] -> {q.get('n_records')} record(s); "
                     f"allowed answers after this query: {nar}")
    else:
        L.append("Your queries: none")
    L.append(f"Your answer: {json.dumps(row.get('answer'))}")
    held = sc.get("held_label")
    c1 = "unknown (solver unfinished)" if sc.get("EC") is None else "yes" if sc["EC"] else "no"
    c2a = "unknown (solver unfinished)" if sc.get("ES") is None else "yes" if sc["ES"] else "no"
    L.append(f"Check: answer matched what your evidence allowed: {c1} (allowed under your evidence: {json.dumps(held)}); "
             f"final evidence reached the level of all queryable logs: {c2a}.")
    return "\n".join(L)


def render():
    from grayagent.agent import hq_active as HA
    xs = {x["input_id"]: x for x in json.loads((P.MANIFESTS / "learning_manifest.json").read_text())["items"]}
    assert all(x["split"] == "learn" for x in xs.values())
    parts = []
    for name, tag in SETS:
        rows = {}
        for l in (P.RUNS / tag / "results.jsonl").read_text().splitlines():
            r = json.loads(l)
            if r.get("status") == "done":
                rows[r["input_id"]] = r
        sc = {r["input_id"]: r for r in json.loads((P.RUNS / tag / "scores.json").read_text())}
        st = json.loads((P.RUNS / tag / "steps.json").read_text())
        ids = [i for i in sorted(rows) if i in sc and i in xs]
        blocks = [block(k, xs[i], rows[i], sc[i], st.get(i, {})) for k, i in enumerate(ids, 1)]
        blocks = [b.replace("### Practice", f"### {name}, practice").replace("Your queries", "The agent's queries")
                   .replace("Your answer", "The agent's answer").replace("answer matched what your evidence allowed",
                   "answer matched what the agent's evidence allowed").replace("allowed under your evidence",
                   "allowed under the agent's evidence").replace("final evidence reached", "the agent's final evidence reached")
                  for b in blocks]
        own = [block(k, xs[i], rows[i], sc[i], st.get(i, {})) for k, i in enumerate(ids, 1)]
        parts.append((name, tag, len(ids), "\n\n".join(blocks), "\n\n".join(own)))
    qsec = HA.QUERY_SECTION.strip().replace("[0, 80] s", "[0, t_now] s (t_now is stated in each question)")
    task = "# Task given to the agent\n\n" + HA.SYSTEM.strip() + "\n\n" + qsec + "\n"
    att = "# Practice attempts on the learning split (offline check of each attempt included)\n\n" + \
          "\n\n".join(f"## {n} ({k} attempts)\n\n{body}" for n, _, k, body, _ in parts) + "\n"
    own = {tag: f"# Your practice attempts on the learning split ({k} attempts; offline check of each attempt included)\n\n{ob}\n"
           for _, tag, k, _, ob in parts}
    return task, json.dumps(HA.TOOLS, indent=1) + "\n", att, own, parts


def main():
    task, tools, att, own, parts = render()
    OUT.mkdir(parents=True, exist_ok=True)
    old = OUT / "learning_attempts.md"            # unsplit file of 76dfc336, never used by any author or run
    if old.exists():
        old.unlink()
    files = {"task.md": task, "tools.json": tools, "brief.md": BRIEF.format(w=WORDS) + "\n",
             "learning_attempts_AB.md": att, "learning_attempts_qwen36.md": own["learn_qwen36_native_seed0"],
             "learning_attempts_qwen38.md": own["learn_qwen38_native_seed0"]}
    for k, v in files.items():
        (OUT / k).write_text(v)
    sha = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in files.items()}
    common = ["task.md", "tools.json", "brief.md"]
    views = {"H_AH": common + ["learning_attempts_AB.md"], "L_qwen36": common + ["learning_attempts_qwen36.md"],
             "L_qwen38": common + ["learning_attempts_qwen38.md"]}
    man = {"version": "learning_pack (views)", "fixed": "2026-11-21 PST, before any H / AH / L candidate; supersedes the unsplit "
           "pack of commit 76dfc336, which no author or run used", "words_limit": WORDS, "files": sha,
           "views": {v: {"files": fs, "sha256": hashlib.sha256("".join(sha[f] for f in fs).encode()).hexdigest()}
                     for v, fs in views.items()},
           "view_use": {"H_AH": "human-only and agent-assisted human authors (same fixed experience pool of both agents)",
                        "L_qwen36": "L induction by Qwen3.6 from its OWN 23 attempts only",
                        "L_qwen38": "L induction by Qwen3.8 from its OWN 23 attempts only"},
           "agents": {n: t for n, t, *_ in parts}, "attempts": {n: k for n, _, k, *_ in parts},
           "learning_worlds": ["MT|T05|195000", "MT|T05|195500"],
           "excluded": "development-world material and results; everything from the frozen v1.0 test"}
    (OUT / "MANIFEST.json").write_text(json.dumps(man, indent=1) + "\n")
    print(json.dumps(man["views"], indent=1))


if __name__ == "__main__":
    from grayagent.cli import maybe_help
    maybe_help(__doc__)
    main()
