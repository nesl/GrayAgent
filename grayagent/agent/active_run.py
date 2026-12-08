"""GrayAgent runner: one job = one benchmark input under one method. Resumable.

  python -m grayagent.agent.active_run --manifest MANIFEST --config CONFIG --tag RUN_NAME
        [--method Native|L|TQP|LQP-K3|LQP-K5|HS1|AH1]   # strategy design (default Native)
        [--interface mcp]                      # Claude models through the Claude Code CLI (native MCP tools)
        [--workers 24] [--show INPUT_ID]
Low-level equivalents of --method: --strategy FILE --wrapper neutral (textual strategies L, TQP, HS1, AH1) and
--prefetch K (Learned Query Planner LQP-K: the logs of K sensors are retrieved before the first turn).

Agent loop (grayagent/agent/hq_active.run_job): tools query_observations + submit_answer, <= 5 queries, <= 8 rounds
(the last round asks for the answer), close-after-truncation once, reasoning not carried over, the answer is the
first submit_answer call or else the last JSON object of the reply.
  * start evidence = the t = 0 plate records (+ an input's start_windows, if any); every deployed sensor is queryable;
  * prompt = grayagent/agent/prompt.prompt (window = the scene's t_now) with "Log NOT provided." ->
    "...; queryable with query_observations." and the querying section's window [0, 80] -> [0, t_now];
  * query tool = grayagent.agent.query_tool.QueryTool on the PUBLIC scene (context, t = 0 records, queryable records;
    asserted: no ground truth), clipped to each sensor's queryable range [0, t_now].
Outputs (append-only, under $GRAYAGENT_RUNS, default runs/): runs/<tag>/results.jsonl and status.jsonl
(running -> done | error). A 'running' without an end is reported as interrupted on the next start and re-run as a
new attempt. A job is skipped when a 'done' row with the same job key exists (input, config hash, strategy hash,
seed, tool settings, wrapper, prefetch).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from grayagent import paths as P
from grayagent.agent import hq_active as HA
from grayagent.agent import prompt as MR

ROOT = P.REPO
RUNS = P.RUNS
TOOL_SETTINGS = {"max_queries": HA.MAX_QUERIES, "max_rounds": HA.MAX_ROUNDS, "start": "t0_records_only",
                 "queryable": "all deployed sensors (E1 mask)", "runner": "hq_active.run_job"}


def load_public(path):
    d = ROOT / path
    scn = {k: json.loads((d / f"{k}.json").read_text()) for k in ("context", "initial_observations", "queryable_observations")}
    return scn


def v2_fields(x):
    """Optional per-item start evidence and deployment. Absent = plain input (t = 0 records only, every sensor).
    start_windows    [[sensor, 0, t_now], ...] full logs given as already held (listed in the prompt as provided logs)
    removed_sensors  sensors not deployed in this instance: absent from the sensor list, not queryable (a query on
                     one returns 'unknown sensor_id' and does not count toward the budget, as for any unknown id)
    label_ref        the full-log label of THIS deployment (used by the scorer instead of label_E1)
    hint             (development diagnosis only, the oracle-source condition) text appended at the end of the user
                     prompt; part of the job key only when present."""
    sw, rm, h = x.get("start_windows") or [], x.get("removed_sensors") or [], x.get("hint") or ""
    if not (sw or rm or h):
        return None
    d = {"start_windows": sw, "removed_sensors": sorted(rm)}
    if h:
        d["hint"] = h
    return d


# Strategy wrapper: 'neutral' = the header used for every textual strategy of the chapter (L, TQP, HS1, AH1; the
# strategy's source is never named in the prompt); 'night' = the earlier default header (kept for completeness).
WRAPPERS = {"night": HA.STRATEGY_HEAD, "neutral": "\n\nTask-solving strategy:\n"}
WRAPPER = "night"
PREFETCH = 0      # LQP-K (grayagent/methods/prefetch.py): 0 = off (loop, prompt and job key unchanged)


def prompt(x, scn, strategy=""):
    T = float(scn["context"]["t_now"])
    sw = x.get("start_windows") or []
    assert all(len(w) == 3 and float(w[1]) == 0.0 and float(w[2]) == T for w in sw), "start logs must be full windows"
    assert not set(w[0] for w in sw) & set(x.get("removed_sensors") or []), "a held log of a removed sensor"
    item = dict(x, sensors_included=sorted({w[0] for w in sw}))
    msgs = MR.prompt(item, scn)
    u = msgs[1]["content"].replace("Log NOT provided.", "Log NOT provided; queryable with query_observations.")
    assert set(scn) <= {"context", "initial_observations", "queryable_observations", "scenario_id"}
    qs = HA.QUERY_SECTION.replace("[0, 80] s", f"[0, {T:g}] s")
    if PREFETCH:
        from grayagent.methods import prefetch as XP
        qs = XP.query_text(qs, PREFETCH)
    return [{"role": "system", "content": HA.SYSTEM + (WRAPPERS[WRAPPER] + strategy.strip() if strategy else "")},
            {"role": "user", "content": u + qs + ("\n\n" + x["hint"].strip() if x.get("hint") else "")}]


def job_key(iid, chash, shash, seed, v2f=None, wrapper="night", ext=None):
    k = [iid, chash, shash, seed, TOOL_SETTINGS]
    k = k + [v2f] if v2f else k
    k = k + [{"wrapper": wrapper}] if wrapper != "night" else k
    return json.dumps(k + [ext] if ext else k, sort_keys=True)


def scene_of(x):
    s = load_public(x["store_path"])
    s["scenario_id"] = x["scenario_id"]
    rm = set(x.get("removed_sensors") or [])
    if rm:                                   # the removed sensors are not part of this deployment
        s["context"] = dict(s["context"], sensors=[c for c in s["context"]["sensors"] if c["sensor_id"] not in rm])
        s["queryable_observations"] = [o for o in s["queryable_observations"] if o["sensor_id"] not in rm]
    return s


METHOD_CHOICES = {"Native": (None, 0), "L": ("L", 0), "TQP": ("TQP/TQP.txt", 0), "LQP-K3": (None, 3),
                  "LQP-K5": (None, 5), "HS1": ("human/HS1.txt", 0), "AH1": ("human/AH1.txt", 0)}


def apply_method(a):
    """--method -> --strategy / --wrapper / --prefetch (the explicit flags must not be given as well)."""
    assert not (a.strategy or a.prefetch), "--method replaces --strategy / --prefetch"
    s, k = METHOD_CHOICES[a.method]
    if s == "L":
        model = ""
        if a.config:
            model = json.loads(Path(a.config).read_text()).get("model", "")
        if "3.8" in model:
            s = "L/L_qwen38.txt"
        elif "3.6" in model:
            s = "L/L_qwen36.txt"
        else:
            raise SystemExit("--method L needs --config of Qwen3.6 or Qwen3.8 (each model uses its own learned strategy)")
    if s:
        a.strategy, a.wrapper = str(P.STRATEGIES / s), "neutral"
    a.prefetch = k


def main():
    ap = argparse.ArgumentParser(description="GrayAgent runner (N / L / TQP / LQP-K / HS1 / AH1).")
    ap.add_argument("--manifest", required=True, help="manifest file (a bare name is looked up in data/manifests)")
    ap.add_argument("--config", help="model config JSON (configs/*.json)")
    ap.add_argument("--tag", help="run name: outputs go to $GRAYAGENT_RUNS/<tag>/")
    ap.add_argument("--method", choices=sorted(METHOD_CHOICES), help="strategy design (default Native); L picks the "
                    "strategy learned by the configured model (Qwen3.6 or Qwen3.8)")
    ap.add_argument("--strategy", help="frozen strategy text appended to the system prompt (L, TQP, HS1, AH1)")
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--max-attempts", type=int, default=2)
    ap.add_argument("--show", help="print the prompt of one input (no model call) and exit")
    ap.add_argument("--wrapper", choices=sorted(WRAPPERS), default="night",
                    help="strategy header; the chapter's textual strategies use 'neutral'")
    ap.add_argument("--prefetch", type=int, default=0, help="LQP-K: K logs of the learned ordering retrieved at the start")
    ap.add_argument("--interface", choices=["openai", "mcp"], default="openai",
                    help="mcp: Claude models only, the loop runs inside 'claude -p' with the tools as native MCP "
                         "tools (grayagent/agent/mcp_run.py); openai (default): OpenAI-compatible chat API")
    a = ap.parse_args()
    if a.method:
        apply_method(a)
    man = json.loads(P.manifest(a.manifest).read_text())
    xs = man["items"]
    strategy = Path(a.strategy).read_text() if a.strategy else ""
    global WRAPPER, PREFETCH
    WRAPPER = a.wrapper
    PREFETCH = a.prefetch
    if PREFETCH:
        assert 0 < PREFETCH <= HA.MAX_QUERIES
        HA.MAX_QUERIES = HA.MAX_QUERIES - PREFETCH      # the agent's own remaining budget (the prefetch counts)
    assert not (a.wrapper != "night" and not strategy), "a wrapper only applies to a strategy run"
    assert not (a.interface == "mcp" and PREFETCH), "mcp interface: plain N / strategy runs only"
    shash = hashlib.sha256(strategy.encode()).hexdigest()[:16] if strategy else None
    HA.prompt = prompt                       # run_job calls the module-level prompt(); same loop otherwise

    scene = scene_of

    if a.show:
        x = next(x for x in xs if x["input_id"] == a.show)
        scn = scene(x)
        if PREFETCH:                         # show the prompt as the agent sees it, with the prefetched logs
            from grayagent.methods import prefetch as XP
            T = float(scn["context"]["t_now"])
            pre = XP.choose(x, scn, PREFETCH)
            x = dict(x, start_windows=[list(w) for w in (x.get("start_windows") or [])] + [[s, 0.0, T] for s in pre])
            print(f"[prefetched: {', '.join(pre)}]\n")
        for m in prompt(x, scn, strategy):
            print(f"[{m['role']}]\n{m['content']}\n")
        return
    from grayagent.agent.llm import Client, load_config
    cfg = load_config(Path(a.config))
    chash = hashlib.sha256(Path(a.config).read_bytes()).hexdigest()[:16]
    out_dir = RUNS / a.tag
    out_dir.mkdir(parents=True, exist_ok=True)
    res_p, st_p = out_dir / "results.jsonl", out_dir / "status.jsonl"
    rows = [json.loads(l) for l in res_p.read_text().splitlines()] if res_p.exists() else []
    sts = [json.loads(l) for l in st_p.read_text().splitlines()] if st_p.exists() else []
    v2 = {x["input_id"]: v2_fields(x) for x in xs}

    KEXT = {"prefetch": f"lqp:{a.prefetch}"} if a.prefetch else {}
    KEXT = dict(KEXT, interface="mcp") if a.interface == "mcp" else KEXT

    def key(iid):
        return job_key(iid, chash, shash, cfg.seed, v2.get(iid), WRAPPER, KEXT)
    done = {r["job_key"] for r in rows if r.get("status") == "done"}
    ended = {(s["job_key"], s["attempt"]) for s in sts if s["state"] in ("done", "error")}
    interrupted = [s for s in sts if s["state"] == "running" and (s["job_key"], s["attempt"]) not in ended]
    lock = threading.Lock()

    def log_state(d):
        with lock:
            with st_p.open("a") as f:
                f.write(json.dumps(d) + "\n")

    for s in interrupted:
        log_state(dict(s, state="interrupted", noted_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
    att = {}
    for s in sts:
        att[s["job_key"]] = max(att.get(s["job_key"], 0), s["attempt"])
    todo = [x for x in xs if key(x["input_id"]) not in done and att.get(key(x["input_id"]), 0) < a.max_attempts]
    print(f"{len(todo)} to run of {len(xs)} (tag {a.tag}, config {chash}, strategy {shash}); "
          f"{len(interrupted)} interrupted earlier", flush=True)

    def one(x):
        k = key(x["input_id"])
        n = att.get(k, 0) + 1
        t0 = time.time()
        log_state({"job_key": k, "input_id": x["input_id"], "attempt": n, "state": "running",
                   "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0))})
        try:
            if a.interface == "mcp":
                from grayagent.agent import mcp_run as CM
                job = CM.run_job(cfg.model, x, scene(x), strategy)
            else:
                cl = Client(cfg)
                cl.close_truncated = True
                if PREFETCH:
                    from grayagent.methods import prefetch as XP
                    job = XP.run_job(cl, x, scene(x), strategy, PREFETCH)
                else:
                    job = HA.run_job(cl, x, scene(x), strategy)
            err = None
        except Exception as e:  # recorded, never retried silently
            job, err = {}, f"{type(e).__name__}: {e}"[:300] + " | " + traceback.format_exc()[-300:]
        row = dict(input_id=x["input_id"], job_key=k, attempt=n, tag=a.tag, model=cfg.model, config=cfg.label,
                   config_sha=chash, seed=cfg.seed, strategy_sha=shash, tool=TOOL_SETTINGS, workers=a.workers,
                   **({"wrapper": WRAPPER} if WRAPPER != "night" else {}), **({"ext": KEXT} if KEXT else {}),
                   status="error" if err else "done", started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0)),
                   error=err, interface="v2" if v2.get(x["input_id"]) else "v1", **(v2.get(x["input_id"]) or {}), **job)
        with lock:
            with res_p.open("a") as f:
                f.write(json.dumps(row) + "\n")
        log_state({"job_key": k, "input_id": x["input_id"], "attempt": n, "state": row["status"],
                   "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        print(x["input_id"], row["status"], row.get("via"), row.get("n_queries"), row.get("n_requests"),
              row.get("seconds"), (err or "")[:200], flush=True)

    with ThreadPoolExecutor(a.workers) as ex:
        list(ex.map(one, todo))


if __name__ == "__main__":
    main()
