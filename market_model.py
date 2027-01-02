"""Fish Market (Aquarium milestone at 700 points), from game-D_StoraD.js (class c7, SX/CX/wX/$9/e7).

- Contracts: 3 offers a day (refresh with the Quest Merchant cycle; 3 free rerolls from the 900-point
  milestone, then 3 more for Moneta). Accept one
  (accepted contracts stay until claimed or abandoned; abandoning starts a 3 h accept cooldown), deliver the fish,
  and get reputation plus a timed buff that starts when you CLAIM.
- Slots: accepted contracts and active contract buffs are each capped at 2, 3 from reputation level 3, 4 from level 5.
- Reputation levels at 0/100/300/650/1100/1700/2500/3500/4700/6200 XP. Higher levels roll rarer contracts, and
  each level adds +4.5% buff value and +3.5% duration.
- Buffs (value adds per type across contracts): Parrot damage / HP (added to the Quest Merchant bonus), life regen
  (x(1+v)), skill points (added to the SP multiplier sum), attack / move speed, chest rewards; fishing reel speed,
  Moneta per catch (xp_mult), fishing luck (uncommon+ weight x(1+v)), shiny chance.
- Claiming takes fish straight from your inventory (locked fish excepted). It does NOT keep copies reserved for
  rods / hooks / lures / upgrades, so check spare copies first.
- Shiny baits (Moneta) unlock with the market: x2.2-3 shiny chance for one fish type while equipped.
- Parrot offers and the Odd Key exist in the save but have no purchase path in this build.
"""
from __future__ import annotations

import math
import time

import breeding_model as bm
import fishing_model as fm
import parrot_model as pm

REP_LEVELS = [0, 100, 300, 650, 1100, 1700, 2500, 3500, 4700, 6200]
PARROT_STAT = {"expedition_damage_mult", "expedition_hp_mult", "expedition_life_regen_mult"}
BUFF_NAME = {
    "expedition_damage_mult": "Parrot damage", "expedition_hp_mult": "Parrot max HP",
    "expedition_life_regen_mult": "Parrot life regen", "expedition_move_speed_mult": "Parrot move speed",
    "expedition_attack_speed_mult": "Parrot attack speed", "expedition_skill_point_mult": "Parrot skill points",
    "expedition_chest_reward_mult": "Expedition chest rewards", "reel_speed_mult": "fishing speed",
    "xp_mult": "Moneta", "fishing_luck_mult": "fishing luck (uncommon+)", "shiny_chance_mult": "shiny chance",
}


def market(save: dict) -> dict:
    return (save.get("aquarium") or {}).get("market") or {}


def unlocked(save: dict) -> bool:
    return bool(market(save).get("unlockedAt"))


def rep_level(xp: float) -> int:
    return max(i + 1 for i, t in enumerate(REP_LEVELS) if xp >= t)


def slot_limit(level: int) -> int:
    return 4 if level >= 5 else 3 if level >= 3 else 2


def active_buff_count(save: dict, now_ms: float | None = None) -> int:
    now = time.time() * 1000 if now_ms is None else now_ms
    return sum(1 for lst in (market(save).get("activeContractBuffs") or {}).values()
               for b in (lst if isinstance(lst, list) else [lst]) if b and float(b.get("expiresAt") or 0) > now
               and float(b.get("value") or 0) > 0)


PAID_REROLLS = [15e6, 30e6, 60e6]      # Moneta, per day, once the free rerolls are used up (game getPaidReroll)
REROLL_MAX_SHARE = .05                 # suggest a paid reroll only while it costs at most this share of your Moneta


def reroll(save: dict, s: fm.Setup, now_ms: float | None = None) -> dict | None:
    """The next reroll of today's offers: {cost, left (free ones), n (which paid one)}. None: no milestone, none left, or the
    save is from before the daily refresh."""
    m = market(save)
    free = sum(int(x.get("rewardValue") or 0) for x in fm.aquarium_milestones(s) if x["rewardType"] == "fish_market_rerolls")
    if not free or float(m.get("nextRefreshAt") or 0) <= (time.time() * 1000 if now_ms is None else now_ms):
        return None
    left = int(m.get("rerollsRemaining") or 0)
    if left > 0:
        return {"cost": 0, "left": left, "n": 0}
    i = int(m.get("rerollIndex") or 0) - free
    return {"cost": PAID_REROLLS[i], "left": 0, "n": i + 1} if 0 <= i < len(PAID_REROLLS) else None


def _fish_name(fid: str, shiny: bool) -> str:
    return ("shiny " if shiny else "") + fm.name(fid)


_SHINY_CACHE: dict = {}


def _shiny_plan(s: fm.Setup, save: dict, fid: str, n: int):
    key = (id(save), fid, n, save.get("shinyPityCatches"))
    if key not in _SHINY_CACHE:
        if len(_SHINY_CACHE) > 64:
            _SHINY_CACHE.clear()
        _SHINY_CACHE[key] = fm.best_shiny_setup(s, save, fid, n)
    return _SHINY_CACHE[key]


def requirement_status(s: fm.Setup, req: dict, save: dict | None = None) -> dict:
    """owned (unlocked copies), spare (owned minus copies reserved for crafting), short, catch rate per hour."""
    fid, shiny, n = req["fishId"], bool(req.get("shiny")), int(req.get("count") or 1)
    key = fid + "__shiny" if shiny and not fid.endswith("__shiny") else fid
    locked = key in s.locked_fish
    # Setup.inventory is keyed by base id and includes shinies; the game counts normal and shiny copies apart
    n_shiny = int(s.shiny_inventory.get(fm.base_id(fid), 0))
    have = n_shiny if shiny else int(s.inventory.get(fid, 0)) - n_shiny
    owned = 0 if locked else max(0, have)
    reserved = 0 if shiny else fm.reserved_count(s, fid)
    spare = max(0, owned - reserved)
    f = fm.FISH.get(fid) or {}
    per_h, where, plan = None, None, None
    short_spare = max(0, n - spare)
    if shiny and save and short_spare > 0 and fid in fm.FISH and f.get("type") != "expedition":
        plan = _shiny_plan(s, save, fid, short_spare)
        if plan:
            per_h, where = short_spare / max(plan["best"]["hours"], 1e-9), fm.LOC_NAME.get(plan["best"].get("loc") or fm.BRIDGE, "the Bridge")
        else:
            where = f"nowhere yet ({fm.catch_block(s, fid)})"
    elif f.get("type") == "expedition":
        where = f"Expedition Floor {f.get('expeditionFloor')} (seagull route)"
    elif not shiny and fid in fm.FISH:
        rows = fm.best_setup_for(s, fid)
        if rows:
            best = max(rows, key=lambda r: r["per_hour"])
            per_h, where = best["per_hour"], fm.LOC_NAME.get(best.get("loc") or fm.BRIDGE, "the Bridge")
        else:
            where = f"nowhere yet ({fm.catch_block(s, fid)})"
    return {"fishId": fid, "shiny": shiny, "count": n, "owned": owned, "spare": spare, "reserved": reserved,
            "locked": locked, "short": max(0, n - owned), "short_spare": max(0, n - spare), "per_hour": per_h,
            "where": where, "name": _fish_name(fid, shiny), "rarity": f.get("rarity", ""), "shiny_plan": plan}


def _hours_for(p: pm.Parrot, need: float, k: float, max_h: float = 500) -> float:
    if need <= 0:
        return 0.0
    got, t = 0.0, 0.0
    while got < need:
        rate = p.sp_per_min(got, k) * 60
        if rate <= 0:
            return math.inf
        step = min(max(0.05, t / 40), (need - got) / rate)
        got += rate * step
        t += step
        if t > max_h:
            return math.inf
    return t


def sp_sum(save: dict) -> float:
    """The game's additive SP multiplier sum (1 + quest + market + Expedition Points + ...), without Muad'Birb and
    community goals (unknown here), so an SP buff's relative gain is a slight overestimate."""
    q = pm._quest_bonus(save).get("expedition_skill_point_mult", 0)
    su = save.get("sunflowerUpgrades") or {}
    return 1 + q + (1 if su.get("d_desert_expedition_points") else 0) \
        + pm.market_buffs(save).get("expedition_skill_point_mult", 0)


def _t(h: float) -> str:
    return f"{h * 60:.0f} min" if h < 1.5 else f"{h:.1f} h"


REEL_MIN_GAIN = .12      # seagulls and Birb don't hunt fish for a speed contract that adds less than this to fish per hour


def reel_gain(save: dict, s: fm.Setup, v: float, running: float | None = None) -> float:
    """What +v fishing speed adds to fish per hour. Reeling can't go below 0.2 s, so with good reel fish, or another speed
    contract running (they add up), more speed does little. running: speed bonus of the other running contracts."""
    if running is None:
        now = time.time() * 1000
        lst = (market(save).get("activeContractBuffs") or {}).get("reel_speed_mult") or []
        running = sum(float(b.get("value") or 0) for b in (lst if isinstance(lst, list) else [lst])
                      if b and float(b.get("expiresAt") or 0) > now)
    act = bm.active_hybrid(save)
    base = fm.reel_mult(s) * (bm.hybrid_effects(act, fm.FISH).get("reel_speed_mult", 1) if act else 1)
    f = lambda x: fm.cycle_seconds(s, base * (1 + max(0.0, x)))["fish_per_hour"]
    return f(running + v) / f(running) - 1


def buff_value(save: dict, p: pm.Parrot | None, buff: str, v: float, dur_h: float, boss: tuple | None,
               s: fm.Setup | None = None, running: float | None = None) -> dict:
    """Hours saved toward the main goals by one contract buff. boss = (floor, name, health) of the next boss.
    s, running: see reel_gain."""
    out = {"hours": 0.0, "kind": "minor", "note": "", "fight_now": False}
    if buff in PARROT_STAT and p is not None and boss:
        fl, bname, hp = boss
        k = p.calibration()
        need0 = p.sp_needed(hp, True)
        q = p.with_market({buff: v})
        need1 = q.sp_needed(hp, True)
        if need0 == math.inf and need1 == math.inf:
            out["note"] = f"{bname} stays out of reach even with it"
            return out
        t0, t1 = _hours_for(p, need0, k), _hours_for(p, need1, k)
        saved = (t0 - t1) if t0 != math.inf and t1 != math.inf else (200.0 if t1 != math.inf else 0.0)
        saved = max(0.0, saved)
        # Hold a ready contract only if the buff would run out before you can fight; otherwise claim now and keep
        # it running while you grind (it also lowers the SP you need, so the fight comes sooner).
        hold = need1 > 0 and t1 != math.inf and t1 > 0.8 * dur_h
        out["short"] = (f"with it you can beat {bname} right away" if need1 <= 0 else
                        f"it cuts the grind to {bname} from ~{_t(t0)} to ~{_t(t1)}" if t0 != math.inf and t1 != math.inf else
                        f"it makes {bname} reachable (~{_t(t1)})" if t1 != math.inf else f"{bname} stays out of reach even with it")
        out.update(kind="fight", hours=saved, t_buffed=t1, t_plain=t0, fight_now=need1 <= 0, hold=hold,
                   note=(f"with it you can beat {bname} now — claim it, then fight within {dur_h:.1f} h" if need1 <= 0 else
                         f"{bname} is ~{_t(t1)} of grinding away even with it (~{_t(t0)} without), longer than the "
                         f"{dur_h:.1f} h buff — claim it once you're within {dur_h:.1f} h of the fight (BirbCalc says when)" if hold else
                         f"{bname} is ~{_t(t1)} of grinding away with it vs ~{_t(t0)} without, well inside the {dur_h:.1f} h "
                         f"buff — claim it now and fight as soon as BirbCalc says it's winnable" if t0 != math.inf else
                         f"makes {bname} reachable in ~{_t(t1)}, inside the {dur_h:.1f} h buff — claim it now"
                         if t1 != math.inf else f"{bname} stays out of reach even with it"))
        return out
    if buff == "expedition_skill_point_mult":
        g = v / sp_sum(save)
        out.update(kind="sp", hours=dur_h * g, note=f"~+{g * 100:.0f}% SP for {dur_h:.1f} h ≈ {dur_h * g:.1f} h of farming; "
                                                   "claim it when you'll farm for the whole duration")
    elif buff == "expedition_attack_speed_mult":
        g = pm.COMBAT_SHARE * v / (1 + v)
        out.update(kind="sp", hours=dur_h * g, note=f"faster kills ≈ +{g * 100:.0f}% SP while farming")
    elif buff == "expedition_move_speed_mult":
        g = (1 - pm.COMBAT_SHARE) * v / (1 + v)
        out.update(kind="sp", hours=dur_h * g, note=f"less travel ≈ +{g * 100:.0f}% SP while farming")
    elif buff == "reel_speed_mult":
        g = reel_gain(save, s or fm.Setup.from_save(save), v, running)
        out.update(kind="fish", hours=dur_h * g, note=f"≈ +{g * 100:.0f}% fish/hour while you fish" if g >= .005 else
                   "no extra fish, because you already reel as fast as the game allows")
    elif buff == "fishing_luck_mult":
        g = 0.5 * v / (1 + v)
        out.update(kind="fish", hours=dur_h * g, note="more uncommon+ catches (rod fish) while you fish")
    elif buff == "shiny_chance_mult":
        out.update(kind="shiny", hours=0.15 * dur_h * v, note="shiny hunting (Aquarium shiny points, x3 shiny buffs)")
    elif buff == "xp_mult":
        out.update(kind="minor", hours=0.1 * dur_h * v, note="more Moneta per catch")
    else:
        out.update(kind="minor", hours=0.1 * dur_h * v, note="small")
    return out


def contracts(save: dict, s: fm.Setup, p: pm.Parrot | None, boss: tuple | None) -> list[dict]:
    m = market(save)
    lvl = rep_level(float(m.get("contractReputationXp") or 0))
    out = []
    for status, lst in (("accepted", m.get("acceptedContracts") or []), ("offer", m.get("contractOffers") or [])):
        for c in lst:
            rw = c.get("reward") or {}
            reqs = [requirement_status(s, r, save) for r in c.get("requirements") or []]
            dur_h = float(rw.get("durationMs") or 0) / 3.6e6
            v = float(rw.get("value") or 0)
            val = buff_value(save, p, str(rw.get("buffType")), v, dur_h, boss, s)
            catch_h = 0.0
            for r in reqs:
                if r["short_spare"] > 0:
                    catch_h = math.inf if not r["per_hour"] else catch_h + r["short_spare"] / r["per_hour"]
            out.append({"id": c["id"], "status": status, "reqs": reqs, "buff": rw.get("buffType"), "value": v,
                        "dur_h": dur_h, "rep": int(rw.get("reputation") or 0), "rarity": rw.get("rarity", "common"),
                        "ready": all(r["spare"] >= r["count"] for r in reqs),
                        "ready_eats_reserved": all(r["owned"] >= r["count"] for r in reqs)
                        and not all(r["spare"] >= r["count"] for r in reqs),
                        "catch_h": catch_h, "val": val, "level": lvl})
    return out



def active_buffs(save: dict, p: pm.Parrot | None, boss: tuple | None, now_ms: float | None = None,
                 s: fm.Setup | None = None) -> list[dict]:
    """Running contract buffs, each valued for its remaining time (hours saved, same scale as buff_value)."""
    now = time.time() * 1000 if now_ms is None else now_ms
    out = []
    for typ, lst in (market(save).get("activeContractBuffs") or {}).items():
        for b in (lst if isinstance(lst, list) else [lst]):
            if not b or float(b.get("expiresAt") or 0) <= now or float(b.get("value") or 0) <= 0:
                continue
            left_h = (float(b["expiresAt"]) - now) / 3.6e6
            v = float(b["value"])
            others = sum(float(o.get("value") or 0) for o in (lst if isinstance(lst, list) else [lst])
                         if o and o is not b and float(o.get("expiresAt") or 0) > now)
            val = buff_value(save, p, typ, v, left_h, boss, s, others)
            out.append({"type": typ, "value": v, "left_h": left_h, "hours": val["hours"], "kind": val["kind"],
                        "name": BUFF_NAME.get(typ, typ), "source": b.get("sourceContractId")})
    return sorted(out, key=lambda x: x["left_h"])


SHINY_BAIT = [i for i in fm.GD["items"] if i.get("shiny") and (i.get("effect") or {}).get("type") == "shiny_type_boost"]


def shiny_bait_pick(s: fm.Setup) -> dict | None:
    """Fish type with the most housed species still missing their shiny, and its shiny bait."""
    best = None
    for b in SHINY_BAIT:
        t = b["effect"]["targetType"]
        if t == "expedition":      # you can't fish Expedition floors yourself (only seagulls do)
            continue
        miss = [f for f in fm.GD["fish"] if f.get("type") == t and f["id"] in s.in_aquarium
                and f["id"] not in s.shiny_released and (b.get("evolutionRequired") or 0) <= s.evolution]
        if miss and (best is None or len(miss) > len(best["missing"])):
            best = {"bait": b, "missing": miss, "type": t}
    return best


def _worth_fishing(save: dict, s: fm.Setup, c: dict) -> bool:
    """False for accepted speed contracts that would hardly add fish: nothing should hunt fish for them."""
    rw = c.get("reward") or {}
    return rw.get("buffType") != "reel_speed_mult" or reel_gain(save, s, float(rw.get("value") or 0)) >= REEL_MIN_GAIN


def contract_shinies_needed(save: dict, s: fm.Setup) -> dict[str, int]:
    """Expedition fish id -> shiny copies still missing for ACCEPTED contracts. Only seagulls can catch these."""
    out: dict[str, int] = {}
    for c in market(save).get("acceptedContracts") or []:
        if not _worth_fishing(save, s, c):
            continue
        for r in c.get("requirements") or []:
            st = requirement_status(s, r)
            if st["shiny"] and st["short_spare"] > 0 and (fm.FISH.get(st["fishId"]) or {}).get("type") == "expedition":
                out[st["fishId"]] = out.get(st["fishId"], 0) + st["short_spare"]
    return out


def contract_fish_needed(save: dict, s: fm.Setup) -> dict[str, int]:
    """fish id -> copies still missing for ACCEPTED contracts (beyond spare copies), for the seagull planner."""
    out: dict[str, int] = {}
    for c in market(save).get("acceptedContracts") or []:
        if not _worth_fishing(save, s, c):
            continue
        for r in c.get("requirements") or []:
            st = requirement_status(s, r)
            if st["short_spare"] > 0 and not st["shiny"]:
                out[st["fishId"]] = out.get(st["fishId"], 0) + st["short_spare"]
    return out
