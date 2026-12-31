"""Riverside, Sawmill (Carpentry production) and the Carpenter's Clearing (colony), ported from the Dec 25 2026
build (game-BumaY5kn.js uve / eY, maps-BPzl-wQz.js Fh / Bd / Ed).

All three need Nest IV (nest.tier >= 3) and Evolution VI.

Riverside (z4): twig items are one-off; Reinforced Beds/Rows and Covered Storage are paid in planks
(Covered Storage also wood) and need the Sawmill workshop plus a workbench level >= the level being bought.
Sawmill (u4): Forestry/Timber (wood), Saw (twigs + wood) level up to 999 with a softcap; the workshop costs
600 wood once Forestry and Timber are both 5; Workbench II/III need Sawmill skill 20/40; 15 tool tiers;
Advanced Sawmill (mastery) needs skill 50, Workbench III and all 15 tools. Sawmill Efficiency was removed in the
Dec 25 patch; Sawmill skill now goes past 99 (+plank yield from 100 on).
Colony: needs Nest IV, Workbench III, Tools 15/15 and Advanced Sawmill. Buildings and companion homes are paid in
planks in three stages (30% / 70% / 100%); each stage is then built over time (helping builds twice as fast).
"""

from __future__ import annotations

import math
import time

# ------------------------------------------------------------------ Riverside
RIVERSIDE = [  # id, name, description
    ("lumberyard", "Wood Workshop", "Unlocks wood collection and the Sawmill's Wood tab (Forestry, Timber); "
                                    "half of a final peck's excess damage becomes twigs (up to 50% of a tree)"),
    ("pollinator", "Pollinator Garden", "+25% Popcorn respawn speed and Seed production"),
    ("compost", "Compost Bin", "every 20 felled trees double the twigs from one bed's next four harvests"),
    ("grove", "Riverside Grove", "+4 trees on the other riverbank per level"),
    ("nursery", "Hatchery Nursery", "−25% hybrid incubation time"),
    ("reinforcedBeds", "Reinforced Beds", "Sunflower Field seeds ×1.25 / ×1.5 / ×2"),
    ("reinforcedRows", "Reinforced Rows", "Cornfield popcorn ×1.25 / ×1.5 / ×2"),
    ("coveredStorage", "Covered Storage", "offline limit 8h → 9h / 10h / 12h"),
]
RIVER_TWIGS = {"pollinator": 1e7, "lumberyard": 5e5, "compost": 6e7, "nursery": 25e7}
GROVE_COST = [1e8, 16e7, 24e7, 36e7]
BEDS_PLANK = [1e3, 4e3, 12e3]
ROWS_PLANK = [1e3, 4e3, 12e3]
STORAGE_PLANK = [1e3, 3e3, 8e3]
STORAGE_WOOD = [1e3, 3e3, 8e3]
QUAD_BOXES = 16

# ------------------------------------------------------------------ Sawmill
SOFT = {  # softcap, twig base, twig growth, wood base, wood growth (maps Ka)
    "forestry": (40, 0, 1.0, 100, 1.3),
    "timber": (25, 0, 1.0, 25, 1.28),
    "saw": (30, 1e6, 1.16, 40, 1.14),
}
WORKSHOP_COST = {"twigs": 0, "wood": 600, "plank": 0}
BENCH = [  # buy Workbench II / III: sawmill skill level, costs
    (20, {"twigs": 8e6, "wood": 250, "plank": 1500}),
    (40, {"twigs": 6e7, "wood": 1e3, "plank": 12e3}),
]
TOOLS = [  # skill level, workbench, twigs, wood, plank (maps _a)
    (10, 1, 0, 0, 100), (15, 1, 5e5, 50, 400), (20, 2, 2e6, 100, 1e3), (25, 2, 5e6, 150, 1500),
    (30, 2, 125e5, 200, 3e3), (34, 2, 8e6, 200, 3e3), (38, 2, 12e6, 250, 4e3), (42, 3, 2e7, 350, 5e3),
    (46, 3, 3e7, 500, 8e3), (50, 3, 5e7, 700, 1e4), (54, 3, 18e7, 600, 12e3), (58, 3, 24e7, 800, 16e3),
    (62, 3, 3e8, 1e3, 22e3), (66, 3, 45e7, 1500, 3e4), (70, 3, 63e7, 2100, 4e4),
]
SAW_NAMES = {"forestry": "Forest Management", "timber": "Timber Recovery", "saw": "Precision Cutting",
             "workshop": "Sawmill (plank workshop)", "bench": "Sawmill Workbench", "tools": "Forest Carpentry (tools)",
             "mastery": "Advanced Sawmill"}
SAW_DESC = {"forestry": "twig gains ×1.08 per level (×1.08^40, then +8%/level)",
            "timber": "wood per tree ×1.15 per level (to 25, then +15%/level)",
            "saw": "more planks per wood",
            "workshop": "unlocks plank production (manual first, AUTO at skill 5)",
            "bench": "larger plank batches from the same wood and +25% base XP per stage",
            "tools": "more planks and +5% base XP per level",
            "mastery": "opens the Carpenter's Clearing (buildings, companion homes)"}


XP = [0.0]   # game Tb/Fb: XP to reach level j+1; no level cap since the Dec 25 patch


def skill_level(xp: float) -> int:
    lv = 1
    while True:
        while len(XP) <= lv:
            e = len(XP) - 1
            XP.append(XP[-1] + 10 * round((150 + 12 * e + 6 * e ** 2.2) / 10))
        if xp < XP[lv] or lv >= 100000:
            return lv
        lv += 1


def amp(e: int) -> float:                      # maps ar
    return (1 + max(0, e) / 4) ** 2


def _series(base: float, g: float, soft: int, start: int, n: int) -> float:   # maps tr
    if not base or n <= 0:
        return 0
    r, s = 0.0, start
    while s < soft and n > 0:
        r += math.ceil(base * g ** s)
        s += 1
        n -= 1
    if n == 0:
        return r
    o = round(2 / (g - 1))
    k = o + s - soft
    return r + math.ceil(base * g ** soft / o ** 2) * (n * k ** 2 + k * n * (n - 1) + n * (n - 1) * (2 * n - 1) / 6)


def level_cost(key: str, level: int, expansion: int = 0, n: int = 1) -> dict:   # game Ab series (no amplification since Dec 25)
    soft, tb, tg, wb, wg = SOFT[key]
    o = 1.0
    return {"twigs": _series(tb * o, tg, soft, level, n), "wood": _series(wb * o, wg, soft, level, n), "plank": 0}


def forestry_mult(level: int, expansion: int = 0) -> float:   # game mb
    return 1.08 ** min(40, level) * (1 + 0.08 * max(0, level - 40))


MASTERY_COST = {"twigs": 1e9, "wood": 5e3, "plank": 24e3}   # game ob


# ------------------------------------------------------------------ Colony
BUILDINGS = [  # id, name, planks (maps Fh), build-time factor (maps Ed), buildings needed, effect
    ("house", "Carpenter's House I", 24e4, 1, [], "the Woodpecker's house (it already works, and Rebirbs, from Workbench II)"),
    ("yard", "Order Yard", 16e4, 3, ["house"], "opens the starter homes (Sparrow, Seagull 1, Dave), "
                                                "Carpenter's House II and Architect's Studio"),
    ("house2", "Carpenter's House II", 24e5, 5, ["yard"], "Woodpecker efficiency 70% → 85%"),
    ("atelier", "Architect's Studio", 16e5, 5, ["yard"], "unlocks the Construction Dock and the Seagull 2 / Parrot homes"),
    ("dock", "Construction Dock", 72e5, 5, ["atelier"], "+1 hybrid slot at stage 1/3 and another when complete; Seagull 3 / Crow homes; "
                                                    "a fishing spot on the dock (the Nest River banks and bridge are fishable without it)"),
    ("house3", "Carpenter's House III", 144e5, 5, ["house2", "dock"], "Woodpecker efficiency → 100%"),
    ("pavilion", "Colony Pavilion", 4e7, 10, ["house3"], "unlocks Legacy projects (50 levels, up to +20% planks)"),
]
BUILD_MIN = [1, 3, 6]   # maps Dd: minutes per stage x the building's factor (homes: x3)
HOMES = [  # companion, planks, building, (unused), bonus
    ("sparrow", 32e4, "yard", 1, "mitosis cap 16 → 32 sparrows"),
    ("seagull1", 48e4, "yard", 1, "+25% fishing speed for Seagull 1, and it can fish the Nest River"),
    ("dave", 64e4, "yard", 1, "+5% Dave movement speed"),
    ("seagull2", 96e4, "atelier", 3, "+25% fishing speed for Seagull 2, and it can fish the Nest River"),
    ("parrot", 16e5, "atelier", 3, "+10% Parrot XP"),
    ("seagull3", 24e5, "dock", 5, "+50% fishing speed for Seagull 3, and it can fish the Nest River"),
    ("crow", 32e5, "dock", 5, "+10% Crow XP"),
]
COMING_SOON = {"parrot", "crow"}   # maps bd: the game shows these homes as "Coming soon"; they can't be built yet
OPEN_HOMES = [h for h in HOMES if h[0] not in COMING_SOON]
STAGES = [0.3, 0.7, 1.0]
LEGACY_MAX, LEGACY_PLANKS = 50, 625e4   # maps Fd, Gd


def _n(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def stage(paid: float, total: float) -> int:
    return 3 if paid >= total else 2 if paid >= 0.7 * total else 1 if paid >= 0.3 * total else 0


def home_done(save: dict, companion: str) -> bool:
    """A companion home gives its bonus only once all 3 stages are built (maps Sd/Nd/Cd: stage 3). The save holds the
    planks paid, not the stage."""
    homes = (((save.get("nest") or {}).get("carpentry") or {}).get("colony") or {}).get("homes") or {}
    return _n(homes.get(companion)) >= next(h[1] for h in HOMES if h[0] == companion)


class Carpentry:
    def __init__(self, save: dict):
        n = save.get("nest") or {}
        self.save, self.nest = save, n
        self.evo = int(_n(save.get("evolutionCount")))
        self.tier = int(_n(n.get("tier")))
        self.tier_progress = _n((n.get("forest") or {}).get("tierTwigsProgress"))
        self.river = ((n.get("riverside") or {}).get("upgrades")) or {}
        c = n.get("carpentry") or {}
        self.prod = c.get("production") or {}
        self.colony = c.get("colony") or {}
        self.workbench = int(_n(c.get("workbenchLevel")) or 1)
        self.up = self.prod.get("upgrades") or {}
        self.tools = int(_n(self.prod.get("toolLevel")))
        self.expansion = 0   # Sawmill Efficiency was removed (Dec 25); kept for callers
        self.mastery = bool(self.prod.get("advancedSawmillUnlocked")) or _n(self.prod.get("expansionLevel")) > 0
        self.skill = skill_level(_n(self.prod.get("xp")))
        self.workshop = bool(self.prod.get("workshopUnlocked")) and self.rl("lumberyard") > 0
        self.res = {"twigs": _n((n.get("resources") or {}).get("twigs")),
                    "wood": _n((n.get("resources") or {}).get("wood")),
                    "plank": _n((self.prod.get("stock") or {}).get("plank"))}
        cult = n.get("cultivation") or {}
        self.special = cult.get("specialUpgrades") or {}
        main = [b for b in (cult.get("treeBoxes") or []) if int(_n(b.get("slotIndex"))) < QUAD_BOXES]
        self.quad = sum(1 for b in main if len(b.get("extraTrees") or []) >= 2)
        # any four-tree plot, main slots or not (game: compost needs treeBoxes.some(isQuad); grove needs all 16 main)
        self.any_quad = any(len(b.get("extraTrees") or []) >= 2 for b in (cult.get("treeBoxes") or []))
        self.breeding = bool((n.get("fishBreeding") or {}).get("unlocked"))

    def rl(self, k: str) -> int:
        return int(_n(self.river.get(k)))

    @property
    def gate(self) -> str | None:
        miss = []
        if self.tier < 3:
            miss.append("Nest IV")
        if self.evo < 6:
            miss.append("Evolution VI")
        return " + ".join(miss) or None

    # -------------------------------------------------------------- riverside
    def riverside(self) -> list[dict]:
        out = []
        for key, name, desc in RIVERSIDE:
            lv = self.rl(key)
            plank_line = {"reinforcedBeds": BEDS_PLANK, "reinforcedRows": ROWS_PLANK, "coveredStorage": STORAGE_PLANK}.get(key)
            mx = len(GROVE_COST) if key == "grove" else len(plank_line) if plank_line else 1
            if lv >= mx:
                continue
            # every level still to buy; plank items need a Workbench level >= the level being bought
            costs = [{"twigs": 0.0 if plank_line else GROVE_COST[l] if key == "grove" else RIVER_TWIGS[key],
                      "wood": STORAGE_WOOD[l] if key == "coveredStorage" else 0.0,
                      "plank": plank_line[l] if plank_line else 0.0}
                     for l in range(lv, mx) if l == lv or not plank_line or self.workbench >= l + 1]
            cost = costs[0]
            lock = self.gate
            if not lock:
                if key == "pollinator" and not (self.special.get("cornfield") and self.special.get("sunflowerField")):
                    lock = "Cornfield and Sunflower Field"
                elif key == "grove" and self.quad < QUAD_BOXES:
                    lock = f"Quad Planting on all {QUAD_BOXES} plots ({self.quad}/{QUAD_BOXES})"
                elif key == "compost" and not self.any_quad:
                    import nest_model as _nm      # local: nest_model doesn't import this module, but keep load order free
                    steps = [] if cult_quad_evo(self.nest) else ["Unlock Quad Planting (1.00T Golden Feathers)"]
                    steps.append(f"one Quad Planting ({_nm.quad_cost(0):,} twigs)")
                    lock = "1 plot with Quad Planting: " + " → ".join(steps)
                elif key == "nursery" and not self.breeding:
                    lock = "the Hatchery (fish breeding)"
                elif plank_line and not self.workshop:
                    lock = "the Sawmill workshop"
                elif key == "reinforcedBeds" and not self.special.get("sunflowerField"):
                    lock = "Sunflower Field"
                elif key == "reinforcedRows" and not self.special.get("cornfield"):
                    lock = "Cornfield"
                elif plank_line and self.workbench < lv + 1:
                    lock = f"Workbench {lv + 1}"
            out.append(dict(area="Riverside", key=key, name=name, level=lv + 1, max=mx, cost=cost, costs=costs, desc=desc,
                            lock=lock,
                            check={"kind": "nest_at_least", "path": ["riverside", "upgrades", key], "value": lv + 1}))
        return out

    # -------------------------------------------------------------- sawmill
    def sawmill(self) -> list[dict]:
        out, lock0 = [], self.gate or (None if self.rl("lumberyard") else "the Wood Workshop (Riverside)")

        def add(key, lv, mx, cost, lock, path, need=None):
            out.append(dict(area="Sawmill", key=key, name=SAW_NAMES[key], level=lv, max=mx, cost=cost, desc=SAW_DESC[key],
                            lock=lock0 or lock, check={"kind": "nest_at_least", "path": path, "value": need or lv}))

        for key in ("forestry", "timber", "saw"):
            lv = int(_n(self.up.get(key)))
            lock = None
            if key == "saw":
                lock = None if self.workshop else "the Sawmill workshop"
                lock = lock or (f"Workbench 2" if lv == 0 and self.workbench < 2 else None)
            add(key, lv + 1, 999, level_cost(key, lv, self.expansion), lock,
                ["carpentry", "production", "upgrades", key])
        if not self.workshop:
            f, t = int(_n(self.up.get("forestry"))), int(_n(self.up.get("timber")))
            add("workshop", 1, 1, dict(WORKSHOP_COST),
                None if f >= 5 and t >= 5 else f"Forest Management and Timber Recovery at level 5 (now {f}/{t})",
                ["carpentry", "production", "workshopUnlocked"], 1)
            out[-1]["check"] = {"kind": "nest_flag", "path": ["carpentry", "production", "workshopUnlocked"]}
        if self.workbench <= len(BENCH):
            sk, cost = BENCH[self.workbench - 1]
            add("bench", self.workbench + 1, len(BENCH) + 1, dict(cost),
                None if self.workshop and self.skill >= sk else
                ("the Sawmill workshop" if not self.workshop else f"Sawmill skill {sk} (now {self.skill})"),
                ["carpentry", "workbenchLevel"])
        if self.tools < len(TOOLS):
            sk, wb, tw, wd, pl = TOOLS[self.tools]
            lock = ("the Sawmill workshop" if not self.workshop else f"Sawmill skill {sk} (now {self.skill})"
                    if self.skill < sk else f"Workbench {wb}" if self.workbench < wb else None)
            add("tools", self.tools + 1, len(TOOLS), {"twigs": tw, "wood": wd, "plank": pl}, lock,
                ["carpentry", "production", "toolLevel"])
        big = None
        if not self.workshop:
            big = "the Sawmill workshop"
        elif self.tools < len(TOOLS):
            big = f"all {len(TOOLS)} tool tiers (now {self.tools})"
        elif self.skill < 50:
            big = f"Sawmill skill 50 (now {self.skill})"
        elif self.workbench < 3:
            big = "Workbench 3"
        if not self.mastery:
            add("mastery", 1, 1, dict(MASTERY_COST), big, ["carpentry", "production", "advancedSawmillUnlocked"], 1)
            out[-1]["check"] = {"kind": "nest_flag", "path": ["carpentry", "production", "advancedSawmillUnlocked"]}
        return out

    # -------------------------------------------------------------- colony
    def construction(self, key: str) -> dict | None:
        """The stage of a project being built now (maps Hd/Od): its planks are already spent and count as paid once it's
        done. key: a building id or home_<companion>. left_s = 0: finishes on your next visit to the Nest."""
        b = (self.colony.get("constructions") or {}).get(key.replace("home_", "home-"))
        if not b or not _n(b.get("targetPaid")):
            return None
        gone = max(0.0, time.time() * 1000 - _n(b.get("startedAt"))) + _n(b.get("assistedMs"))
        return {"paid_to": _n(b["targetPaid"]), "left_s": max(0.0, _n(b.get("durationMs")) - gone) / 1000}

    def colony_items(self) -> list[dict]:
        out = []
        gate = self.gate
        if not gate:
            miss = []
            if self.workbench < 3:
                miss.append("Workbench III")
            if self.tools < len(TOOLS):
                miss.append(f"Tools {len(TOOLS)}/{len(TOOLS)}")
            if not self.mastery:
                miss.append("Advanced Sawmill")
            gate = None if self.colony.get("unlocked") else (" + ".join(miss) or None)
        built = {b: stage(_n(self.colony.get(b)), cost) for b, _, cost, *_ in BUILDINGS}
        names = {b: nm for b, nm, *_ in BUILDINGS}
        for b, name, cost, tf, needs, desc in BUILDINGS:
            paid = _n(self.colony.get(b))
            if paid >= cost:
                continue
            lock = gate
            if not lock:
                lock = " + ".join(names[x] for x in needs if built[x] < 3) or None
            nxt = next(f for f in STAGES if f * cost > paid)
            out.append(dict(area="Colony", key=b, name=name, level=STAGES.index(nxt) + 1, max=3,
                            cost={"twigs": 0, "wood": 0, "plank": nxt * cost - paid},
                            desc=f"{desc} (stage builds in {BUILD_MIN[STAGES.index(nxt)] * tf} min, half if you help)", lock=lock,
                            total=cost, paid=paid, building=self.construction(b),
                            check={"kind": "nest_at_least", "path": ["carpentry", "colony", b], "value": nxt * cost}))
        homes = self.colony.get("homes") or {}
        for c, cost, bld, _, desc in OPEN_HOMES:
            paid = _n(homes.get(c))
            if paid >= cost:
                continue
            lock = gate
            if not lock:
                lock = names[bld] if built[bld] < 3 else None
            nxt = next(f for f in STAGES if f * cost > paid)
            out.append(dict(area="Colony", key=f"home_{c}", name=f"Home: {c.replace('seagull', 'Seagull ').title()}",
                            level=STAGES.index(nxt) + 1, max=3, cost={"twigs": 0, "wood": 0, "plank": nxt * cost - paid},
                            desc=desc + " (permanent, kept after Evolution; bonus when complete)", lock=lock,
                            total=cost, paid=paid, building=self.construction(f"home_{c}"),
                            check={"kind": "nest_at_least", "path": ["carpentry", "colony", "homes", c], "value": nxt * cost}))
        return out

    def legacy(self) -> dict | None:
        """The next Legacy project (after the Pavilion): project n costs (n + 3)^2 x 6.25M planks (maps Wd), paid in as many
        deliveries as you like."""
        lg = self.colony.get("legacy") or {}
        n = int(_n(lg.get("completed"))) + 1
        pav = next(b[2] for b in BUILDINGS if b[0] == "pavilion")
        if self.gate or n > LEGACY_MAX or stage(_n(self.colony.get("pavilion")), pav) < 3:
            return None
        return {"n": n, "cost": (n + 3) ** 2 * LEGACY_PLANKS, "paid": _n(lg.get("paid")), "bonus": 1.0 if n <= 10 else 0.25}

    def all(self) -> list[dict]:
        return self.riverside() + self.sawmill() + self.colony_items()

    def short_of(self, cost: dict) -> dict:
        return {k: v - self.res.get(k, 0) for k, v in cost.items() if v > self.res.get(k, 0)}


WOOD_HOURS = 2.0   # a Forest Management / Timber Recovery level is worth it while it costs <= this much wood income


def cult_quad_evo(nest: dict) -> bool:
    return bool((nest.get("cultivation") or {}).get("treeBoxQuadEvolution"))


def planks_per_wood(c: "Carpentry") -> float:
    """Game wb x WE (one plank batch = 1 wood): min(3, workbench) x (1 + 0.1 x Precision Cutting) x 2.5^(tools/5)
    x planks_bonus. The same for your own sawing, AUTO and the Woodpecker."""
    return (min(3, max(1, c.workbench)) * (1 + 0.1 * int(_n(c.up.get("saw"))))
            * 2.5 ** (min(len(TOOLS), c.tools) / 5)) * planks_bonus(c)


def planks_bonus(c: "Carpentry") -> float:
    """Plank yield from the Woodpecker's sawing level (sqrt(level), level s needs 25 s XP more), its Rebirbs (+0.25%
    each), Legacy projects (+1% each to 10, then +0.25%) and Sawmill skill 100+ (maps pd/td/Kd, game yb)."""
    wp = c.colony.get("woodpecker") or {}
    lvl = max(1, math.floor((1 + math.sqrt(1 + 8 * max(0.0, _n(wp.get("sawingXp"))) / 25)) / 2))
    leg = min(50.0, _n((c.colony.get("legacy") or {}).get("completed")))
    over = max(0, c.skill - 99)
    return (math.sqrt(lvl) * (1 + 0.0025 * _n((wp.get("rebirb") or {}).get("count")))
            * (1 + (min(leg, 10) + max(0.0, leg - 10) / 4) / 100) * (1 + 0.2 * over / (over + 1999)))


def woodpecker_boards_s(c: "Carpentry") -> float:
    """Boards per second of a sawing Woodpecker before its Rebirb talents (0.5 x maps sg: House I / II / III)."""
    done = lambda k: stage(_n(c.colony.get(k)), next(b[2] for b in BUILDINGS if b[0] == k)) == 3
    return 0.5 * (1.0 if done("house3") else 0.85 if done("house2") else 0.7 if done("house") else 0.3)


AUTO_SAW_S = 1.0   # game OE: AUTO saws one board (1 wood) per second, only while you're in the Carpentry workshop room,
                   # and pauses 1 s after each hand stroke
AUTO_SKILL = 5   # game kb: sawing runs by itself (autoEnabled) from Sawmill skill 5; before that every board is by hand


def xp_per_board(c: "Carpentry") -> float:
    """Game Rb x Ig: 10 XP per plank x (1 / 1.25 / 1.5 at Workbench I/II/III + 0.25 per 5 tool tiers),
    x1.25 with the Nest Interior Project Bookcase (Nest II+)."""
    bench = 1.5 if c.workbench >= 3 else 1.25 if c.workbench >= 2 else 1.0
    book = 1.25 if c.tier >= 2 and _n(((c.nest.get("interior") or {}).get("levels") or {}).get("projects")) >= 1 else 1.0
    return 10 * (bench + 0.25 * min(len(TOOLS), c.tools) / 5) * book


def manual_sawing(c: "Carpentry") -> dict | None:
    """Hand-sawing still needed before AUTO: one craft = 1 wood = two strokes across the saw (game: strokeTurns 2),
    gives planks_per_wood planks and XP per plank. None once skill >= AUTO_SKILL."""
    if c.skill >= AUTO_SKILL:
        return None
    skill_level(0)
    while len(XP) <= AUTO_SKILL:
        skill_level(XP[-1] + 1)
    left = max(0.0, XP[AUTO_SKILL - 1] - _n(c.prod.get("xp")))
    ppw, xpb = planks_per_wood(c), xp_per_board(c)
    crafts = math.ceil(left / (ppw * xpb) - 1e-9)
    book_crafts = crafts if _book(c) else math.ceil(left / (ppw * xpb * 1.25) - 1e-9)
    return {"xp_left": left, "crafts": crafts, "wood": crafts, "planks": math.floor(crafts * ppw), "ppw": ppw,
            "xp_per_board": xpb, "target_xp": XP[AUTO_SKILL - 1], "bookcase": _book(c), "crafts_with_bookcase": book_crafts}


def _book(c: "Carpentry") -> bool:
    return c.tier >= 2 and _n(((c.nest.get("interior") or {}).get("levels") or {}).get("projects")) >= 1


MASTERY_SKILL = 50


WOODPECKER_BENCH, WOODPECKER_SKILL = 2, 20   # game QL: Workbench >= 2 and skill >= 20 (Fb(20) XP), or House I built


def woodpecker_unlocked(c: "Carpentry") -> bool:
    """Game QL: the Woodpecker works once Workbench II is bought and Sawmill skill is 20 (Workbench II itself needs
    skill 20, so in practice: right after Workbench II), or when Carpenter's House I is complete."""
    house = next(b for b in BUILDINGS if b[0] == "house")
    return ((c.workbench >= WOODPECKER_BENCH and skill_level(_n(c.prod.get("xp"))) >= WOODPECKER_SKILL)
            or stage(_n(c.colony.get("house")), house[2]) == 3)


# Woodpecker Rebirb (maps Zh / _h / ed / td / rd / sd): costs only its XP (the rest carries over, both skill levels stay)
WP_REBIRB_MAX, WP_AUTO = 100, 5       # the AUTO button opens at Rebirb 5
WP_TREE_XP, WP_LOG_XP = 5, 1
WP_MILESTONES = {1: "Timber! (35% chance to knock down a nearby mature tree)", 3: "Double Cut (20% chance to saw two logs at once)",
                 5: "Auto Rebirb"}


def wp_rebirb_cost(count: int) -> int:
    return 500 + 50 * count


def woodpecker_rebirb(c: "Carpentry") -> dict:
    """count, xp, auto, ready: Rebirbs the XP on hand pays for up to the one that opens AUTO."""
    r = ((c.colony.get("woodpecker") or {}).get("rebirb")) or {}
    count, xp = min(WP_REBIRB_MAX, int(_n(r.get("count")))), _n(r.get("xp"))
    ready, left = 0, xp
    while count + ready < WP_AUTO and left >= wp_rebirb_cost(count + ready):
        left -= wp_rebirb_cost(count + ready)
        ready += 1
    return {"count": count, "xp": xp, "auto": r.get("auto") is True, "ready": ready, "left": left}


def wp_total_xp(c: "Carpentry") -> float:
    """All Rebirb XP ever earned, incl. what past Rebirbs spent (only goes up until Rebirb 100)."""
    r = woodpecker_rebirb(c)
    return r["xp"] + sum(wp_rebirb_cost(i) for i in range(r["count"]))


def woodpecker_xp() -> float:
    """Sawmill XP for skill WOODPECKER_SKILL (game Fb(20))."""
    skill_level(0)
    while len(XP) < WOODPECKER_SKILL:
        skill_level(XP[-1] + 1)
    return XP[WOODPECKER_SKILL - 1]


def woodpecker_road(c: "Carpentry") -> dict | None:
    """The Sawmill only saws while you stand in the Carpentry workshop room (AUTO: 1 board = 1 wood per second).
    The Woodpecker saws or chops while you're away, offline too; it starts working at Workbench II + skill 20
    (game QL). Road: saw boards to skill 20 (buying tool tiers that open on the way, since they raise planks and XP
    per board), saw the planks for Workbench II, buy it. Returns boards (= wood = seconds of AUTO), twigs, wood paid
    for items, the steps; None once the Woodpecker works."""
    if woodpecker_unlocked(c):
        return None
    xp = _n(c.prod.get("xp"))
    bench, tools, planks = c.workbench, c.tools, c.res.get("plank", 0)
    saw = int(_n(c.up.get("saw")))
    boards = twigs = wood_items = 0.0
    steps = []
    book = 1.25 if _book(c) else 1.0
    for _ in range(200):
        if bench >= WOODPECKER_BENCH and skill_level(xp) >= WOODPECKER_SKILL:
            break
        if bench < WOODPECKER_BENCH and skill_level(xp) >= BENCH[bench - 1][0]:
            nxt = ("bench", BENCH[bench - 1][1])
        elif tools < len(TOOLS) and skill_level(xp) >= TOOLS[tools][0] and bench >= TOOLS[tools][1]:
            sk, wb, tw, wd, pl = TOOLS[tools]
            nxt = ("tools", {"twigs": tw, "wood": wd, "plank": pl})
        else:
            nxt = None
        ppw = min(3, bench) * (1 + 0.1 * saw) * 2.5 ** (min(len(TOOLS), tools) / 5)
        xpb = 10 * ((1.5 if bench >= 3 else 1.25 if bench >= 2 else 1.0) + 0.25 * min(len(TOOLS), tools) / 5) * book
        if nxt is None:      # saw to the next skill gate (Workbench II / a tool tier / skill 20)
            gates = [g for g in ([BENCH[bench - 1][0]] if bench < WOODPECKER_BENCH else [])
                     + ([TOOLS[tools][0]] if tools < len(TOOLS) else []) + [WOODPECKER_SKILL] if g > skill_level(xp)]
            target = min(gates)
            skill_level(0)
            while len(XP) < target:
                skill_level(XP[-1] + 1)
            n = max(1, math.ceil((XP[target - 1] - xp) / (ppw * xpb)))
        else:
            n = max(0, math.ceil((nxt[1]["plank"] - planks) / ppw))
        boards += n
        planks += n * ppw
        xp += n * ppw * xpb
        if nxt is None:
            continue
        kind, cost = nxt
        planks -= cost["plank"]
        twigs += cost["twigs"]
        wood_items += cost["wood"]
        if kind == "bench":
            bench += 1
            steps.append(f"Workbench II at skill {BENCH[0][0]}")
        else:
            tools += 1
            steps.append(f"tool tier {tools}")
    ppw = min(3, bench) * (1 + 0.1 * saw) * 2.5 ** (min(len(TOOLS), tools) / 5) * planks_bonus(c)
    return {"boards": boards, "planks_now_ppw": planks_per_wood(c), "final_ppw": ppw, "twigs": twigs,
            "wood_items": wood_items, "steps": steps, "skill": c.skill}


# Plank buys that beat a Forest Management / Timber Recovery level: wood for their planks is held back first.
PLANK_FIRST = ("reinforcedRows", "reinforcedBeds")


def plank_reserve(c: "Carpentry") -> tuple[float, list[dict]]:
    """Wood to keep for the next level of each open PLANK_FIRST item (planks still missing / planks per wood)."""
    if not c.workshop:
        return 0.0, []
    items = [i for i in c.riverside() if i["key"] in PLANK_FIRST and not i["lock"]]
    miss = max(0.0, sum(i["cost"]["plank"] for i in items) - c.res.get("plank", 0))
    return miss / planks_per_wood(c), items


def saw_gain(level: int) -> float:
    """Extra planks per wood from the next Precision Cutting level (+0.1 on 1 + 0.1 x level, so it shrinks)."""
    return 0.1 / (1 + 0.1 * level)


def tools_open(c: "Carpentry") -> int:
    """Highest tool tier today's Sawmill skill and Workbench allow (tiers open in order)."""
    t = c.tools
    while c.workshop and t < len(TOOLS) and c.skill >= TOOLS[t][0] and c.workbench >= TOOLS[t][1]:
        t += 1
    return t


# While Legacy projects are open. Grain Silo counts the most twigs you've ever held, so twigs do double duty: save up to a
# new peak (popcorn & seeds for good), then spend them all on Precision Cutting. Simulated to Legacy 50, saving first
# delays it by hours out of ~7 weeks, because Precision Cutting's later levels cost more and add less.
LEGACY_WOOD_HOURS = 24.0      # wood has no other use then: Forest Management / Timber Recovery levels up to this much income
TWIG_MARK = 1e8               # peaks to aim for: this x 2^k (each doubling = +1.11 on the Silo multiplier)
TWIG_SAVE_HOURS = 120.0       # don't save when filling up to the next peak takes longer than this
LEGACY_PAYBACK_H = 48.0       # Nest shop twig buys that take longer to pay for themselves lose to Precision Cutting


def twig_phase(c: "Carpentry", peak: float, twigs_per_h: float) -> dict | None:
    """None without an open Legacy project, else {"save": twigs to save up to, or 0 = spend on Precision Cutting now}.
    At or past the last peak passed -> spend; below it -> save for the next one. peak 0 = no Grain Silo."""
    if not c.legacy():
        return None
    held = c.res.get("twigs", 0)
    if peak < TWIG_MARK or twigs_per_h <= 0:
        return {"save": 0.0}
    last = TWIG_MARK * 2 ** math.floor(math.log2(peak / TWIG_MARK) + 1e-9)
    nxt = 2 * last
    return {"save": 0.0 if held >= last or nxt / twigs_per_h > TWIG_SAVE_HOURS else nxt}


def saw_levels(level: int, twigs: float, wood: float = math.inf) -> int:
    """Precision Cutting levels these twigs and this wood buy."""
    n = 0
    while level + n < 999:
        cst = level_cost("saw", level + n)
        twigs, wood = twigs - cst["twigs"], wood - cst["wood"]
        if twigs < 0 or wood < 0:
            break
        n += 1
    return n


def _wood_gain(key: str, level: int) -> float:
    """Relative gain of the next Forest Management (twigs) or Timber Recovery (wood) level."""
    if key == "forestry":
        return forestry_mult(level + 1) / forestry_mult(level) - 1
    return 0.15 if level < 25 else 0.15 / (1 + 0.15 * (level - 25))


def sawmill_plan(c: "Carpentry", wood_per_h: float, twigs_per_h: float = 0.0, phase: dict | None = None) -> dict:
    """Final level and levels affordable today for Forest Management, Timber Recovery, Precision Cutting and the tools,
    planned from one pool of wood, twigs and planks so the "now" levels always fit together.
    Targets: a Forest Management / Timber Recovery level is worth it while it costs at most WOOD_HOURS of wood income
    (both go to 5 before the Sawmill workshop); a Precision Cutting level while its wood and twigs each cost at most
    WOOD_HOURS of income, scaled down once it adds less than Forest Management's 8%; tools go to the highest open tier.
    Claims on the pool: an open Workbench, then tools, then the cheapest wood level, after the wood held back for the
    workshop (600) or for Reinforced Rows/Beds planks (plank_reserve). phase (twig_phase, Legacy open): Precision Cutting
    takes every twig you have, or is left out while you save; the wood levels go up to LEGACY_WOOD_HOURS, best gain per
    wood first. Returns key -> {"from", "now", "target",
    "cost": of the 'now' levels, "next": of the first level, "rest": from 'now' to the target, "left": pool after the plan}."""
    need5 = not c.workshop
    cap = (LEGACY_WOOD_HOURS if phase else WOOD_HOURS) * max(0.0, wood_per_h)
    twig_cap = WOOD_HOURS * max(0.0, twigs_per_h)
    cur = {k: int(_n(c.up.get(k))) for k in ("forestry", "timber")}
    if c.workshop and (_n(c.up.get("saw")) or c.workbench >= 2) and not (phase and phase["save"]):
        cur["saw"] = int(_n(c.up.get("saw")))
    target = {}
    for k, t in cur.items():
        if k == "saw" and phase:
            target[k] = min(999, t + max(1, saw_levels(t, c.res.get("twigs", 0), c.res.get("wood", 0))))
            continue
        while t < 999:
            cst = level_cost(k, t)
            share = min(1.0, saw_gain(t) / 0.08) if k == "saw" else 1.0
            if not ((cst["wood"] <= cap * share and cst["twigs"] <= twig_cap * share) or (need5 and t < 5)):
                break
            t += 1
        target[k] = t
    if tools_open(c) > c.tools:
        cur["tools"], target["tools"] = c.tools, tools_open(c)

    def cost_of(k, l):
        return dict(zip(("twigs", "wood", "plank"), TOOLS[l][2:])) if k == "tools" else level_cost(k, l)

    def total(k, a, b):
        cs = [cost_of(k, l) for l in range(a, b)]
        return {r: sum(x[r] for x in cs) for r in ("twigs", "wood", "plank")}

    left = {r: c.res.get(r, 0) for r in ("twigs", "wood", "plank")}
    fits = lambda cst: all(v <= left[r] for r, v in cst.items() if v)

    def pay(cst):
        for r, v in cst.items():
            left[r] -= v

    lv = dict(cur)
    if c.workshop and c.workbench <= len(BENCH) and c.skill >= BENCH[c.workbench - 1][0] and fits(BENCH[c.workbench - 1][1]):
        pay(BENCH[c.workbench - 1][1])
    while "tools" in lv and lv["tools"] < target["tools"] and fits(cost_of("tools", lv["tools"])):
        pay(cost_of("tools", lv["tools"]))
        lv["tools"] += 1
    left["wood"] -= WORKSHOP_COST["wood"] if need5 else plank_reserve(c)[0]
    while True:
        opts = [(k, cost_of(k, lv[k])) for k in lv if k != "tools" and lv[k] < target[k]]
        if need5:   # workshop prerequisites first
            opts = [o for o in opts if lv[o[0]] < 5] or opts
        opts = [o for o in opts if o[1]["twigs"] <= left["twigs"]]
        if not opts:
            break
        k, cst = min(opts, key=(lambda o: (o[0] != "saw", o[1]["wood"] / _wood_gain(o[0], lv[o[0]]) if o[0] != "saw" else 0))
                     if phase else (lambda o: o[1]["wood"]))
        if not fits(cst):
            break
        pay(cst)
        lv[k] += 1
    return {k: {"from": cur[k], "now": lv[k], "target": target[k], "cost": total(k, cur[k], lv[k]),
                "next": total(k, cur[k], cur[k] + 1), "rest": total(k, lv[k], target[k]), "left": dict(left)} for k in cur}
