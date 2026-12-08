"""Apply the pre-registered v1.1-extension test rule (EXTENSION_TEST_RULE.md) to a FRESH world set. CPU only, no model.

  python -m grayagent.benchmark.ext.make_test11 build WORLDSET_DIR [--workers 16]
        # writes work/regenerated/test11_{manifest,labels,audit}.json (shipped: data/sets/v11test_R ->
        # data/manifests/extension_manifest.json, data/labels/extension_labels.json)
  ... build WORLDSET_DIR --dryrun-dev --limit-worlds N   # rehearsal: outputs prefixed dryrun_ (split development-dryrun)

WORLDSET_DIR = <set>/ with scenarios/MT_{T05|BB}_<seed>_T80/{context,initial_observations,queryable_observations,
ground_truth}.json (80 s worlds as grayagent/benchmark/build.py world(map, seed, 80.0)); an audit.json with {"worlds": [{"sid", "ok"}]}
is honoured when present (worlds with ok = false are skipped). Every rule constant below is part of the
pre-registration; changing one requires a new rule version (EXTENSION_TEST_RULE.md section 8).
"""
from __future__ import annotations

from grayagent import paths as P

import argparse
import collections
import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = P.REPO
H = P.SETS
OUTD = P.WORK / "regenerated"         # outputs; the shipped copies are data/manifests/extension_manifest.json, data/labels/
RULE_DOC = P.LABELS / "EXTENSION_TEST_RULE.md"
from grayagent.scoring import relabel11 as R  # noqa: E402
from grayagent.benchmark.ext import templates11 as TPL  # noqa: E402

RULE_VERSION = "v11ext-test-rule-1"
T = 80.0
MS_TARGET = {"proven_yes": 15, "undeterminable": 5, "proven_no_near_miss": 20}
JFI_TARGET = 40
MS_CAP_PER_WORLD_STRATUM = 2
JFI_CAP_PER_WORLD = 2
PAIRS = (("A", "B"), ("A", "C"), ("B", "C"))
# seeds that must never be in a fresh pool. HELD_OUT_V10: v1.0 held-out test worlds (always refused, also in a dry run);
# DEV_V11: the v1.1 development worlds and the v11ms_R batch (refused unless --dryrun-dev)
HELD_OUT_V10 = {"190100", "190101", "190103", "190104", "190505", "190506", "191414", "191427"}
DEV_V11 = {"190000", "190002", "190003", "190001", "190500", "190501", "190512", "191407"} | \
    {str(s) for s in range(198600, 198660)}


def hk(*parts):
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def rel(p):
    return os.path.relpath(Path(p).resolve(), ROOT)


# ------------------------------------------------------------------ worlds
def worlds(wdir, limit=None, only_map=None):
    wdir = Path(wdir).resolve()
    sids = sorted(p.name for p in (wdir / "scenarios").iterdir() if p.is_dir())
    audit = wdir / "audit.json"
    if audit.exists():
        bad = {a["sid"] for a in json.loads(audit.read_text())["worlds"] if not a.get("ok", True) and "sid" in a}
        sids = [s for s in sids if s not in bad]
    if only_map:                                   # dry runs only
        sids = [s for s in sids if s.split("_")[1] == only_map]
    return sids[:limit] if limit else sids


def scene(wdir, sid):
    return R.load_scene(rel(Path(wdir) / "scenarios" / sid))


def gtw(scn):
    return {v: [(a["junction"], float(a["time"])) for a in tr["arrivals"]]
            for v, tr in scn["ground_truth"]["trajectories"].items()}


# ------------------------------------------------------------------ candidates (copies of the v11 rules)
def ms_candidates(wdir, sid):
    """v11/v11ms.py candidates() for one world: rule 1 true meetings, rule 2 near misses, rule 3 fallback."""
    gw = gtw(scene(wdir, sid))
    out = []
    for U, W in PAIRS:
        su, sw = TPL.segs(gw[U]), TPL.segs(gw[W])
        seen, n = set(), 0
        for x, y, a1, a2 in su:
            if a1 >= T:
                continue
            for u, v, b1, b2 in sw:
                if (u, v) != (y, x) or b1 >= T:
                    continue
                met = a1 < b2 and b1 < a2 and min(a2, b2) <= T
                k = frozenset((x, y))
                if k in seen:
                    if met:
                        for c in out:
                            if c["U"] == U and c["W"] == W and frozenset((c["X"], c["Y"])) == k:
                                c["truth_met"], c["rule"] = True, "meeting"
                    continue
                seen.add(k)
                out.append(dict(sid=sid, src=f"{U}{W} {x}-{y}", qj=[x, y], U=U, W=W, X=x, Y=y, truth_met=met,
                                rule="meeting" if met else "near_miss"))
                n += 1
        if n == 0:
            c1 = [(x, y) for x, y, a1, a2 in su if a1 < T]
            rev = {(x, y) for x, y, b1, b2 in sw if b1 < T}
            if not c1:
                continue
            x, y = next(((x, y) for x, y in c1 if (y, x) in rev), c1[0])
            out.append(dict(sid=sid, src=f"{U}{W} {x}-{y}", qj=[x, y], U=U, W=W, X=x, Y=y, truth_met=False,
                            rule="fallback"))
    return out


def jfi_windows(wdir, sid):
    """v11/v11_jfi2.py candidates() for one world, grouped per window: [(src, win, J, a, b, prof, [pairs])]."""
    scn = scene(wdir, sid)
    prof = {s["sensor_id"]: s for s in scn["context"]["sensors"]}
    recs, sens = collections.defaultdict(list), {}
    for s_id in sorted(scn["ground_truth"]["sensor_logs"]):
        if prof[s_id]["profile"] == "lpr_rgb":
            continue
        for r in sorted(scn["ground_truth"]["sensor_logs"][s_id], key=lambda r: r["time"]):
            if 0 < r["time"] <= T and r.get("true_vehicle"):
                recs[s_id].append(float(r["time"]))
                sens[s_id] = prof[s_id]
    out = []
    for s_id, ts in recs.items():
        J = sens[s_id]["junction"]
        wins = [("W1", f"{s_id}@{t}", max(0.0, round(t - 3, 1)), min(T, round(t + 3, 1))) for t in ts]
        wins += [("W2", f"{s_id}@{t1}+{t2}", max(0.0, round(t1 - 3, 1)), min(T, round(t2 + 3, 1)))
                 for t1, t2 in zip(ts, ts[1:]) if t2 - t1 <= 20]
        for wk, src, a, b in wins:
            out.append(dict(sid=sid, src=src, win=wk, J=J, a=a, b=b, prof=sens[s_id]["profile"]))
    return out


def jfi_params(w, U, W):
    return {"c1": dict(V=U, J=w["J"], a=w["a"], b=w["b"]), "c2": dict(V=W, J=w["J"], a=w["a"], b=w["b"])}


# ------------------------------------------------------------------ deployments and evidence levels (v11 rules)
def levels(wdir, sid, qj, dep):
    """(deployment sensors S, {REF, E0, P2, M1..M5}) by v11ms.deployment (E1) / v11_validate.deployment (D3)."""
    from grayagent.benchmark.ext import v11ms
    st = os.path.relpath(Path(wdir).resolve(), H)
    c = {"set": st, "sid": sid, "qj": list(qj)}
    return v11ms.deployment(c, dep)


def label_levels(q, ev, need=("REF", "E0")):
    """labels (v1.1 path) of the levels in need, then M1..M5 until one equals REF. unknowns are listed."""
    out, unk = {}, []
    for lv in need:
        r = R.relabel(q, [[s, 0.0, T] for s in ev[lv]])
        out[lv] = r.get("allowed") if r.get("status") == "ok" else None
        if out[lv] is None:
            unk.append(f"{lv}:{r.get('status')}")
        out[lv + "_truth"] = r.get("truth")
    M = None
    if out.get("REF") is not None:
        for k in range(1, 6):
            if f"M{k}" not in ev:
                break
            r = R.relabel(q, [[s, 0.0, T] for s in ev[f"M{k}"]])
            lk = r.get("allowed") if r.get("status") == "ok" else None
            if lk is None:
                unk.append(f"M{k}:{r.get('status')}")
            elif lk == out["REF"]:
                M = ev[f"M{k}"]
                break
    out["M"] = M
    return out, unk


JFI_POSSIBLE = {"jointly_possible": (1, 1, 1), "each_possible_not_jointly": (1, 1, 0), "only_c1_possible": (1, 0, 0),
                "only_c2_possible": (0, 1, 0), "neither_possible": (0, 0, 0)}     # (c1, c2, both) possible?


def contains(a, b, fam="MS"):
    """does label a allow everything label b allows? MS: value sets. JFI: per check (c1, c2, both), possible under b
    implies possible under a (a category is not a set of worlds, so set containment of categories does not apply)."""
    if fam == "JFI":
        return all(x >= y for x, y in zip(JFI_POSSIBLE[a[0]], JFI_POSSIBLE[b[0]]))
    return set(map(json.dumps, b)) <= set(map(json.dumps, a))


def classify(lab, fam):
    """A / B / U (+C) as dev11.classify and evcond_classify (containment E0 >= REF must hold)."""
    ref, e0 = lab["REF"], lab["E0"]
    if not contains(e0, ref, fam):
        return "ANOMALY"
    cls = "A" if e0 == ref else "B" if lab["M"] is not None else "U"
    return cls + "C" if cls != "U" and len(ref) > 1 else cls


# ------------------------------------------------------------------ build
def build(wdir, workers=16, limit=None, dryrun=False, only_map=None):
    wdir = Path(wdir).resolve()
    assert dryrun or not (limit or only_map), "--limit-worlds / --only-map are for dry runs only"
    sids = worlds(wdir, limit, only_map)
    seeds = {s.split("_")[2] for s in sids}
    if seeds & HELD_OUT_V10:
        sys.exit(f"refused: world set contains v1.0 held-out seeds {sorted(seeds & HELD_OUT_V10)}")
    if dryrun and not seeds <= DEV_V11:
        sys.exit("--dryrun-dev is only for v1.1 development worlds")
    if not dryrun and seeds & DEV_V11:
        sys.exit(f"refused: world set contains v1.1 development seeds {sorted(seeds & DEV_V11)}")
    pre = "dryrun_" if dryrun else ""
    split = "development-dryrun" if dryrun else "test"
    store = lambda sid: rel(wdir / "scenarios" / sid)  # noqa: E731
    audit = {"rule": RULE_VERSION, "world_set": rel(wdir), "n_worlds": len(sids), "worlds": sids, "excluded": [],
             "ms": {}, "jfi": {}}
    ex = ThreadPoolExecutor(workers)

    # ---- MS80 (E1): REF of every candidate (strata), then E0 / M of the candidates walked in hash order
    cands = [c for sid in sids for c in ms_candidates(wdir, sid)]

    def ms_ref(c):
        S, ev = levels(wdir, c["sid"], c["qj"], "E1")
        q = {"kind": "MS", "store_path": store(c["sid"]), "params": {k: c[k] for k in "UWXY"}, "removed": []}
        r = R.relabel(q, [[s, 0.0, T] for s in ev["REF"]])
        return dict(c, q=q, ev=ev, REF=r.get("allowed") if r.get("status") == "ok" else None, ref_status=r.get("status"))
    cands = list(ex.map(ms_ref, cands))
    stratum = lambda c: ("proven_yes" if c["REF"] == ["yes"] else "undeterminable" if c["REF"] == ["no", "yes"]  # noqa: E731
                         else "proven_no_near_miss" if c["REF"] == ["no"] and c["rule"] == "near_miss" else
                         "proven_no_other" if c["REF"] == ["no"] else None)
    audit["ms"]["n_candidates"] = len(cands)
    audit["ms"]["original_REF_counts_E1"] = dict(collections.Counter(json.dumps(c["REF"]) for c in cands))
    audit["ms"]["original_by_rule"] = dict(collections.Counter(f"{c['rule']}:{json.dumps(c['REF'])}" for c in cands))
    for c in cands:
        if c["REF"] is None:
            audit["excluded"].append({"fam": "MS", "sid": c["sid"], "src": c["src"], "why": f"REF {c['ref_status']}"})
    picked = []
    for st_name, n in MS_TARGET.items():
        pool = sorted((c for c in cands if stratum(c) == st_name), key=lambda c: hk("v11ext-ms80-test", c["sid"],
                                                                                     c["U"] + c["W"], f"{c['X']}-{c['Y']}"))
        got, per = [], collections.Counter()
        for c in pool:
            if len(got) == n:
                break
            if per[c["sid"]] >= MS_CAP_PER_WORLD_STRATUM:
                continue
            lab, unk = label_levels(c["q"], c["ev"])
            cls = None if lab["REF"] is None or lab["E0"] is None else classify(lab, "MS")
            if cls in (None, "U", "ANOMALY"):
                audit["excluded"].append({"fam": "MS", "sid": c["sid"], "src": c["src"], "stratum": st_name,
                                          "why": f"class {cls}; unknowns {unk}"})
                continue
            per[c["sid"]] += 1
            got.append((st_name, c, lab, cls))
        audit["ms"][st_name] = {"target": n, "pool": len(pool), "taken": len(got), "shortfall": n - len(got)}
        picked += got

    # ---- JFI (D3): rule v2 filter on E0, then hash order, D3 levels
    wins = [w for sid in sids for w in jfi_windows(wdir, sid)]

    def first_pair(w):
        for U, W in PAIRS:
            q = {"kind": "JFI", "store_path": store(w["sid"]), "params": jfi_params(w, U, W), "removed": []}
            r = R.relabel(q, [])
            if r.get("status") != "ok":
                return dict(w, pair=None, why=f"E0 {U}{W} {r.get('status')}")
            if r["allowed"] == ["jointly_possible"]:
                return dict(w, pair=U + W, U=U, W=W)
        return dict(w, pair=None, why="no pair with E0 jointly_possible")
    fw = list(ex.map(first_pair, wins))
    kept = [w for w in fw if w["pair"]]
    for w in fw:
        if w["pair"] is None and w["why"].startswith("E0"):
            audit["excluded"].append({"fam": "JFI", "sid": w["sid"], "src": w["src"], "why": w["why"]})
    audit["jfi"].update(n_windows=len(wins), n_kept_rule_v2=len(kept),
                        windows_by_kind=dict(collections.Counter(w["win"] for w in wins)))
    pool = sorted(kept, key=lambda w: hk("v11ext-jfi-test", w["sid"], w["src"], w["pair"]))
    jp, per = [], collections.Counter()
    for w in pool:
        if len(jp) == JFI_TARGET:
            break
        if per[w["sid"]] >= JFI_CAP_PER_WORLD:
            continue
        S, ev = levels(wdir, w["sid"], [w["J"]], "D3")
        allS = sorted(s["sensor_id"] for s in R.load_scene(store(w["sid"]), ("context",))["context"]["sensors"])
        q = {"kind": "JFI", "store_path": store(w["sid"]), "params": jfi_params(w, w["U"], w["W"]),
             "removed": sorted(set(allS) - set(S))}
        lab, unk = label_levels(q, ev)
        cls = None if lab["REF"] is None or lab["E0"] is None else classify(lab, "JFI")
        if cls in (None, "U", "ANOMALY"):
            audit["excluded"].append({"fam": "JFI", "sid": w["sid"], "src": w["src"], "why": f"class {cls}; unknowns {unk}"})
            continue
        per[w["sid"]] += 1
        dfS, dfev = levels(wdir, w["sid"], [w["J"]], "E1")
        r1 = R.relabel(dict(q, removed=[]), [[s, 0.0, T] for s in dfev["REF"]])
        jp.append((w, q, lab, cls, r1.get("allowed") if r1.get("status") == "ok" else None))
    audit["jfi"].update(target=JFI_TARGET, taken=len(jp), shortfall=JFI_TARGET - len(jp))
    ex.shutdown()

    # ---- items, labels file, manifest
    items = []
    for st_name, c, lab, cls in picked:
        ctx = R.load_scene(c["q"]["store_path"], ("context",))["context"]
        iid = f"v11-MS80-{c['sid']}-{c['U']}{c['W']}-{c['X']}-{c['Y']}-E1"
        items.append(base_item(iid, "MS", c["sid"], c["q"], ctx, lab, cls, lab["REF"], split, pre, st_name,
                               {"src": c["src"], "rule": c["rule"], "truth_met": c["truth_met"]}))
    for w, q, lab, cls, le1 in jp:
        ctx = R.load_scene(q["store_path"], ("context",))["context"]
        iid = f"v11-JFI-{w['sid']}-{w['src'].replace('@', '_at_').replace('+', '_')}-{w['pair']}-D3"
        it = base_item(iid, "JFI", w["sid"], q, ctx, lab, cls, le1, split, pre, "rule_v2",
                       {"src": w["src"], "win": w["win"], "profile": w["prof"]})
        it["jfi_jointly"] = lab["REF"] == ["jointly_possible"]
        items.append(it)
    # verification (as evcond_classify): the t = 0 start of every input relabelled through the scorer's entry point
    for x in items:
        r = R.relabel(R.qspec(x), x["start_windows"])
        x["verify_L0"] = r.get("allowed") if r.get("status") == "ok" else None
        assert x["verify_L0"] == x["label_E0"], x["item_id"]
        assert (x["verify_L0"] == x["label_ref"]) == x["ev_class"].startswith("A"), x["item_id"]
    OUTD.mkdir(parents=True, exist_ok=True)
    lp = OUTD / f"{pre}extension_labels.json"
    lp.write_text(json.dumps([{"item_id": x["item_id"], "fam": x["fam"], "deployment": x["deployment"],
                               "allowed": x["label_ref"], "label_E1": x["label_E1"], "label_E0": x["label_E0"],
                               "M": x["M"], "removed_sensors": x["removed_sensors"], "path": "grayagent/scoring/relabel11.py",
                               "rule": RULE_VERSION} for x in sorted(items, key=lambda x: x["item_id"])], indent=1) + "\n")
    ls = {"set": f"v11ext-{split}", "file": rel(lp), "sha256": sha(lp)}
    for x in items:
        x["label_source"] = ls
    items.sort(key=lambda x: x["input_id"])
    counts = {fam: {"n": sum(x["fam"] == fam for x in items),
                    "ev_class": dict(collections.Counter(x["ev_class"] for x in items if x["fam"] == fam)),
                    "stratum": dict(collections.Counter(x["stratum"] for x in items if x["fam"] == fam)),
                    "label_ref": dict(collections.Counter(json.dumps(x["label_ref"]) for x in items if x["fam"] == fam)),
                    "worlds": len({x["scenario_id"] for x in items if x["fam"] == fam})} for fam in ("MS", "JFI")}
    counts["JFI"]["jointly_possible"] = sum(bool(x.get("jfi_jointly")) for x in items)
    man = {"rule": RULE_VERSION, "rule_doc": "data/labels/EXTENSION_TEST_RULE.md",
           "rule_doc_sha256": sha(RULE_DOC), "script_sha256": sha(__file__), "world_set": rel(wdir),
           "split": split, "counts": counts, "items": items}
    (OUTD / f"{pre}extension_manifest.json").write_text(json.dumps(man, indent=1, default=str) + "\n")
    audit["counts"] = counts
    (OUTD / f"{pre}extension_audit.json").write_text(json.dumps(audit, indent=1, default=str) + "\n")
    print(json.dumps(counts))
    print("excluded", len(audit["excluded"]), "| MS strata", {k: audit["ms"][k] for k in MS_TARGET},
          "| JFI", {k: audit["jfi"][k] for k in ("n_windows", "n_kept_rule_v2", "taken", "shortfall")})


def base_item(iid, kind, sid, q, ctx, lab, cls, le1, split, pre, stratum, src):
    mp, seed = sid.split("_")[1], sid.split("_")[2]
    return {"item_id": iid, "fam": kind, "world": f"MT|{mp}|{seed}", "scenario_id": sid, "store_path": q["store_path"],
            "t_now": float(ctx["t_now"]), "question": TPL.question(kind, ctx, q["params"]), "form": TPL.FORM,
            "params": q["params"], "truth": lab.get("REF_truth"), "condition": "E1" if kind == "MS" else "D3",
            "deployment": "E1" if kind == "MS" else "D3", "split": split, "label_E1": le1, "label_ref": lab["REF"],
            "label_E0": lab["E0"], "M": lab["M"], "removed_sensors": q["removed"],
            "input_id": f"{'X11' if pre else 'T11'}-{iid}-{cls.replace('+', '')}", "ev_class": cls,
            "start_windows": [], "stratum": stratum, "source": src}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("build",))
    ap.add_argument("path", nargs="?")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--limit-worlds", type=int)
    ap.add_argument("--dryrun-dev", action="store_true")
    ap.add_argument("--only-map", choices=("T05", "BB"))
    a = ap.parse_args()
    build(a.path, a.workers, a.limit_worlds, a.dryrun_dev, a.only_map)
