"""Nest model: twig income and the Nest shop, ported from game v0.12.0 (game-D_StoraD.js / maps / main).

Twig income (game getEstimatedTwigGenPerSecond):
    twigs/s = min(chop damage/s, tree HP regrowth/s) * twigs per hit
    chop damage/s (Birb, while you are in the Nest) = (2.5*1.2^tier + 0.2*PeckRate) * mineBlades * (1 + PeckPower)
    Red Panda (background, x0.55)                    = 2.5*1.2^tier * mineBlades * (1.5 with Stone Paths)
    tree HP regrowth/s = 12/30 (wild trees) + sum(box HP * trees per box) / (growth + 3)
        box HP 24 with Specialized Fertilizer else 12; growth 40s with Fertilizer else 60s;
        trees per box: 1 normal, 2 specialized, 4 quadruple (Grove Expansion boxes come with 4)
    twigs per hit = (1 + 0.2*TwigValue) * resourceMult
        resourceMult = tier mult [1,2,5,10] * Watering Well x2 * Living Hedges x1.25 * Red Panda chill x1.5
                       * cooperation Golden Fertilizer * Forest Management (Sawmill) * (1 + quest twig bonus)
                       * active nest_material_mult fish (+ the community goal's twig bonus, which the save doesn't have)
    An active nest_tree_respawn_speed_mult fish speeds up wild spawns and the 3 s regrow delay.
Red Panda while you're away (game canAssistInBackground / Yxe): needs its intro, "assist" mode and Nest II+.
Forest upgrades (axe power, spawn rate, ...) are disabled in this build (constant zero levels).
Twigs are only spent inside the Nest; they don't feed seeds/popcorn/feathers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

TIER_MULT = [1, 2, 5, 10]                 # main Ll[].resourceMult (Basic, Sturdy, Cozy, Grand)
TIER_NAMES = ["Basic", "Sturdy", "Cozy", "Grand"]
TIER_COST = [1e5, 1e6, 1e8, 2e10]         # main Al: twigs to collect while at tier i to build tier i+1
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII"]

TWIG_VALUE_MAX, PECK_RATE_MAX, PECK_POWER_MAX = 999, 20, 15
BOXES = 16                                 # maps Ri / Yi / Ei
EXPANSION_BOXES = 8
NATURE = {  # game OY/HY + r4 descriptions
    "hedges": ("Living Hedges", "sunflowerSeeds", 5e13, "+25% Twigs collected"),
    "paths": ("Stone Paths", "twigs", 25e6, "+50% Red Panda harvesting speed"),
    "shore": ("Flowering Shore", "goldenPopcorn", 75e7, "+25% hybrid incubation speed"),
    "glade": ("Golden Glade", "goldenPopcorn", 2e9, "5% of new trees are golden: felling one gives 4x extra twigs"),
}
NATURE_PARENT = {"paths": "hedges", "glade": "paths"}


def twig_value_cost(lv: int) -> float:   # game M4
    return math.ceil(15 * 1.06496 ** lv)


def peck_rate_cost(lv: int) -> float:    # game S4
    return math.ceil(150 * 1.18 ** lv)


def peck_power_cost(lv: int) -> float:   # game k4
    return math.ceil(5000 * 2.3 ** lv)


def _c15(base: float, n: int, cap: int = 15) -> int:
    return math.ceil(base * 1.2 ** max(0, min(cap, n)))


def box_cost(n: int) -> int:             # maps kl: normal tree box #n
    return _c15(100, n)


_SPEC_BASE = 2 * box_cost(15)


def specialize_cost(n: int) -> int:      # maps Il
    return _c15(_SPEC_BASE, n)


_QUAD_BASE = 2 * specialize_cost(15)


def quad_cost(n: int) -> int:            # maps Rl
    return _c15(_QUAD_BASE, n)


_EXP_BASE = math.ceil(quad_cost(15) * 1.2)


def expansion_cost(n: int) -> int:       # maps Yl
    return _c15(_EXP_BASE, n, 7)


def max_tier_for_evo(evo: int) -> int:   # main Cl
    return 1 if evo < 3 else (2 if evo < 6 else 3)


def _n(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


@dataclass
class Nest:
    unlocked: bool = False
    tier: int = 0
    twigs: float = 0.0
    tier_progress: float = 0.0
    twig_value: int = 0
    peck_rate: int = 0
    peck_power: int = 0
    box_count: int = 0
    specialized: int = 0
    quad: int = 0
    expansion: int = 0
    box_evo: bool = False
    box_quad_evo: bool = False
    special: dict = field(default_factory=dict)
    nature: dict = field(default_factory=dict)
    panda_chill: bool = False
    mine_blades: bool = False
    coop_fert_mult: float = 1.0
    other_mult: float = 1.0        # Forest Management x quest twig bonus x active Nest-material fish
    respawn_mult: float = 1.0      # active tree-respawn fish
    panda_away: bool = False       # the Red Panda chops while you're on another map
    evo: int = 0

    @classmethod
    def from_save(cls, save: dict) -> "Nest":
        n = save.get("nest") or {}
        cult = n.get("cultivation") or {}
        boxes = cult.get("treeBoxes") or []
        main = [b for b in boxes if int(b.get("slotIndex", 0)) < BOXES]
        up = n.get("upgrades") or {}
        evo = int(save.get("evolutionCount") or 0)
        tier = int(_n(n.get("tier")))
        coop_lv = int(_n(((n.get("cooperation") or {}).get("levels") or {}).get("fertilizer")))
        coop = [1, 1.25, 1.5, 1.8, 2.1, 2.5][min(5, coop_lv)] if evo >= 5 and tier >= 2 else 1
        panda = save.get("redPanda") or {}
        import carpentry_model as cpm      # local: these import a lot (and carpentry_model uses this module)
        import fishing_model as fm
        import parrot_model as pm
        su = fm.Setup.from_save(save)
        forestry = int(_n((((n.get("carpentry") or {}).get("production") or {}).get("upgrades") or {}).get("forestry")))
        other = (cpm.forestry_mult(forestry) * (1 + pm._quest_bonus(save).get("twig_gain_mult", 0))
                 * fm.active_buff_mult(su, "nest_material_mult"))
        return cls(
            unlocked=bool(n.get("unlocked", True)), tier=tier,
            twigs=_n((n.get("resources") or {}).get("twigs")),
            tier_progress=_n((n.get("forest") or {}).get("tierTwigsProgress")),
            twig_value=int(_n(up.get("n_twig_value"))), peck_rate=int(_n(up.get("n_peck_rate"))),
            peck_power=int(_n(up.get("n_peck_power"))),
            box_count=int(_n(cult.get("treeBoxCount")) or len(boxes)),
            specialized=sum(1 for b in main if b.get("specialized")),
            quad=sum(1 for b in main if len(b.get("extraTrees") or []) >= 2),
            expansion=sum(1 for b in boxes if BOXES <= int(b.get("slotIndex", 0)) < BOXES + EXPANSION_BOXES),
            box_evo=bool(cult.get("treeBoxEvolution")), box_quad_evo=bool(cult.get("treeBoxQuadEvolution")),
            special=dict(cult.get("specialUpgrades") or {}), nature=dict(n.get("nature") or {}),
            panda_chill=bool(panda.get("introSeen")) and panda.get("mode") == "chill",
            mine_blades=_n((save.get("sunflowerUpgrades") or {}).get("d_mine_nest_blades")) > 0,
            coop_fert_mult=coop, evo=evo, other_mult=other,
            respawn_mult=fm.active_buff_mult(su, "nest_tree_respawn_speed_mult"),
            panda_away=bool(panda.get("introSeen")) and panda.get("mode") == "assist" and tier >= 1)

    def copy(self, **kw) -> "Nest":
        d = dict(self.__dict__)
        d["special"], d["nature"] = dict(self.special), dict(self.nature)
        d.update(kw)
        return Nest(**d)

    # ---------------------------------------------------------------- rates
    def resource_mult(self) -> float:
        m = TIER_MULT[min(self.tier, len(TIER_MULT) - 1)]
        m *= 2 if self.special.get("wateringWell") else 1
        m *= 1.25 if self.nature.get("hedges") else 1
        m *= 1.5 if self.panda_chill else 1
        return m * self.coop_fert_mult * self.other_mult

    def twigs_per_hit(self) -> float:
        return max(0.1, (1 + 0.2 * self.twig_value) * self.resource_mult())

    def _base_chop(self) -> float:
        return 2.5 * 1.2 ** self.tier * (1.25 if self.mine_blades else 1)

    def birb_damage(self) -> float:
        hits = self._base_chop() + 0.2 * self.peck_rate * (1.25 if self.mine_blades else 1)
        return hits * (1 + self.peck_power)

    def panda_hits(self) -> float:
        return self._base_chop() * (1.5 if self.nature.get("paths") else 1)

    def tree_supply(self) -> float:
        hp = 24 if self.special.get("specializedFertilizer") else 12
        growth = 40 if self.special.get("fertilizer") else 60
        main = self.quad * 4 + (self.specialized - self.quad) * 2 + (min(self.box_count, BOXES) - self.specialized)
        trees = main + 4 * self.expansion
        return 12 / 30 * self.respawn_mult + hp * trees / (growth + 3 / self.respawn_mult)

    def _glade(self) -> float:
        return 1.2 if self.nature.get("glade") else 1.0

    def active_rate(self) -> float:
        """Twigs/s while you are in the Nest (Birb chopping)."""
        return min(self.birb_damage(), self.tree_supply()) * self.twigs_per_hit() * self._glade()

    def background_rate(self) -> float:
        """Twigs/s from the Red Panda while you are elsewhere."""
        return 0.55 * min(self.panda_hits(), self.tree_supply()) * self.twigs_per_hit() * self._glade()

    def income_rate(self) -> float:
        """Twigs/s to plan with. You're nearly always on another map, so it's the Red Panda's background income; your own
        chopping only counts while the Red Panda can't work without you (not met, chilling, or Nest I)."""
        return self.background_rate() if self.panda_away else self.active_rate()

    def bottleneck(self) -> str:
        """What limits income_rate()."""
        if self.panda_away:
            return "the Red Panda's chopping speed" if self.panda_hits() < self.tree_supply() else "tree regrowth"
        return "chopping speed" if self.birb_damage() < self.tree_supply() else "tree regrowth"

    # ------------------------------------------------------------- shop
    def shop(self) -> list[dict]:
        """Next purchase of each Nest shop line that is visible to you, with the state after buying it."""
        out = []
        if not self.unlocked:
            return out
        if self.twig_value < TWIG_VALUE_MAX:
            out.append(dict(key="twig_value", name="Twig Value", level=self.twig_value + 1, currency="twigs",
                            cost=twig_value_cost(self.twig_value), after=self.copy(twig_value=self.twig_value + 1),
                            check={"kind": "nest_at_least", "path": ["upgrades", "n_twig_value"], "value": self.twig_value + 1}))
        if self.special.get("fertilizer") and self.peck_rate < PECK_RATE_MAX:
            out.append(dict(key="peck_rate", name="Peck Rate", level=self.peck_rate + 1, currency="twigs",
                            cost=peck_rate_cost(self.peck_rate), after=self.copy(peck_rate=self.peck_rate + 1),
                            check={"kind": "nest_at_least", "path": ["upgrades", "n_peck_rate"], "value": self.peck_rate + 1}))
        if self.peck_rate >= 10 and self.peck_power < PECK_POWER_MAX:
            out.append(dict(key="peck_power", name="Peck Power", level=self.peck_power + 1, currency="twigs",
                            cost=peck_power_cost(self.peck_power), after=self.copy(peck_power=self.peck_power + 1),
                            check={"kind": "nest_at_least", "path": ["upgrades", "n_peck_power"], "value": self.peck_power + 1}))
        # tree boxes (game Y4)
        if self.box_count < BOXES:
            out.append(dict(key="box", name="Tree Planting", level=self.box_count + 1, currency="twigs",
                            cost=box_cost(self.box_count), after=self.copy(box_count=self.box_count + 1),
                            check={"kind": "nest_at_least", "path": ["cultivation", "treeBoxCount"], "value": self.box_count + 1}))
        elif not self.box_evo:
            out.append(dict(key="box_evo", name="Unlock Double Planting", level=1, currency="goldenFeathers",
                            cost=1e9, after=self.copy(box_evo=True),
                            check={"kind": "nest_flag", "path": ["cultivation", "treeBoxEvolution"]}))
        elif self.specialized < BOXES:
            out.append(dict(key="specialize", name="Double Planting", level=self.specialized + 1, currency="twigs",
                            cost=specialize_cost(self.specialized), after=self.copy(specialized=self.specialized + 1),
                            check={"kind": "nest_boxes", "what": "specialized", "value": self.specialized + 1}))
        elif not self.box_quad_evo:
            if self.tier + 1 >= 2:
                out.append(dict(key="box_quad_evo", name="Unlock Quad Planting", level=1, currency="goldenFeathers",
                                cost=1e12, after=self.copy(box_quad_evo=True),
                                check={"kind": "nest_flag", "path": ["cultivation", "treeBoxQuadEvolution"]}))
        elif self.quad < BOXES:
            out.append(dict(key="quad", name="Quad Planting", level=self.quad + 1, currency="twigs",
                            cost=quad_cost(self.quad), after=self.copy(quad=self.quad + 1),
                            check={"kind": "nest_boxes", "what": "quad", "value": self.quad + 1}))
        if (self.quad >= BOXES or self.expansion > 0) and self.expansion < EXPANSION_BOXES:
            out.append(dict(key="expansion", name="Grove Expansion", level=self.expansion + 1, currency="twigs",
                            cost=expansion_cost(self.expansion), after=self.copy(expansion=self.expansion + 1),
                            check={"kind": "nest_boxes", "what": "expansion", "value": self.expansion + 1}))
        # nature (needs Nest III at Evo 5)
        if self.tier >= 2 and self.evo >= 5:
            for key, (name, cur, cost, desc) in NATURE.items():
                if self.nature.get(key):
                    continue
                par = NATURE_PARENT.get(key)
                lock = f"needs {NATURE[par][0]}" if par and not self.nature.get(par) else None
                nat = dict(self.nature)
                nat[key] = True
                out.append(dict(key=key, name=name, level=1, currency=cur, cost=cost, desc=desc, lock=lock,
                                after=self.copy(nature=nat), check={"kind": "nest_flag", "path": ["nature", key]}))
        return out


def greedy_plan(nest: Nest, budget: float | None = None, max_steps: int = 2000) -> list[dict]:
    """Spend twigs greedily on whatever adds the most twigs/s per twig (income_rate: the Red Panda's while
    you're away). Returns the purchases in order."""
    budget = nest.twigs if budget is None else budget
    cur, plan = nest, []
    for _ in range(max_steps):
        best = None
        for o in cur.shop():
            if o["currency"] != "twigs" or o.get("lock") or o["cost"] > budget:
                continue
            gain = o["after"].income_rate() - cur.income_rate()
            if gain <= 0:
                continue
            eff = gain / o["cost"]
            if best is None or eff > best[0]:
                best = (eff, o, gain)
        if not best:
            break
        _, o, gain = best
        budget -= o["cost"]
        plan.append({**o, "gain": gain})
        cur = o["after"]
    return plan
