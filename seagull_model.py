"""What each Seagull should hold (rod / bait / hook / lure / doctrine), from game-D_StoraD.js (MM, xM, c8, d8, fM, $6).

- Gulls unlocked: 1, 2 from migration 3, 3 from migration 30 (MM). The 3rd is the Specialist: only catches rare or
  better (minimumRarity "rare"), fishes 2.5x slower and always uses the Balanced doctrine.
- Each gull fishes the bridge with its own rod (any owned rod), bait (consumed from your bait inventory; only used
  while you have some), hook and lure ("current" = whatever you have equipped). Same catch table as yours.
- Doctrines (fM): balanced; hunter = x1.3 interval, rerolls 72% of below-rare catches keeping the better one;
  training = x1.45 XP / x2 Sparrow share, but rerolls 56% of rare+ catches keeping the WORSE one.
  Rare Routes (d_rare_routes) adds a 15% below-rare reroll.
- Every gull with Gull Sonar rolls twice and keeps the rarer fish; Seagull Rebirbs reroll below-rare catches (+2% each,
  x2 at 100, up to 95%). Shiny chance: base 1e-5 for every rarity, no pity, Legend Lure and shiny contracts count.
- Expedition-floor routes (gM) need Scout Gull (d_desert_scout_gull) and that floor reached: expedition_f1/f2/f4/f6,
  fishing x1.18/1.22/1.28/1.34 slower. They catch only that floor's Expedition fish (F8: expeditionCatchChance, rod
  tier gate per rarity, no bait applies so none is used). Tackle Crate (d_desert_tackle_crate) adds a 100% below-rare
  reroll there, keeping the better catch.

Shiny Expedition fish for an accepted contract come first (_shiny_route): only gulls can catch them. The Specialist takes
the one it finds fastest, the others fill in whichever is expected last.

The Nest River ("nest", same speed as the Bridge) opens for each gull once its own home in the Nest is finished; it has only
river and freshwater fish plus Willow Carp and Heartwood Sturgeon. A finished home also makes that gull 25/25/50% faster.
The Specialist's daily legendary (from migration 50) is a random legendary of its route, so a small pool like the Nest River's
is a good way to a missing one.

When nothing below is left, or only new species that would add fewer Aquarium points in a day, a gull looks for new
shinies for the Aquarium instead (_shiny_hunt).

Targets, in order: fish still needed for your next rod / unlocked upgrades (weight 2 per type), then species not in
the Aquarium (weight 1; Expedition fish with a Parrot buff 1.5, with a popcorn / seed / Golden Popcorn / SP buff 2). For one-off targets (a single new species) each later gull halves the weight of what an earlier gull
already covers, so the flock splits the work; multi-count crafting needs stay shared.
"""
from __future__ import annotations

import copy
import math

import carpentry_model as cpm
import companions_model as cm
import expedition_model as em
import fishing_model as fm
import market_model as mkm

RARITIES = ["common", "uncommon", "rare", "epic", "legendary", "mythic"]
RARE_PLUS = {"rare", "epic", "legendary", "mythic"}
DOCTRINE = {"balanced": (1.0, 0.0, 0.0), "hunter": (1.3, 0.72, 0.0), "training": (1.02, 0.0, 0.56)}  # interval, reroll, penalty
SPECIALIST_MIGRATION, FLOCK_MIGRATION = 30, 3
ROUTES = {"bridge": (0, 1.0), "nest": (0, 1.0), "expedition_f1": (1, 1.18), "expedition_f2": (2, 1.22),
          "expedition_f4": (4, 1.28), "expedition_f6": (6, 1.34)}     # route -> (floor, interval multiplier)
HOMES = (("seagull1", 1.25), ("seagull2", 1.25), ("seagull3", 1.5))   # gull -> its home and the speed it gives
HUNT_H = 24                                               # hours of fishing a shiny hunt is planned for
DAILY_LEGENDARY_MIGRATION = 50
ECON_EFFECTS = ("popcorn", "seed", "golden_popcorn", "sp", "skill_point")


def route_name(r: str | None) -> str:
    if r == "nest":
        return "Nest River"
    fl = ROUTES.get(r or "bridge", (0, 1))[0]
    return f"Expedition Floor {fl}" if fl else "Bridge"


def home_speed(save: dict, gull: int) -> float:
    return HOMES[gull][1] if gull < len(HOMES) and cpm.home_done(save, HOMES[gull][0]) else 1.0


def routes_available(save: dict, s: fm.Setup, gull: int | None = None) -> list[str]:
    """Routes open to one gull (0-based), or to any gull: the Nest River needs that gull's own finished home."""
    homes = range(gull_count(save)) if gull is None else [gull]
    out = ["bridge"] + (["nest"] if any(home_speed(save, i) > 1 for i in homes) else [])
    if "d_desert_scout_gull" in s.upgrades:
        hi = em.highest_floor(save)
        out += [r for r, (fl, _) in ROUTES.items() if 0 < fl <= hi]
    return out


def _route_rows(s: fm.Setup, route: str, rod, bait, hook, lure, prog) -> list[dict]:
    fl = ROUTES[route][0]
    if fl:
        return fm.expedition_catch_table(s, fl, rod, hook, lure, prog)
    return fm.catch_table(s, rod, bait, hook, lure, prog, fm.NEST_RIVER if route == "nest" else fm.BRIDGE)


def _daily_legendary(save: dict, s: fm.Setup, route: str, bait: str | None) -> dict[str, float]:
    """fish id -> chance per Specialist catch that its daily legendary is this one: any legendary of the route (of the
    bait's type if it has one), whatever the rod."""
    if int((save.get("seagull") or {}).get("migrationCount") or 0) < DAILY_LEGENDARY_MIGRATION:
        return {}
    fl, rmult = ROUTES[route]
    pool = [f for f in (fm.GD["fish"] if fl else fm.LOC_POOL[fm.NEST_RIVER if route == "nest" else fm.BRIDGE])
            if f["rarity"] == "legendary" and (not fl or f.get("expeditionFloor") == fl)]
    bt = fm.bait_type(bait) if bait else None
    pool = [f for f in pool if f.get("type") == bt] or pool
    cool = (16 if "d_legend_beacon" in s.upgrades else 24) * 3600
    return {f["id"]: min(1.0, _interval(save, 2) * rmult * 2.5 / cool) / len(pool) for f in pool}


def _interval(save: dict, gull: int) -> float:
    """Seconds per Balanced catch on the Bridge for one gull, before the Specialist's x2.5."""
    sg = save.get("seagull") or {}
    return max(0.25, cm.gull_interval(int(sg.get("level") or 1), int(sg.get("migrationCount") or 0))) / home_speed(save, gull)


def gull_count(save: dict) -> int:
    m = int((save.get("seagull") or {}).get("migrationCount") or 0)
    return 3 if m >= SPECIALIST_MIGRATION else 2 if m >= FLOCK_MIGRATION else 1


def _iname(i: str | None) -> str:
    return fm._iname(i) if i else "none"


def _rod_name(r: str | None) -> str:
    return fm.ROD[r]["name"] + " rod" if r in fm.ROD else (r or "?")


def _rolls(save: dict, s: fm.Setup) -> tuple[bool, float]:
    """(Gull Sonar owned, chance of the Seagull Rebirb reroll of a below-rare catch), game DRe / IRe."""
    m = min(100, max(0, int((save.get("seagull") or {}).get("migrationCount") or 0)))
    amp = float((save.get("sunflowerUpgrades") or {}).get("d_migration_amplifier") or 0)
    return "d_gull_sonar" in s.upgrades, min(0.95, m * 0.02 * (2 if m >= 100 else 1) * (1 + 0.05 * amp))


def _rerolls(doctrine: str, rare_routes: bool, crate: bool, instinct: float) -> tuple[float, float, float, float]:
    return instinct, 0.15 if rare_routes else 0.0, DOCTRINE[doctrine][1], 1.0 if crate else 0.0


def _below_rare(q: float, specialist: bool, doctrine: str, rare_routes: bool, crate: bool, rolls: tuple) -> float:
    """Chance that the kept catch is below rare, when one roll is rare or better with chance q."""
    if specialist:
        return 0.0
    sonar, instinct = rolls
    b = (1 - q) ** (2 if sonar else 1)
    r1, r2, r3, r4 = _rerolls(doctrine, rare_routes, crate, instinct)
    b *= (1 - r1 * q) * (1 - r2 * q) * (1 - r3 * q)
    b += (1 - b) * DOCTRINE[doctrine][2] * (1 - q)          # training: rare+ rerolled, the worse one is kept
    return b * (1 - r4 * q)


def _adjust(rows: list[dict], specialist: bool, doctrine: str, rare_routes: bool, crate: bool = False,
            rolls: tuple = (False, 0.0)) -> dict[str, float]:
    """fish id -> chance per gull catch after the Specialist filter and every reroll."""
    if specialist:
        rows = [r for r in rows if r["fish"]["rarity"] in RARE_PLUS]
    n = len(RARITIES)
    base = [0.0] * n                                         # one roll, by rarity
    for r in rows:
        base[RARITIES.index(r["fish"]["rarity"])] += r["p"]
    tot = sum(base) or 1
    base = [x / tot for x in base]

    def reroll(cur, chance, hit, better=True):
        out = [0.0] * n
        for i, pi in enumerate(cur):
            c = chance if hit(i) else 0.0
            out[i] += pi * (1 - c)
            for j, pj in enumerate(base):
                out[max(i, j) if better else min(i, j)] += pi * c * pj
        return out
    cur = reroll(base, 1.0 if rolls[0] else 0.0, lambda i: True)
    if not specialist:
        r1, r2, r3, r4 = _rerolls(doctrine, rare_routes, crate, rolls[1])
        for c in (r1, r2, r3):
            cur = reroll(cur, c, lambda i: i < 2)
        cur = reroll(cur, DOCTRINE[doctrine][2], lambda i: i >= 2, better=False)
        cur = reroll(cur, r4, lambda i: i < 2)
    out = {}
    for r in rows:
        i = RARITIES.index(r["fish"]["rarity"])
        out[r["fish"]["id"]] = r["p"] / tot * cur[i] / base[i] if base[i] else 0.0
    return out


def _score(rows: list[dict], weights: dict, specialist: bool, doctrine: str, rare_routes: bool, crate: bool,
           rolls: tuple = (False, 0.0)) -> float:
    """sum(weight x chance) over _adjust(...) without building its dict (thousands of setups per refresh): _adjust scales
    every fish of a rarity alike; here rare+ is one group, so Gull Sonar's shift from rare to epic+ is left out."""
    pr = pl = wr = wl = 0.0
    get = weights.get
    for r in rows:
        f, p = r["fish"], r["p"]
        if f["rarity"] in RARE_PLUS:
            pr += p
            wr += get(f["id"], 0) * p
        else:
            pl += p
            wl += get(f["id"], 0) * p
    if specialist:
        return wr / (pr or 1)
    below = _below_rare(pr, False, doctrine, rare_routes, crate, rolls)
    return (wr / pr * (1 - below) if pr else 0.0) + (wl / pl * below if pl else 0.0)


def _shiny_route(s: fm.Setup, save: dict, fid: str, specialist: bool, cur: dict, opts: tuple) -> dict | None:
    """Best Expedition route setup for one gull to catch a shiny fid; val = relative shinies per second."""
    rods, hooks, lures, routes, prog, rare_routes, crate, rolls = opts
    fl = (fm.FISH.get(fid) or {}).get("expeditionFloor")
    route = next((r for r in routes if fl and ROUTES[r][0] == fl), None)
    if not route:
        return None
    best = None
    tier = lambda x: fm.ROD[x]["tier"] if x in fm.ROD else x
    for r in rods:
        for h in hooks:
            for l in lures:
                rows = fm.expedition_catch_table(s, fl, r, h, l, prog)
                if not any(x["fish"]["id"] == fid for x in rows):
                    continue
                a, post = fm.shiny_base(s, save, fid, None, l)
                shiny = a * post / (1 if fm.FISH[fid]["rarity"] in ("legendary", "mythic") else 2)   # gulls: 1e-5 for all
                for d in (["balanced"] if specialist else ["balanced", "hunter"]):
                    p = _adjust(rows, specialist, d, rare_routes, crate, rolls).get(fid, 0.0)
                    val = p * shiny / (DOCTRINE[d][0] * ROUTES[route][1] * (2.5 if specialist else 1))
                    same = (tier(r) == tier(cur["rod"])) + (h == cur["hook"]) + (l == cur["lure"]) + (d == cur["doctrine"])
                    if val > 0 and (best is None or val * (1 + 0.01 * same) > best["key"] * (1 + 1e-9)):
                        best = {"key": val * (1 + 0.01 * same), "val": val, "route": route, "rod": r, "bait": None, "hook": h,
                                "lure": l, "doctrine": d, "rows": rows, "crate": crate, "shiny_fish": fid, "shiny_p": p * shiny}
    return best


def PTS(fid: str) -> float:
    """Aquarium points of a new species, and also of its shiny when the normal one is already housed."""
    return fm.AQ["rarityPoints"][fm.FISH[fid]["rarity"]]


def _shiny_hunt(s: fm.Setup, save: dict, gull: int, specialist: bool, miss: dict[str, float], keep, opts: tuple) -> dict | None:
    """Setup that should find the most species whose shiny you've never had in HUNT_H hours. miss: fish id -> chance that
    it's still missing after the gulls already placed. No bait: it would run out."""
    rods, hooks, lures, routes, prog, rare_routes, crate, rolls = opts
    lures = ["lure_legend"] if "lure_legend" in lures else lures[-1:]
    a, post = fm.shiny_base(s, save, "", None, lures[0])
    shiny, best = a * post / 2, None                         # gulls: 1e-5 for every rarity
    for route in routes:
        fl, rmult = ROUTES[route]
        for r in rods:
            for h in hooks:
                for l in lures:
                    rows = _route_rows(s, route, r, None, h, l, prog)
                    if not any(x["fish"]["id"] in miss for x in rows):
                        continue
                    for d in (["balanced"] if specialist else DOCTRINE):
                        p = _adjust(rows, specialist, d, rare_routes, crate and fl > 0, rolls)
                        n = HUNT_H * 3600 / (_interval(save, gull) * rmult * DOCTRINE[d][0] * (2.5 if specialist else 1))
                        got = {f: 1 - math.exp(-n * q * shiny) for f, q in p.items() if f in miss}
                        ev = sum(miss[f] * g for f, g in got.items())
                        key = ev * keep(route, r, h, l, d)
                        if ev > 0 and (best is None or key > best["key"] + 1e-12):
                            best = {"key": key, "val": ev, "route": route, "rod": r, "bait": None, "hook": h, "lure": l,
                                    "doctrine": d, "rows": rows, "crate": crate and fl > 0, "p": p, "got": got, "shiny": shiny}
    return best


PARROT_FX = {"parrot_life_regen_mult": 1.0, "parrot_hp_mult": 1.0, "parrot_damage_mult": 1.0,
             "parrot_skill_point_mult": 1.0, "parrot_attack_speed_mult": 0.8, "parrot_move_speed_mult": 0.4}


def focus(goals: list | None) -> dict:
    """Which is closer: the next Evolution-road boss (Parrot power) or the next rod (crafting fish)?"""
    evo_h = rod_h = boss = rod = None
    for g in goals or []:
        if g.id.startswith("evo:") and (g.extra or {}).get("next_boss_h"):
            evo_h, boss = g.extra["next_boss_h"], g.extra.get("next_boss")
        elif g.id.startswith("fish:rod:") and g.eta_s:
            if rod_h is None or g.eta_s / 3600 < rod_h:
                rod_h, rod = g.eta_s / 3600, g.title
    parrot = evo_h is not None and (rod_h is None or evo_h <= rod_h * 1.5)
    return {"parrot": parrot, "evo_h": evo_h, "rod_h": rod_h, "boss": boss, "rod": rod}


def targets(s: fm.Setup, fc: dict | None = None, save: dict | None = None) -> dict[str, dict]:
    """fish id -> {weight, why, left}. Parrot-buff Expedition fish count by buff size, more when the next Evolution-road
    boss is closer than the next rod (the Parrot speeds up as it grows; the rod is fixed fishing time)."""
    parrot_first = bool(fc and fc.get("parrot"))
    out: dict[str, dict] = {}
    for fid, n in fm.needed_counts(s).items():
        left = n - s.inventory.get(fid, 0)
        if left > 0 and fid in fm.FISH:
            out[fid] = {"weight": 1.5 if parrot_first else 2.0, "why": f"need {left} more for crafting", "left": left}
    for fid, left in (mkm.contract_fish_needed(save, s) if save else {}).items():
        if fid in fm.FISH:
            w = out.get(fid, {}).get("weight", 0) + 2.0
            out[fid] = {"weight": w, "why": f"need {left} more for a Fish Market contract", "left": left}
    nest = bool(save) and "nest" in routes_available(save, s)
    for f in fm.LOCAL_FISH if nest else fm.BRIDGE_FISH:
        if f["id"] not in s.in_aquarium and s.inventory.get(f["id"], 0) == 0 and f["id"] not in out:
            out[f["id"]] = {"weight": 1.0, "why": "new Aquarium species", "left": 1}
    for f in fm.GD["fish"]:
        if f.get("type") != "expedition" or f["id"] in s.in_aquarium or s.inventory.get(f["id"], 0) > 0 or f["id"] in out:
            continue
        fx = f.get("effect") or {}
        et, boost = str(fx.get("type") or ""), max(0.0, float(fx.get("value") or 1) - 1)
        if et in PARROT_FX:   # the buff works from a fish-buff slot; housing it adds Aquarium points (+ Expedition biome)
            w = 1 + min(2.0, (10 if parrot_first else 4) * boost * PARROT_FX[et])
        else:
            w = 2.0 if any(et.startswith(e) for e in ECON_EFFECTS) else 1.0
        desc = f" ({f['description']} as a fish buff)" if f.get("description") else ""
        out[f["id"]] = {"weight": w, "why": "new Aquarium species" + desc, "left": 1}
    return out


_PLAN_CACHE: list = []    # [(save, focus, result)]: the goal list's AFK step and the Seagulls panel ask for the same plan


def plan(save: dict, goals: list | None = None) -> dict:
    """Recommended route + gear per gull. Depends on the goals only through focus(), so the second request in a
    refresh (same save object, same focus) reuses the first result."""
    fc = focus(goals)
    for sv, f, res in _PLAN_CACHE:
        if sv is save and f == fc:
            return copy.deepcopy(res)
    res = _plan(save, goals)
    _PLAN_CACHE[:] = [(save, fc, res)]        # keeps the save alive, so `is` can't match a recycled object
    return copy.deepcopy(res)


def _plan(save: dict, goals: list | None = None) -> dict:
    sg = save.get("seagull") or {}
    if not save.get("hasMetSeagull") and not sg.get("discovered"):
        return {"gulls": []}
    s = fm.Setup.from_save(save)
    n = gull_count(save)
    gulls = (sg.get("gulls") or [])[:n]
    baits_held = {b["baitId"]: int(b.get("count") or 0) for b in (save.get("fishing") or {}).get("baitInventory") or []}
    rods, _, hooks, lures = fm.gear_options(s)
    baits = [None] + [b for b, c in baits_held.items() if c > 0 and b in fm.ITEM]
    prog = fm.progression_fish(s)
    rare_routes = "d_rare_routes" in s.upgrades
    crate = "d_desert_tackle_crate" in s.upgrades
    fc = focus(goals)
    tg = targets(s, fc, save)
    weights = {k: v["weight"] for k, v in tg.items()}
    rolls = _rolls(save, s)
    shiny_left = mkm.contract_shinies_needed(save, s)
    shiny_rate = {fid: 0.0 for fid in shiny_left}             # shinies per second (relative) from the gulls placed so far
    order = sorted(range(n), key=lambda i: 0 if i == 2 and n == 3 else 1)   # Specialist first (narrowest pool)
    res: dict[int, dict] = {}
    unseen = {f["id"]: 1.0 for f in fm.GD["fish"]             # species whose shiny you've never donated and don't hold
              if f["id"] not in s.shiny_released and s.shiny_inventory.get(f["id"], 0) <= 0}
    for i in order:
        specialist = i == 2 and n == 3
        routes = routes_available(save, s, i)
        cur = gulls[i] if i < len(gulls) else {}
        best = None
        cur_res = {"route": cur.get("routeId") or "bridge", "rod": cur.get("equippedRodId"),
                   "hook": s.hook_id if cur.get("equippedHookId") == "current" else cur.get("equippedHookId"),
                   "lure": s.lure_id if cur.get("equippedLureId") == "current" else cur.get("equippedLureId"),
                   "doctrine": cur.get("doctrine") or "balanced"}

        def keep(route, r, h, l, d):   # prefer the gull's current gear unless a change is clearly better (no churn on ties)
            tier = lambda x: fm.ROD[x]["tier"] if x in fm.ROD else x
            m = (route == cur_res["route"]) + (tier(r) == tier(cur_res["rod"])) + (h == cur_res["hook"])                 + (l == cur_res["lure"]) + (d == cur_res["doctrine"])
            return 1 + 0.01 * m
        sh = [x for x in (_shiny_route(s, save, fid, specialist, cur_res,
                                       (rods, hooks, lures, routes, prog, rare_routes, crate, rolls)) for fid in shiny_left) if x]
        if sh:     # first gull: the quickest one; later gulls: the one that would take longest so far
            best = max(sh, key=lambda x: (shiny_left[x["shiny_fish"]] / shiny_rate[x["shiny_fish"]] if shiny_rate[x["shiny_fish"]]
                                          else math.inf, x["val"]))
            shiny_rate[best["shiny_fish"]] += best["val"] * home_speed(save, i)
        for route in ([] if sh else routes):
            fl, rmult = ROUTES[route]
            for r in rods:
                for b in ([None] if fl else baits if route == "bridge" else
                          [b for b in baits if not b or fm.bait_type(b) in ("river", "freshwater")]):
                    daily = _daily_legendary(save, s, route, b) if specialist else {}
                    extra = sum(weights.get(f, 0) * q for f, q in daily.items())
                    for h in hooks:
                        for l in lures:
                            rows = _route_rows(s, route, r, b, h, l, prog)
                            if not rows:
                                continue
                            for d in (["balanced"] if specialist else ["balanced", "hunter"]):
                                val = (_score(rows, weights, specialist, d, rare_routes, crate and fl > 0, rolls) + extra) / (DOCTRINE[d][0] * rmult)
                                val *= keep(route, r, h, l, d)
                                if best is None or val > best["val"] + 1e-12:
                                    best = {"val": val, "route": route, "rod": r, "bait": b, "hook": h, "lure": l,
                                            "doctrine": d, "rows": rows, "crate": crate and fl > 0, "daily": daily}
        hunt, day = None, math.inf if sh else 0.0            # contract shinies stay first
        if best and best["val"] > 0 and not sh:              # only new species left? Aquarium points this gull adds in HUNT_H
            p = _adjust(best["rows"], specialist, best["doctrine"], rare_routes, best["crate"], rolls)
            for f, q in best["daily"].items():
                p[f] = p.get(f, 0.0) + q
            n_day = HUNT_H * 3600 / (_interval(save, i) * ROUTES[best["route"]][1] * DOCTRINE[best["doctrine"]][0]
                                     * (2.5 if specialist else 1))
            hit = [f for f in p if f in tg]
            day = (math.inf if any(tg[f]["left"] > 1 or tg[f]["why"].startswith("need") or p[f] * n_day >= 2
                                   for f in hit) else       # a fish due within ~12 h comes first
                   sum(PTS(f) * (1 - math.exp(-n_day * p[f])) * min(1.0, weights[f] / tg[f]["weight"]) for f in hit))
        if day < math.inf:
            hunt = _shiny_hunt(s, save, i, specialist, unseen, keep, (rods, hooks, lures, routes, prog, rare_routes, crate, rolls))
            if hunt and sum(PTS(f) * unseen[f] * g for f, g in hunt["got"].items()) <= day:
                hunt = None
        if hunt:
            best = hunt
            for f, g in hunt["got"].items():                 # the next gull looks for what this one probably won't find
                unseen[f] *= 1 - g
        elif best is None or best["val"] <= 0:
            best = {"val": 0, "route": "bridge", "rod": cur.get("equippedRodId"), "bait": cur.get("equippedBaitId"),
                    "hook": cur.get("equippedHookId"), "lure": cur.get("equippedLureId"),
                    "doctrine": "balanced" if specialist else "training", "p": {}}
        else:
            best["p"] = _adjust(best["rows"], specialist, best["doctrine"], rare_routes, best["crate"], rolls)
            for f, q in (best.get("daily") or {}).items():
                best["p"][f] = best["p"].get(f, 0.0) + q
        hits = sorted(((f, pv) for f, pv in best["p"].items() if f in tg), key=lambda x: -x[1] * tg[x[0]]["weight"])[:6]
        for f, _ in hits[:3]:
            if tg[f]["left"] <= 1:          # a one-off catch: let the next gull chase something else
                weights[f] = weights.get(f, 0) * 0.5
        shiny_hit = [{"name": "shiny " + fm.name(f), "rarity": fm.FISH[f]["rarity"], "chance": best["p"][f] * best["shiny"],
                      "one_in": 1 / (best["p"][f] * best["shiny"]),
                      "why": f"new shiny for the Aquarium (~{best['val']:.1f} new ones a day from this gull)"}
                     for f in sorted(hunt["got"], key=lambda f: -hunt["got"][f])[:6]] if hunt else \
            [] if not best.get("shiny_fish") else [{
            "name": "shiny " + fm.name(best["shiny_fish"]), "rarity": fm.FISH[best["shiny_fish"]]["rarity"],
            "why": f"need {shiny_left[best['shiny_fish']]} for a Fish Market contract", "chance": best["shiny_p"],
            "one_in": 1 / best["shiny_p"]}]
        now = {"route": cur.get("routeId") or "bridge", "rod": cur.get("equippedRodId"), "bait": cur.get("equippedBaitId"), "hook": cur.get("equippedHookId"),
               "lure": cur.get("equippedLureId"), "doctrine": cur.get("doctrine") or "balanced"}
        rec = {k: best[k] for k in ("route", "rod", "bait", "hook", "lure", "doctrine")}

        def same(k):
            a, b_ = now[k], rec[k]
            if a == "current":
                a = {"hook": s.hook_id, "lure": s.lure_id, "bait": s.bait_id}.get(k, a)
            if k == "bait" and ROUTES[rec["route"]][0]:
                return True                     # bait does nothing on an Expedition floor
            return a == b_ or (k == "rod" and a in fm.ROD and b_ in fm.ROD and fm.ROD[a]["tier"] == fm.ROD[b_]["tier"])
        res[i] = {
            "index": i + 1, "specialist": specialist, "route": cur.get("routeId") or "bridge",
            "now": {"route": route_name(now["route"]), "rod": _rod_name(now["rod"]), "bait": _iname(None if now["bait"] == "current" else now["bait"]) if now["bait"] != "current" else "yours",
                    "hook": "yours" if now["hook"] == "current" else _iname(now["hook"]),
                    "lure": "yours" if now["lure"] == "current" else _iname(now["lure"]), "doctrine": now["doctrine"]},
            "rec": {"route": route_name(rec["route"]), "rod": _rod_name(rec["rod"]),
                    "bait": _iname(rec["bait"]) if not ROUTES[rec["route"]][0] else "not used here", "hook": _iname(rec["hook"]),
                    "lure": _iname(rec["lure"]), "doctrine": rec["doctrine"]},
            "change": [k for k in ("route", "rod", "bait", "hook", "lure", "doctrine") if not (specialist and k == "doctrine") and not same(k)],
            "bait_left": baits_held.get(rec["bait"], 0) if rec["bait"] else None,
            "targets": shiny_hit + [{"name": fm.name(f), "rarity": fm.FISH[f]["rarity"] if f in fm.FISH else "", "why": tg[f]["why"],
                         "chance": pv, "one_in": (1 / pv) if pv > 0 else None} for f, pv in hits],
            "last": (cur.get("lastCatchSummary") or {}).get("name"),
        }
    return {"gulls": [res[i] for i in range(n)], "count": n, "migrations": int(sg.get("migrationCount") or 0),
            "next_unlock": None if n >= 3 else (FLOCK_MIGRATION if n == 1 else SPECIALIST_MIGRATION),
            "scout_gull": "d_desert_scout_gull" in s.upgrades, "routes": [route_name(r) for r in routes_available(save, s)],
            "tackle_crate": crate, "targets": len(tg), "focus": _focus_txt(fc)}


def _focus_txt(fc: dict) -> str | None:
    h = lambda x: f"~{x:.0f} h" if x >= 1 else f"~{x * 60:.0f} min"
    if fc["evo_h"] is None and fc["rod_h"] is None:
        return None
    if fc["parrot"]:
        return (f"Focus: Parrot power. The next Evolution-road boss ({fc['boss'] or 'next floor'}, {h(fc['evo_h'])}) is "
                f"closer than the next rod" + (f" ({h(fc['rod_h'])} of fishing)" if fc["rod_h"] else "")
                + ", and the Parrot gets faster as it grows, so big Parrot-buff Expedition fish rank above crafting fish.")
    return (f"Focus: the next rod ({h(fc['rod_h'])} of fishing) is closer than the next Evolution-road boss"
            + (f" ({h(fc['evo_h'])})" if fc["evo_h"] else " (over 200 h)") + ", so crafting fish rank first.")
