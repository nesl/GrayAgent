"""Minimal stdio MCP server exposing the GrayAgent tools natively to Claude Code (one process per job).

  python -m grayagent.agent.mcp_server JOBDIR      (JOBDIR/job.json = {"x": input item, "scn": PUBLIC scene})

Tool semantics are those of grayagent/agent/hq_active.run_job, reusing its code: same tool names / descriptions / parameter
schemas (HA.TOOLS), same query tool (stqa.agent.QueryTool on the public scene), same result text (HA.result_text),
same budget rule (at most HA.MAX_QUERIES queries that RAN; an unknown sensor does not count), same messages
("Not run: an answer was already submitted.", "Not run: the query budget (5) is used up. Call submit_answer.",
"Answer received."); the first submit_answer is the answer. Every call is appended to JOBDIR/events.jsonl.
No ground truth is loaded (asserted on the scene keys, as in HA.prompt).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from grayagent.agent import hq_active as HA

JOB = Path(sys.argv[1])
d = json.loads((JOB / "job.json").read_text())
X, SCN = d["x"], d["scn"]
assert set(SCN) <= {"context", "initial_observations", "queryable_observations", "scenario_id"}
from grayagent.agent.query_tool import QueryTool  # noqa: E402

QT = QueryTool(SCN)
STATE = {"answer": None, "ran": 0, "n": 0}
# A resumed CLI session starts a NEW server process: restore the job's state from its event log (budget and answer
# persist across resumes, as in hq_active's single loop).
if (JOB / "events.jsonl").exists():
    for _l in (JOB / "events.jsonl").read_text().splitlines():
        _e = json.loads(_l)
        STATE["n"] += 1
        STATE["ran"] += bool(_e.get("ran"))
        if _e.get("tool") == "submit_answer" and _e.get("accepted") and STATE["answer"] is None:
            STATE["answer"] = _e.get("answer")
TOOLS = [{"name": t["function"]["name"], "description": t["function"]["description"],
          "inputSchema": t["function"]["parameters"]} for t in HA.TOOLS]


def event(e):
    with open(JOB / "events.jsonl", "a") as f:
        f.write(json.dumps(dict(e, i=STATE["n"], t=round(time.time(), 2))) + "\n")
    STATE["n"] += 1


def call(name, args):
    if name == "submit_answer":
        a = HA.as_answer(args.get("answer", args))
        first = STATE["answer"] is None
        if first:
            STATE["answer"] = a
        event({"tool": name, "answer": a, "accepted": first})
        return "Answer received.", False
    if name == "query_observations":
        rec = {"tool": name, "sensor_id": args.get("sensor_id"), "start_time": args.get("start_time"),
               "end_time": args.get("end_time"), "ran": False}
        if STATE["answer"] is not None:
            text = "Not run: an answer was already submitted."
        elif STATE["ran"] >= HA.MAX_QUERIES:
            text = f"Not run: the query budget ({HA.MAX_QUERIES}) is used up. Call submit_answer."
        else:
            res = QT(args.get("sensor_id"), args.get("start_time"), args.get("end_time"))
            text = HA.result_text(SCN, args.get("sensor_id"), res)
            rec["ran"] = not res.get("error")
            rec["error"] = res.get("error")
            rec["n_records"] = len([o for o in res.get("records", []) if o.get("type") != "log_coverage"])
            STATE["ran"] += rec["ran"]
        rec["text_head"] = text[:120]
        event(rec)
        return text, False
    event({"tool": name, "unknown": True})
    return f"Unknown function {name!r}.", True


def reply(i, res=None, err=None):
    m = {"jsonrpc": "2.0", "id": i}
    m.update({"error": err} if err else {"result": res})
    sys.stdout.write(json.dumps(m) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    if not line.strip():
        continue
    q = json.loads(line)
    meth, i = q.get("method"), q.get("id")
    if meth == "initialize":
        reply(i, {"protocolVersion": (q.get("params") or {}).get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "grayagent", "version": "1.0"}})
    elif meth == "tools/list":
        reply(i, {"tools": TOOLS})
    elif meth == "tools/call":
        p = q.get("params") or {}
        try:
            text, is_err = call(p.get("name"), p.get("arguments") or {})
        except Exception as e:  # recorded as a tool failure, returned to the model as an error result
            event({"tool": p.get("name"), "exception": f"{type(e).__name__}: {e}"[:300]})
            text, is_err = f"Error: {type(e).__name__}: {e}", True
        reply(i, {"content": [{"type": "text", "text": text}], "isError": is_err})
    elif meth == "ping":
        reply(i, {})
    elif i is not None:
        reply(i, err={"code": -32601, "message": f"method not found: {meth}"})
