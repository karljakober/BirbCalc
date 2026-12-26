"""Quest Merchant (Desert tree: d_desert_quest_merchant), ported from game-D_StoraD.js (class V3, pX/mX tables).

- Dailies: 3 per day (one each of floor_kill / enemy_hunt / boss_clear when possible), refreshed at UTC midnight
  (nextRefreshAt). Progress = lifetime stat now - stat at the refresh (dailyBaselineStats).
  Rewards are PERMANENT and stack per completion (rules v1: bonus = completions x value; chest bonus diminishes).
  Unfinished dailies are simply lost at the refresh -> do them first.
- Main quests: lifetime stats vs target, visible once your highest floor >= requiredHighestFloor.
  "multiplicative" rewards multiply (x(1+v)), the rest add.
- Everything completes automatically when the target is reached (completeEligibleActiveQuests).
"""
from __future__ import annotations

import time

DAILY = {  # id: (family, target, rewardStat, value, floor, enemyType, requiredHighestFloor)
    "daily_floor1_clearance": ("floor_kill", 35, "popcorn_gain_mult", .01, 1, None, 1),
    "daily_floor2_predator_control": ("floor_kill", 25, "seed_gain_mult", .02, 2, None, 2),
    "daily_floor3_recon": ("floor_kill", 20, "twig_gain_mult", .03, 3, None, 3),
    "daily_floor4_tidebreak_patrol": ("floor_kill", 18, "feather_gain_mult", .02, 4, None, 4),
    "daily_floor1_boss": ("boss_clear", 1, "expedition_skill_point_mult", .01, 1, None, 1),
    "daily_floor2_boss": ("boss_clear", 1, "expedition_skill_point_mult", .02, 2, None, 2),
    "daily_floor3_boss": ("boss_clear", 1, "expedition_damage_mult", .02, 3, None, 3),
    "daily_floor4_boss": ("boss_clear", 1, "expedition_chest_reward_mult", .05, 4, None, 4),
    "daily_hunt_harpy": ("enemy_hunt", 8, "seed_gain_mult", .01, None, "harpy", 4),
    "daily_hunt_witch": ("enemy_hunt", 3, "twig_gain_mult", .02, None, "witch", 2),
    "daily_hunt_cobra": ("enemy_hunt", 12, "popcorn_gain_mult", .02, None, "cobra", 2),
    "daily_hunt_whipe": ("enemy_hunt", 10, "popcorn_gain_mult", .03, None, "fishfolk-whipe", 4),
    "daily_hunt_inkbender": ("enemy_hunt", 8, "twig_gain_mult", .04, None, "fishfolk-inkbender", 4),
}
# rules v1 lowers some daily targets (getQuestTarget)
V1_TARGET = {"daily_floor2_predator_control": 25, "daily_floor3_recon": 20, "daily_floor4_tidebreak_patrol": 18}

MAIN = {  # id: (family, target, rewardStat, value, multiplicative, floor, enemyType, requiredHighestFloor, title)
    "main_floor1_first_incursion": ("floor_kill", 150, "expedition_damage_mult", .10, False, 1, None, 1, "First Incursion"),
    "main_floor1_break_the_fangs": ("boss_clear", 1, "expedition_skill_point_mult", .25, False, 1, None, 1, "Break the Fangs"),
    "main_floor2_swamp_trail": ("floor_kill", 350, "expedition_hp_mult", .15, False, 2, None, 2, "Swamp Trail"),
    "main_floor2_break_the_coven": ("boss_clear", 2, "expedition_skill_point_mult", .25, True, 2, None, 2, "Break the Coven"),
    "main_defeat_anubis": ("enemy_hunt", 1, "expedition_skill_point_mult", .50, True, None, "anubis", 3, "Defeat Anubis"),
    "main_floor3_war_of_attrition": ("floor_kill", 600, "expedition_damage_mult", .25, True, 3, None, 3, "War of Attrition"),
    "main_floor4_boss_gauntlet": ("boss_clear", 3, "expedition_skill_point_mult", 1.25, False, 4, None, 4, "Boss Gauntlet: Floor 4"),
    "main_floor4_whipline_collapse": ("enemy_hunt", 100, "expedition_chest_reward_mult", .25, False, None, "fishfolk-whipe", 4, "Whipline Collapse"),
    "main_floor4_inkbender_blackout": ("enemy_hunt", 80, "expedition_skill_point_mult", .40, False, None, "fishfolk-inkbender", 4, "Inkbender Blackout"),
    "main_floor4_tidebreak_pressure": ("floor_kill", 1000, "expedition_skill_point_mult", .65, False, 4, None, 4, "Tidebreak Pressure"),
    "main_floor5_horror_encore": ("boss_clear", 3, "expedition_skill_point_mult", 1.25, False, 5, None, 5, "Horror Encore"),
    "main_floor6_frozen_apex": ("boss_clear", 5, "expedition_skill_point_mult", 1.5, False, 6, None, 6, "Frozen Apex"),
    "main_floor6_winter_breaker": ("floor_kill", 2000, "expedition_hp_mult", .50, False, 6, None, 6, "Winter Breaker"),
    "main_floor7_marsh_siege": ("floor_kill", 3000, "expedition_damage_mult", .35, False, 7, None, 7, "Marsh Siege"),
    "main_floor7_chieftains_fall": ("boss_clear", 5, "expedition_skill_point_mult", 1.75, False, 7, None, 7, "The Chieftain's Fall"),
    "main_floor8_beyond_the_reflection": ("floor_kill", 4000, "expedition_hp_mult", .75, False, 8, None, 8, "Beyond the Reflection"),
    "main_floor8_end_the_feast": ("boss_clear", 5, "expedition_skill_point_mult", 2.0, False, 8, None, 8, "End the Feast"),
    "main_floor9_ash_march": ("floor_kill", 5000, "expedition_damage_mult", .50, False, 9, None, 9, "March through Ash"),
    "main_floor9_silence_the_archivist": ("boss_clear", 1, "expedition_skill_point_mult", 2.5, False, 9, None, 9, "Silence the Archivist"),
}
STAT_NAME = {"popcorn_gain_mult": "popcorn", "seed_gain_mult": "seeds", "twig_gain_mult": "twigs",
             "feather_gain_mult": "Golden Feathers", "expedition_skill_point_mult": "Parrot skill points",
             "expedition_damage_mult": "Parrot damage", "expedition_hp_mult": "Parrot HP",
             "expedition_chest_reward_mult": "chest rewards"}
# where hunt targets live; bosses respawn on the boss timer
ENEMY_FLOOR = {"masked-forest-spirit": 1, "twig-blight": 1, "harpy": 2, "cobra": 2, "witch": 2, "giant-fly": 3,
               "anubis": 3, "fishfolk-whipe": 4, "fishfolk-inkbender": 4, "fishfolk-brute": 4}
BOSS_ENEMY = {"witch": 2, "anubis": 3}
NAMES = {  # English quest titles as shown in game (main-*.js questMerchant.quests.<id>.title)
    "daily_floor1_clearance": "Garden Cleanup", "daily_floor2_predator_control": "Swamp Predator Control",
    "daily_floor3_recon": "Dune Recon Sweep", "daily_floor4_tidebreak_patrol": "Tidebreak Patrol",
    "daily_floor1_boss": "Floor 1 Boss Checkpoint", "daily_floor2_boss": "Floor 2 Boss Checkpoint",
    "daily_floor3_boss": "Floor 3 Boss Checkpoint", "daily_floor4_boss": "Floor 4 Boss Checkpoint",
    "daily_hunt_harpy": "Harpy Cull", "daily_hunt_witch": "Witch Hunt", "daily_hunt_cobra": "Serpent Sweep",
    "daily_hunt_whipe": "Whipline Break", "daily_hunt_inkbender": "Ink Drying Duty"}


def merchant(save: dict) -> dict:
    return ((save.get("expedition") or {}).get("questMerchant")) or {}


def unlocked(save: dict) -> bool:
    """Only after the Desert upgrade is bought AND the merchant has initialised its state."""
    return ((save.get("sunflowerUpgrades") or {}).get("d_desert_quest_merchant") or 0) >= 1 \
        and float(merchant(save).get("unlockedAt") or 0) > 0


def _stats(save: dict) -> dict:
    return ((save.get("expedition") or {}).get("questStats")) or {}


def metric(stats: dict, family: str, floor: int | None, enemy: str | None) -> float:
    if family == "floor_kill":
        return float((stats.get("killsByFloor") or {}).get(str(floor)) or 0)
    if family == "boss_clear":
        return float((stats.get("bossClearsByFloor") or {}).get(str(floor)) or 0)
    return float((stats.get("killsByEnemyType") or {}).get(enemy) or 0)


def daily_target(qm: dict, qid: str) -> int:
    t = DAILY[qid][1]
    return V1_TARGET.get(qid, t) if int(qm.get("dailyRulesVersion") or 1) == 1 else t


def refresh_in_s(save: dict, now: float | None = None) -> float:
    now = time.time() if now is None else now
    return max(0.0, float(merchant(save).get("nextRefreshAt") or 0) / 1000 - now)


def dailies(save: dict) -> list[dict]:
    qm = merchant(save)
    st, base = _stats(save), qm.get("dailyBaselineStats") or {}
    done = set(qm.get("dailyCompletedQuestIds") or [])
    out = []
    for qid in qm.get("dailyQuestIds") or []:
        if qid not in DAILY:
            continue
        fam, _, stat, val, floor, enemy, _ = DAILY[qid]
        prog = max(0.0, metric(st, fam, floor, enemy) - metric(base, fam, floor, enemy))
        tgt = daily_target(qm, qid)
        out.append({"id": qid, "name": NAMES.get(qid, qid), "family": fam, "floor": floor, "enemy": enemy,
                    "progress": prog, "target": tgt, "done": qid in done or prog >= tgt, "stat": stat, "value": val,
                    "completions": int((qm.get("dailyCompletionCounts") or {}).get(qid) or 0),
                    "cycle": qm.get("dailyCycle")})
    return out


def mains(save: dict, highest_floor: int) -> list[dict]:
    qm = merchant(save)
    st = _stats(save)
    done = set(qm.get("mainCompletedQuestIds") or [])
    out = []
    for qid, (fam, tgt, stat, val, mult, floor, enemy, req, title) in MAIN.items():
        if qid in done or highest_floor < req:
            continue
        prog = metric(st, fam, floor, enemy)
        out.append({"id": qid, "name": title, "family": fam, "floor": floor, "enemy": enemy, "progress": prog,
                    "target": tgt, "stat": stat, "value": val, "multiplicative": mult})
    return out


def daily_bonuses(save: dict) -> dict[str, float]:
    """Current permanent bonuses from completed dailies (rules v1: count x value)."""
    qm = merchant(save)
    counts = qm.get("dailyCompletionCounts") or {}
    out: dict[str, float] = {}
    for qid, (_, _, stat, val, *_r) in DAILY.items():
        n = int(counts.get(qid) or 0)
        if n and val:
            out[stat] = out.get(stat, 0) + n * val
    for k, v in (qm.get("legacyDailyBonuses") or {}).items():
        if int(qm.get("dailyRulesVersion") or 1) != 1 and v:
            out[k] = out.get(k, 0) + v
    return out


def reward_txt(q: dict) -> str:
    name = STAT_NAME.get(q["stat"], q["stat"])
    if q.get("value") is None:
        return f"+{name}"
    if q.get("multiplicative"):
        return f"x{1 + q['value']:g} {name}"
    return f"+{q['value'] * 100:g}% {name}"


def main_bonuses(save: dict) -> tuple[dict[str, float], dict[str, float]]:
    """Permanent bonuses from completed main quests: (additive per stat, multiplicative per stat)."""
    done = set(merchant(save).get("mainCompletedQuestIds") or [])
    add: dict[str, float] = {}
    mul: dict[str, float] = {}
    for qid, (_, _, stat, val, mult, *_r) in MAIN.items():
        if qid in done and val:
            if mult:
                mul[stat] = mul.get(stat, 1.0) * (1 + val)
            else:
                add[stat] = add.get(stat, 0) + val
    return add, mul


def relative_gain(save: dict, q: dict) -> float:
    """How much a main quest's reward raises its stat relative to today (additive bonuses share one pool)."""
    if q.get("multiplicative"):
        return q["value"]
    add, _ = main_bonuses(save)
    pool = 1 + add.get(q["stat"], 0) + daily_bonuses(save).get(q["stat"], 0)
    return q["value"] / pool


def future_mains(save: dict, highest_floor: int) -> dict[int, list[dict]]:
    """Main quests that appear once you reach a deeper floor: floor -> quests."""
    done = set(merchant(save).get("mainCompletedQuestIds") or [])
    out: dict[int, list[dict]] = {}
    for qid, (fam, tgt, stat, val, mult, floor, enemy, req, title) in MAIN.items():
        if qid not in done and highest_floor < req:
            out.setdefault(req, []).append({"id": qid, "name": title, "family": fam, "floor": floor, "enemy": enemy,
                                            "target": tgt, "stat": stat, "value": val, "multiplicative": mult})
    return out


def objective_txt(q: dict) -> str:
    if q["family"] == "boss_clear":
        return f"beat the Floor {q['floor']} boss {q['target']}x"
    if q["family"] == "floor_kill":
        return f"{q['target']:,} kills on Floor {q['floor']}"
    return f"kill {q['target']:,} {str(q.get('enemy') or '').replace('-', ' ')}"
