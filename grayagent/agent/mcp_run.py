"""MCP-native interface for Claude models (2026-11-24, user request; opt-in via active_run --interface mcp).

The agent loop runs INSIDE the unmodified Claude Code CLI (`claude -p`): query_observations / submit_answer are native
tools of a local stdio MCP server (grayagent/agent/mcp_server.py, hq_active semantics and code). Kept identical to the simulated
(OpenAI tool_calls via the bridge) interface: system prompt and user prompt (HA.prompt as patched by active_run),
tool names / descriptions / schemas, result texts, budget 5 queries that ran, scorer input (same result-row fields).
Round mapping to hq_active (MAX_ROUNDS = 8): CLI turns = model API calls = rounds.
  call 1: --max-turns 7 (rounds 1-7);
  no answer and the model stopped with text holding no answer JSON -> resume the same session with hq_active's nudge
    "Call query_observations or submit_answer." (as hq_active does), within the remaining rounds;
  no answer after 7 rounds -> resume with "This is your last reply: call submit_answer now." and --max-turns 1.
  An answer = the first submit_answer, else the last JSON object in the final text (hq_active's 'text' route).
Differences that cannot be removed: Claude Code adds MCP tool names as mcp__grayagent__<name>; the client cannot
inject the last-round message INSIDE a CLI run (done by resume instead); thinking / effort = CLI default for the
model; no temperature / seed. Login: the CLI's own login; set CC_CONFIG_DIR to use another Claude Code config
directory (passed as CLAUDE_CONFIG_DIR). CC_CLAUDE = path of the claude executable (default: 'claude' on PATH).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from grayagent.agent import hq_active as HA

from grayagent import paths as P

ROOT = P.REPO
CLAUDE = os.environ.get("CC_CLAUDE", "claude")
CONFIG_DIR = os.environ.get("CC_CONFIG_DIR", "default")
ALLOWED = "mcp__grayagent__query_observations mcp__grayagent__submit_answer"
NUDGE = "Call query_observations or submit_answer."
QUOTA_RE = re.compile(r"usage limit|limit reached|hit your [\w -]{0,20}limit|limit will reset|resets? (at|in) |resets \d|out of (extra )?"
                      r"(usage|credit)|credit balance|insufficient credit|quota", re.I)
TRANSIENT_RE = re.compile(r"\b429\b|rate.?limit|overloaded|\b5\d\d\b|timed? ?out|timeout|temporarily", re.I)
LAST = "This is your last reply: call submit_answer now."


def _cli(args, prompt, wd):
    env = {k: v for k, v in os.environ.items()
           if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CONFIG_DIR")}
    if CONFIG_DIR != "default":             # CC_CONFIG_DIR=default: the CLI's default login (~/.claude)
        env["CLAUDE_CONFIG_DIR"] = CONFIG_DIR
    p = subprocess.run([CLAUDE, "-p"] + args, input=prompt, capture_output=True, text=True, env=env, cwd=wd,
                       timeout=3600)
    try:
        return json.loads(p.stdout)
    except ValueError:
        raise RuntimeError(f"CLI exit {p.returncode}: {(p.stderr or p.stdout)[-400:]}")


def run_job(model, x, scn, strategy=""):
    from grayagent.agent.llm import extract_json
    msgs = HA.prompt(x, scn, strategy)
    system, user = msgs[0]["content"], msgs[1]["content"]
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="ccmcp_") as wd:
        job = Path(wd) / "job"
        job.mkdir()
        (job / "job.json").write_text(json.dumps({"x": x, "scn": scn}))
        mcp = {"mcpServers": {"grayagent": {"type": "stdio", "command": sys.executable,
                                            "args": ["-m", "grayagent.agent.mcp_server", str(job)],
                                            "env": {"PYTHONPATH": str(ROOT), "PYTHONHASHSEED": "0"},
                                            "cwd": str(ROOT)}}}
        (Path(wd) / "mcp.json").write_text(json.dumps(mcp))
        sid = str(uuid.uuid4())
        base = ["--model", model, "--tools", "", "--strict-mcp-config", "--mcp-config", str(Path(wd) / "mcp.json"),
                "--allowedTools", ALLOWED, "--setting-sources", "", "--output-format", "json"]
        calls, used, prompt, answer, via, final_text = [], 0, user, None, None, ""
        while used < HA.MAX_ROUNDS:
            last = used >= HA.MAX_ROUNDS - 1
            turns = 1 if last else HA.MAX_ROUNDS - 1 - used
            args = base + ["--max-turns", str(turns)]
            args += (["--resume", sid] if calls else ["--session-id", sid]) + ["--system-prompt", system]
            msg_in = LAST if last and calls else prompt
            waits = []
            while True:                       # limit / timeout: wait on the SAME login, never switch (user 2026-11-24)
                try:
                    d = _cli(args, msg_in, wd)
                    err = str(d.get("result")) if d.get("is_error") and d.get("subtype") not in ("error_max_turns",) else ""
                except (RuntimeError, subprocess.TimeoutExpired) as e:
                    d, err = None, f"{type(e).__name__}: {e}"
                if not err or not (QUOTA_RE.search(err) or TRANSIENT_RE.search(err)):
                    break
                w = 600 if QUOTA_RE.search(err) else 60
                waits.append({"wait_s": w, "reason": err[:200], "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
                time.sleep(w)
                if not calls:                 # first call failed: fresh session if nothing ran, else resume it
                    if not (job / "events.jsonl").exists():
                        sid = str(uuid.uuid4())
                        args = base + ["--max-turns", str(turns), "--session-id", sid, "--system-prompt", system]
                    else:
                        args = base + ["--max-turns", str(turns), "--resume", sid, "--system-prompt", system]
                        msg_in = NUDGE
            if d is None:
                raise RuntimeError(err)
            u = d.get("usage") or {}
            nt = d.get("num_turns") or 0
            calls.append({"call": len(calls), "prompt": "user" if len(calls) == 0 else ("last" if last else "nudge"),
                          "subtype": d.get("subtype"), "is_error": d.get("is_error"), "num_turns": nt,
                          "prompt_tokens": (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                          + (u.get("cache_read_input_tokens") or 0),
                          "completion_tokens": u.get("output_tokens") or 0, "cost_usd": d.get("total_cost_usd"),
                          "permission_denials": d.get("permission_denials") or [], "limit_waits": waits,
                          "content": str(d.get("result") or "")[-1500:]})
            used += max(nt, 1)
            ev = [json.loads(l) for l in (job / "events.jsonl").read_text().splitlines()] \
                if (job / "events.jsonl").exists() else []
            sub = [e for e in ev if e["tool"] == "submit_answer" and e.get("accepted")]
            if sub:
                answer, via = sub[0]["answer"], "submit_answer"
                break
            final_text = str(d.get("result") or "")
            a = extract_json(final_text)
            if a is not None and d.get("subtype") == "success":
                answer, via = a, "text"
                break
            if d.get("is_error") and d.get("subtype") not in ("error_max_turns", "success"):
                break                                   # CLI-level error: recorded, not retried here
            prompt = NUDGE
        ev = [json.loads(l) for l in (job / "events.jsonl").read_text().splitlines()] \
            if (job / "events.jsonl").exists() else []
    queries = [{k: e.get(k) for k in ("sensor_id", "start_time", "end_time", "ran", "error", "n_records")}
               for e in ev if e["tool"] == "query_observations"]
    fails = {"query_error": sum(1 for q in queries if q.get("error")),
             "not_run": sum(1 for e in ev if e["tool"] == "query_observations" and not e["ran"] and not e.get("error")),
             "unknown_tool": sum(1 for e in ev if e.get("unknown")),
             "exception": sum(1 for e in ev if e.get("exception")),
             "permission_denied": sum(len(c["permission_denials"]) for c in calls),
             "cli_error": sum(1 for c in calls if c["is_error"] and c["subtype"] not in ("error_max_turns",))}
    return {"answer": answer, "via": via or "none", "queries": queries, "n_queries": sum(bool(q["ran"]) for q in queries),
            "rounds": calls, "n_rounds": used, "n_requests": used,
            "prompt_tokens": sum(c["prompt_tokens"] for c in calls),
            "completion_tokens": sum(c["completion_tokens"] for c in calls), "truncations": 0,
            "seconds": round(time.time() - t0, 1), "cc_interface": "mcp",
            "cc_login": "default" if CONFIG_DIR == "default" else "custom (CC_CONFIG_DIR)",
            "cost_usd": round(sum(c["cost_usd"] or 0 for c in calls), 5), "tool_failures": fails,
            "events": ev}
