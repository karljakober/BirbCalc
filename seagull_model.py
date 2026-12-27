"""What each Seagull should hold (rod / bait / hook / lure / doctrine), from game-D_StoraD.js (MM, xM, c8, d8, fM, $6).

- Gulls unlocked: 1, 2 from migration 3, 3 from migration 30 (MM). The 3rd is the Specialist: only catches rare or
  better (minimumRarity "rare"), fishes 2.5x slower and always uses the Balanced doctrine.
- Each gull fishes the bridge with its own rod (any owned rod), bait (consumed from your bait inventory; only used
  while you have some), hook and lure ("current" = whatever you have equipped). Same catch table as yours.
- Doctrines (fM): balanced; hunter = x1.3 interval, rerolls 72% of below-rare catches keeping the better one;
  training = x1.45 XP / x2 Sparrow share, but rerolls 56% of rare+ catches keeping the WORSE one.
  Rare Routes (d_rare_routes) adds a 15% below-rare reroll.
- Expedition-floor routes (gM) need Scout Gull (d_desert_scout_gull) and that floor reached: expedition_f1/f2/f4/f6,
  fishing x1.18/1.22/1.28/1.34 slower. They catch only that floor's Expedition fish (F8: expeditionCatchChance, rod
  tier gate per rarity, no bait applies so none is used). Tackle Crate (d_desert_tackle_crate) adds a 100% below-rare
  reroll there, keeping the better catch.

Targets, in order: fish still needed for your next rod / unlocked upgrades (weight 2 per type), then species not in
the Aquarium (weight 1; Expedition fish with a Parrot buff 1.5, with a popcorn / seed / Golden Popcorn / SP buff 2). For one-off targets (a single new species) each later gull halves the weight of what an earlier gull
already covers, so the flock splits the work; multi-count crafting needs stay shared.
"""
from __future__ import annotations

import copy

import expedition_model as em
import fishing_model as fm
import market_model as mkm

RARE_PLUS = {"rare", "epic", "legendary", "mythic"}
DOCTRINE = {"balanced": (1.0, 0.0, 0.0), "hunter": (1.3, 0.72, 0.0), "training": (1.02, 0.0, 0.56)}  # interval, reroll, penalty
SPECIALIST_MIGRATION, FLOCK_MIGRATION = 30, 3
ROUTES = {"bridge": (0, 1.0), "expedition_f1": (1, 1.18), "expedition_f2": (2, 1.22),
          "expedition_f4": (4, 1.28), "expedition_f6": (6, 1.34)}     # route -> (floor, interval multiplier)
ECON_EFFECTS = ("popcorn", "seed", "golden_popcorn", "sp", "skill_point")


def route_name(r: str | None) -> str:
    fl = ROUTES.get(r or "bridge", (0, 1))[0]
    return f"Expedition Floor {fl}" if fl else "Bridge"


def routes_available(save: dict, s: fm.Setup) -> list[str]:
    if "d_desert_scout_gull" not in s.upgrades:
        return ["bridge"]
    hi = em.highest_floor(save)
    return [r for r, (fl, _) in ROUTES.items() if fl <= hi]


def gull_count(save: dict) -> int:
    m = int((save.get("seagull") or {}).get("migrationCount") or 0)
    return 3 if m >= SPECIALIST_MIGRATION else 2 if m >= FLOCK_MIGRATION else 1


def _iname(i: str | None) -> str:
    return fm._iname(i) if i else "none"


def _rod_name(r: str | None) -> str:
    return fm.ROD[r]["name"] + " rod" if r in fm.ROD else (r or "?")


def _adjust(rows: list[dict], specialist: bool, doctrine: str, rare_routes: bool, crate: bool = False) -> dict[str, float]:
    """fish id -> chance per gull catch after the Specialist filter and doctrine rerolls."""
    if specialist:
        rows = [r for r in rows if r["fish"]["rarity"] in RARE_PLUS]
        tot = sum(r["p"] for r in rows) or 1
        return {r["fish"]["id"]: r["p"] / tot for r in rows}
    _, reroll, penalty = DOCTRINE[doctrine]
    if rare_routes:
        reroll = 1 - (1 - reroll) * (1 - 0.15)
    if crate:
        reroll = 1.0
    q = sum(r["p"] for r in rows if r["fish"]["rarity"] in RARE_PLUS)
    out = {}
    for r in rows:
        p, rare = r["p"], r["fish"]["rarity"] in RARE_PLUS
        if rare:   # gained from rerolled below-rare catches; lost to training's keep-worse penalty
            p = p * (1 + (1 - q) * reroll) * (1 - penalty * (1 - q))
        else:
            p = p * (1 - reroll * q) * (1 + penalty * q)
        out[r["fish"]["id"]] = p
    tot = sum(out.values()) or 1
    return {k: v / tot for k, v in out.items()}


def _score(rows: list[dict], weights: dict, specialist: bool, doctrine: str, rare_routes: bool, crate: bool) -> float:
    """sum(weight x chance) over _adjust(...) without building its dict (thousands of setups per refresh): _adjust scales
    every rare+ fish by one factor and every other fish by another, then normalizes."""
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
    _, reroll, penalty = DOCTRINE[doctrine]
    if rare_routes:
        reroll = 1 - (1 - reroll) * (1 - 0.15)
    if crate:
        reroll = 1.0
    a = (1 + (1 - pr) * reroll) * (1 - penalty * (1 - pr))
    b = (1 - reroll * pr) * (1 + penalty * pr)
    return (a * wr + b * wl) / (a * pr + b * pl or 1)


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
    for f in fm.BRIDGE_FISH:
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
    routes = routes_available(save, s)
    fc = focus(goals)
    tg = targets(s, fc, save)
    weights = {k: v["weight"] for k, v in tg.items()}
    order = sorted(range(n), key=lambda i: 0 if i == 2 and n == 3 else 1)   # Specialist first (narrowest pool)
    res: dict[int, dict] = {}
    for i in order:
        specialist = i == 2 and n == 3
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
        for route in routes:
            fl, rmult = ROUTES[route]
            for r in rods:
                for b in (baits if fl == 0 else [None]):
                    for h in hooks:
                        for l in lures:
                            rows = fm.catch_table(s, r, b, h, l, prog) if fl == 0 else \
                                fm.expedition_catch_table(s, fl, r, h, l, prog)
                            if not rows:
                                continue
                            for d in (["balanced"] if specialist else ["balanced", "hunter"]):
                                val = _score(rows, weights, specialist, d, rare_routes, crate and fl > 0) / (DOCTRINE[d][0] * rmult)
                                val *= keep(route, r, h, l, d)
                                if best is None or val > best["val"] + 1e-12:
                                    best = {"val": val, "route": route, "rod": r, "bait": b, "hook": h, "lure": l,
                                            "doctrine": d, "rows": rows, "crate": crate and fl > 0}
        if best is None or best["val"] <= 0:
            best = {"val": 0, "route": "bridge", "rod": cur.get("equippedRodId"), "bait": cur.get("equippedBaitId"),
                    "hook": cur.get("equippedHookId"), "lure": cur.get("equippedLureId"),
                    "doctrine": "balanced" if specialist else "training", "p": {}}
        else:
            best["p"] = _adjust(best["rows"], specialist, best["doctrine"], rare_routes, best["crate"])
        hits = sorted(((f, pv) for f, pv in best["p"].items() if f in tg), key=lambda x: -x[1] * tg[x[0]]["weight"])[:6]
        for f, _ in hits[:3]:
            if tg[f]["left"] <= 1:          # a one-off catch: let the next gull chase something else
                weights[f] = weights.get(f, 0) * 0.5
        now = {"route": cur.get("routeId") or "bridge", "rod": cur.get("equippedRodId"), "bait": cur.get("equippedBaitId"), "hook": cur.get("equippedHookId"),
               "lure": cur.get("equippedLureId"), "doctrine": cur.get("doctrine") or "balanced"}
        rec = {k: best[k] for k in ("route", "rod", "bait", "hook", "lure", "doctrine")}

        def same(k):
            a, b_ = now[k], rec[k]
            if a == "current":
                a = {"hook": s.hook_id, "lure": s.lure_id, "bait": s.bait_id}.get(k, a)
            if k == "bait" and rec["route"] != "bridge":
                return True                     # bait does nothing off the bridge
            return a == b_ or (k == "rod" and a in fm.ROD and b_ in fm.ROD and fm.ROD[a]["tier"] == fm.ROD[b_]["tier"])
        res[i] = {
            "index": i + 1, "specialist": specialist, "route": cur.get("routeId") or "bridge",
            "now": {"route": route_name(now["route"]), "rod": _rod_name(now["rod"]), "bait": _iname(None if now["bait"] == "current" else now["bait"]) if now["bait"] != "current" else "yours",
                    "hook": "yours" if now["hook"] == "current" else _iname(now["hook"]),
                    "lure": "yours" if now["lure"] == "current" else _iname(now["lure"]), "doctrine": now["doctrine"]},
            "rec": {"route": route_name(rec["route"]), "rod": _rod_name(rec["rod"]),
                    "bait": _iname(rec["bait"]) if rec["route"] == "bridge" else "not used here", "hook": _iname(rec["hook"]),
                    "lure": _iname(rec["lure"]), "doctrine": rec["doctrine"]},
            "change": [k for k in ("route", "rod", "bait", "hook", "lure", "doctrine") if not (specialist and k == "doctrine") and not same(k)],
            "bait_left": baits_held.get(rec["bait"], 0) if rec["bait"] else None,
            "targets": [{"name": fm.name(f), "rarity": fm.FISH[f]["rarity"] if f in fm.FISH else "", "why": tg[f]["why"],
                         "chance": pv, "one_in": (1 / pv) if pv > 0 else None} for f, pv in hits],
            "last": (cur.get("lastCatchSummary") or {}).get("name"),
        }
    return {"gulls": [res[i] for i in range(n)], "count": n, "migrations": int(sg.get("migrationCount") or 0),
            "next_unlock": None if n >= 3 else (FLOCK_MIGRATION if n == 1 else SPECIALIST_MIGRATION),
            "scout_gull": "d_desert_scout_gull" in s.upgrades, "routes": [route_name(r) for r in routes],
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
