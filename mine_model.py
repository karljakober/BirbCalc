"""The Mine (the Crow Cave under Expedition Floor 1): entrance requirements, giant-ore areas, the Mine shop and
the Mine (Treasure Room) tree. Ported from the game bundle (main: Ei/li tree list, Qi/dt cost formulas, T0 entrance
guide, ya/ua legendary gates; game: SM/vI/BM unlock checks).

Entrance (game T0): Parrot Rebirb II + Feather Punch, Feather Armor and Parrot Aura each at Epic V (or legendary),
then break the bars at the dungeon entrance on Floor 1 (save flag floorOneMineEntranceOpened).
Treasure Room (where the tree is) opens after the first giant ore (mine area >= 1).
Areas: beating the giant ore of your highest area opens the next one (save mine.highestArea).
Legendary gear: Legendary I-II after the Area 1 giant, III-IV after Area 3, V after Area 5; each Legendary level
costs Gold Ore (3 / 8 / 24 / 64 / 160).
Tree nodes: cost = node.cost, else Qi(area, branch) = ceil(qi[area-1] * (6 + branch)) (qi grows x36 past its end);
a node needs its parent(s), mine area >= node area, and the Deep Mine nodes need Deep Mine (Floor 8 boss beaten).
"""
from __future__ import annotations

import math

import fishing_model as fm

GD = fm.GD
TREE = GD.get("mineTree") or []
NODE = {n["id"]: n for n in TREE}
QI = (GD.get("treeRules") or {}).get("mineQi") or [240, 14400, 967680, 65028096, 4369888051, 293656477041,
                                                     19733715257131, 1326105665279205]
LEGENDARY_GOLD = [3, 8, 24, 64, 160]
LEGENDARY_AREA = {1: 1, 2: 1, 3: 3, 4: 3, 5: 5}      # legendary level -> giant area that unlocks it (game ya)
DEEP = {"d_mine_royal_impact", "d_mine_mineral_coffers", "d_mine_seismic_echo", "d_mine_royal_cut",
        "d_mine_abyssal_forge", "d_mine_abyssal_treasure", "d_mine_deep_rebirb"}
SLOT_NAME = {"beak": "Feather Punch", "armor": "Feather Armor", "aura": "Parrot Aura"}
CURRENCY = {"bruteOre": "Brute Ore", "gold_ore": "Gold Ore"}
# Metal Drain tracks per gear slot: (on-screen name, save key in mine, effect). Opens at Legendary V of that slot.
# (Older ids like d_mine_anvil_perch / d_mine_core_set_armor only survive in a legacy bonus table; nothing sells them.)
# The game build has Metalwork switched off (isCrowForgeMetalworkAvailable returns false); re-extraction updates this.
METALWORK_AVAILABLE = bool((GD.get("treeRules") or {}).get("metalworkAvailable", False))
DRAIN = {"armor": ("Armor Plating", "crowArmorLevel", "Parrot HP"),
         "beak": ("Core Edge", "crowDamageLevel", "Parrot damage and mine ore damage"),
         "aura": ("Aura Rivets", "crowRegenLevel", "Parrot regen and combat regen relief")}

# Mine shop (tree "M") costs, game dt(): Mining Power / Ore Value interpolate geometrically between anchor tables.
_GI = [180, 9e3, 504e3, 28224e3, 1580544e3, 88510464e3, 4956585984e3, 0xfc7286a00000]
_HI = QI + [36 * QI[7]]
# Charged Strike's baseCost/multiplier/maxLevel are main exports Mi/Ni/Oi (game imports them as gl/ml/pl).
SHOP_FIX = {"m_charged_strike": {"baseCost": 4800, "costMultiplier": 24, "maxLevel": 4}}


def _n(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _xi(table: list, i: int, mult: float) -> float:
    return table[i] if i < len(table) else table[-1] * mult ** (i - len(table) + 1)


def _ji(table: list, i: int, step: int, mult: float) -> float:
    r = i // step
    lo, hi = _xi(table, r, mult), _xi(table, r + 1, mult)
    return math.ceil(lo * (hi / lo) ** (i % step / step))


def shop_cost(uid: str, level: int) -> float | None:
    """Brute Ore for the next level of a Mine shop upgrade. Mining Power / Ore Value start at level 1, Rupture and
    Charged Strike at 0."""
    if uid == "m_mining_power":
        return _ji(_HI, max(1, level) - 1, 12, 400)
    if uid == "m_ore_value":
        return _ji(_GI, max(1, level) - 1, 10, 30)
    if uid == "m_rupture":
        return math.ceil(2e6 * 2.7 ** level)
    if uid == "m_charged_strike":
        return 4800 * 24 ** level
    return None


def node_cost(n: dict, level: int = 0) -> float:
    if not n.get("parent"):
        return 0                                    # the root (Crow Rebirb) is free
    base = n.get("cost")
    if base is None:
        a = max(1, int(n.get("area") or 1))
        base = math.ceil(_xi(QI, a - 1, 36) * (6 + int(n.get("branch") or 0)))
    if n["id"] == "d_mine_abyssal_forge":
        return math.ceil(base * 3 ** min(200, level) * 2.85 ** max(0, level - 200))
    if n.get("growth"):
        return math.ceil(base * n["growth"] ** level)
    return base


class Mine:
    def __init__(self, save: dict):
        self.save = save
        self.m = save.get("mine") or {}
        self.sun = save.get("sunflowerUpgrades") or {}
        par = save.get("parrot") or {}
        self.rebirbs = int(_n(par.get("rebirbCount")))
        eq = par.get("equipmentUpgrades") or {}
        self.gear = {s: ((eq.get(s) or {}).get("rarity") or "common", int(_n((eq.get(s) or {}).get("level")) or 1))
                     for s in SLOT_NAME}
        self.opened = save.get("floorOneMineEntranceOpened") is True
        self.area = int(_n(self.m.get("highestArea")))
        self.gold = _n(self.m.get("goldOre"))
        self.ore = _n((save.get("resources") or {}).get("bruteOre"))
        self.boss_clears = {int(k): _n(v) for k, v in
                            (((save.get("expedition") or {}).get("questStats") or {}).get("bossClearsByFloor") or {}).items()}

    # ---- entrance
    @staticmethod
    def gear_ok(r: str, lv: int) -> bool:
        return r == "legendary" or (r == "epic" and lv >= 5)

    def entrance_reqs(self) -> list[tuple[str, bool]]:
        out = [("Parrot Rebirb II", self.rebirbs >= 2)]
        for s, nm in SLOT_NAME.items():
            r, lv = self.gear[s]
            out.append((f"{nm} at Epic V (now {r} {lv})", self.gear_ok(r, lv)))
        return out

    # ---- tree
    def level(self, uid: str) -> int:
        return int(_n(self.sun.get(uid)))

    def lock(self, n: dict) -> str | None:
        """Why a tree node can't be bought yet (None = buyable)."""
        if not self.opened:
            return "opening the Mine"
        for p in (n.get("parent"), n.get("extraParent")):
            if p and self.level(p) < 1:
                return NODE.get(p, {}).get("name", p)
        if n.get("bossFloorRequired") and self.boss_clears.get(int(n["bossFloorRequired"]), 0) <= 0:
            return f"the Floor {n['bossFloorRequired']} boss"
        if n["id"] in DEEP and self.level("d_mine_deep_mine") < 1:
            return "Deep Mine"
        if self.area < int(n.get("area") or 1):
            return f"the Area {n['area']} giant ore"
        return None

    def have(self, cur: str) -> float:
        return self.gold if cur == "gold_ore" else self.ore

    def tree_items(self) -> list[dict]:
        """Next level of every unowned (or levelled) node, with its lock reason."""
        out = []
        for n in TREE:
            lv = self.level(n["id"])
            multi = bool(n.get("growth"))
            if lv >= 1 and not multi:
                continue
            cur = n.get("currency") or "bruteOre"
            out.append({"id": n["id"], "name": n["name"], "desc": n.get("description", ""), "area": n.get("area"),
                        "level": lv + 1, "multi": multi, "cost": node_cost(n, lv), "currency": cur,
                        "lock": self.lock(n), "free": not n.get("parent") or n.get("cost") == 0})
        return out

    # ---- legendary gear
    def legendary_next(self, slot: str) -> dict | None:
        r, lv = self.gear[slot]
        if r == "epic" and lv >= 5:
            nxt = 1
        elif r == "legendary" and lv < 5:
            nxt = lv + 1
        else:
            return None
        need_area = LEGENDARY_AREA[nxt]
        return {"level": nxt, "gold": LEGENDARY_GOLD[nxt - 1], "area": need_area, "ok_area": self.area >= need_area}

    # ---- Temper (game "refine": mine.expeditionCycle.refinements[slot], on Legendary V gear)
    def temper(self, slot: str) -> int:
        refs = ((self.m.get("expeditionCycle") or {}).get("refinements") or {})
        return int(_n(refs.get(slot)))

    def temper_next(self, slot: str) -> dict | None:
        r, lv = self.gear[slot]
        if r != "legendary" or lv < 5:
            return None
        n = self.temper(slot) + 1
        a = temper_area(n)
        return {"level": n, "gold": temper_gold(n), "mythic": temper_mythic(n), "area": a, "ok_area": self.area >= a}


# Temper costs/gates (main fa / ga / Aa): Temper I-III, then Eternal Temper 1, 2, ... (game shows level-3)
TEMPER_GOLD = [180, 540, 1620]


def temper_gold(n: int) -> int:
    return TEMPER_GOLD[n - 1] if n <= 3 else math.ceil(25e3 * 1.08 ** (n - 4))


def temper_mythic(n: int) -> int:
    i = n - 3 - 30 + 1
    return 0 if i <= 0 else math.ceil(10 * 1.08 ** (i - 1))


def temper_area(n: int) -> int:
    return 4 + n if n <= 3 else 7 + (n - 4) // 10


def temper_label(n: int) -> str:
    return f"Temper {['I', 'II', 'III'][n - 1]}" if n <= 3 else f"Eternal Temper {n - 3}"


# ================================================================ value model
# Ported from main (Ki/nt/ct/lt/vt/Rt/$1/dp/Ti/Ci) and game (getMineOreValue / getMineOreDamageBonus / p2 reward):
#   ore HP (common)  nt(a) = a<2 ? Ki(Fi,a) : Ki(Ui,a)/32      giant HP  ct(a) = Ki(Ui,a)
#   reward per ore   oreValue x lt(a) x rarityReward x rich x HP_roll   (higher rarities take hp x more hits)
#   crow hit         interval = max(0.18, base/speed), base = max(0.24-0.01 reb (>=0.16), 0.55/((1+0.015(lvl-1)) 1.06^reb))
#                    speed beyond the 0.18 s limit becomes damage; ordinary ores leave a 0.5 s gap (0.25 with Unbroken Rhythm)
#   damage per hit   1.1^(Mining Power-1) x (1+0.04 area milestones) x tree (Impact Transfer 1.25, Mineral Temper 1.08,
#                    Royal Impact 2, Abyssal Forge 1.2^n) x 1.25^crow rebirbs; Precise Peck: every 4th peck hits (3+Charged
#                    Strike lvl +3 Seismic Strike)x
#   Ore Value        1.1^(lvl-1) x 1.12^crow rebirbs x2 at Evolution VI
#   giant            break it in 60 s; the game's own estimate assumes Birb clicking adds +30% DPS.
_FI = [10, 100, 1e3, 1e4, 1e5, 1e6, 1e7]
_UI = [360, 2600, 13e4, 18e5, 21e6, 285e6, 18e8]
_ZI = [7, 17, 34, 47, 60, 73, 86]
_WI = [(1.1 / 1.15) ** (z - 1) for z in _ZI]
RARITY = [("common", 1, 1), ("uncommon", 1.15, 3), ("rare", 1.35, 8), ("epic", 1.6, 20), ("legendary", 2, 50)]  # (id, hp, reward)
RARITY_W = [[88, 12, 0, 0, 0], [78, 18, 4, 0, 0], [68, 24, 8, 0, 0], [64, 24, 10, 2, 0], [58, 27, 12, 3, 0],
            [54, 28, 13, 4, 1], [48, 30, 15, 5, 2]]
GIANT_MARGIN = 1.05
GIANT_S, GIANT_WALK = 60, 1.0    # fight timer; ~1 s for the Crow to walk from the cart


def _ki(t: list, a: int) -> float:
    a = max(0, int(a))
    i = min(a, len(t) - 1)
    return max(1.0, t[i] * _WI[i] * 5.8 ** (a - i))


def ore_hp(a: int) -> float:
    return _ki(_FI, a) if a < 2 else _ki(_UI, a) / 32


def giant_hp(a: int) -> float:
    return _ki(_UI, a)


def reward_mult(a: int) -> float:
    i = max(0, int(a))
    return ((1 if i < 2 else .8) / _WI[min(i, len(_WI) - 1)] * (1 + min(5, max(0, i - 6) / 12)) * 2 ** min(1, i)
            * 1.6 ** max(0, min(6, i) - 1) * (8.8 / 5.8) ** max(0, i - 6))


def _rarity_dist(a: int, owned) -> list[float]:
    """Share of ores per rarity. Survey guarantees (Rich Vein every 5th ore rare+, Deep Survey every 3rd rare+ and
    every 12th epic+, Crown Survey every 20th legendary) replace that share of random rolls with a roll of at least
    that rarity (or the best rarity the area can roll)."""
    w = RARITY_W[min(6, max(0, a))]
    p = [x / sum(w) for x in w]
    top = max(i for i, x in enumerate(w) if x > 0)
    g = [0.0] * 5
    if "d_mine_rich_vein" in owned:
        g[2] = max(g[2], 1 / 5)
    if "d_mine_deep_survey" in owned:
        g[2], g[3] = max(g[2], 1 / 3), max(g[3], 1 / 12)
    if "d_mine_crown_survey" in owned:
        g[4] = max(g[4], 1 / 20)
    out, forced = [0.0] * 5, 0.0
    for k in (4, 3, 2):
        f = max(0.0, g[k] - forced)
        if not f:
            continue
        kk = min(k, top)
        tail = sum(p[kk:])
        for r in range(kk, 5):
            out[r] += f * p[r] / tail
        forced += f
    return [o + (1 - forced) * x for o, x in zip(out, p)]


class MineStats:
    """Crow farming income and giant damage for one configuration (levels / owned nodes / area)."""

    def __init__(self, mm: "Mine", power=None, value=None, charged=None, add=(), area=None, crow_reb=None):
        lv = lambda k, d: int(_n((mm.save.get("upgrades") or {}).get(k)) or d)
        self.power = lv("m_mining_power", 1) if power is None else power
        self.value = lv("m_ore_value", 1) if value is None else value
        self.charged = lv("m_charged_strike", 0) if charged is None else charged
        own = {k for k, v in mm.sun.items() if k.startswith("d_mine_") and _n(v) >= 1} | set(add)
        forge = int(_n(mm.sun.get("d_mine_abyssal_forge"))) + sum(1 for x in add if x == "d_mine_abyssal_forge")
        self.area = mm.cur_area if area is None else area
        reb_all = int(_n(mm.m.get("crowRebirbCount"))) if crow_reb is None else crow_reb
        reb = min(8, reb_all)
        # speed uses the *legacy* Rebirb count (game q1: crowRebirbLegacyCount ?? crowRebirbCount, max 8); a Rebirb
        # sets legacy = min(count, legacy), so in this version new Rebirbs never add speed or lower the 0.24 s floor
        leg = mm.m.get("crowRebirbLegacyCount")
        reb_spd = min(reb, int(_n(leg))) if leg is not None else reb
        crow_lvl = max(1, int(_n(mm.m.get("crowLevel"))), int(_n(mm.m.get("crowTrainingLevel"))))
        speed = (1.35 if "d_mine_peck_rhythm" in own else 1) * (1.25 if "d_mine_unbroken_rhythm" in own else 1) \
            * (1.05 if "d_mine_work_pulse" in own else 1)
        base = max(max(.16, .24 - .01 * reb_spd), .55 / ((1 + .015 * (crow_lvl - 1)) * 1.06 ** reb_spd))
        t = max(.18, base) / speed
        self.interval = max(.18, t)
        overflow = self.interval / t
        miles = min(4, int(_n(((mm.m.get("campaign") or {}).get("areaMilestones") or {}).get(str(self.area)))))
        tree = (1.25 if "d_mine_impact_transfer" in own else 1) * (1.08 if "d_mine_mineral_temper" in own else 1) \
            * (2 if "d_mine_royal_impact" in own else 1) * 1.2 ** forge * 2 ** (forge // 10) \
            * (1.2 if _n(mm.sun.get("d_archivist_echo_resonant_pick")) >= 1 else 1)    # Archivist echo M2
        self.hit = 1.1 ** (self.power - 1) * (1 + .04 * miles) * tree * 1.25 ** reb * 2 ** max(0, reb_all - 8) * overflow
        # game Ji: a charged peck = 3 + min(3, Charged Strike level - 1) (+3 Seismic Strike), every 4th Crow peck
        charge = (3 + min(3, max(1, self.charged) - 1) + (3 if "d_mine_seismic_strike" in own else 0)) \
            if "d_mine_precise_peck" in own else 1
        echo = .5 * charge if "d_mine_seismic_echo" in own else 0
        self.peck_mult = (3 + charge + echo) / 4             # average over the 4-peck cycle
        self.gap = .25 if "d_mine_unbroken_rhythm" in own else .5
        self.carry = "d_mine_impact_transfer" in own
        self.ore_value = 1.1 ** (self.value - 1) * 1.12 ** reb_spd * (2 if int(_n(mm.save.get("evolutionCount"))) >= 6 else 1) \
            * 1.15 ** int(_n(mm.sun.get("d_mine_abyssal_treasure")))
        rich = (1.5 if "d_mine_rich_vein" in own else 1) * (1.08 if "d_mine_fine_cut" in own else 1)
        brk = 1.35 / 1.25 if "d_mine_clean_extraction" in own else 1
        coffer = (1 + (1.0 if "d_mine_royal_cut" in own else .5) / 6) if "d_mine_mineral_coffers" in own else 1
        h, d = ore_hp(self.area), self.hit * self.peck_mult
        dist = _rarity_dist(self.area, own)
        gain = tm = 0.0
        for (rid, hpm, rew), p in zip(RARITY, dist):
            if p <= 0:
                continue
            hits = h * hpm / d
            hits = hits + .25 * (math.ceil(hits) - hits) if self.carry else math.ceil(hits)
            tm += p * (max(1.0, hits) * self.interval + self.gap)
            gain += p * self.ore_value * reward_mult(self.area) * rew * (rich if rid != "common" else 1) * h
        self.rate_h = gain / tm * 3600 * brk * coffer if tm else 0.0      # Crow alone, Brute Ore per hour
        self.farm_dps = sum(p * h * hpm for (_, hpm, _), p in zip(RARITY, dist)) / tm if tm else 0.0  # damage to normal ores per s (counts toward area milestones)
        g_mult = 4 / 3 if "d_mine_royal_mastery" in own else 1               # double damage below half HP
        # Birb with auto-mine on (game takeHit/gp): one strike per Crow interval worth 0.3 x 0.28 / interval of a
        # base Crow hit (never charged). Faster manual clicking adds more; not counted.
        self.birb_auto = bool(mm.m.get("playerAutoEnabled"))
        birb = .3 * .28 / self.interval if self.birb_auto else 0
        self.giant_dmg = self.hit * (self.peck_mult + birb) / self.interval * (GIANT_S - GIANT_WALK) * g_mult


def _mine_init_extra(self):
    self.cur_area = int(_n(self.m.get("currentArea", self.area)))
    if self.cur_area > self.area:
        self.cur_area = self.area


_old_init = Mine.__init__


def _new_init(self, save):
    _old_init(self, save)
    _mine_init_extra(self)


Mine.__init__ = _new_init


# ================================================================ area milestones
# game $i / et / p2: each area has 4 milestones for damage dealt to its normal (non-golden) ores, at
# ceil(12 x BI[a] x clamp(a,1,4) x {.2,.45,.7,.9}) x Ki(Fi, a). Each pays Brute Ore (et) and gives +4% mine damage
# while you're in that area (incl. its giant fight). Saved as mine.campaign.areaDamage / areaMilestones (0-based areas).
_BI = [10, 15, 20, 30, 40, 50, 60]
MILESTONE_FRAC = [.2, .45, .7, .9]


def milestone_thresholds(a: int) -> list[float]:
    a = max(0, int(a))
    base = 12 * _BI[min(6, a)] * max(1, min(4, a))
    return [math.ceil(base * f) * _ki(_FI, a) for f in MILESTONE_FRAC]


def milestone_reward(a: int, i: int) -> float:
    a = max(0, int(a))
    if a >= 7:
        return milestone_reward(6, i) * 8 ** (a - 6)
    if a < 2:
        return 2 * shop_cost("m_mining_power", 11 * a + 1 + 2 * i)
    return .75 * shop_cost("m_mining_power", _ZI[min(6, a)] + 12 * max(0, a - 6) - 6 + 2 * i)


def milestone_state(mm: "Mine", a: int) -> dict:
    camp = mm.m.get("campaign") or {}
    done = min(4, int(_n((camp.get("areaMilestones") or {}).get(str(a)))))
    dmg = _n((camp.get("areaDamage") or {}).get(str(a)))
    th = milestone_thresholds(a)
    return {"area": a, "done": done, "damage": dmg, "next": th[done] if done < 4 else None,
            "reward": milestone_reward(a, done) if done < 4 else 0.0, "thresholds": th}


def giant_plan(mm: "Mine") -> dict:
    """Can the Crow (+ Birb clicking) break the giant of your highest area in 60 s, and if not, how many Mining Power
    levels are missing and what they cost."""
    st = MineStats(mm, area=mm.area)
    hp = giant_hp(mm.area)
    need = 0
    if st.giant_dmg < hp * GIANT_MARGIN:           # small margin: a near miss wastes the attempt and the respawn
        need = math.ceil(math.log(hp * GIANT_MARGIN / st.giant_dmg) / math.log(1.1))
    cost = sum(shop_cost("m_mining_power", st.power + j) for j in range(need))
    return {"area": mm.area, "hp": hp, "dmg": st.giant_dmg, "birb_auto": st.birb_auto, "ready": need == 0, "levels": need, "cost": cost,
            "target": st.power + need}


def area_gain(mm: "Mine") -> float:
    """Brute Ore/h gained by moving the farm to the next area once the giant falls (same gear)."""
    now = MineStats(mm, area=mm.cur_area).rate_h
    nxt = MineStats(mm, area=mm.area + 1).rate_h
    return max(0.0, nxt - now)


# ================================================================ Crow Rebirb
# game Q1/X1/a2/i2: Rebirb n+1 needs the Crow Rebirb node (d_mine_work_perch), Crow level >= REQ[n].level and
# mine area (giants beaten) >= REQ[n].giants. Past 8 only with Deep Rebirb: level 20+5(n-8), giants 10+3(n-8).
# Rebirb resets crowLevel/crowXp to 1/0 but first stores the peak as crowTrainingLevel, and speed uses
# max(crowLevel, crowTrainingLevel): no speed is lost. Each Rebirb: damage x1.25 (x2 each past 8), Crow XP x1.25,
# golden ore chance +0.5%, rarity x(1+0.15n), gold x(1+0.1n). Speed x1.06, the -0.01 s floor and Ore Value x1.12 per
# Rebirb only count the frozen crowRebirbLegacyCount (q1), so new Rebirbs no longer give them. Crow XP to the next level: 60 L^1.55 + 120 max(0, L-25)^1.25.
CROW_REQ = [(3, 1), (5, 2), (7, 3), (7, 3), (10, 4), (12, 5), (16, 6), (20, 7)]


def crow_xp_needed(level: int) -> int:
    l = max(1, int(level))
    return max(1, math.floor(60 * l ** 1.55 + 120 * max(0, l - 25) ** 1.25))


def crow_total_xp(m: dict) -> float:
    """XP earned since the last Crow Rebirb (levels climbed + XP into the current level)."""
    lvl = max(1, int(_n(m.get("crowLevel")) or 1))
    return sum(crow_xp_needed(l) for l in range(1, lvl)) + _n(m.get("crowXp"))


def crow_rebirb(mm: "Mine") -> dict | None:
    """Next Crow Rebirb: requirements, readiness and what it's worth (model income / giant damage ratios)."""
    n = int(_n(mm.m.get("crowRebirbCount")))
    deep = mm.level("d_mine_deep_rebirb") >= 1
    if n < len(CROW_REQ):
        lvl_req, giants = CROW_REQ[n]
    elif deep:
        lvl_req, giants = 20 + 5 * (n - 8), 10 + 3 * (n - 8)
    else:
        return {"maxed": True, "count": n}
    lvl = max(1, int(_n(mm.m.get("crowLevel")) or 1))
    xp_left = max(0.0, sum(crow_xp_needed(l) for l in range(1, lvl_req)) - crow_total_xp(mm.m))
    now, after = MineStats(mm), MineStats(mm, crow_reb=n + 1)
    g_now, g_after = MineStats(mm, area=mm.area), MineStats(mm, area=mm.area, crow_reb=n + 1)
    return {"maxed": False, "count": n, "next": n + 1, "node": mm.level("d_mine_work_perch") >= 1,
            "level_req": lvl_req, "giants_req": giants, "level": lvl, "level_ok": lvl >= lvl_req,
            "giants_ok": mm.area >= giants, "xp_left": xp_left,
            "income_x": after.rate_h / now.rate_h if now.rate_h else 1, "giant_x": g_after.giant_dmg / g_now.giant_dmg,
            "xp_x": 1.25 if n < 8 else 1.0, "deep_needed": n + 1 >= 8 and not deep}
