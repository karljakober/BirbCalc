"""Popcorn Rebirb payout + Golden Cascade (ported from game-D_StoraD.js getPotentialPrestigePoints / performRebirth /
goldenRainAccumulator, and main-BtEqubGu.js Ja/Ya).

- Payout (Golden Feathers) = floor(popcorn / 1000) x r x s, i.e. LINEAR in the popcorn you hold when you Rebirb.
  r = playtime mult (min(10, 1 + 0.01 x playTime minutes) with d_rebirth_playtime) + (More Feathers effect - 1),
      x3 Golden Harvest, x2 Rebirb Manipulation (desert), x(1 + quest feather_gain_mult)
  s = feather_mult (fish buffs x active hybrid x aquarium bonus x equipped tackle) x Evolution count (from Evolution 2)
      x Auric Rebirb (1 + Ya(golden popcorn held)) x Golden Ascension (1 + Ya(Echo Popcorn held) / 4)
      x Gilded Flight (+5% per Golden Echo collected since the last Rebirb, max 50%; a Rebirb uses them up)
  In a multiplayer room that is public or has 2+ players the game pays another x1.25 (ROOM_MULT). The save doesn't say
  whether you're in one, so the page has a switch for it; birb_goals.generate puts it in the save copy as IN_ROOM_KEY.
- Golden Cascade (d_golden_rain): +0.1% of your BEST Rebirb payout per second, forever (= 3.6 x best per hour).
  The best is the max over all Rebirbs, so a Rebirb only raises it if it pays more than the best.
- A Rebirb sets popcorn to 0 and deletes every non-permanent P-tree upgrade, including Golden Popcorn Value and
  Auric Silo (bought with Golden Popcorn). Golden Popcorn itself is kept.

Timing rule (assumption, not in the code): each run starts from ~0 popcorn, so the best grows fastest if you Rebirb
when the payout is about e (2.72) x your best (maximizes ln(m)/m). Waiting longer than that still pays more per run,
but the higher cascade starts later.
"""
from __future__ import annotations

import math

import breeding_model as bm
import fishing_model as fm

DB = 1000.0
CASCADE_PER_S = 0.001
DUE_RATIO = math.e
ROOM_MULT = 1.25
IN_ROOM_KEY = "_birbcalcInRoom"


def _n(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _ya(x: float) -> float:
    if x <= 0:
        return 0.0
    a = math.log10(x + 1) / 16
    return 6 * (a if a <= 1 else 1 + math.log1p(a - 1) / 10)


def payout_per_popcorn(save: dict) -> float:
    su = save.get("sunflowerUpgrades") or {}
    up = save.get("upgrades") or {}
    play = min(10.0, 1 + 0.01 * _n(save.get("playTime")) / 60) if su.get("d_rebirth_playtime") else 1.0
    mf = int(up.get("s_more_feathers") or 0)
    r = play + ((1 + .2 * max(0, mf - 1)) - 1 if mf > 0 else 0)
    if su.get("d_golden_harvest"):
        r *= 3
    if su.get("d_desert_rebirb_golden_feathers"):
        r *= 2
    try:
        import parrot_model as pm
        r *= 1 + pm._quest_bonus(save).get("feather_gain_mult", 0)
    except Exception:
        pass
    evo = int(save.get("evolutionCount") or 0)
    s = feather_mult(save) * gilded_flight_mult(save) * (evo if evo >= 2 else 1)
    if su.get("d_archivist_auric_rebirb"):
        s *= 1 + _ya(_n((save.get("resources") or {}).get("goldenPopcorn")))
    s *= ascension_mult(save)
    return r * s * room_mult(save) / DB


def room_mult(save: dict) -> float:
    return ROOM_MULT if save.get(IN_ROOM_KEY) else 1.0


def feather_mult(save: dict) -> float:
    """The game's getFishMultiplier("feather_mult"): fish buffs, active hybrid, aquarium bonus, equipped tackle."""
    st = fm.Setup.from_save(save)
    h = bm.active_hybrid(save)
    return (fm.active_buff_mult(st, "feather_mult") * fm.aquarium_modifier(st, "feather_mult")
            * fm.item_mult("feather_mult", st.bait_id, st.lure_id, st.hook_id)
            * (bm.hybrid_effects(h, fm.FISH).get("feather_mult", 1.0) if h else 1.0))


def gilded_flight_mult(save: dict) -> float:
    """Gilded Flight: +5% Golden Feathers on the next Rebirb per Golden Echo collected, max 10 (then back to 0)."""
    if not (save.get("sunflowerUpgrades") or {}).get("d_archivist_echo_gilded_flight"):
        return 1.0
    return 1 + .05 * min(10, max(0, math.floor(_n((save.get("echoGrove") or {}).get("gildedFlightCharges")))))


def ascension_mult(save: dict, echo_popcorn: float | None = None) -> float:
    """Golden Ascension (game maps Xt): x(1 + Ya(Echo Popcorn held) / 4) on every Rebirb's Golden Feathers;
    x1.47 at 100K, x1.75 at 100M, x2.5 at 1e16 (then grows very slowly). Spending Echo Popcorn lowers it."""
    if echo_popcorn is None:
        if not (save.get("sunflowerUpgrades") or {}).get("d_archivist_golden_ascension"):
            return 1.0
        echo_popcorn = _n((save.get("resources") or {}).get("echoPopcorn"))
    return 1 + _ya(echo_popcorn) / 4


def payout(save: dict, popcorn: float | None = None) -> float:
    pc = _n((save.get("resources") or {}).get("popcorn")) if popcorn is None else popcorn
    return math.floor(pc / DB) * payout_per_popcorn(save) * DB


def has_cascade(save: dict) -> bool:
    return bool((save.get("sunflowerUpgrades") or {}).get("d_golden_rain"))


def best(save: dict) -> float:
    return _n(save.get("goldenCascadeBestRebirb"))


def cascade_per_h(b: float) -> float:
    return CASCADE_PER_S * b * 3600


def advice(save: dict, popcorn_rate_h: float) -> dict:
    """Rebirb now or keep saving popcorn: payout, best, cascade before/after, popcorn needed and hours to the target."""
    x, b, k = payout(save), best(save), payout_per_popcorn(save)
    target = max(DUE_RATIO * b, 1.0)
    pc = _n((save.get("resources") or {}).get("popcorn"))
    need_pc = target / k if k > 0 else math.inf
    hours = 0.0 if x >= target else ((need_pc - pc) / popcorn_rate_h if popcorn_rate_h > 0 else None)
    return {"payout": x, "best": b, "k": k, "target": target, "due": x >= target, "need_popcorn": need_pc,
            "popcorn": pc, "hours": hours, "cascade_now": cascade_per_h(b) if has_cascade(save) else 0.0,
            "cascade_after": cascade_per_h(max(b, x)) if has_cascade(save) else 0.0,
            "ratio": x / b if b > 0 else math.inf}
