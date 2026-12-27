"""Nest fish breeding ("Lineage Lake"), ported from the game's breeding manager (Dec 25 2026 build: getPreview, Xbe, Hbe).

Unlock: Evolution >= 5, Aquarium points >= 600, pay 1M twigs (Nest shop).
Breed two owned fish whose breeding effect (fish.breedingEffect, else fish.effect) is in BREEDABLE; both are consumed and
it costs Moneta. Since the Dec 25 update the two parents MUST have DIFFERENT effect types (game reason "same-effect").
The hatched hybrid is a PERMANENT buff on both parents' effects (only the active hybrid counts):
    dominant effect x(1 + (dominant.v - 1) * shiny),  other effect x(1 + (other.v - 1) * RARITY_SHARE[hybrid rarity] * shiny)
Dominant parent = 50/50 pick at breeding time. Hybrid rarity rolls from ODDS[min(8, tier(A)+tier(B)+sameBiome)]; with a
mythic parent the other's rarity sets a mythic chance (mythic 5%, legendary 2%, taken from the uncommon share).
Breeding the same pair again and FUSING adds LINEAGE_PTS[result rarity]; 100 pts = +1 rarity (lineage stops at legendary).
It stacks multiplicatively with your temporary fish buffs (getActiveFishEffectMultiplier * hybrid).
"""
from __future__ import annotations

import time

REQ_EVO, REQ_AQ_POINTS, UNLOCK_TWIGS, RESERVE_SLOT_POINTS = 5, 600, 1e6, 1000
BREEDABLE = {"popcorn_mult", "feather_mult", "seed_mult", "speed_mult", "reel_speed_mult", "pickup_mult", "xp_mult",
             "sell_mult", "expedition_mult", "golden_popcorn_mult", "parrot_damage_mult", "parrot_life_regen_mult",
             "parrot_hp_mult", "parrot_skill_point_mult", "parrot_attack_speed_mult", "parrot_move_speed_mult",
             "mine_damage_mult", "mine_gold_mult", "mine_brute_ore_mult"}
RARITIES = ["common", "uncommon", "rare", "epic", "legendary"]
TIER = {"common": 0, "uncommon": 1, "rare": 2, "epic": 3, "legendary": 4, "mythic": 5}
ODDS = [{"common": 68, "uncommon": 25, "rare": 6, "epic": .9, "legendary": .1}] * 2 + \
       [{"common": 38, "uncommon": 38, "rare": 18, "epic": 5, "legendary": 1}] * 2 + \
       [{"common": 15, "uncommon": 30, "rare": 35, "epic": 16, "legendary": 4}] * 2 + \
       [{"common": 5, "uncommon": 15, "rare": 35, "epic": 35, "legendary": 10}] * 2 + \
       [{"common": 0, "uncommon": 10, "rare": 30, "epic": 45, "legendary": 15}]
HATCH_S = {"common": 300, "uncommon": 1200, "rare": 3600, "epic": 10800, "legendary": 21600, "mythic": 43200}
MONETA = {"common": 25e3, "uncommon": 5e4, "rare": 1e5, "epic": 2.5e5, "legendary": 5e5, "mythic": 1e6}
RARITY_SHARE = {"common": .2, "uncommon": .35, "rare": .55, "epic": .75, "legendary": 1, "mythic": 1.25}
LINEAGE_PTS = {"common": 10, "uncommon": 20, "rare": 35, "epic": 60, "legendary": 100, "mythic": 150}
# rough worth of +100% in each stat, used only to rank which hybrid to make first
EFFECT_WEIGHT = {"popcorn_mult": 1.0, "seed_mult": .8, "feather_mult": .75, "xp_mult": .6, "golden_popcorn_mult": .6,
                 "parrot_damage_mult": .55, "parrot_hp_mult": .45, "parrot_skill_point_mult": .5,
                 "reel_speed_mult": .45, "sell_mult": .3, "expedition_mult": .4}
EFFECT_NAME = {"popcorn_mult": "popcorn", "seed_mult": "seeds", "feather_mult": "golden feathers", "xp_mult": "fishing XP",
               "reel_speed_mult": "reel speed", "pickup_mult": "pickup radius", "speed_mult": "move speed",
               "sell_mult": "fish sell value", "golden_popcorn_mult": "golden popcorn",
               "parrot_damage_mult": "Parrot damage", "parrot_hp_mult": "Parrot HP",
               "parrot_skill_point_mult": "Parrot skill points", "parrot_life_regen_mult": "Parrot regen",
               "parrot_attack_speed_mult": "Parrot attack speed", "parrot_move_speed_mult": "Parrot move speed",
               "expedition_mult": "expedition rewards"}


def state(save: dict) -> dict:
    return ((save.get("nest") or {}).get("fishBreeding")) or {}


def beff(f: dict) -> dict | None:
    """The effect a fish breeds with (game qbe: breedingEffect, e.g. Floor 10 mythics' secondary effect, else effect)."""
    return f.get("breedingEffect") or f.get("effect")


def can_pair(a: dict, b: dict) -> bool:
    ea, eb = beff(a), beff(b)
    return bool(ea and eb and ea["type"] in BREEDABLE and eb["type"] in BREEDABLE and ea["type"] != eb["type"])


def odds_for(a: dict, b: dict) -> dict:
    same = 1 if a.get("type") and a.get("type") == b.get("type") else 0
    o = dict(ODDS[min(8, TIER[a["rarity"]] + TIER[b["rarity"]] + same)])
    o.setdefault("mythic", 0)
    if "mythic" in (a["rarity"], b["rarity"]):
        other = b["rarity"] if a["rarity"] == "mythic" else a["rarity"]
        o["mythic"] = 5 if other == "mythic" else 2 if other == "legendary" else 0
        o["uncommon"] -= o["mythic"]
    return o


def hybrid_mult(dom: dict, other: dict, rarity: str, shiny: bool = False, effect: str | None = None) -> float:
    d, t = beff(dom), beff(other)
    effect = effect or d["type"]
    o = 0.0
    if d["type"] == effect:
        o += max(0, d["value"] - 1)
    if t["type"] == effect:
        o += max(0, t["value"] - 1) * RARITY_SHARE[rarity]
    return 1 + o * (1.25 if shiny else 1)


def pair_value(a: dict, b: dict, weight=None) -> dict:
    """Expected result of breeding a + b (dominant parent 50/50, rarity from the odds): expected multiplier per effect,
    weighted score, and the best case once FUSED to legendary (the dominant parent you'd want)."""
    w = weight or (lambda e: EFFECT_WEIGHT.get(e, .2))
    odds = odds_for(a, b)
    effs = {beff(a)["type"], beff(b)["type"]}
    ev = {e: 0.0 for e in effs}
    for dom, oth in ((a, b), (b, a)):
        for r, p in odds.items():
            if p:
                for e in effs:
                    ev[e] += .5 * p / 100 * (hybrid_mult(dom, oth, r, effect=e) - 1)
    score = sum(w(e) * v for e, v in ev.items())
    leg = max((((d, o), {e: hybrid_mult(d, o, "legendary", effect=e) for e in effs}) for d, o in ((a, b), (b, a))),
              key=lambda t: sum(w(e) * (m - 1) for e, m in t[1].items()))
    return {"mults": {e: 1 + v for e, v in ev.items()}, "score": score, "odds": odds,
            "legendary": leg[1], "dom": leg[0][0]}


def hatch_seconds(save: dict, rarity: str) -> float:
    n = save.get("nest") or {}
    t = HATCH_S[rarity]
    if ((n.get("riverside") or {}).get("upgrades") or {}).get("nursery"):
        t *= .75
    if (n.get("nature") or {}).get("shore"):
        t /= 1.25
    return t


def reserved_fish(save: dict, game_data: dict) -> dict[str, int]:
    """Fish still needed for rods / hooks / lures you haven't crafted yet (don't breed these away)."""
    fi = save.get("fishing") or {}
    owned = set(fi.get("ownedRods") or []) | set(fi.get("unlockedHooks") or []) | set(fi.get("unlockedLures") or [])
    need: dict[str, int] = {}
    for x in (game_data.get("rods") or []) + (game_data.get("items") or []):
        if x["id"] in owned or x.get("type") == "consumable":
            continue
        for c in x.get("cost") or []:
            if c.get("fishId"):
                need[c["fishId"]] = max(need.get(c["fishId"], 0), int(c["count"]))
    return need


def candidates(save: dict, fish_db: dict, reserved: dict[str, int] | None = None) -> list[dict]:
    """Owned breedable fish: [{id, fish, count}] minus counts reserved for crafting."""
    reserved = reserved or {}
    out = {}
    for e in save.get("fishInventory") or []:
        fid = e.get("fishId", "")
        base = fish_db.get(fid) or fish_db.get(fid.removesuffix("__shiny"))
        if not base or not beff(base) or beff(base)["type"] not in BREEDABLE or (e.get("count") or 0) <= 0:
            continue
        out.setdefault(fid, {"id": fid, "fish": base, "count": 0})["count"] += int(e["count"])
    for x in out.values():
        x["count"] = max(0, x["count"] - reserved.get(x["id"], 0))
    return [x for x in out.values() if x["count"] > 0]


def best_pairs(save: dict, fish_db: dict, top: int | None = 5, reserved: dict[str, int] | None = None,
               extra: list[dict] | None = None) -> list[dict]:
    """Rank breedable pairs by weighted expected hybrid strength (extra: candidate rows for fish you'd catch first). Parents must have different effect types; the hybrid
    gives the dominant parent's effect in full and the other's at the rarity share (both count)."""
    c = candidates(save, fish_db, reserved) + (extra or [])
    by: dict[str, list] = {}
    for x in c:
        by.setdefault(beff(x["fish"])["type"], []).append(x)
    pool = [x for xs in by.values() for x in sorted(xs, key=lambda x: -beff(x["fish"])["value"])[:3]]
    res = []
    for i, a in enumerate(pool):
        for b in pool[i + 1:]:
            if not can_pair(a["fish"], b["fish"]):
                continue
            v = pair_value(a["fish"], b["fish"])
            main = max(v["mults"], key=lambda e: EFFECT_WEIGHT.get(e, .2) * (v["mults"][e] - 1))
            res.append({"a": a, "b": b, "effect": main, "expected": v["mults"][main], "mults": v["mults"],
                        "legendary": v["legendary"][main], "legendary_mults": v["legendary"], "dom": v["dom"],
                        "odds": v["odds"], "moneta": MONETA[a["fish"]["rarity"]] + MONETA[b["fish"]["rarity"]],
                        "breeds": min(a["count"], b["count"]), "score": v["score"]})
    res.sort(key=lambda r: -r["score"])
    return res[:top]


def active_hybrid(save: dict) -> dict | None:
    st = state(save)
    return next((h for h in st.get("hybrids") or [] if h.get("id") == st.get("activeHybridId")), None)


def hybrid_value(h: dict, fish_db: dict) -> tuple[str, float] | None:
    a = fish_db.get(h["parentAId"]) or fish_db.get(str(h["parentAId"]).removesuffix("__shiny"))
    b = fish_db.get(h["parentBId"]) or fish_db.get(str(h["parentBId"]).removesuffix("__shiny"))
    if not a or not b:
        return None
    dom, oth = (b, a) if h.get("dominantParentId") == h["parentBId"] else (a, b)
    return beff(dom)["type"], hybrid_mult(dom, oth, h["rarity"], bool(h.get("shiny")))


def is_legacy(h: dict, fish_db: dict) -> bool:
    """A hybrid whose parents share a buff (e.g. two Midas Fish): the Dec 25 update stopped such pairs from being bred
    (can_pair), but existing ones keep working. It can't be made again, so it's never suggested for replacing."""
    a = fish_db.get(h.get("parentAId")) or fish_db.get(str(h.get("parentAId")).removesuffix("__shiny"))
    b = fish_db.get(h.get("parentBId")) or fish_db.get(str(h.get("parentBId")).removesuffix("__shiny"))
    return bool(a and b and beff(a) and beff(b) and not can_pair(a, b))


def lineage_score(h: dict) -> int:
    return RARITIES.index(h["rarity"]) * 100 + int(h.get("lineagePoints") or 0) if h["rarity"] in RARITIES else 999


def incubation_left_s(save: dict) -> float | None:
    inc = state(save).get("incubation")
    if not inc:
        return None
    return max(0.0, (inc["hatchAt"] - time.time() * 1000) / 1000)


# Hybrid slots (game reconcileFishBreedingHybridSlots / claimFishBreeding): 1 slot; the reserve slot (2 total) opens at
# 1000 Aquarium resonance (= aquarium points); Fishing Dock construction stages 1 and 3 in the Carpenter's Clearing add
# one each (dockSlotsUnlocked), and with the reserve slot plus both dock slots you get 5. Only the ACTIVE hybrid's buff counts; extra slots let you keep others and switch. Claiming with
# every slot full asks you to discard the new hybrid or replace one you have (with 1 slot the old one is wiped).
BASE_SLOTS, RESERVE_SLOTS, DOCK_SLOT_STAGES, FULL_SLOTS = 1, 2, (1, 3), 5   # game yl, bl, Vg, ri (Dec 25 build)


def capacity(save: dict, aq_points: float) -> int:
    st = state(save)
    reserve = bool(st.get("reserveSlotUnlocked")) or aq_points >= RESERVE_SLOT_POINTS
    dock = int(st.get("dockSlotsUnlocked") or 0)
    if reserve and dock >= len(DOCK_SLOT_STAGES):
        return FULL_SLOTS
    return (RESERVE_SLOTS if reserve else BASE_SLOTS) + dock


def incubation_hybrid(save: dict) -> dict | None:
    inc = state(save).get("incubation")
    if not inc:
        return None
    return {"parentAId": inc["parentAId"], "parentBId": inc["parentBId"], "dominantParentId": inc.get("dominantParentId"),
            "rarity": inc["resultRarity"], "shiny": bool(inc.get("resultShiny"))}


def hybrid_score(v: tuple[str, float] | None) -> float:
    """Rough worth of a hybrid (same weights as pair ranking)."""
    return EFFECT_WEIGHT.get(v[0], .3) * (v[1] - 1) if v else 0.0


# ---- Expedition hybrid (for a spare hybrid slot) -------------------------------------------------------------
# A hybrid buffs BOTH parents' effect types (game u5: dominant full, other x RARITY_SHARE), even when they differ,
# so e.g. attack speed + damage parents give two Parrot buffs. Only the active hybrid counts, so a spare slot holds
# one to switch to before a boss push (switching is free) and back afterwards.
PARROT_COMBAT = ("parrot_damage_mult", "parrot_attack_speed_mult", "parrot_hp_mult", "parrot_life_regen_mult")


def effect_mults(dom: dict, other: dict, rarity: str, shiny: bool = False) -> dict[str, float]:
    effs = {beff(dom)["type"], beff(other)["type"]}
    return {e: hybrid_mult(dom, other, rarity, shiny, effect=e) for e in effs}


def hybrid_effects(h: dict, fish_db: dict) -> dict[str, float]:
    a = fish_db.get(h["parentAId"]) or fish_db.get(str(h["parentAId"]).removesuffix("__shiny"))
    b = fish_db.get(h["parentBId"]) or fish_db.get(str(h["parentBId"]).removesuffix("__shiny"))
    if not a or not b or not beff(a) or not beff(b):
        return {}
    dom, oth = (b, a) if h.get("dominantParentId") == h["parentBId"] else (a, b)
    return effect_mults(dom, oth, h["rarity"], bool(h.get("shiny")))


def is_parrot_hybrid(h: dict, fish_db: dict) -> bool:
    return any(e in PARROT_COMBAT for e in hybrid_effects(h, fish_db))


def parrot_pairs(save: dict, fish_db: dict, power, reserved: dict[str, int] | None = None, per_type: int = 4,
                 extra: list[dict] | None = None) -> list[dict]:
    """Rank breedable pairs by expected boss-push power (extra: candidate rows for fish you'd catch first). power(mults: dict effect->mult) -> beatable boss health.
    Expectation over the rarity roll and the 50/50 dominant parent; 'legendary' = best case after FUSING."""
    c = [x for x in candidates(save, fish_db, reserved) + (extra or []) if beff(x["fish"])["type"] in PARROT_COMBAT]
    by: dict[str, list] = {}
    for x in c:
        by.setdefault(beff(x["fish"])["type"], []).append(x)
    pool = [x for xs in by.values() for x in sorted(xs, key=lambda x: -beff(x["fish"])["value"])[:per_type]]
    base = power({})
    res = []
    for i, a in enumerate(pool):
        for b in pool[i + 1:]:
            if not can_pair(a["fish"], b["fish"]):   # parents must differ in effect type
                continue
            odds = odds_for(a["fish"], b["fish"])
            ev = 0.0
            for dom, oth in ((a["fish"], b["fish"]), (b["fish"], a["fish"])):
                ev += .5 * sum(p / 100 * power(effect_mults(dom, oth, r)) for r, p in odds.items() if p)
            leg = max(power(effect_mults(d, o, "legendary")) for d, o in ((a["fish"], b["fish"]), (b["fish"], a["fish"])))
            likely_dom = max(((a["fish"], b["fish"]), (b["fish"], a["fish"])), key=lambda t: power(effect_mults(*t, "epic")))
            res.append({"a": a, "b": b, "odds": odds, "gain": ev / base - 1 if base > 0 else 0,
                        "gain_leg": leg / base - 1 if base > 0 else 0,
                        "mults_epic": effect_mults(likely_dom[0], likely_dom[1], "epic"), "dom": likely_dom[0],
                        "moneta": MONETA[a["fish"]["rarity"]] + MONETA[b["fish"]["rarity"]],
                        "breeds": min(a["count"], b["count"])})
    res.sort(key=lambda r: -r["gain"])
    return res
