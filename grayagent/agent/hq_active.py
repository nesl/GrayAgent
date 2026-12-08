"""The GrayAgent QA loop (native agent N; strategies only change the system prompt, LQP adds prefetched logs).

One job = one input. Functions given to the model: query_observations (grayagent.agent.query_tool.QueryTool: every
record of one sensor in one window + a coverage statement) and submit_answer. Limits, the same for every method:
<= 5 queries, <= 8 rounds (the last round asks for the answer; without a submit_answer call the last JSON object in
the text is taken), max_tokens and sampling from the model config (close-after-truncation: one extra request),
reasoning not carried to the next round. The agent never receives ground truth, labels, sufficiency or source
information: the scene given to the prompt and to QueryTool has only context, initial_observations,
queryable_observations (asserted). grayagent/agent/active_run.py replaces prompt() with the benchmark prompt.
"""
from __future__ import annotations

import json
import time

from grayagent.agent import hq_run as HR

MAX_QUERIES, MAX_ROUNDS = 5, 8

SYSTEM = ("You answer questions about vehicles on a road network from sensor records. You start with some records and "
          "may retrieve more with query_observations. Reason only from the map, the stated assumptions and the "
          "records you hold; consider every world consistent with them. Report exactly what the evidence you hold "
          "allows: neither more certain nor less certain than it is. When you are done, call submit_answer with the "
          "answer JSON.")
STRATEGY_HEAD = ("\n\nStrategy notes (written from earlier practice questions of this task; use them where they "
                 "apply):\n")
QUERY_SECTION = (
    "\n\n# Querying\n"
    f"You may call query_observations(sensor_id, start_time, end_time) at most {MAX_QUERIES} times in total for this "
    "question. A call returns every record of that sensor with start_time <= t <= end_time (clipped to the sensor's "
    "queryable range [0, 80] s), followed by a coverage statement: the log is complete for that window. Sensors whose "
    "complete log is already listed above return nothing new. Query only when the result could change your answer; "
    "you may answer without querying. Give your final answer by calling submit_answer with the answer JSON object in "
    "the answer format above.")
TOOLS = [
    {"type": "function", "function": {
        "name": "query_observations",
        "description": "Retrieve the records of one sensor in a time window, with a completeness statement.",
        "parameters": {"type": "object", "properties": {
            "sensor_id": {"type": "string"}, "start_time": {"type": "number"}, "end_time": {"type": "number"}},
            "required": ["sensor_id", "start_time", "end_time"]}}},
    {"type": "function", "function": {
        "name": "submit_answer",
        "description": "Give the final answer (ends the question).",
        "parameters": {"type": "object", "properties": {
            "answer": {"type": "object", "description": "the answer JSON object in the required answer format"}},
            "required": ["answer"]}}},
]


def prompt(x, scn, strategy=""):
    msgs = HR.prompt(x, scn)
    u = msgs[1]["content"].replace("Log NOT provided.", "Log NOT provided; queryable with query_observations.")
    assert set(scn) <= {"context", "initial_observations", "queryable_observations", "scenario_id"}   # no ground truth
    return [{"role": "system", "content": SYSTEM + (STRATEGY_HEAD + strategy.strip() if strategy else "")},
            {"role": "user", "content": u + QUERY_SECTION}]


def parse_args(s):
    if isinstance(s, dict):
        return s
    try:
        return json.loads(s or "{}")
    except (TypeError, ValueError):
        from grayagent.agent.llm import extract_json
        return extract_json(s or "") or {}


def as_answer(a):
    if isinstance(a, dict):
        return a
    if isinstance(a, str):
        from grayagent.agent.llm import extract_json
        try:
            v = json.loads(a)
            return v if isinstance(v, dict) else None
        except ValueError:
            return extract_json(a)
    return None


def result_text(scn, sid, res):
    if res.get("error"):
        return f"Error: {res['error']}"
    recs = [r for r in res["records"] if r.get("type") != "log_coverage"]
    cov = next(r for r in res["records"] if r.get("type") == "log_coverage")
    L = [f"{cov['sensor_id']} (junction {cov['junction']}), window [{cov['start']:g}, {cov['end']:g}] s: "
         f"{len(recs)} record(s). The log is complete for this window."]
    L += [HR.rec_line(scn["scenario_id"], r) for r in sorted(recs, key=lambda r: r["time"])]
    return "\n".join(L)


def run_job(client, x, scn, strategy=""):
    from grayagent.agent.query_tool import QueryTool
    from grayagent.agent.llm import extract_json
    qt = QueryTool(scn)
    msgs = prompt(x, scn, strategy)
    n0 = client.n_calls
    rounds, queries, answer, via = [], [], None, None
    t0 = time.time()
    for turn in range(MAX_ROUNDS):
        if turn == MAX_ROUNDS - 1:
            msgs = msgs + [{"role": "user", "content": "This is your last reply: call submit_answer now."}]
        r = client.chat(msgs, tools=TOOLS)
        u = r.get("usage") or {}
        rounds.append({"turn": turn, "finish_reason": r.get("finish_reason"), "closed": r.get("closed_after_truncation", False),
                       "prompt_tokens": u.get("prompt_tokens"), "completion_tokens": u.get("completion_tokens"),
                       "latency_s": r.get("latency_s"), "content": (r.get("content") or "")[-1500:],
                       "reasoning_tail": (r.get("reasoning") or "")[-1500:], "tool_calls": r.get("tool_calls")})
        tcs = r.get("tool_calls") or []
        if not tcs:
            a = extract_json(r.get("content") or "")
            if a is not None:
                answer, via = a, "text"
                break
            msgs = msgs + [{"role": "assistant", "content": r.get("content") or ""},
                           {"role": "user", "content": "Call query_observations or submit_answer."}]
            continue
        am = {"role": "assistant", "content": r.get("content") or "", "tool_calls": []}
        outs = []
        for i, tc in enumerate(tcs):
            cid = tc.get("id") or f"call_{turn}_{i}"
            am["tool_calls"].append({"id": cid, "type": "function",
                                     "function": {"name": tc.get("name"), "arguments": tc.get("arguments") or "{}"}})
            args = parse_args(tc.get("arguments"))
            if tc.get("name") == "submit_answer":
                a = as_answer(args.get("answer", args))
                if answer is None:
                    answer, via = a, "submit_answer"
                outs.append({"role": "tool", "tool_call_id": cid, "content": "Answer received."})
            elif tc.get("name") == "query_observations":
                rec = {"turn": turn, "sensor_id": args.get("sensor_id"), "start_time": args.get("start_time"),
                       "end_time": args.get("end_time"), "ran": False}
                if answer is not None:
                    text = "Not run: an answer was already submitted."
                elif len([q for q in queries if q["ran"]]) >= MAX_QUERIES:
                    text = f"Not run: the query budget ({MAX_QUERIES}) is used up. Call submit_answer."
                else:
                    res = qt(args.get("sensor_id"), args.get("start_time"), args.get("end_time"))
                    text = result_text(scn, args.get("sensor_id"), res)
                    rec["ran"] = not res.get("error")
                    rec["error"] = res.get("error")
                    rec["n_records"] = len([o for o in res.get("records", []) if o.get("type") != "log_coverage"])
                queries.append(rec)
                outs.append({"role": "tool", "tool_call_id": cid, "content": text})
            else:
                outs.append({"role": "tool", "tool_call_id": cid, "content": f"Unknown function {tc.get('name')!r}."})
        msgs = msgs + [am] + outs
        if answer is not None or via is not None:
            break
    return {"answer": answer, "via": via or "none", "queries": queries, "n_queries": sum(q["ran"] for q in queries),
            "rounds": rounds, "n_rounds": len(rounds), "n_requests": client.n_calls - n0,
            "prompt_tokens": sum(x["prompt_tokens"] or 0 for x in rounds),
            "completion_tokens": sum(x["completion_tokens"] or 0 for x in rounds),
            "truncations": sum(1 for x in rounds if x["closed"] or x["finish_reason"] == "length"),
            "seconds": round(time.time() - t0, 1)}
