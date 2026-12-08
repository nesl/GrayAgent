"""Parameterised world generator for the task-environment round (internal design notes). CPU only, no model.

A thin layer over the unchanged generator pieces: routes stqa.stage_a.random_route (no U-turns, a new speed in
7-11 m/s per segment), sensors one per junction (scope of the exact solver), observations hetero obsgen.assemble,
maps hiermap.bigmap (T32, T64) or data/maps (variants). What a configuration may change:

  t_now        observation span (s); every sensor's queryable range is [0, t_now]
  registry     vehicles and their public plate / colour / type (look-alikes make anonymous records ambiguous)
  sensor_mix   probabilities of the profiles at junctions that are not a start junction (start junctions always get
               an LPR camera: the identity anchor the solver needs; history before an anchor is not modelled)
  initial      which records are public at the start:
                 anchor            each vehicle's t = 0 anchor only
                 anchor_last       anchor + the vehicle's last LPR passage after 5 s (the existing rule)
                 anchor_mid        anchor + the vehicle's LPR passage closest to t_now / 2, if any (the later part
                                   of the route stays open)
  windows      question windows: "full" [0, t_now]; "late" [t_now / 2, t_now]
  (2026-11-20) optional motion / duration keys, see the block after CONFIGS (internal design notes):
  gen_speed_mph / gen_speed_mps, assumed_mph / assumed_mps, query_range, route_horizon, window_defs. Absent keys keep
  the earlier behaviour exactly (generation 7-11 m/s, assumed 5-12 m/s from obsgen, queryable [0, t_now]).

alt_worlds() draws other worlds with the same public state: every vehicle keeps its route up to the junction of its
last public record, the next junction is forced by that record's exit direction, and the rest is redrawn. Every
public record is reproduced exactly (same sensor, time, fields); nothing else is public, so each such world is
consistent with the initial state. It samples only worlds that share the prefixes, i.e. a subset of the consistent
worlds; conclusions from it are sampled, never exact.
"""
from __future__ import annotations

from grayagent import paths as P

import json
import random
from pathlib import Path

from grayagent.benchmark.hetero import build_cases as BC
from grayagent.benchmark.hetero import obsgen as OG
from grayagent.benchmark.hiermap import bigmap
from grayagent.benchmark.stqa import stage_a as SA

ROOT = P.REPO
REG3 = {"A": {"plate": "XR-A", "color": "white", "vehicle_type": "sedan"},
        "B": {"plate": "XR-B", "color": "red", "vehicle_type": "suv"},
        "C": {"plate": "XR-C", "color": "white", "vehicle_type": "sedan"}}
REG5 = dict(REG3, D={"plate": "XR-D", "color": "white", "vehicle_type": "sedan"},
            E={"plate": "XR-E", "color": "red", "vehicle_type": "suv"})
MIX_BASE = (("lpr_rgb", 0.15), ("appearance_rgb", 0.15), ("presence", 0.25), ("event_camera", 0.15), ("radar", 0.05))
MIX_WEAK = (("lpr_rgb", 0.08), ("appearance_rgb", 0.17), ("presence", 0.30), ("event_camera", 0.15), ("radar", 0.05))
# 2026-11-11 (internal design notes): MIX_BASE plus extra sensors at junctions whose draw falls in [0.75, 0.94), which have
# no sensor under MIX_BASE; same profile proportions. With the same seed every MIX_BASE sensor is unchanged (the
# junction draws do not depend on the mix): the only change is more sensors (more candidate sources).
MIX_DENSE = MIX_BASE + (("lpr_rgb", 0.038), ("appearance_rgb", 0.038), ("presence", 0.064), ("event_camera", 0.038),
                        ("radar", 0.012))

CONFIGS = {
    # the existing generator (hiermap.exp_build.world / autostrat.gen_eval.world), reproduced by this layer
    "B0": {"t_now": 40.0, "registry": REG3, "sensor_mix": MIX_BASE, "initial": "anchor_last", "windows": ("full",)},
    # one change at a time
    "I40": {"t_now": 40.0, "registry": REG3, "sensor_mix": MIX_BASE, "initial": "anchor", "windows": ("full",)},
    "D80": {"t_now": 80.0, "registry": REG3, "sensor_mix": MIX_BASE, "initial": "anchor", "windows": ("full", "late")},
    "D80V": {"t_now": 80.0, "registry": REG5, "sensor_mix": MIX_BASE, "initial": "anchor", "windows": ("full", "late")},
    "D80W": {"t_now": 80.0, "registry": REG3, "sensor_mix": MIX_WEAK, "initial": "anchor", "windows": ("full", "late")},
    "D80S": {"t_now": 80.0, "registry": REG3, "sensor_mix": MIX_DENSE, "initial": "anchor", "windows": ("full", "late")},
}

# ------------------------------------------------------------------ motion / duration parameters (2026-11-20,
# internal design notes. Every key is optional; a configuration without them behaves exactly as before
# (defaults = the values that were hard-coded here: generation speed 7-11 m/s per segment, the assumed bounds written
# by obsgen.assemble (v_min 5.0, v_max stage_a.V_MAX = 12.0), queryable range [0, t_now], routes drawn to t_now).
#   gen_speed_mph   (lo, hi) generation speed per segment in mph, converted with MPS_PER_MPH (else gen_speed_mps)
#   gen_speed_mps   (lo, hi) generation speed per segment in m/s (default GEN_SPEED_MPS)
#   assumed_mph     (v_min, v_max) the motion assumption given to the agent and used by the labeller, in mph
#   assumed_mps     the same in m/s (default: obsgen's 5.0 / 12.0, untouched)
#   query_range     (lo, hi) every sensor's queryable range (default (0, t_now))
#   route_horizon   draw every route until it is on a segment at this time, then cut it at t_now (keep the first
#                   arrival after t_now, as a route drawn to t_now ends). Same seed + same horizon = the same routes
#                   and the same sensor deployment for every t_now <= horizon, so the shorter scene is a prefix.
#   window_defs     {name: (lo_frac, hi_frac)} question windows as fractions of t_now (default WINDOW_DEFS)
MPS_PER_MPH = 0.44704
GEN_SPEED_MPS = (7.0, 11.0)
WINDOW_DEFS = {"full": (0.0, 1.0), "late": (0.5, 1.0)}


def _mps(cfg, key):
    if cfg.get(key + "_mph") is not None:
        return tuple(round(x * MPS_PER_MPH, 6) for x in cfg[key + "_mph"])
    return tuple(cfg[key + "_mps"]) if cfg.get(key + "_mps") is not None else None


def gen_speed(cfg) -> tuple:
    return _mps(cfg, "gen_speed") or GEN_SPEED_MPS


def assumed_speed(cfg):
    """(v_min, v_max) in m/s if the configuration sets it, else None (obsgen's defaults are written)."""
    return _mps(cfg, "assumed")


def truncate_route(arr: list, t_now: float) -> list:
    """Prefix of a route ending with its first arrival after t_now (identity on a route drawn to t_now)."""
    k = next((i for i, (_, t) in enumerate(arr) if t > t_now), len(arr) - 1)
    return list(arr[: k + 1])


def _set_assumed(scn, vmin, vmax):
    """Write the assumed bounds into context.motion_assumptions and the assumption sentences (which obsgen words with
    its own constants); the labeller (grayagent/benchmark/smt.py) reads motion_assumptions only."""
    ma = scn["context"]["motion_assumptions"]
    old_max, old_min = ma["v_max_mps"], ma["v_min_mps_while_moving"]
    ma["v_max_mps"], ma["v_min_mps_while_moving"] = vmax, vmin
    rep = lambda s: s.replace(f"{old_max} m/s", f"{vmax} m/s").replace(f"{old_min} and", f"{vmin} and") \
        .replace(f"L/{old_max}", f"L/{vmax}").replace(f"L/{old_min}", f"L/{vmin}")  # noqa: E731
    scn["context"]["assumptions"] = [rep(a) for a in scn["context"]["assumptions"]]
    return scn


def derived(base: str, **kw) -> dict:
    return dict(CONFIGS[base], **kw)


MPH_5_35 = (5.0, 35.0)
CONFIGS.update({
    # 80 s, generation 5-35 mph (2.2352-15.6464 m/s) and the SAME range as the agent-visible / labeller assumption
    "D80_mph5_35": derived("D80", gen_speed_mph=MPH_5_35, assumed_mph=MPH_5_35),
    # duration series at the current speeds: routes drawn to 320 s and cut, so P80 is a prefix of P160 of P320
    "D80_h320": derived("D80", route_horizon=320.0),
    "D160_h320": derived("D80", t_now=160.0, route_horizon=320.0),
    "D320": derived("D80", t_now=320.0, route_horizon=320.0),
})


def load_map(name: str) -> dict:
    if name in ("T32", "T64"):
        return bigmap.load(name)
    return json.loads((P.MAPS / f"{name}.json").read_text())


def profile_rule(mix):
    def rule(j, r):
        acc = 0.0
        for prof, p in mix:
            acc += p
            if r < acc:
                return prof
        return None
    return rule


def _lpr_passages(logs, sensors, v):
    return sorted((r["time"], sid) for sid, rs in logs.items() for r in rs
                  if r["true_vehicle"] == v and sensors[sid]["profile"] == "lpr_rgb")


def checkpoints(sensors: dict, routes: dict, t_now: float) -> dict:
    """checkpoint option: an LPR camera at the junction each vehicle passes closest to t_now / 2 (after 5 s), replacing
    whatever sensor was there, so that every vehicle has a mid-route identity record (anchor_mid then picks it).
    Drawn after the random deployment, so the other junctions are unchanged."""
    out = dict(sensors)
    for v in sorted(routes):
        cands = [(abs(t - t_now / 2), t, j) for j, t in routes[v][1:] if 5 < t <= t_now]
        if not cands:
            continue
        _, _, j = min(cands)
        for sid in [k for k, x in out.items() if x["junction"] == j]:
            del out[sid]
        out[f"{OG.PREFIX['lpr_rgb']}_{j}"] = {"profile": "lpr_rgb", "junction": j, "range": [0.0, t_now]}
    return dict(sorted(out.items()))


def initial_sightings(kind: str, logs, sensors, routes, t_now):
    out = BC.anchors(routes)
    if kind == "anchor":
        return out
    for v in sorted(routes):
        recs = [x for x in _lpr_passages(logs, sensors, v) if x[0] > 5]
        if not recs:
            continue
        if kind == "anchor_last":
            out.append(max(recs)[::-1])
        elif kind == "anchor_mid":
            out.append(min(recs, key=lambda x: (abs(x[0] - t_now / 2), x[0]))[::-1])
        else:
            raise ValueError(kind)
    return out


def assemble(name, M, m, routes, cfg, sensors, sights):
    av = assumed_speed(cfg)
    scn = OG.assemble(name, m, routes, cfg["t_now"], sensors, cfg["registry"], lambda logs: (list(sights), []),
                      **({} if av is None else {"v_min": av[0]}))
    if av is not None:
        _set_assumed(scn, av[0], av[1])
    scn["context"]["map"]["description"] = M["description"]
    return scn


def random_route_mov(rng, gm, start, t_now, speed_range, mov):
    """SA.random_route with the map's allowed movements (full-map support, 2026-11-19): at junction cur, arriving
    from prev, only the listed (prev, next) movements are candidates; still no U-turn. Same draw order otherwise."""
    arr = [(start, 0.0)]
    while arr[-1][1] <= t_now:
        cur = arr[-1][0]
        prev = arr[-2][0] if len(arr) > 1 else None
        ok = None if prev is None else {o for a, o in mov.get(cur, []) if a == prev}
        opts = [(b, L) for _, b, L in gm.out(cur) if b != prev and (ok is None or b in ok)]
        if not opts:
            raise ValueError(f"no allowed movement at {cur} arriving from {prev}")
        b, L = rng.choice(opts)
        t = round(arr[-1][1] + L / rng.uniform(*speed_range), 1)
        arr.append((b, t))
    return arr


def world(cfg_name: str, mapname: str, seed: int, name: str | None = None):
    """(world dict, None) or (None, reason). Same random-draw order as hiermap.exp_build.world, so B0 reproduces it."""
    cfg = CONFIGS[cfg_name]
    M = load_map(mapname)
    m = bigmap.as_scale_map(M)
    rng = random.Random(seed)
    gm = SA.gridmap(m)
    vs = sorted(cfg["registry"])
    road = set(M.get("road_nodes", ()))      # road nodes (points on a road, not junctions): no start, no sensor
    starts = rng.sample(sorted(j for j in m["junctions"] if j not in road), len(vs))
    sp, hz = gen_speed(cfg), cfg.get("route_horizon", cfg["t_now"])
    if M.get("movements"):
        routes = {v: random_route_mov(rng, gm, st, hz, sp, M["movements"]) for v, st in zip(vs, starts)}
    else:
        routes = {v: SA.random_route(rng, gm, st, hz, sp) for v, st in zip(vs, starts)}
    if hz != cfg["t_now"]:
        routes = {v: truncate_route(arr, cfg["t_now"]) for v, arr in routes.items()}
    if not SA.gaps_ok(routes, cfg["t_now"]):
        return None, "two passages at one junction closer than 0.5 s"
    m_s = m if not road else dict(m, junctions={k: v for k, v in m["junctions"].items() if k not in road})
    sensors = BC.sensors_for(m_s, routes, rng, cfg["t_now"], profile_rule(cfg["sensor_mix"]))
    if cfg.get("query_range") is not None:
        sensors = {k: dict(x, range=[float(a) for a in cfg["query_range"]]) for k, x in sensors.items()}
    if cfg.get("checkpoint"):
        sensors = checkpoints(sensors, routes, cfg["t_now"])
    name = name or f"{mapname}{cfg_name}_{seed}"
    holder = {}

    def choose(logs):
        holder["sights"] = initial_sightings(cfg["initial"], logs, sensors, routes, cfg["t_now"])
        return holder["sights"], []
    av = assumed_speed(cfg)
    if av is None:
        scn = OG.assemble(name, m, routes, cfg["t_now"], sensors, cfg["registry"], choose)
    else:
        scn = _set_assumed(OG.assemble(name, m, routes, cfg["t_now"], sensors, cfg["registry"], choose, v_min=av[0]),
                           av[0], av[1])
    scn["context"]["map"]["description"] = M["description"]
    if M.get("movements"):
        scn["context"]["map"]["movements"] = M["movements"]
    if road:
        scn["context"]["map"]["road_nodes"] = sorted(road)
    return {"cfg": cfg_name, "map": mapname, "seed": seed, "M": M, "m": m, "routes": routes, "sensors": sensors,
            "sights": holder["sights"], "scn": scn}, None


def public_prefix(w: dict, v: str) -> tuple:
    """(index of the junction of v's last public record in its route, forced next junction)."""
    route = w["routes"][v]
    sj = {sid: s["junction"] for sid, s in w["sensors"].items()}
    last = max(((t, sid) for sid, t in w["sights"] if any(abs(tt - t) < 1e-9 and jj == sj[sid]
                                                           for jj, tt in route)), default=None)
    k = next(i for i, (j, t) in enumerate(route) if j == sj[last[1]] and abs(t - last[0]) < 1e-9)
    return k, (route[k + 1][0] if k + 1 < len(route) else None)


def alt_worlds(w: dict, n: int, seed: int, max_tries: int = 400) -> list:
    """Up to n other worlds with the same public state (see module docstring), distinct routes, gaps_ok."""
    cfg = CONFIGS[w["cfg"]]
    rng = random.Random(seed)
    gm = SA.gridmap(w["m"])
    seg = {(s["from"], s["to"]): float(s["length_m"]) for s in w["m"]["segments"]}
    pref = {v: public_prefix(w, v) for v in w["routes"]}
    seen = {json.dumps(w["routes"], sort_keys=True)}
    out = []
    for _ in range(max_tries):
        if len(out) >= n:
            break
        routes = {}
        for v, arr in w["routes"].items():
            k, nxt = pref[v]
            new = list(arr[: k + 1])
            if nxt is not None:
                t = round(new[-1][1] + seg[(new[-1][0], nxt)] / rng.uniform(*gen_speed(cfg)), 1)
                new.append((nxt, t))
            while new[-1][1] <= cfg["t_now"]:
                cur, prev = new[-1][0], new[-2][0] if len(new) > 1 else None
                b, L = rng.choice([(b, L) for _, b, L in gm.out(cur) if b != prev])
                new.append((b, round(new[-1][1] + L / rng.uniform(*gen_speed(cfg)), 1)))
            routes[v] = new
        key = json.dumps(routes, sort_keys=True)
        if key in seen or not SA.gaps_ok(routes, cfg["t_now"]):
            continue
        seen.add(key)
        scn = assemble(w["scn"]["scenario_id"], w["M"], w["m"], routes, cfg, w["sensors"], w["sights"])
        if _public(scn) != _public(w["scn"]):
            continue
        out.append({**w, "routes": routes, "scn": scn})
    return out


def _public(scn):
    return json.dumps([{k: v for k, v in o.items()} for o in scn["initial_observations"]], sort_keys=True)


def windows(cfg_name: str) -> list:
    cfg = CONFIGS[cfg_name]
    t, wd = cfg["t_now"], cfg.get("window_defs", WINDOW_DEFS)
    return [(wd[k][0] * t, wd[k][1] * t) for k in cfg["windows"]]
