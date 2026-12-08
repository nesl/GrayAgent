"""LQP-K (runner flag --prefetch K): a LEARNED ACQUISITION POLICY compiled into the agent framework.
Before the agent's first turn, the runner retrieves the complete [0, t_now] logs of the first K sensors of the query
ordering selected by the TRAINING-TIME offline search (grayagent/methods/policy_search.py, ordering O2 = grayagent/methods/catalog.rank: nearest to
the junctions named in the question, else nearest along the asked vehicle's heading at t = 0; anonymous sensors first
at equal distance; sensors already held are skipped). K was chosen on TRAIN only (the K that maximises how often the
first K contain the minimal sufficient set; ties -> smaller K). The retrieved logs are shown as provided logs and COUNT
toward the budget of 5 queries (the agent may make 5 - K more); they are recorded as queries (prefetch: true) so the
scorer's held evidence includes them. Public information only (map, question text, t = 0 records); no label or
oracle at evaluation time."""
from __future__ import annotations

from grayagent.agent import hq_active as HA
from grayagent.methods import catalog as XC


ORDER = "nearest"   # the learned ordering selected by the offline search (the only ordering used in the chapter)


def choose(x, scn, k):
    """first k sensors of the learned ordering that are not already held."""
    held = {w[0] for w in x.get("start_windows") or []}
    rk = XC.rank(x, scn)
    order = sorted((s for s in rk if s not in held), key=lambda s: (rk[s][0], rk[s][1], s))
    return order[:k]


def query_text(qs, k):
    old = f"at most {HA.MAX_QUERIES + k} times in total for this question"
    assert old in qs, qs
    return qs.replace(old, f"at most {HA.MAX_QUERIES} more times for this question (the complete logs of {k} sensors "
                           f"{'near the question' + chr(39) + 's junctions ' if ORDER == 'nearest' else ''}were retrieved for you at the start: they are listed above as "
                           f"provided and count toward the budget of {HA.MAX_QUERIES + k} queries)")


def run_job(cl, x, scn, strategy, k):
    T = float(scn["context"]["t_now"])
    pre = choose(x, scn, k)
    x2 = dict(x, start_windows=[list(w) for w in (x.get("start_windows") or [])] + [[s, 0.0, T] for s in pre])
    job = HA.run_job(cl, x2, scn, strategy)
    obs = scn["queryable_observations"]
    pq = [{"turn": -1, "sensor_id": s, "start_time": 0.0, "end_time": T, "ran": True, "prefetch": True,
           "n_records": sum(1 for o in obs if o.get("sensor_id") == s and 0 < float(o.get("time", 0)) <= T)} for s in pre]
    job["queries"] = pq + job["queries"]
    job["n_queries"] = job["n_queries"] + len(pq)
    job["prefetched"] = pre
    return job
