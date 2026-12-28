"""Parrot power vs Expedition enemies, and how long grinding takes to get strong enough.

From game-D_StoraD.js:
- Parrot max HP = (100 + HP skill) x mults, damage = (100 + Damage skill) x mults, regen = Regen skill.
  1 SP = 1 skill point. Parrot LEVEL gives no stats. A Parrot Rebirb resets level, XP and skills to 0 (SP x2 / x4 / x8 after).
- Enemy health = depth band (how deep into the floor you are, 5 bands) x floor multiplier (F2 x1200, F3 x250k ...)
  x type factor; bosses x8.8 x 2.756^(floor-1); elites x5.5. Enemy attack ~= its health / 25 (bosses x1.12).
- SP per kill grows with enemy health: max(3, round(16.61 log10 H - 23.23)) x (H/120)^0.14 (plus band minimums).

- Equipment (Parrot Forge) multiplies directly: damage x Beak, max HP x Armor, regen x Aura (common lvl 1 Beak = x0.1!).
- Regen is halved while in combat. Equipped artifacts add % stats (+12% of their stats per infusion level).

Model (assumption, not in the code): both sides hit about once per second. The Parrot wins a duel against health H if
    (H/25 - R) x H/D <= maxHP      (H/25 x 1.12 for bosses; R = in-combat regen)
which gives the closed form in max_beatable(). New SP is split across HP/Damage/Regen to maximize that.
SP income is calibrated to the game's own measured SP/min (questMerchant.flockFarmSamples).
"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import expedition_model as em

BANDS = {  # floor: [(min,max) x5] from getDepthHealthBand
    1: [(18, 36), (360, 540), (1800, 2400), (9e3, 1e4), (45e3, 6e4)],
    2: [(18, 36), (100, 160), (430, 560), (1200, 1800), (4500, 6e3)],
    3: [(13, 17), (140, 220), (900, 1300), (4500, 7e3), (22e3, 3e4)],
    4: [(6, 12), (48, 84), (360, 600), (1800, 2800), (4600, 6200)],
    5: [(18, 36), (80, 120), (280, 420), (1e3, 1500), (3500, 5200)],
    6: [(18, 36), (88, 112), (260, 380), (800, 1200), (2400, 3600)],
}
BOSS_NAME = {f[0]: f[3] for f in em.FLOORS}


def boss_ref(floor_or_name) -> str:
    """'the Cobra', 'The Archivist' (names that already start with 'The' don't get a second one)."""
    nm = BOSS_NAME.get(floor_or_name, f"floor {floor_or_name} boss") if isinstance(floor_or_name, int) else str(floor_or_name)
    return nm if nm.startswith("The ") else f"the {nm}"


def floor_mult(f: int) -> float:
    return em.HP_MULT.get(f, 1)


def band_health(f: int, b: int) -> float:
    lo, hi = BANDS.get(f, BANDS[6])[b]
    return (lo + hi) / 2 * floor_mult(f)


def boss_health(f: int) -> float:
    return band_health(f, 4) * 8.8 * 2.756 ** (f - 1)




def sp_per_kill_raw(h: float) -> float:
    n = 3 if h <= 60 else max(3, round(16.61 * math.log10(h) - 23.23))
    r = 1 if h <= 120 else (h / 120) ** 0.14
    return max(3, round(n * r))


EQUIP = {  # multiplier tables by slot / rarity / level 1-5 (maps chunk Jo / qo)
    "beak": {"common": [.1, .325, .55, .775, 1], "uncommon": [1, 2, 3, 4, 5], "rare": [5, 8, 12, 17, 25],
             "epic": [25, 40, 60, 85, 120], "legendary": [150, 190, 255, 340, 430]},
    "armor": {"common": [1, 2, 3, 4, 5], "uncommon": [5, 7.5, 10, 12.5, 15], "rare": [15, 22, 32, 45, 65],
              "epic": [65, 100, 150, 220, 320], "legendary": [400, 520, 720, 1e3, 1320]},
}
EQUIP["aura"] = EQUIP["beak"]
COMBAT_REGEN = 0.5          # regen is halved while in combat
ALLOCS = [(a / 10, b / 10, (10 - a - b) / 10) for a in range(11) for b in range(11 - a)]  # (hp, dmg, regen) shares


RARITY = ["common", "uncommon", "rare", "epic", "legendary"]
LEVEL_COST = [10, 100, 500, 1000]  # same-rarity aura for gear level 1->2 ... 4->5
AURA_RATIO = 50                    # forge converts 50 aura -> 1 aura of the next rarity
INFUSE_COST = {"common": [10, 25, 50], "uncommon": [10, 25, 50, 75, 100], "rare": [25, 50, 100, 150, 250, 350, 500],
               "epic": [50, 100, 150, 250, 400, 600, 850, 1200, 1600, 2200],
               "legendary": [100, 150, 250, 400, 600, 850, 1200, 1600, 2200, 3e3, 4e3, 5500, 7500, 1e4, 15e3]}
FUSE_COST = {"common": 50, "uncommon": 100, "rare": 200, "epic": 500}


def aura_name(r: str) -> str:
    return "Spirit Aura" if r == "common" else f"{r.capitalize()} Spirit Aura"


def aura_held(save: dict) -> dict:
    """{rarity: count} of Spirit Aura in the Parrot's inventory."""
    names = {aura_name(r): r for r in RARITY}
    out = {r: 0 for r in RARITY}
    for it in (save.get("parrot") or {}).get("artifactInventory") or []:
        r = names.get(it.get("name"))
        if r:
            out[r] += int(it.get("count") or 1)
    return out


def common_equiv(held: dict, upto: str = "legendary") -> float:
    """Value of aura at or below a rarity, in common Spirit Aura (50:1 per tier)."""
    return sum(held.get(r, 0) * AURA_RATIO ** i for i, r in enumerate(RARITY[:RARITY.index(upto) + 1]))


def convertible(held: dict, rarity: str) -> int:
    """How many aura of `rarity` you could make by converting all lower aura."""
    i = RARITY.index(rarity)
    return int(common_equiv(held, RARITY[i - 1]) // AURA_RATIO ** i) if i > 0 else 0


def aura_common_equiv(save: dict) -> float:
    return common_equiv(aura_held(save))


def forge_unlocked(save: dict, GD: dict) -> bool:
    """Game isParrotForgeUnlocked: sacrifice milestone I reached AND (any gear upgraded OR >= 10 Spirit Aura)."""
    par = save.get("parrot") or {}
    if not par.get("unlocked"):
        return False
    sac = (save.get("__expeditionPersistent") or {}).get("sacrifice") or {}
    ms = GD.get("sacrificeMilestones") or [{"threshold": 100}]
    if float(sac.get("skillPointsSacrificed") or 0) < ms[0]["threshold"]:
        return False
    eq = par.get("equipmentUpgrades") or {}
    upgraded = any((v or {}).get("rarity", "common") != "common" or int((v or {}).get("level") or 1) > 1 for v in eq.values())
    return upgraded or aura_held(save)["common"] >= 10


def temper_mult(n: int) -> float:
    """Gear multiplier from Mine Temper levels (main Ra): x1.25 for Temper I-III, then Eternal Temper adds
    +1% per level plus +1% every 3rd level. Only counts on Legendary gear."""
    n = max(0, int(n or 0))
    if n <= 3:
        return 1.25 ** n
    t = n - 3
    return 1.25 ** 3 * (1 + .01 * (t + t // 3))


def temper_levels(save: dict) -> dict:
    refs = (((save.get("mine") or {}).get("expeditionCycle") or {}).get("refinements") or {})
    return {s_: int(refs.get(s_) or 0) for s_ in ("beak", "armor", "aura")}


def equip_mult(slot: str, rarity: str, level: int) -> float:
    t = EQUIP[slot].get(rarity, EQUIP[slot]["common"])
    return float(t[max(1, min(5, level)) - 1])


TREND_REACH = 1000.0   # measured SP-growth trend is trusted up to 1000x the largest SP total it was fitted on
COMBAT_SHARE, KILL_SPEED_CAP = 0.75, 6.0   # assumption: share of a kill spent hitting; max kill-rate gain
KILL_TIME = {False: 30.0, True: 120.0}   # assumption: a fight longer than this isn't practical (normal / boss)


def max_beatable(d: float, hp: float, regen: float, boss: bool = False) -> float:
    """Largest enemy health the Parrot beats in a duel (enemy hits health/25 per second, x1.12 for bosses).
    Solves (H/c - R) * H/D = HP for H, with c = 25/k; capped at KILL_TIME seconds of damage so huge
    regen alone (an endless fight) doesn't count as a win."""
    k = 1.12 if boss else 1.0
    c = 25 / k
    return min(c / 2 * (regen + math.sqrt(regen * regen + 4 * hp * d / c)), d * KILL_TIME[boss])


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


class Parrot:
    def __init__(self, save: dict, artifacts: dict | None = None):
        p = save.get("parrot") or {}
        sk = p.get("skills") or {}
        self.hp_sk, self.dmg_sk, self.regen_sk = float(sk.get("hp") or 0), float(sk.get("damage") or 0), float(sk.get("lifeRegen") or 0)
        self.unspent = float(p.get("skillPoints") or 0)
        self.level = int(p.get("level") or 1)
        self.rebirbs = em.parrot_rebirbs(save)
        self.highest = em.highest_floor(save)
        su = save.get("sunflowerUpgrades") or {}
        qmb = _quest_bonus(save)
        eq = p.get("equipmentUpgrades") or {}
        self.equip = {s_: (str((eq.get(s_) or {}).get("rarity") or "common"), int((eq.get(s_) or {}).get("level") or 1))
                      for s_ in ("beak", "armor", "aura")}
        self.temper = temper_levels(save)   # Mine Temper (game expeditionCycle.refinements), legendary gear only
        self.awake = relics_awakened(save)
        self.art = _artifact_bonus(p, artifacts, max(1, em.highest_floor(save)), self.awake)
        self._su, self._qmb = su, qmb
        self.mkt = market_buffs(save)     # active Fish Market contract buffs (timed), game getFishMarketParrotBuffBonus
        self._set_bases()
        self.farm = em.farm_rates(save)
        self.trend: tuple | None = None   # (a, alpha, total SP now, max total seen): measured SP/min = e^a * total^alpha
        self.measured_spm: float | None = None   # real SP/min from save history (set by the app); overrides a low model
        self._cache: dict = {}

    def _set_bases(self) -> None:
        su, qmb, mk = self._su, self._qmb, self.mkt
        # game: damageMult / hpMult = quest bonus + market buff (+ ...), regen = market buff only
        self._b_dmg = (1 + .1 * (su.get("d_spirit_scouting") or 0)) * (1 + qmb.get("expedition_damage_mult", 0)
                                                                     + mk.get("expedition_damage_mult", 0))
        self._b_hp = (1 + .1 * (su.get("d_spirit_shell") or 0)) * (1 + qmb.get("expedition_hp_mult", 0)
                                                                 + mk.get("expedition_hp_mult", 0))
        self._b_regen = (1 + .1 * (su.get("d_desert_oasis_recovery") or 0)) * (1 + mk.get("expedition_life_regen_mult", 0))

    def with_market(self, extra: dict[str, float]) -> "Parrot":
        """Copy with extra Fish Market buffs active (values add per type, like stacked contract buffs)."""
        q = copy.copy(self)
        q._cache = {}
        q.mkt = {k: self.mkt.get(k, 0) + extra.get(k, 0) for k in set(self.mkt) | set(extra)}
        q._set_bases()
        return q

    m_dmg = property(lambda self: self._b_dmg * (1 + self.art["damage"]))
    m_hp = property(lambda self: self._b_hp * (1 + self.art["maxHealth"]))
    m_regen = property(lambda self: self._b_regen * (1 + self.art["lifeRegenMult"]))

    def variant(self, equip: dict | None = None, parrot: dict | None = None, artifacts: dict | None = None,
                temper: dict | None = None) -> "Parrot":
        """Copy with different gear levels, Temper levels and/or artifacts (parrot = modified save['parrot'])."""
        q = copy.copy(self)
        q._cache = {}
        if equip:
            q.equip = {**self.equip, **equip}
        if temper:
            q.temper = {**self.temper, **temper}
        if parrot is not None:
            q.art = _artifact_bonus(parrot, artifacts, max(1, self.highest), self.awake)
        return q

    def eq_mult(self, slot: str, override: tuple[str, int] | None = None) -> float:
        r, lv = override or self.equip[slot]
        return equip_mult(slot, r, lv) * (temper_mult(self.temper.get(slot, 0)) if r == "legendary" else 1)

    # --- stats
    def raw(self, hp: float, dmg: float, regen: float, equip: dict | None = None) -> tuple[float, float, float]:
        e = {**self.equip, **(equip or {})}
        d = (100 + dmg) * self.eq_mult("beak", e["beak"]) * self.m_dmg \
            * (1 + self.art.get("attackSpeed", 0)) * self.art.get("dmg_x", 1)
        h = (100 + hp + self.art["maxHealthAdd"]) * self.eq_mult("armor", e["armor"]) * self.m_hp
        r = (regen + self.art["lifeRegenAdd"]) * self.eq_mult("aura", e["aura"]) * self.m_regen \
            * self.art.get("regen_factor", COMBAT_REGEN) * self.art.get("regen_x", 1)
        return d, h, r

    def best(self, extra_sp: float = 0, boss: bool = False, equip: dict | None = None) -> tuple[float, tuple]:
        """(max beatable health, allocation) after spending unspent + extra SP in the best split."""
        key = (round(extra_sp), boss, tuple(sorted((equip or {}).items())))
        if key in self._cache:
            return self._cache[key]
        pool = self.unspent + extra_sp
        # hot loop (100k+ calls per artifact plan): raw() and max_beatable() inlined with the constant factors taken out,
        # multiplied in the same order so the results are bit-identical
        e, art = {**self.equip, **(equip or {})}, self.art
        d1, d2, d3, d4 = self.eq_mult("beak", e["beak"]), self.m_dmg, 1 + art.get("attackSpeed", 0), art.get("dmg_x", 1)
        h1, h2, h_add = self.eq_mult("armor", e["armor"]), self.m_hp, art["maxHealthAdd"]
        r1, r2, r_add = self.eq_mult("aura", e["aura"]), self.m_regen, art["lifeRegenAdd"]
        r3, r4 = art.get("regen_factor", COMBAT_REGEN), art.get("regen_x", 1)
        hp0, dmg0, reg0, sqrt = self.hp_sk, self.dmg_sk, self.regen_sk, math.sqrt
        c = 25 / (1.12 if boss else 1.0)
        c2, t_max = c / 2, KILL_TIME[boss]
        top, alloc = -1.0, (0, 0, 0)
        for a in ALLOCS:
            d = (100 + (dmg0 + a[1] * pool)) * d1 * d2 * d3 * d4
            h = (100 + (hp0 + a[0] * pool) + h_add) * h1 * h2
            r = ((reg0 + a[2] * pool) + r_add) * r1 * r2 * r3 * r4
            m, cap = c2 * (r + sqrt(r * r + 4 * h * d / c)), d * t_max
            if cap < m:
                m = cap
            if m > top:
                top, alloc = m, a
        best = (top, alloc)
        self._cache[key] = best
        return best

    def stats(self, extra_sp: float = 0) -> tuple[float, float, float]:
        _, a = self.best(extra_sp)
        pool = self.unspent + extra_sp
        return self.raw(self.hp_sk + a[0] * pool, self.dmg_sk + a[1] * pool, self.regen_sk + a[2] * pool)

    def farmable_health(self, extra_sp: float = 0) -> float:
        return self.best(extra_sp)[0]

    def best_farm(self, extra_sp: float = 0) -> tuple[int, int, float]:
        """Deepest (floor, band, health) you can safely farm, among floors you've reached."""
        hmax = self.farmable_health(extra_sp)
        best = (1, 0, band_health(1, 0))
        for f in range(1, max(1, self.highest) + 1):
            for b in range(5):
                h = band_health(f, b)
                if h <= hmax and h > best[2]:
                    best = (f, b, h)
        return best

    def sp_needed(self, target_h: float, boss: bool = False) -> float:
        """Extra SP (beyond unspent) to beat an enemy with health target_h."""
        if self.best(0, boss)[0] >= target_h:
            return 0.0
        lo, hi = 0.0, 1.0
        while self.best(hi, boss)[0] < target_h:
            hi *= 2
            if hi > 1e40:
                return math.inf
        for _ in range(60):
            mid = (lo + hi) / 2
            if self.best(mid, boss)[0] >= target_h:
                hi = mid
            else:
                lo = mid
        return hi

    # --- income
    def calibration(self) -> float:
        """Measured SP/kill on the floor you farm now / model SP/kill at your current farmable band."""
        f, b, h = self.best_farm()
        s = self.farm.get(f) or {}
        kpm, spm = float(s.get("killsPerMinute") or 0), float(s.get("spPerMinute") or 0)
        model = sp_per_kill_raw(h)
        if kpm > 0 and spm > 0 and model > 0:
            k = max(0.5, min(50.0, spm / kpm / model))
        else:
            k = float(2 ** min(self.rebirbs, 3))
        # your real income beats the model (you farm deeper / stronger enemies as you upgrade): scale up to it
        base = self.kills_per_min(f) * model
        if self.measured_spm and base > 0:
            k = max(k, self.measured_spm / base)
        return k

    def kills_per_min(self, f: int) -> float:
        s = self.farm.get(f) or {}
        k = float(s.get("killsPerMinute") or 0)
        if k > 0:
            return k
        ks = [float(v.get("killsPerMinute") or 0) for v in self.farm.values() if v.get("killsPerMinute")]
        return sum(ks) / len(ks) if ks else 15.0

    def kill_speed(self, extra_sp: float, h: float) -> float:
        """Kill-rate factor vs what you measure now. Kills are damage-bound (deep enemies take many hits): assume
        ~75% of each kill's time is spent hitting, scaling with enemy health / damage; the rest (travel) is fixed.
        Capped at x6 (travel / spawn limits)."""
        f0, b0, h0 = self.best_farm(0)
        d0, d = self.stats(0)[0], self.stats(extra_sp)[0]
        if d0 <= 0 or d <= 0:
            return 1.0
        r = (h / d) / (h0 / d0)
        return max(0.2, min(KILL_SPEED_CAP, 1 / (1 - COMBAT_SHARE + COMBAT_SHARE * r)))

    def sp_per_min(self, extra_sp: float = 0, k: float | None = None) -> float:
        k = self.calibration() if k is None else k
        f, b, h = self.best_farm(extra_sp)
        model = self.kills_per_min(f) * self.kill_speed(extra_sp, h) * sp_per_kill_raw(h) * k
        if self.trend:
            a, al, t0, tmax = self.trend
            t = min(t0 + extra_sp, max(t0, tmax) * TREND_REACH)     # don't extrapolate the trend forever
            model = max(model, math.exp(a) * t ** al)
        return model

    def hours_to(self, target_h: float, boss: bool = False, max_h: float = 500) -> float:
        """Grinding hours (always farming the deepest safe band) until the Parrot beats target_h."""
        key = ("h", round(target_h), boss)
        if key in self._cache:
            return self._cache[key]
        need = self.sp_needed(target_h, boss)
        if need <= 0 or need == math.inf:
            self._cache[key] = 0.0 if need <= 0 else math.inf
            return self._cache[key]
        k = self.calibration()
        got, t = 0.0, 0.0
        while got < need:
            step = min(1800.0, max(60.0, t / 30))
            rate = self.sp_per_min(got, k) / 60
            if rate <= 0:
                t = math.inf
                break
            got += rate * step
            t += step
            if t > max_h * 3600:
                t = math.inf
                break
        self._cache[key] = t / 3600
        return self._cache[key]


ART_PATH = Path(__file__).parent / "data/artifacts.json"


def load_artifacts() -> dict:
    try:
        return json.loads(ART_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def artifact_by_name(arts: dict) -> dict:
    return {a["name"]: {**a, "id": k} for k, a in arts.items()}


# Artifact effects (game ArtifactManager.calculateParrotBonuses + main Dm constants). Max 2 copies of an artifact count;
# effect power per copy = 1 + 0.04 x infusion, stats x (1 + 0.12 x infusion); effects use the 2 strongest copies.
# Duel (boss / toughest-enemy) values for the conditional effects are time-averaged assumptions, marked "~":
#   Relentless Hunter focused_assault   +4% dmg per hit, 7 hits (full stacks held in a duel)
#   Blood Beak redline_fury             +24%/+12% dmg, ramps 70% -> 20% HP  (~45% of it on average while HP drains)
#   Predator Instinct opening_strike    +45%/+22.5% dmg while the target is >= 85% HP (first 15% of its HP)
#   Echo Shell resonant_recovery        +50%/+25% regen, ramps 60% -> 20% HP (~40% on average)
#   Venom Tart splitter_haste           +30% attack speed for 3 s after every 5th hit (~60% uptime)
#   Divine Symbol combat_regen_relief   in-combat regen penalty (x0.5) reduced by 20% per power
#   Depth Chronicle scale_per_floor     +8% (+12% with 2) dmg and HP per floor past 1, in a run
#   Mythic Ledger scale_per_artifact    +8% (+12% with 2) dmg per other equipped artifact
#   Storm Locket storm_chain / Lone Strider hunter_momentum only help vs other enemies / after kills: 0 in a duel.
EFFECT_DUEL = {"focused_assault", "redline_fury", "opening_strike", "resonant_recovery", "splitter_haste_5th_3s",
               "combat_regen_relief_10", "scale_per_floor", "scale_per_artifact"}


# Mythic relics (one at a time, in their own slot). Their stats multiply the summed artifact bonuses instead of adding to
# them (game pMe): x(1 + stat x (1 + 0.12 x infusion) x 2 once Mythic Sacrifice III awakens them). Awakening doesn't double
# their effect, which stacks with the matching artifact's (2 strongest copies count).
RELICS = {
    "Heart of the Veil": {"name": "Heart of the Veil", "rarity": "mythic", "effect": "storm_chain", "stats": {},
                          "relic": {"damage": .75, "attackSpeed": .15}},
    "Watcher's Oath": {"name": "Watcher's Oath", "rarity": "mythic", "effect": "resonant_recovery", "stats": {},
                       "relic": {"maxHealth": 1.0, "lifeRegenMult": 1.0}},
}


def relics_awakened(save: dict) -> bool:
    return _num(((save.get("expedition") or {}).get("mythicSacrifice") or {}).get("level")) >= 3


def relic_item(name: str, infusion: int, awake: bool) -> tuple:
    """A relic as an (artifact, infusion) set item."""
    return {**RELICS[name], "awake": awake}, int(infusion or 0)


def relic_mult(items: list) -> dict:
    """{stat: multiplier} of the relic in a set (empty without one)."""
    for a, inf in items:
        if a and a.get("relic"):
            m = (1 + .12 * int(inf or 0)) * (2 if a.get("awake") else 1)
            return {k: 1 + v * m for k, v in a["relic"].items()}
    return {}


def equipped_relic(p: dict, awake: bool) -> list:
    """[the relic in the relic slot], or []."""
    for it in p.get("artifactInventory") or []:
        if p.get("relicSlot") and it.get("instanceId") == p["relicSlot"] and it.get("name") in RELICS:
            return [relic_item(it["name"], it.get("infusionLevel") or 0, awake)]
    return []


def _eff_key(eid: str | None) -> str | None:
    if not eid:
        return None
    for k in ("splitter_haste", "hunter_momentum", "combat_regen_relief", "loot_aura_chance"):
        if eid.startswith(k):
            return k
    return eid


def artifact_set_bonus(items: list, floor: int = 1) -> dict:
    """Bonuses of an equipped set. items = [(artifact dict, infusion level), ...]; copies past 2 are ignored.
    A relic (relic_item) in the set multiplies the total."""
    out = {"damage": 0.0, "maxHealth": 0.0, "lifeRegenMult": 0.0, "maxHealthAdd": 0.0, "lifeRegenAdd": 0.0,
           "attackSpeed": 0.0, "dmg_x": 1.0, "regen_x": 1.0, "regen_factor": COMBAT_REGEN, "sp_mult": 1.0}
    copies: dict = {}
    powers: dict = {}
    kept = 0
    for a, inf in items:
        if not a:
            continue
        copies[a["name"]] = copies.get(a["name"], 0) + 1
        if copies[a["name"]] > 2:
            continue
        kept += 1
        m = 1 + 0.12 * int(inf or 0)
        st = a.get("stats") or {}
        out["damage"] += st.get("damage", 0) * m
        out["maxHealth"] += st.get("maxHealth", 0) * m
        out["lifeRegenMult"] += st.get("lifeRegenMult", 0) * m
        out["maxHealthAdd"] += st.get("maxHealthAdd", 0) * m
        out["lifeRegenAdd"] += st.get("lifeRegen", 0) * m
        out["attackSpeed"] += st.get("attackSpeed", 0) * m
        k = _eff_key(a.get("effect"))
        if k:
            powers.setdefault(k, []).append(1 + 0.04 * int(inf or 0))
    pw = {k: (sorted(v, reverse=True) + [0, 0])[:2] for k, v in powers.items()}
    n = {k: min(2, len(v)) for k, v in powers.items()}
    if "scale_per_floor" in pw:
        b = (.08 + (.04 if n["scale_per_floor"] >= 2 else 0)) * max(0, floor - 1)
        out["damage"] += b
        out["maxHealth"] += b
    if "scale_per_artifact" in pw:
        c = n["scale_per_artifact"]
        out["damage"] += max(0, kept - c) * (.08 + (.04 if c >= 2 else 0))
    for k, m in relic_mult(items).items():
        out[k] = (1 + out[k]) * m - 1
    if "combat_regen_relief" in pw:
        relief = min(1.0, .2 * sum(pw["combat_regen_relief"]))
        out["regen_factor"] = 1 - .5 * (1 - relief)
    if "focused_assault" in pw:
        p1, p2 = pw["focused_assault"]
        out["dmg_x"] *= 1 + 7 * .04 * (p1 + .5 * p2)
    if "redline_fury" in pw:
        p1, p2 = pw["redline_fury"]
        out["dmg_x"] *= 1 + .45 * (.24 * p1 + .12 * p2)
    if "opening_strike" in pw:
        p1, p2 = pw["opening_strike"]
        b = .45 * p1 + .225 * p2
        out["dmg_x"] *= 1 / (.15 / (1 + b) + .85)
    if "resonant_recovery" in pw:
        p1, p2 = pw["resonant_recovery"]
        out["regen_x"] *= 1 + .4 * (.5 * p1 + .25 * p2)
    if "splitter_haste" in pw:
        out["attackSpeed"] += .3 * n["splitter_haste"] * .6
    sp = {"sp_gain_10": .1, "sp_gain_15": .15, "xp_gain_2": .1, "sp_gain_20": .2}
    out["sp_mult"] = (1 + sum(sp.get(a.get("effect"), 0) for a, _ in _capped(items))) \
        * (1 + 2 * (.15 if n.get("sp_triple_jackpot", 0) >= 2 else .1 if n.get("sp_triple_jackpot") else 0))
    return out


def _capped(items: list) -> list:
    seen: dict = {}
    out = []
    for a, inf in items:
        if a:
            seen[a["name"]] = seen.get(a["name"], 0) + 1
            if seen[a["name"]] <= 2:
                out.append((a, inf))
    return out


def equipped_items(p: dict, artifacts: dict | None = None) -> list:
    by_name = artifact_by_name(artifacts if artifacts is not None else load_artifacts())
    inv = {a.get("instanceId"): a for a in p.get("artifactInventory") or []}
    out = []
    for iid in p.get("equippedArtifacts") or []:
        it = inv.get(iid) if iid else None
        a = by_name.get((it or {}).get("name"))
        if a:
            out.append((a, int(it.get("infusionLevel") or 0)))
    return out


def _artifact_bonus(p: dict, artifacts: dict | None, floor: int = 1, awake: bool = False) -> dict:
    """Bonuses from the equipped artifacts and relic (see artifact_set_bonus)."""
    return artifact_set_bonus(equipped_items(p, artifacts) + equipped_relic(p, awake), floor)


def market_buffs(save: dict, now_ms: float | None = None) -> dict[str, float]:
    """Active Fish Market buffs: max(parrot offer, sum of contract buffs) per type (game getActiveParrotBuffBonus)."""
    import time as _t
    m = (save.get("aquarium") or {}).get("market") or {}
    now = _t.time() * 1000 if now_ms is None else now_ms
    out: dict[str, float] = {}
    for k, b in (m.get("activeParrotBuffs") or {}).items():
        if b and float(b.get("expiresAt") or 0) > now:
            out[k] = max(out.get(k, 0), float(b.get("value") or 0))
    for k, lst in (m.get("activeContractBuffs") or {}).items():
        s = sum(float(b.get("value") or 0) for b in (lst if isinstance(lst, list) else [lst])
                if b and float(b.get("expiresAt") or 0) > now)
        out[k] = max(out.get(k, 0), s)
    return out


def _quest_bonus(save: dict) -> dict:
    """Quest Merchant expedition bonuses: additive mains + dailies, times multiplicative mains."""
    try:
        import quest_model as qm
    except ImportError:
        return {}
    m = qm.merchant(save)
    done = set(m.get("mainCompletedQuestIds") or [])
    add: dict[str, float] = dict(qm.daily_bonuses(save))
    mul: dict[str, float] = {}
    for qid, (fam, tgt, stat, val, mult, *_r) in qm.MAIN.items():
        if qid in done:
            if mult:
                mul[stat] = mul.get(stat, 1) * (1 + val)
            else:
                add[stat] = add.get(stat, 0) + val
    return {k: (1 + add.get(k, 0)) * mul.get(k, 1) - 1 for k in set(add) | set(mul)}


def requirement(kind: str, floor: int) -> tuple[float, bool, str]:
    """(enemy health to beat, is boss, description) for an activity."""
    if kind == "boss":
        h = boss_health(floor)
        return h, True, f"{boss_ref(floor)} (~{h:.3g} HP)"
    h = band_health(floor, 0)
    return h, False, f"floor {floor} enemies (~{h:.3g} HP near the entrance)"
