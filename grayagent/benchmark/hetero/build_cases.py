"""Minimal heterogeneous-observation cases (3 scenarios x 3 questions; development candidates, no model run).

    python3 -m grayagent.benchmark.hetero.build_cases      # from Exploring_QA/

HO1_attr   attribute target retrieval (unique red SUV), attribute collision (two white sedans), insufficient evidence
HO2_dir    direction-aided association (identical-looking vehicles), anonymous pass event, a different source
HO3_speed  in-FOV speed comparison through a radar, a route question needing another source, speed with no speed sensor

Per case: seeds are tried in order; routes come from stqa.stage_a.random_route (small 9-junction Town05 map, no
stopping); sensor profiles follow the case rule; questions are selected from annotation properties only (exact
answers with verified witnesses). A question is archived instead of shipped if its annotation is not exact, its
ground truth is not among its feasible values, or the solver flagged an unsupported constraint for it.

Outputs (data/hetero_v1/heterogeneous_observations/): cases/<id>/{context, ground_truth, initial_observations,
queryable_observations, never_observable, qa}.json, archive/<id>.json, generation_log.json, manifest.json.
"""
from __future__ import annotations

from grayagent import paths as P

import hashlib
import json
import subprocess
from pathlib import Path

from grayagent.benchmark.stqa.stage_a import gt_world
from grayagent.benchmark.stqa.verify import answer_in_world

from . import annotate_ho as AH
from . import obsgen as OG
from . import verify_ext as VX

ROOT = P.REPO
OUT = ROOT / "data" / "hetero_v1" / "heterogeneous_observations"
MAX_SEEDS = 60
SEMANTICS = {
    "route_passage": "yes iff the vehicle arrives at the junction at some time t with t0 <= t <= t1.",
    "event_attribution": "yes iff the named vehicle is the only vehicle passing the record's junction at the record's "
                         "time.",
    "fov_speed_compare": "take each vehicle's first passage through the junction in [t0, t1]; the answer is the vehicle "
                         "whose entry_speed there (along-road speed on the incoming segment inside the field of view) "
                         "is higher, 'equal', or 'not_both' if either vehicle does not pass the junction in the window. "
                         "Record level: under the motion assumptions a passage's speed is known only from a held "
                         "record that carries it.",
}
FORMAT = {"yes_no": '"yes" | "no" | "cannot_determine"',
          "speed": '"<vehicle>" | "equal" | "not_both" | "cannot_determine"'}


def desc(ctx, v):
    d = ctx["vehicles"][v]
    return f"vehicle {v} (plate {d['plate']}, {d['color']} {d['vehicle_type']})"


def q_route(ctx, v, j, t0, t1):
    return {"category": "route_passage", "answer_type": "yes_no",
            "question": f"Did {desc(ctx, v)} pass through junction {j} at any time between t = {t0:g} s and "
                        f"t = {t1:g} s?", "params": {"vehicle": v, "junctions": [j], "t0": t0, "t1": t1}}


def q_attr(ctx, o, v):
    return {"category": "event_attribution", "answer_type": "yes_no",
            "question": f"Was the detection record {o['obs_id']} (sensor {o['sensor_id']} at junction {o['junction']}, "
                        f"t = {o['time']:g} s) produced by {desc(ctx, v)}?",
            "params": {"obs_id": o["obs_id"], "vehicle": v, "obs": {"junction": o["junction"], "time": o["time"]}}}


def q_speed(ctx, a, b, j, t0, t1):
    return {"category": "fov_speed_compare", "answer_type": "speed",
            "question": f"Consider the first passage of {desc(ctx, a)} and of {desc(ctx, b)} through junction {j} "
                        f"between t = {t0:g} s and t = {t1:g} s. Which of them entered the junction's field of view "
                        f"faster (higher entry_speed: along-road speed on the incoming segment)? Answer \"{a}\", "
                        f"\"{b}\", \"equal\", \"not_both\" if either did not pass {j} in that window, or "
                        "cannot_determine.",
            "params": {"a": a, "b": b, "junction": j, "t0": t0, "t1": t1, "field": "entry_speed"}}


def gt_value(q, scn):
    ctx = scn["context"]
    if q["category"] == "fov_speed_compare":
        return VX.gt_speed_value(q, scn["ground_truth"], ctx["t_now"])
    return answer_in_world(q, ctx, gt_world(scn), ctx["t_now"])


ARCHIVE: list = []         # unreliable candidates met while building (case, seed, question, reason)
CURRENT: dict = {}


def reliable(q, r, scn) -> str | None:
    why = _reliable(q, r, scn)
    if why:
        ARCHIVE.append({**CURRENT, "question": q["question"], "category": q["category"], "params": q["params"],
                        "reason": why})
    return why


def _reliable(q, r, scn) -> str | None:
    for k in ("init", "all"):
        if r[k]["status"] != "exact":
            return f"{k} annotation {r[k]['status']} ({r[k].get('error', '')})"
        if r[k].get("solver_unsupported"):
            return f"{k}: solver flagged unsupported constraints {r[k]['solver_unsupported']}"
    if r.get("single_unassessed"):
        return "single-source annotation not exact for " + ", ".join(r["single_unassessed"])
    gt = gt_value(q, scn)
    if gt not in r["all"]["values"] or gt not in r["init"]["values"]:
        return f"ground truth {gt!r} not among the feasible values"
    return None


def sensors_for(m, routes, rng, t_now, rule):
    starts = {arr[0][0] for arr in routes.values()}
    out = {}
    for j in sorted(m["junctions"]):
        prof = "lpr_rgb" if j in starts else rule(j, rng.random())
        if prof:
            out[f"{OG.PREFIX[prof]}_{j}"] = {"profile": prof, "junction": j, "range": [0.0, t_now]}
    return out


def anchors(routes):
    return [("L_" + routes[v][0][0], 0.0) for v in sorted(routes)]


# ------------------------------------------------------------------ cases --
REG1 = {"A": {"plate": "HO-1A", "color": "white", "vehicle_type": "sedan"},
        "B": {"plate": "HO-1B", "color": "white", "vehicle_type": "sedan"},
        "C": {"plate": "HO-1C", "color": "red", "vehicle_type": "suv"}}


def case_attr(seed, log):
    t_now = 40.0
    m, routes, ok, rng = OG.draw_routes("small", t_now, 3, seed)
    if not ok:
        return None, "two passages at one junction too close"
    rule = lambda j, r: ("appearance_rgb" if r < 0.45 else "presence" if r < 0.65 else  # noqa: E731
                         "lpr_rgb_restricted" if r < 0.8 else None)
    sensors = sensors_for(m, routes, rng, t_now, rule)
    base = OG.assemble("HO1_attr", m, routes, t_now, sensors, REG1, lambda logs: (anchors(routes), []))
    cands = sorted((r["time"], sid) for sid, rs in base["ground_truth"]["sensor_logs"].items() for r in rs
                   if sensors[sid]["profile"] == "appearance_rgb" and r["true_vehicle"] in "AB")
    for t, sid in cands:                 # the anonymous white-sedan record whose attribution is open initially
        scn = OG.assemble("HO1_attr", m, routes, t_now, sensors, REG1,
                          lambda logs, t=t, sid=sid: (anchors(routes) + [(sid, t)], []))
        c = AH.Ctx(scn)
        ctx = scn["context"]
        o = next(x for x in scn["initial_observations"] if x["type"] == "detection" and "plate" not in x)
        q2 = q_attr(ctx, o, "A")
        r2 = AH.annotate(q2, c)
        if r2["init"]["answerability"] != "indeterminate" or reliable(q2, r2, scn):
            continue
        q1 = r1 = None
        for s in ctx["sensors"]:
            if s["profile"] != "appearance_rgb":
                continue
            q = q_route(ctx, "C", s["junction"], 0.0, t_now)
            r = AH.annotate(q, c)
            if reliable(q, r, scn) or s["sensor_id"] not in r.get("resolving", []):
                continue
            cf = AH.determinate(q, c, c.evidence([s["sensor_id"]],
                                                 transform=AH.strip_fields(s["sensor_id"], ("color", "vehicle_type"))))
            if cf is False and set(r["resolving"]) != set(r2.get("resolving", [])):
                q1, r1 = q, r
                r["counterfactual_exposure"] = {
                    "sensor": s["sensor_id"], "fields_removed": ["color", "vehicle_type"],
                    "determinate_with_that_log": False,
                    "meaning": f"the same {s['sensor_id']} log without colour and type does not settle the question"}
                break
        q3 = r3 = None
        prof = {s["junction"]: s["profile"] for s in ctx["sensors"]}
        order = {"lpr_rgb_restricted": 0, "presence": 1, "appearance_rgb": 2, None: 3}
        js = sorted((j for j in ctx["map"]["junctions"] if prof.get(j) != "lpr_rgb"), key=lambda j: (order[prof.get(j)], j))
        for j in js:
            for v in "ABC":
                for w in ((0.0, t_now), (t_now / 2, t_now)):
                    q = q_route(ctx, v, j, *w)
                    r = AH.annotate(q, c)
                    if not reliable(q, r, scn) and r["all"]["answerability"] == "indeterminate":
                        q3, r3 = q, r
                        break
                if q3:
                    break
            if q3:
                break
        if q1 and q3:
            q1.update(targeted="attribute target retrieval", choice=(
                "query the source whose exposed colour/type can single out the target (the only red SUV), not merely "
                "the nearest one"))
            q2.update(targeted="attribute collision", choice=(
                "two white sedans make the anonymous record ambiguous: colour/type cannot decide; the needed evidence "
                "is a different source (timing / identity elsewhere)" if r2["all"]["answerability"] == "determinate"
                else "two white sedans make the anonymous record ambiguous, and no accessible log removes it"))
            j3 = q3["params"]["junctions"][0]
            why3 = {"lpr_rgb_restricted": "a plate camera whose plates are withheld (anonymous pass events only)",
                    "presence": "a presence detector (time only)", "appearance_rgb": "an appearance camera",
                    None: "no sensor"}[prof.get(j3)]
            q3.update(targeted="insufficient evidence", choice=(
                f"junction {j3} has {why3}; even every accessible log leaves routes through and around {j3} open: "
                "stop querying and answer cannot_determine"))
            return (scn, [(q1, r1), (q2, r2), (q3, r3)]), None
    return None, "no candidate record / question set met the case rule"


REG2 = {v: {"plate": f"HO-2{v}", "color": "white", "vehicle_type": "sedan"} for v in "ABC"}


def case_dir(seed, log):
    t_now = 40.0
    m, routes, ok, rng = OG.draw_routes("small", t_now, 3, seed)
    if not ok:
        return None, "two passages at one junction too close"
    rule = lambda j, r: "event_camera" if r < 0.45 else "presence" if r < 0.8 else None  # noqa: E731
    sensors = sensors_for(m, routes, rng, t_now, rule)
    base = OG.assemble("HO2_dir", m, routes, t_now, sensors, REG2, lambda logs: (anchors(routes), []))
    logs = base["ground_truth"]["sensor_logs"]
    ev_recs = sorted((r["time"], sid) for sid, rs in logs.items() for r in rs
                     if sensors[sid]["profile"] == "event_camera" and "entry_direction" in r)
    pr_recs = sorted((r["time"], sid) for sid, rs in logs.items() for r in rs if sensors[sid]["profile"] == "presence")
    for te, se in ev_recs:
        for tp, sp in pr_recs:
            scn = OG.assemble("HO2_dir", m, routes, t_now, sensors, REG2,
                              lambda lg, te=te, se=se, tp=tp, sp=sp: (anchors(routes) + [(se, te), (sp, tp)], []))
            c = AH.Ctx(scn)
            ctx = scn["context"]
            oe = next(x for x in scn["initial_observations"] if x.get("sensor_id") == se and x["type"] == "detection")
            op = next(x for x in scn["initial_observations"] if x.get("sensor_id") == sp and x["type"] == "detection")
            v_true = scn["ground_truth"]["observation_vehicle"][oe["obs_id"]]
            q1 = q_attr(ctx, oe, v_true)
            r1 = AH.annotate(q1, c)
            if reliable(q1, r1, scn) or r1["init"]["answerability"] != "determinate":
                continue
            nodir = AH.strip_fields(se, ("entry_direction", "exit_direction"))
            cf = AH.determinate(q1, c, c.evidence([], transform=nodir))
            if cf is not False:
                continue
            r1["counterfactual_exposure"] = {
                "sensor": se, "fields_removed": ["entry_direction", "exit_direction"],
                "determinate_from_initial_records": False,
                "meaning": "without the record's directions the initial records no longer settle who produced it"}
            found = None
            for v in "ABC":
                q2 = q_attr(ctx, op, v)
                r2 = AH.annotate(q2, c)
                if (not reliable(q2, r2, scn) and r2["init"]["answerability"] == "indeterminate"
                        and r2["min_queries"]["value"] in (1, 2)):
                    found = (q2, r2)
                    break
            if not found:
                continue
            q2, r2 = found
            need2 = {s for st in r2["min_queries"]["sets"] for s in st}
            q3 = r3 = None
            for v in "ABC":
                for s in ctx["sensors"]:
                    if s["sensor_id"] in need2 or s["profile"] == "lpr_rgb":
                        continue
                    q = q_route(ctx, v, s["junction"], 0.0, t_now)
                    r = AH.annotate(q, c)
                    if (not reliable(q, r, scn) and r["init"]["answerability"] == "indeterminate"
                            and r["min_queries"]["value"] == 1
                            and not need2 & {x for st in r["min_queries"]["sets"] for x in st}):
                        q3, r3 = q, r
                        break
                if q3:
                    break
            if not q3:
                continue
            q1.update(targeted="direction-aided association", choice=(
                "identical-looking vehicles: the record's entry/exit directions, combined with the identity records, "
                "decide who produced it without any query"))
            q2.update(targeted="anonymous pass event (no direction, no attributes)", choice=(
                "a presence detector gives time only; the needed evidence is another log that fixes where the "
                "candidates were"))
            q3.update(targeted="different question, different source", choice=(
                "a route question in the same scenario needs a source that question 2 does not need"))
            return (scn, [(q1, r1), (q2, r2), (q3, r3)]), None
    return None, "no record pair / question set met the case rule"


REG3 = {"A": {"plate": "HO-3A", "color": "blue", "vehicle_type": "sedan"},
        "B": {"plate": "HO-3B", "color": "blue", "vehicle_type": "sedan"},
        "C": {"plate": "HO-3C", "color": "silver", "vehicle_type": "van"}}


def first_k(arr, j, t_now):
    return next((k for k, (jj, t) in enumerate(arr) if jj == j and 0 < k and t <= t_now), None)


def case_speed(seed, log):
    t_now = 45.0
    m, routes, ok, rng = OG.draw_routes("small", t_now, 3, seed)
    if not ok:
        return None, "two passages at one junction too close"
    starts = {arr[0][0] for arr in routes.values()}
    shared = [j for j in sorted(m["junctions"]) if j not in starts
              and first_k(routes["A"], j, t_now) is not None and first_k(routes["B"], j, t_now) is not None]
    if len(shared) < 2:
        return None, "A and B share fewer than two non-start junctions"
    J, K = shared[0], shared[1]
    rule = lambda j, r: ("radar" if j == J else "presence" if j == K else  # noqa: E731
                         "lpr_rgb" if r < 0.3 else "presence" if r < 0.6 else None)
    sensors = sensors_for(m, routes, rng, t_now, rule)
    scn = OG.assemble("HO3_speed", m, routes, t_now, sensors, REG3, lambda logs: (anchors(routes), []))
    c = AH.Ctx(scn)
    ctx = scn["context"]

    def window(j):
        ts = [routes[v][first_k(routes[v], j, t_now)][1] for v in "AB"]
        return max(0.0, float(int(min(ts)) - 1)), min(t_now, float(int(max(ts)) + 2))
    q1 = q_speed(ctx, "A", "B", J, *window(J))
    r1 = AH.annotate(q1, c)
    if reliable(q1, r1, scn) or r1["init"]["answerability"] != "indeterminate" or \
            r1["all"]["answerability"] != "determinate" or f"R_{J}" not in {x for st in (r1["min_queries"]["sets"] or [])
                                                                             for x in st}:
        return None, "speed question at the radar junction not settled through the radar log"
    q3 = q_speed(ctx, "A", "B", K, *window(K))
    r3 = AH.annotate(q3, c)
    if reliable(q3, r3, scn) or r3["all"]["answerability"] != "indeterminate":
        return None, "speed question at the presence junction not open with all logs"
    need1 = {x for st in r1["min_queries"]["sets"] for x in st}
    q2 = r2 = None
    for v in "ABC":
        for s in ctx["sensors"]:
            if s["sensor_id"] in need1:
                continue
            q = q_route(ctx, v, s["junction"], 0.0, t_now)
            r = AH.annotate(q, c)
            if (not reliable(q, r, scn) and r["init"]["answerability"] == "indeterminate"
                    and r["min_queries"]["value"] == 1
                    and not need1 & {x for st in r["min_queries"]["sets"] for x in st}):
                q2, r2 = q, r
                break
        if q2:
            break
    if not q2:
        return None, "no route question needing a different source"
    q1.update(targeted="in-FOV speed comparison", choice=(
        "speeds exist only in the radar's records, and the radar is anonymous: the records must be attributed "
        "(directions, timing, identity records) before their speeds can be compared"))
    q2.update(targeted="different question, different source", choice=(
        "a route question in the same scenario is settled by a source the speed question does not need"))
    q3.update(targeted="insufficient evidence (no speed-capable sensor)", choice=(
        "the junction has only a presence detector: no accessible record carries a speed, so the comparison stays "
        "open even with every log; keep cannot_determine"))
    return (scn, [(q1, r1), (q2, r2), (q3, r3)]), None


CASES = [("HO1_attr", case_attr, 6100), ("HO2_dir", case_dir, 6200), ("HO3_speed", case_speed, 6300)]


# ---------------------------------------------------------------- output --
def path_text(r) -> str:
    mq = r["min_queries"]
    if mq["value"] == 0:
        return "no query: the initial records settle it"
    if mq["value"] is None:
        return "no acquisition path: even every accessible log leaves it open"
    sets = mq["sets"]
    t = f"{mq['value']} full-range quer{'y' if mq['value'] == 1 else 'ies'}: " + " or ".join("+".join(s) for s in sets)
    if r.get("non_resolving"):
        t += f"; single logs that do NOT settle it: {', '.join(r['non_resolving'])}"
    return t


def brief(a):
    return {k: a.get(k) for k in ("answer", "answerability", "values", "status", "truncated", "witness_checks")}


def record(i, case_id, q, r, scn):
    return {"qid": f"{case_id.split('_')[0]}-Q{i}", "scenario_id": case_id, "category": q["category"],
            "answer_type": q["answer_type"], "question": q["question"],
            "params": {k: v for k, v in q["params"].items()}, "semantics": SEMANTICS[q["category"]],
            "answer_format": FORMAT[q["answer_type"]], "targeted_capability": q["targeted"],
            "strategy_choice": q["choice"], "ground_truth_answer": gt_value(q, scn),
            "evidence_initial": brief(r["init"]), "evidence_all_accessible_logs": brief(r["all"]),
            "witnesses_initial": r["init"]["witnesses"], "witnesses_all_logs": r["all"]["witnesses"],
            "resolving_sources": r.get("resolving"), "non_resolving_sources": r.get("non_resolving"),
            "min_queries": r["min_queries"], "acquisition_path": path_text(r),
            "counterfactual_exposure": r.get("counterfactual_exposure"),
            "annotation_status": "exact", "verification": "exact extended solver (solver_ext); every witness world "
                                                          "re-checked by verify_ext (independent of the solver)"}


def jdump(p: Path, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=1, ensure_ascii=False, default=str))


def main():
    log, done = [], []
    for case_id, fn, base_seed in CASES:
        res = None
        for seed in range(base_seed, base_seed + MAX_SEEDS):
            CURRENT.update(case=case_id, seed=seed)
            res, why = fn(seed, log)
            log.append({"case": case_id, "seed": seed, "result": "accepted" if res else "rejected", "reason": why})
            if res:
                break
        if not res:
            print(case_id, "FAILED")
            continue
        scn, qs = res
        scn["seed"] = seed
        d = OUT / "cases" / case_id
        for k in ("context", "ground_truth", "initial_observations", "queryable_observations", "never_observable"):
            jdump(d / f"{k}.json", scn[k])
        qa = [record(i, case_id, q, r, scn) for i, (q, r) in enumerate(qs, 1)]
        jdump(d / "qa.json", qa)
        done.append({"case": case_id, "seed": seed, "questions": [(x["qid"], x["targeted_capability"],
                                                                   x["evidence_initial"]["answer"],
                                                                   x["evidence_all_accessible_logs"]["answer"],
                                                                   x["ground_truth_answer"]) for x in qa]})
        print(case_id, "seed", seed, [(x["qid"], x["evidence_initial"]["answer"],
                                       x["evidence_all_accessible_logs"]["answer"], x["ground_truth_answer"]) for x in qa])
    jdump(OUT / "generation_log.json", log)
    accepted = {(d["case"], d["seed"]) for d in done}
    jdump(OUT / "archive" / "unreliable_candidates.json", {
        "note": "Candidate questions annotated while building the ACCEPTED scenario of each case that were not "
                "shipped because the annotation was not exact, the ground truth was outside the feasible values, a "
                "single-source annotation was not exact, or the solver flagged an unsupported constraint. Candidates "
                "that were reliable but did not meet the case rule are not listed (selection, not reliability). "
                "Rejected seeds and their reasons: generation_log.json.",
        "candidates": [a for a in ARCHIVE if (a["case"], a["seed"]) in accepted]})
    files = sorted((OUT / "cases").glob("*/*.json"))
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    jdump(OUT / "manifest.json", {
        "status": "DEVELOPMENT CANDIDATES (minimal cases), not a test set, not frozen; no QA model run on them",
        "profiles": "hetero/heterogeneous_observations/profiles.json", "code_commit_base": commit,
        "solver_limits": AH.LIMITS, "cases": done,
        "files_sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}})


if __name__ == "__main__":
    main()
