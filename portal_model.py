"""The Portal (save key "corruption"): which fish buffs work in there, how long a run lasts, what to buy next.

Formulas are the game's (Dec 26 build, game.js/maps.js readable names in brackets):
- Only popcorn_mult, speed_mult and pickup_mult reach a run, each with HALF its bonus: 1 + (mult - 1)/2 [IF/RF]. The mult is
  fish buffs x active Nest hybrid; Aquarium, talents, gear and golden/echo popcorn buffs don't count.
- Stability 100 drains (1/s, 0.5 with Reality Anchor) + t/600 per s; every pickup gives back 0.1/1.5 x recovery mults [zT, qT].
- Feathers = (floor(minutes/2 + sqrt(popcorn/100)) x node mults + 1 per 10 natural pickups) x (1 + 20% per 3 min, max 60%) [EF].
- The old harvest/fissures/anchor feather shop is dead data: the game keeps the levels but no run reads them.
How fast Birb picks popcorn up is fitted to a 2D run of the game's Auto steering on the island (capacity()); the rest of the
run is stepped every half second. Portal II (golden popcorn, embers, heat) uses run2(): a fit to tools/portal2_sim.py, which
assumes the whole tree is owned."""
from __future__ import annotations

import itertools
import math

import breeding_model as bm
import fishing_model as fm

EFFECTS = {"popcorn_mult": "popcorn", "speed_mult": "move speed", "pickup_mult": "pickup range"}
GLOBAL = "production_mult"                       # multiplies popcorn_mult too (game JX)
# seconds survived in Portal I -> what opens [cF]
MILESTONES = [(120, "featherPopcornUnlocked", "Popcorn Mult (permanent, ×2 portal popcorn per level)"),
              (180, "featherStabilityUnlocked", "Stability Mult (permanent, +50% stability recovered per level)"),
              (300, "runUpgradeExpansionUnlocked", "10 more levels of Echo attraction and Unstable stride in every run"),
              (600, "deepTreeUnlocked", "the deeper Corrupted tree (Resonant Feathers onward)"),
              (900, "featherReflectionUnlocked", "Last Reflection (prevents 1 collapse, +10% feathers)"),
              (1200, "secondPortalUnlocked", "Portal II")]
RUN_SHOP = {"value": ("Abundant kernels", 1, 1.7, 998), "spawn": ("Unstable fissures", 25, 1.8, 7),
            "magnet": ("Echo attraction", 20, 1.7, 10), "speed": ("Unstable stride", 25, 1.7, 10)}
FEATHER_SHOP = {"popcorn": ("Popcorn Mult", "featherPopcorn", 3.5, 7), "stability": ("Stability Mult", "featherStability", 4, 7)}
REFLECTION_COST = 500
# seconds survived in Portal II (game ke); each one reached moves the start of heat to the next from the next run on
MILESTONES2 = [(120, "opens the Portal II part of the tree and moves heat to 5:00"), (300, "moves heat to 8:00"),
               (480, "moves heat to 12:00"), (720, "moves heat to 20:00"), (1200, "opens Portal III and slows the Portal II drain")]
P2_LINK = 4.012                                  # Corrupted bond in the fitted runs
# per milestones reached: (seconds, feathers) = exp(coefficients x terms in the log multipliers), from tools/portal2_sim.py
P2_FIT = [
    ([5.4092, 0.0095, 0.0005, 0.0954, 0.027, 0.2029, -0.0728, -0.0632, 0.001, 0.0025],
     [8.8114, 0.6291, 0.023, 0.3924, 0.0115, 0.604, -0.2311, -0.2555, 0.0163, 0.0191]),
    ([5.9819, 0.0199, -0.0042, 0.0701, -0.0107, 0.1173, -0.0415, -0.035, 0.0043, 0.0041],
     [9.5668, 0.6732, 0.0148, 0.3905, -0.0565, 0.5372, -0.204, -0.1993, 0.0131, 0.0175]),
    ([6.3309, 0.0119, -0.0023, 0.0506, -0.0195, 0.0738, -0.0225, -0.0116, 0.0009, 0.0027],
     [10.0874, 0.6856, 0.0137, 0.3888, -0.1037, 0.4766, -0.172, -0.1707, 0.0057, 0.0121]),
    ([6.6404, 0.0132, -0.0023, 0.0406, -0.0092, 0.07, -0.0236, -0.0192, 0.0001, -0.0009],
     [10.4494, 0.7119, 0.009, 0.38, -0.0747, 0.4938, -0.1829, -0.1963, 0.003, 0.0068]),
    ([6.7305, 0.0476, -0.0068, 0.2276, 0.0057, 0.3684, -0.11, -0.087, -0.0111, -0.011],
     [10.5148, 0.7671, -0.0013, 0.4384, 0.033, 0.6829, -0.2249, -0.0921, -0.0062, -0.0034]),
    ([7.0295, 0.0106, -0.0003, 0.2177, -0.1218, 0.2055, -0.0847, -0.1279, -0.0086, -0.0075],
     [10.7507, 0.754, 0.0023, 0.8032, -0.3561, 0.7873, -0.3073, -0.4352, -0.0192, -0.0098])]
RESTART_S = 20.0                                 # assumption: time between runs
_CACHE: dict = {}


def num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def halved(m: float) -> float:
    return 1 + .5 * max(0.0, m - 1)


def state(save: dict) -> dict:
    """What a run starts with: nodes, permanent feather upgrades, the popcorn record behind Corrupted bond."""
    c = save.get("corruption") or {}
    lv = lambda k: max(1, min(7, int(num(c.get(k + "Level")) or 1))) if c.get(k + "Unlocked") else 1
    return {"nodes": frozenset(k for k, v in (c.get("nodes") or {}).items() if v is True), "popcorn": lv("featherPopcorn"),
            "stability": lv("featherStability"), "reflection": lv("featherReflection") > 1, "peak": num(c.get("peakPopcorn")),
            "expanded": bool(c.get("runUpgradeExpansionUnlocked"))}


def record_mode(save: dict) -> bool:
    """Every Portal II milestone reached and nothing left to buy with Corrupted Feathers: only survival time is left to improve."""
    c = save.get("corruption") or {}
    return (bool(c.get("secondPortalUnlocked")) and num(c.get("wastelandMilestones")) >= len(MILESTONES2)
            and all((c.get("nodes") or {}).get(n["id"]) is True for n in (fm.GD.get("portal") or {}).get("nodes") or [])
            and num(c.get("featherPopcornLevel")) >= 7 and num(c.get("featherStabilityLevel")) >= 7 and num(c.get("featherReflectionLevel")) >= 2)


def fish_mults(s: "fm.Setup", ids, hybrid: dict | None) -> tuple[float, float, float]:
    """(popcorn, speed, pickup) as a run sees them."""
    he = bm.hybrid_effects(hybrid, fm.FISH) if hybrid else {}
    add, prod = dict.fromkeys(EFFECTS, 0.0), 0.0
    for i in ids:
        f = fm.FISH.get(fm.base_id(i)) or {}
        scale = None
        for e in (f.get("effect"), f.get("secondaryEffect")):
            if not e:
                continue
            if scale is None:                    # x3 while a shiny is fresh, else the Aquarium's normal-buff bonus
                scale = (fm.scaled_buff(s, i) - 1) / (e["value"] - 1) if e["value"] != 1 else 1.0
            if e["type"] in add:
                add[e["type"]] += (e["value"] - 1) * scale
            elif e["type"] == GLOBAL:
                prod = max(prod, (e["value"] - 1) * scale)
    m = {k: (1 + v) * he.get(k, 1.0) for k, v in add.items()}
    m["popcorn_mult"] *= (1 + prod) * he.get(GLOBAL, 1.0)
    return tuple(halved(m[k]) for k in EFFECTS)


def capacity(speed: float, base: float, fish: float, field: float) -> float:
    """Pickups per second the Auto steering manages with `field` popcorn on the island (fit to the 2D run, about ±10%)."""
    lg = math.log2(max(1.0, fish))
    r = base * (1 + .35 * lg)
    r += min(base, math.sqrt(max(0.0, base * fish - r) * base))
    return 1.29 * speed ** .93 * (min(r, 80) / 40) ** .43 * max(1.0, r / 80) ** .75 * (min(field, 64) / 64) ** .6


def run(st: dict, mults: tuple[float, float, float], t_max: float = 1800.0) -> dict:
    """One Portal I run with Auto on, run upgrades bought by gain per popcorn and Harvest pressed when it's full."""
    key = (st["nodes"], st["popcorn"], st["stability"], st["reflection"], st["expanded"], round(st["peak"]),
           tuple(round(m, 4) for m in mults), t_max)
    if key in _CACHE:
        return _CACHE[key]
    has = st["nodes"].__contains__
    pop, f_speed, f_pick = mults
    link = max(1.0, min(10.0, math.log10(st["peak"] + 1) / 6)) if has("auto") and has("link") else 1.0
    gain = link * 2 ** (st["popcorn"] - 1) * pop
    if has("prism_crystal"):                     # 8 (12) of every 40 pickups pay x2 (x3 with Convergence)
        gain *= 1 + (12 if has("crystal_memory") else 8) / 40 * (2 if has("crystal_harmony") else 1)
    recover = .1 / 1.5 * (1 + .5 * (st["stability"] - 1)) * (1.5 if has("reflection") else 1)
    drain0, grow = (.5 if has("stability") else 1.0), (.7 if has("containment") else 1.0) / 600
    interval = 2 / 1.5 * (.5 if has("rift_flow") else 1)
    burst = 8 + 4 * has("resonance") + 4 * has("shard_crown") if has("explosive") else 0
    every = 8 if has("prismatic_pulse") else 10
    b_gain = 1.5 if has("shard_echo") else 1.0
    lv = dict.fromkeys(RUN_SHOP, 0)
    t, stab, purse, earned, nat, plain, extra, dt, saved = 0.0, 100.0, 0.0, 0.0, 0.0, 4.0, 0.0, .5, not st["reflection"]
    used = False
    while t < t_max:
        lvl = lv["value"] + 1
        freq = 1.5 if lvl >= 30 else 1.25 if lvl >= 15 else 1.0
        spawn = min(2.0, 1 + .15 * lv["spawn"]) * freq / interval
        field = plain + extra
        speed, base = (1 + .1 * lv["speed"]) * f_speed, 40 * (1 + .1 * lv["magnet"])
        got = min(field, capacity(speed, base, f_pick, field) * dt)
        g_n = got * plain / field if field else 0.0
        g_b = got - g_n
        plain = min(64.0, plain - g_n + spawn * dt)
        extra = max(0.0, min(64.0 - plain, extra - g_b + g_n / every * burst))
        nat += g_n
        inc = (1 + lv["value"]) * gain * (g_n + g_b * b_gain)
        purse, earned = purse + inc, earned + inc
        t += dt
        stab = min(100.0, stab + got * recover) - (drain0 + grow * t) * dt
        if stab <= 0:
            if saved:
                break
            saved, used, stab = True, True, 30.0
        crowd = min(1.0, field / 30)             # a crowded island is limited by Birb, an empty one by spawns
        while True:
            cap = 10 + (10 if st["expanded"] or t >= 300 else 0)
            best = None
            for k, (_, cost, growth, mx) in RUN_SHOP.items():
                i, mx = lv[k], cap if k in ("magnet", "speed") else mx
                if i >= mx:
                    continue
                over = max(0, i - 10) if k in ("magnet", "speed") else 0
                c = math.ceil(cost * growth ** (i - over) * 2.1 ** over)
                g = {"value": math.log((i + 2) / (i + 1)), "spawn": math.log((1.15 + .15 * i) / (1 + .15 * i)) * (1 - crowd),
                     "speed": .93 * math.log((1.1 + .1 * i) / (1 + .1 * i)) * crowd,
                     "magnet": .43 * math.log((1.1 + .1 * i) / (1 + .1 * i)) * crowd}[k]
                if c <= purse and (best is None or g / c > best[0]) and g > 0:
                    best = (g / c, k, c)
            if not best:
                break
            purse -= best[2]
            lv[best[1]] += 1
    mult = (1.2 if has("containment") else 1) * (1.25 if has("feather_echo") else 1) * (1.1 if used else 1)
    core = math.floor(math.floor(t / 120 + math.sqrt(earned / 100)) * mult) + math.floor(nat / 10)
    out = {"seconds": t, "earned": earned, "feathers": round(core * (1 + min(.6, t / 180 * .2))), "levels": lv}
    out["per_hour"] = out["feathers"] / (t + RESTART_S) * 3600
    if len(_CACHE) > 4000:
        _CACHE.clear()
    _CACHE[key] = out
    return out


def run2(st: dict, stage: int, mults: tuple[float, float, float]) -> dict:
    """One Portal II run with every node and feather upgrade owned (fit; clamped to the multipliers it was fitted on)."""
    link = max(1.0, min(10.0, math.log10(st["peak"] + 1) / 6))
    p, s, r = (math.log(max(1.0, min(top, m))) for m, top in zip((mults[0] * link / P2_LINK, *mults[1:]), (80, 2.5, 4.5)))
    terms = (1, p, p * p, s, s * s, r, r * r, s * r, p * s, p * r)
    sec, fe = (math.exp(sum(a * b for a, b in zip(c, terms))) for c in P2_FIT[max(0, min(5, stage))])
    return {"seconds": sec, "feathers": round(fe), "per_hour": fe / (sec + RESTART_S) * 3600}


def best_buffs(save: dict, s: "fm.Setup") -> dict:
    """The fish (one copy each, no shinies: they're better saved) and owned hybrid that earn the most feathers per hour."""
    st, slots = state(save), fm.buff_slots(s)
    c = save.get("corruption") or {}
    second, stage = bool(c.get("secondPortalUnlocked")), int(num(c.get("wastelandMilestones")))
    pools: dict[str, list] = {}
    for i, n in s.inventory.items():
        if i.endswith("__shiny") or (n - fm.reserved_count(s, i) < 1 and i not in s.active_fish):
            continue
        f = fm.FISH.get(i) or {}
        for e in (f.get("effect"), f.get("secondaryEffect")):
            if e and (e["type"] in EFFECTS or e["type"] == GLOBAL):
                pools.setdefault(e["type"], []).append((e["value"], i))
    cand = sorted({i for p in pools.values() for _, i in sorted(p, reverse=True)[:slots]})
    hybrids = bm.state(save).get("hybrids") or []
    active = bm.active_hybrid(save)
    rank = lambda r: (r["per_hour"], r["seconds"])

    def score(ids, h):
        m = fish_mults(s, ids, h)
        return run2(st, stage, m) if second else run(st, m)
    # the hybrid first (its size doesn't depend on which fish you eat), then the fish with it
    hy = max([active] + [h for h in hybrids if not active or h.get("id") != active.get("id")], key=lambda h: rank(score((), h)))
    sets = list(itertools.combinations(cand, min(slots, len(cand)))) or [()]
    best = max(sets, key=lambda ids: rank(score(ids, hy)))
    now = tuple(s.active_fish)
    return {"fish": list(best), "hybrid": hy, "hybrid_changes": bool(hy) and hy is not active, "mults": fish_mults(s, best, hy),
            "now": score(now, active), "best": score(best, hy), "now_mults": fish_mults(s, now, active), "portal": 2 if second else 1}


def shop_cost(key: str, level: int) -> int:
    """Corrupted Feathers for the next level of a FEATHER_SHOP upgrade that is at `level`."""
    return math.floor(FEATHER_SHOP[key][2] ** (level - 1))


def upgrades(save: dict, nodes: list[dict], mults: tuple[float, float, float]) -> list[dict]:
    """Every Corrupted Feather buy open now, best first: gain in feathers per hour and survival time per feather spent.
    gain is None for tree nodes the run model doesn't cover."""
    c, st = save.get("corruption") or {}, state(save)
    base, out = run(st, mults), []

    def add(name, cost, desc, new, known=True, **level):
        r = run(new, mults)
        v = math.log(max(1, r["per_hour"]) / max(1, base["per_hour"])) + math.log(r["seconds"] / base["seconds"])
        out.append({"name": name, "cost": cost, "desc": desc, "value": v / cost if known else 0.0, "run": r if known else None, **level})
    modelled = {"stability", "explosive", "link", "resonance", "reflection", "containment", "feather_echo", "rift_flow",
                "prismatic_pulse", "shard_crown", "shard_echo", "prism_crystal", "crystal_memory", "crystal_harmony"}
    for n in nodes:
        add(n["name"], n["cost"], n["description"], {**st, "nodes": st["nodes"] | {n["id"]}}, n["id"] in modelled)
    for k, (name, key, growth, mx) in FEATHER_SHOP.items():
        if c.get(key + "Unlocked") and st[k] < mx:
            add(name, shop_cost(k, st[k]),
                "×2 portal popcorn" if k == "popcorn" else "+50% stability recovered", {**st, k: st[k] + 1},
                key=k, level=st[k] + 1, max=mx, n=1)
    if c.get("featherReflectionUnlocked") and not st["reflection"]:
        add("Last Reflection", REFLECTION_COST, "prevents 1 collapse (+30 stability) and +10% feathers", {**st, "reflection": True})
    return sorted(out, key=lambda x: (-x["value"], x["cost"]))
