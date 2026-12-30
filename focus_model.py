"""What the player is going for (the page's "Going for" selector) and which fish buffs and Nest hybrid suit each goal.

The save doesn't say what you're playing for, so the page has a selector; birb_goals.generate puts the choice in the save
copy as GOAL_KEY. Every ROLE has a value(): how good a set of buff multipliers is for it. The fish to eat (kit), the fish
worth catching (wish) and the hybrid to breed (pairs) are all ranked with that one number.

Hybrids: only the active one counts, but switching is free, so with the Aquarium's reserve slot and both Fishing Dock slots
(5 in total) you can keep one hybrid per role.
"""
from __future__ import annotations

import math

import breeding_model as bm
import fishing_model as fm
import portal_model as ptm

GOAL_KEY = "_birbcalcGoal"
GOALS = ("popcorn", "expedition", "portal", "fishing")         # selectable; "" = everything
ROLES = GOALS + ("mine",)                                      # roles a hybrid can have
NAME = {"popcorn": "Popcorn", "expedition": "Expedition", "portal": "Portal", "fishing": "Fishing", "mine": "Mine"}

# exponents: what each buff is worth to the role relative to its main buff (assumptions, except where value() simulates)
WEIGHT = {"popcorn": {"popcorn_mult": 1.0, "production_mult": 1.0, "golden_popcorn_mult": .6, "feather_mult": .75, "seed_mult": .5,
                      "echo_popcorn_mult": .5},
          "mine": {"mine_damage_mult": 1.0, "mine_brute_ore_mult": 1.0, "mine_gold_mult": .3}}
FX = {"popcorn": tuple(WEIGHT["popcorn"]), "mine": tuple(WEIGHT["mine"]), "expedition": bm.PARROT_COMBAT,
      "portal": (*ptm.EFFECTS, ptm.GLOBAL), "fishing": ("reel_speed_mult", "xp_mult")}
XP_WEIGHT = .1               # fishing: xp_mult (fishing XP and Moneta) next to fish per hour, which matters most
GOOD_ENOUGH = .6             # a hybrid covers its role at 60% of the gain the best pair would give at legendary
LONG_SHOT_H = 100

# goal categories that go first for each goal
CATS = {"popcorn": {"Popcorn", "Feathers", "Golden Popcorn", "Desert", "Seeds"}, "expedition": {"Expedition"},
        "portal": {"Portal"}, "fishing": {"Fishing", "Aquarium", "Seagull"}}
# contract buff kind (market_model.buff_value) -> how much it helps the goal; unlisted = 1
CONTRACT_FIT = {"popcorn": {"fight": .5, "sp": .5, "fish": .5, "shiny": .5},
                "expedition": {"fight": 2, "sp": 2, "fish": .5, "shiny": .5},
                "portal": {"fight": .1, "sp": .1, "fish": .5, "shiny": .5},
                "fishing": {"fight": .2, "sp": .2, "fish": 1.5, "shiny": 2}}


def goal(save: dict) -> str:
    g = save.get(GOAL_KEY) or ""
    return g if g in GOALS else ""


def shiny_id(fid: str) -> str:
    return fm.base_id(fid) + "__shiny"


class Roles:
    """Buff ranking for one save. power(mults) = strongest boss the Parrot beats with these fish/hybrid multipliers."""

    def __init__(self, save: dict, s: "fm.Setup", power=None):
        self.save, self.s, self.power, self.goal = save, s, power, goal(save)
        self.hybrids = bm.state(save).get("hybrids") or []
        self.active = bm.active_hybrid(save)
        self.slots = bm.capacity(save, fm.aquarium_points(s))
        self.record = ptm.record_mode(save)
        self._pst, self._stage = ptm.state(save), int(ptm.num((save.get("corruption") or {}).get("wastelandMilestones")))
        self._second = bool((save.get("corruption") or {}).get("secondPortalUnlocked"))
        self._memo: dict = {}

    def open(self, role: str) -> bool:
        sv = self.save
        if role == "expedition":
            return self.power is not None and bool((sv.get("parrot") or {}).get("unlocked"))
        if role == "portal":
            return bool((sv.get("expedition") or {}).get("hasFedRefugeMonster"))
        if role == "mine":
            return sv.get("floorOneMineEntranceOpened") is True
        return True

    def order(self) -> list[str]:
        """Roles by importance for the hybrid slots: your goal first; the Parrot last once the Portal is reached."""
        late = ptm.num((self.save.get("corruption") or {}).get("runs")) >= 1
        base = ["popcorn", "portal", "fishing", "expedition", "mine"] if late else ["popcorn", "expedition", "portal", "fishing", "mine"]
        return [r for r in ([self.goal] if self.goal else []) + [r for r in base if r != self.goal] if self.open(r)]

    # ---- how good are these multipliers for the role?
    def value(self, role: str, m: dict) -> float:
        k = (role, *sorted((e, round(v, 5)) for e, v in m.items() if e in FX[role] and v != 1))
        if k not in self._memo:
            self._memo[k] = self._value(role, m)
        return self._memo[k]

    def _value(self, role: str, m: dict) -> float:
        g = lambda e: m.get(e, 1.0)
        if role in WEIGHT:
            return math.exp(sum(w * math.log(max(1e-9, g(e))) for e, w in WEIGHT[role].items()))
        if role == "expedition":
            return self.power({e: v for e, v in m.items() if e in bm.PARROT_COMBAT}) or 1e-9
        if role == "fishing":        # real fish per hour: extra reel speed stops counting at the game's fastest reel
            rm = fm.reel_mult(self.s, fish_ids=[]) * g("reel_speed_mult")
            return fm.cycle_seconds(self.s, rm)["fish_per_hour"] * g("xp_mult") ** XP_WEIGHT
        pop, sp, pk = ptm.halved(g("popcorn_mult") * g(ptm.GLOBAL)), ptm.halved(g("speed_mult")), ptm.halved(g("pickup_mult"))
        if self.record:
            # nothing left to buy with feathers, only time counts. The 2D simulator (tools/portal2_sim.py) ranks sets by reach,
            # move speed x pickup range; popcorn hardly adds time
            return sp * pk * pop ** .02
        return (ptm.run2(self._pst, self._stage, (pop, sp, pk)) if self._second else ptm.run(self._pst, (pop, sp, pk)))["per_hour"] or 1e-9

    # ---- fish buffs
    def mults(self, ids, fresh: bool = False) -> dict[str, float]:
        """Combined multipliers of these eaten fish (they add up per effect; production buffs take the best one).
        fresh: count shinies as just eaten."""
        add: dict[str, float] = {}
        for i in ids:
            f = fm.FISH.get(fm.base_id(i)) or {}
            e0 = f.get("effect")
            if not e0 or e0["value"] == 1:
                continue
            scale = (fm.scaled_buff(self.s, i, assume_fresh_shiny=fresh) - 1) / (e0["value"] - 1)
            for e in (e0, f.get("secondaryEffect")):
                if e:
                    d = (e["value"] - 1) * scale
                    add[e["type"]] = max(add.get(e["type"], 0), d) if e["type"] == ptm.GLOBAL else add.get(e["type"], 0) + d
        return {e: 1 + v for e, v in add.items()}

    def _effs(self, f: dict, role: str) -> list[dict]:
        return [e for e in (f.get("effect"), f.get("secondaryEffect")) if e and e["type"] in FX[role]]

    def _top(self, rows: list[tuple[str, dict]], role: str, n: int = 4) -> list[str]:
        """The n best ids per effect; the rest can't be in a best set."""
        by: dict[str, list] = {}
        for i, f in rows:
            for e in self._effs(f, role):
                by.setdefault(e["type"], []).append((e["value"], i))
        return sorted({i for xs in by.values() for _, i in sorted(xs, reverse=True)[:n]})

    def shinies(self, role: str) -> bool:
        """Shinies are only suggested for eating where a short, strong buff is the point: Portal record attempts."""
        return role == "portal" and self.record

    def owned(self, role: str) -> list[str]:
        rows = []
        for i, n in self.s.inventory.items():
            f = fm.FISH.get(i) or {}
            if not self._effs(f, role):
                continue
            ns = self.s.shiny_inventory.get(i, 0)
            if self.shinies(role) and (ns or shiny_id(i) in self.s.active_fish):
                rows.append((shiny_id(i), f))
            elif n - ns - fm.reserved_count(self.s, i) >= 1:
                rows.append((i, f))
        have = {fm.base_id(i) for i, _ in rows}
        rows += [(i, fm.FISH[fm.base_id(i)]) for i in self.s.active_fish if fm.base_id(i) in fm.FISH and fm.base_id(i) not in have]
        return self._top(rows, role)

    def _best_set(self, role: str, pool: list[str], hybrid: dict) -> tuple[list[str], float]:
        """Greedy, then single swaps until nothing improves."""
        def val(ids):
            m = self.mults(ids, True)
            return self.value(role, {e: m.get(e, 1) * hybrid.get(e, 1) for e in {*m, *hybrid}})
        cur, best = [], val([])
        for _ in range(fm.buff_slots(self.s)):
            v, i = max(((val(cur + [i]), i) for i in pool if i not in cur), default=(0, None))
            if i is None or v <= best * 1.0001:
                break
            cur, best = cur + [i], v
        for _ in range(3):
            v, st = max(((val(t), t) for k in range(len(cur)) for i in pool if i not in cur
                         for t in [cur[:k] + [i] + cur[k + 1:]]), default=(0, None))
            if st is None or v <= best * 1.0001:
                break
            cur, best = st, v
        return cur, best

    def kit(self, role: str) -> dict:
        """The best set you own for the role: fish to eat and hybrid to switch to, against what's active now."""
        k = ("kit", role)
        if k not in self._memo:
            pool = self.owned(role)
            fx = {h["id"]: bm.hybrid_effects(h, fm.FISH) for h in self.hybrids}
            hy, fish, best = None, *self._best_set(role, pool, {})
            for h in sorted(self.hybrids, key=lambda h: h is not self.active):       # ties: keep the active one
                ids, v = self._best_set(role, pool, fx[h["id"]])
                if v > best * 1.0001:
                    hy, fish, best = h, ids, v
            m, ah = self.mults(self.s.active_fish), fx.get((self.active or {}).get("id"), {})
            now = self.value(role, {e: m.get(e, 1) * ah.get(e, 1) for e in {*m, *ah}})
            self._memo[k] = {"fish": fish, "hybrid": hy, "value": best, "now": now, "gain": best / max(now, 1e-9) - 1,
                             "eat": [i for i in fish if i not in self.s.active_fish],
                             "switch": hy is not None and hy is not self.active}
        return self._memo[k]

    def wish(self, role: str, reachable) -> dict | None:
        """A better set including fish you'd have to catch. reachable(id) -> {"hours", ...} or None (can't catch it, or a
        long shot). None when what you own is within 5%."""
        kit = self.kit(role)
        have, sh = set(self.owned(role)), self.shinies(role)
        rows = [(shiny_id(f["id"]) if sh else f["id"], f) for f in fm.GD["fish"] if self._effs(f, role)]
        best_have = {}
        for i in have:
            for e in self._effs(fm.FISH[fm.base_id(i)], role):
                if sh == i.endswith("__shiny"):
                    best_have.setdefault(e["type"], []).append(e["value"])
        n = fm.buff_slots(self.s)
        full = {e: sorted(v)[-n] for e, v in best_have.items() if len(v) >= n}       # already n fish this good
        new = [(i, f) for i, f in rows if i not in have and any(e["value"] > full.get(e["type"], 0) for e in self._effs(f, role))]
        src = {}
        for i in self._top(new, role):
            r = reachable(i)
            if r and r["hours"] <= LONG_SHOT_H:
                src[i] = r
        if not src:
            return None
        hy = bm.hybrid_effects(kit["hybrid"], fm.FISH) if kit["hybrid"] else {}
        fish, v = self._best_set(role, sorted(have | set(src)), hy)
        miss = [i for i in fish if i not in have]
        if not miss or v < kit["value"] * 1.05:
            return None
        return {"fish": fish, "miss": {i: src[i] for i in miss}, "gain": v / kit["value"] - 1, "hours": sum(src[i]["hours"] for i in miss)}

    def keep_shinies(self) -> set[str]:
        """Shiny fish (base ids) whose last copy is worth keeping: the set for Portal record attempts."""
        if not self.record or not self.open("portal"):
            return set()
        return {fm.base_id(i) for i in self.kit("portal")["fish"] if i.endswith("__shiny")
                and self.s.shiny_inventory.get(fm.base_id(i), 0) == 1}

    # ---- hybrids
    def hybrid_gain(self, role: str, fx: dict) -> float:
        """What a hybrid adds to the role on top of the fish you'd eat for it."""
        m = self.mults(self.kit(role)["fish"], True)
        return self.value(role, {e: m.get(e, 1) * fx.get(e, 1) for e in {*m, *fx}}) / self.value(role, m) - 1

    def best_hybrid(self, role: str, hybrids: list[dict] | None = None) -> tuple[dict | None, float]:
        hs = self.hybrids if hybrids is None else hybrids
        g, h = max(((self.hybrid_gain(role, bm.hybrid_effects(h, fm.FISH)), k) for k, h in enumerate(hs)), default=(0, None))
        return (hs[h], g) if h is not None and g > .01 else (None, 0.0)

    def assign(self, hybrids: list[dict] | None = None) -> dict[str, dict]:
        """role -> the hybrid that's best for it, for as many roles as there are slots."""
        out = {}
        for r in self.order():
            h, g = self.best_hybrid(r, hybrids)
            if h and (len({id(x["hybrid"]) for x in out.values()} | {id(h)}) <= self.slots):
                out[r] = {"hybrid": h, "gain": g}
        return out

    def pairs(self, role: str, reserved: dict, extra: list[dict] | None = None, top: int = 3) -> list[dict]:
        """Breedable pairs for the role, best first: average gain over the rarity roll and the dominant-parent coin flip, and
        the gain once FUSED to legendary; ranked by the mean of both."""
        c = [x for x in bm.candidates(self.save, fm.FISH, reserved) + (extra or []) if bm.beff(x["fish"])["type"] in FX[role]
             and not x["id"].endswith("__shiny")]
        by: dict[str, list] = {}
        for x in c:
            by.setdefault(bm.beff(x["fish"])["type"], []).append(x)
        pool = [x for xs in by.values() for x in sorted(xs, key=lambda x: (-bm.beff(x["fish"])["value"], -bm.TIER[x["fish"]["rarity"]]))[:top]]
        out = []
        for i, a in enumerate(pool):
            for b in pool[i + 1:]:
                fa, fb = a["fish"], b["fish"]
                if not bm.can_pair(fa, fb):
                    continue
                odds, ways = bm.odds_for(fa, fb), ((fa, fb), (fb, fa))
                ev = sum(.5 * p / 100 * self.hybrid_gain(role, bm.effect_mults(d, o, r)) for d, o in ways for r, p in odds.items() if p)
                leg, dom = max(((self.hybrid_gain(role, bm.effect_mults(d, o, "legendary")), k) for k, (d, o) in enumerate(ways)))
                out.append({"a": a, "b": b, "odds": odds, "gain": ev, "gain_leg": leg, "dom": ways[dom][0], "rank": (ev + leg) / 2,
                            "legendary_mults": bm.effect_mults(*ways[dom], "legendary"),
                            "moneta": bm.MONETA[fa["rarity"]] + bm.MONETA[fb["rarity"]], "breeds": min(a["count"], b["count"])})
        return sorted(out, key=lambda r: -r["rank"])
