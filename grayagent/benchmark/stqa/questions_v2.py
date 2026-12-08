"""Task version 2: the version-1 questions with explicit objectives.

Changes (stqa/task_defs.py, TASK_V2):
* last observed  -> `<qid>-rec`  latest sighting in the records provided/retrieved
                    `<qid>-hist` latest sighting in the accessible sensor history,
                                 with an explicit search_complete flag in the answer
* sensor choice  -> `<qid>-one`  name one sensor that could resolve the target
                    `<qid>-all`  list every such sensor
* all questions  -> answerability labels of prompts.DEFINITIONS_V2 (a fixed set
                    answer is "determinate")
Unchanged questions keep their version-1 qid and text.

Each question lists the conditions it is run under (`conditions`), chosen by
what the question asks for: set-valued and sensor-selection questions ask about
the evidence as given, so they are not run with the query tool.
"""

from __future__ import annotations

import dataclasses
import re

from .questions import QBY, QUESTIONS, Question, resolving_sensors, solve_question

V2_FORMATS = {
    "latest_records": '{"junction": "<junction id>", "time": <seconds>}',
    "latest_history": ('{"junction": "<junction id>", "time": <seconds>, "search_complete": true | false}  '
                       '(search_complete = true only if the evidence shows that no later camera '
                       'sighting of the vehicle exists up to t = 40 s)'),
    "sensor_one": '["<sensor_id>"]  (exactly ONE sensor id; [] if no sensor could)',
    "sensor_all": ('["<sensor_id>", ...]  (EVERY sensor whose full log could determine the answer for '
                   'some possible outcome; [] if none could)'),
}


def _vehicle(q: Question) -> str:
    return re.search(r"of (vehicle [AB](?: \(plate [^)]+\))?)", q.text).group(1)


def _whether(q: Question) -> str:
    return q.text.split("could determine ", 1)[1].rstrip("?")


def _variants(q: Question) -> list[tuple[Question, list[str]]]:
    rep = dataclasses.replace
    t = q.answer_type
    if t in ("yes_no", "vehicle_first"):
        conds = ["fixed_full", "agent"]
        if q.paired:
            conds += ["fixed_decisive_removed", "fixed_irrelevant_removed"]
        if q.agent:
            conds += ["rule_baseline", "info_rich_reference"]
        return [(q, conds)]
    if t == "segment_set":
        return [(q, ["fixed_full"])]
    if t == "junction_time":
        v = _vehicle(q)
        rec = rep(q, qid=f"{q.qid}-rec", category="last_observed_records", answer_type="latest_records",
                  text=f"Among the observation records provided to you, what is the latest camera "
                       f"sighting of {v}? Give the junction and time.")
        hist = rep(q, qid=f"{q.qid}-hist", category="last_observed_history", answer_type="latest_history",
                   paired=None,
                   text=f"As of t = 40 s, what is the latest camera sighting of {v} anywhere in the "
                        f"sensor history that is accessible to you (all sensors, over their queryable "
                        f"time ranges)? If the evidence does not establish that no later sighting "
                        f"exists, answer with the latest sighting you have and set search_complete "
                        f"to false.")
        return [(rec, ["fixed_full"] + (["fixed_decisive_removed", "fixed_irrelevant_removed"]
                                        if q.paired else [])),
                (hist, ["fixed_full", "agent"])]
    if t == "sensor_set":
        w = _whether(q)
        one = rep(q, qid=f"{q.qid}-one", category="resolving_source_one", answer_type="sensor_one",
                  text=f"Name ONE sensor whose full historical log (queried over its full range) could "
                       f"determine {w}, depending on what the log shows. Answer [] if no sensor could.")
        allq = rep(q, qid=f"{q.qid}-all", category="resolving_source_all", answer_type="sensor_all",
                   text=f"List EVERY sensor whose full historical log (queried over its full range) "
                        f"could determine {w}, depending on what the log shows.")
        return [(one, ["fixed_full"]), (allq, ["fixed_full"])]
    raise ValueError(q.qid)


QUESTIONS_V2: list[Question] = []
CONDITIONS_V2: dict[str, list[str]] = {}
for _q in QUESTIONS:
    for _v, _c in _variants(_q):
        QUESTIONS_V2.append(_v)
        CONDITIONS_V2[_v.qid] = _c
QBY_V2 = {q.qid: q for q in QUESTIONS_V2}

# Denser sampling for the version-2 sensor references (paper: the default
# sample misses G_S1 for S2). Still a sampled lower bound.
DENSE_SAMPLING = {"S1_basic": dict(n_max=10**6, fracs=tuple(i / 10 for i in range(1, 10))),
                  "S2_identity": dict(n_max=10**6, fracs=(0.02, 0.15, 0.5, 0.85, 0.98)),
                  "S3_region": dict(n_max=10**6, fracs=tuple(i / 10 for i in range(1, 10)))}


def solve_v2(q: Question, scn: dict, observations: list[dict], **sample_kw) -> dict:
    """Evidence-supported answer for a version-2 question."""
    t = q.answer_type
    if t in ("latest_records", "latest_history"):
        r = solve_question(dataclasses.replace(q, answer_type="junction_time"), scn, observations)
        if r["answerability"] == "inconsistent" or t == "latest_records" or r["answer"] is None:
            return r
        return dict(r, answer=dict(r["answer"], search_complete=not r["later_sighting_possible"]))
    if t in ("sensor_one", "sensor_all"):
        return resolving_sensors(QBY[q.params["target"]], scn, observations, **sample_kw)
    r = solve_question(q, scn, observations)
    if t == "segment_set" and r["answerability"] == "partially_determinate":
        r = dict(r, answerability="determinate")   # a fixed set answers the question (v2 labels)
    return r
