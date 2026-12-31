"""Sparrow + Seagull model, ported from game v0.12.0 (game-D_StoraD.js).

SPARROW
- XP to go from level n to n+1 (_de): 40n for n <= 100, else 40*(100 + (n-100)^2).
- Mitosis: when total XP >= req(count), count doubles (max 16, 32 with the finished Sparrow home), level -> 0.
  Rebirb: at max count and total XP >= req(max): count -> 1, level -> 1, prestige +1.
  req(count) = {1:1e4, 2:1e5, 4:1e6, 8:1e7, >=16: 1e6*count} * milestone mults
  (Mitosis Rhythm x0.8 at 2 "mitoses", Loop Engine x0.85 at 5 rebirbs; milestones need Evolution II+).
  "mitoses" metric = prestige*4 + log2(count).
- Seed feeding (per second): XP = pct * min(seedIncome * xpPerSeed, 0.25 * xpToNext(level));
  seeds spent = XP / xpPerSeed * 0.75 (with Sparrow XP II). So feeding can give at most 1/4 level per second,
  i.e. leveling takes 4/pct seconds per level once you earn enough seeds.
  xpPerSeed = 0.01 * 1.25 (XP II) * 1.5 (Snacks) * 1.5 (Wisdom) * (1 + 2*sqrt(prestige)) * milestone feed mults.
- Prestige p (Rebirbs, capped at 100 since the Dec 25 patch; auto-rebirb turns off at 100): field popcorn spawns
  x min(10, 1 + 1.5*sqrt(p)) (maxed at p = 36); feed XP x (1 + 1.9*sqrt(p)) = x20 at 100 (game RC/TC).
- Resonance (drain, mutually exclusive with feeding): turns total sparrow XP into Resonance XP
  x1.25 (Resonance Flow) x1.25 (First Rebirb). Resonance multiplies POPCORN and SEED gain by
  1 + 2.5*ln(1 + R/5000)/ln(40.6). Draining is fast: max(2, 0.1*level) levels per second.
  Evolution resets Resonance, sparrow level and count (prestige stays).
- Auto-mitosis unlocks at the first rebirb, auto-rebirb at the 5th.

SEAGULL
- Catch interval = 10 * 0.99^level / (1 + 0.02*migrations) s (per gull). XP per level: 100*1.12^(level-1).
- Max level 50, or 100 after the first rebirth ("hasReborn", migration 9 -> 10 needs Evolution IV).
- Migration needs level >= 25 (count < 10), 50 (10-49), 100 (50+); level -= requirement; count +1 (max 100).
  Each migration: +2% catch speed, +1x seagull XP multiplier, +2% "reroll below-rare" chance.
  Milestones: 1 frenzy, 3 second gull, 5 ancestral wisdom (5% of gull XP -> sparrow), 10 instinct,
  15 echo catch, 30 third gull, 50 daily legendary + auto-rebirb, 75 moonlit waters, 100 alpha (x2).
- Doctrines: Training = x1.45 XP, x2 sparrow share, worse rarity; Hunter = rarer/heavier, slower.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import carpentry_model as cpm


def _n(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# ================================================================ sparrow
def sp_xp_to_next(level: int) -> float:
    n = max(1, int(level))
    return 40 * n if n <= 100 else 40 * (100 + (n - 100) ** 2)


def sp_cum_xp(level: int, xp: float = 0.0) -> float:
    """Game jde(): XP banked in levels 1..level-1 plus current xp."""
    L = int(level)
    if L <= 1:
        return xp
    m = min(L - 1, 100)
    tot = 20 * m * (m + 1)  # sum 40n, n=1..m
    if L - 1 > 100:
        a = L - 1 - 100
        tot += 40 * (100 * a + a * (a + 1) * (2 * a + 1) / 6)
    return tot + xp


def sp_level_for(total: float, start: int = 1) -> int:
    """Smallest level whose banked XP (from 0 xp) >= total."""
    lo, hi = max(1, start), 10 ** 7
    while lo < hi:
        mid = (lo + hi) // 2
        if sp_cum_xp(mid) >= total:
            hi = mid
        else:
            lo = mid + 1
    return lo


def sp_base_req(count: int) -> float:
    t = max(1, int(count))
    return {1: 1e4, 2: 1e5, 4: 1e6, 8: 1e7}.get(t, 16e6 * t / 16 if t >= 16 else 5e5 * t)


def spawn_mult(p: int) -> float:       # game f5
    return min(10.0, 1 + 1.5 * math.sqrt(max(0, p)))


MAX_PRESTIGE = 100      # game SC
SPAWN_MAX_PRESTIGE = 36  # spawn mult hits its x10 cap here


def feed_prestige_mult(p: int) -> float:  # game RC: 1 + sqrt(min(100, p)) * 19/sqrt(100)
    return 1 + 1.9 * math.sqrt(max(0, min(MAX_PRESTIGE, p)))


def resonance_mult(r: float) -> float:
    return 1 + 2.5 * math.log(1 + max(0.0, r) / 5000) / math.log(40.6)


@dataclass
class Sparrow:
    unlocked: bool = False
    level: int = 1
    xp: float = 0.0
    count: int = 1
    max_count: int = 16
    prestige: int = 0
    feed_pct: int = 25
    feeding: bool = False
    draining: bool = False
    auto_mitosis: bool = False
    auto_rebirb: bool = False
    resonance: float = 0.0
    evo: int = 0
    sun: dict = field(default_factory=dict)
    milestones: list = field(default_factory=list)

    @classmethod
    def from_save(cls, save: dict) -> "Sparrow":
        sp = save.get("sparrow") or {}
        return cls(unlocked=bool(sp.get("unlocked")), level=int(_n(sp.get("level")) or 1), xp=_n(sp.get("xp")),
                   count=int(_n(save.get("sparrowCount")) or 1), max_count=32 if cpm.home_done(save, "sparrow") else 16,
                   prestige=int(_n(save.get("sparrowPrestigeCount"))),
                   feed_pct=int(min(100, max(1, _n(save.get("sparrowSeedFeedRatePercent")) or 25))),
                   feeding=save.get("isFeedingSparrow") is True, draining=save.get("isDrainingSparrow") is True,
                   auto_mitosis=save.get("sparrowAutoMitosisEnabled") is True,
                   auto_rebirb=save.get("sparrowAutoRebirbEnabled") is True,
                   resonance=_n(save.get("sparrowResonanceXP")), evo=int(_n(save.get("evolutionCount"))),
                   sun=dict(save.get("sunflowerUpgrades") or {}), milestones=list(sp.get("unlockedMilestones") or []))

    def has(self, uid: str) -> bool:
        return _n(self.sun.get(uid)) > 0

    # milestones (game Fde / Ude)
    def mitoses_metric(self, prestige=None, count=None) -> int:
        p = self.prestige if prestige is None else prestige
        c = self.count if count is None else count
        return p * 4 + int(math.log2(max(1, min(self.max_count, c))))

    def _ms(self, mid: str, prestige=None, count=None) -> bool:
        if self.evo < 2:
            return False
        p = self.prestige if prestige is None else prestige
        m = self.mitoses_metric(p, count)
        req = {"resonance_flow": m >= 1, "mitosis_rhythm": m >= 2, "full_flock": m >= 3, "first_rebirb": p >= 1,
               "loop_engine": p >= 5, "steady_feeder": True}  # steady feeder = level 50 ever (always true for you)
        return mid in self.milestones or req.get(mid, False)

    def req_mult(self, prestige=None, count=None) -> float:
        m = 1.0
        if self._ms("mitosis_rhythm", prestige, count):
            m *= 0.8
        if self._ms("loop_engine", prestige, count):
            m *= 0.85
        return m

    def req(self, count=None, prestige=None) -> float:
        c = self.count if count is None else count
        return max(1, math.floor(sp_base_req(c) * self.req_mult(prestige, c)))

    def xp_per_seed(self, prestige=None) -> float:
        p = self.prestige if prestige is None else prestige
        t = 0.01
        t *= 1.25 if self.has("d_sparrow_xp_2") else 1
        t *= 1.5 if self.has("d_sparrow_snacks") else 1
        t *= 1.5 if self.has("d_sparrow_wisdom") else 1
        t *= feed_prestige_mult(p)
        t *= 1.5 if self._ms("steady_feeder", p) else 1
        t *= 1.25 if self._ms("full_flock", p) else 1
        return t

    def seed_cost_mult(self) -> float:
        return 0.75 if self.has("d_sparrow_xp_2") else 1.0

    def feed_xp_rate(self, level: int, pct: float, seed_income_s: float, prestige=None) -> float:
        """XP/s from feeding at `pct` (0..100)."""
        return pct / 100 * min(seed_income_s * self.xp_per_seed(prestige), 0.25 * sp_xp_to_next(level))

    def feed_seed_cost(self, level: int, pct: float, seed_income_s: float, prestige=None) -> float:
        """Seeds/s spent feeding at `pct`."""
        return self.feed_xp_rate(level, pct, seed_income_s, prestige) / self.xp_per_seed(prestige) * self.seed_cost_mult()

    def total_xp(self) -> float:
        return sp_cum_xp(self.level, self.xp)

    def can_mitosis(self) -> bool:
        return self.count < self.max_count and self.total_xp() >= self.req()

    def can_rebirb(self) -> bool:
        return self.count >= self.max_count and self.total_xp() >= self.req()

    def drain_mult(self, prestige=None) -> float:
        p = self.prestige if prestige is None else prestige
        m = 1.25 if self._ms("resonance_flow", p) else 1
        return m * (1.25 if self._ms("first_rebirb", p) else 1)

    def time_to_level(self, start_level: int, start_xp: float, target_total: float, pct: float,
                      seed_income_s: float, prestige=None) -> float:
        """Seconds of feeding to bank `target_total` XP starting at (level, xp). Ignores popcorn-pickup XP."""
        L, xp, t = max(0, start_level), start_xp, 0.0
        total = sp_cum_xp(L, xp)
        for _ in range(20000):
            if total >= target_total:
                return t
            need = sp_xp_to_next(L) - xp
            rate = self.feed_xp_rate(L, pct, seed_income_s, prestige)
            if rate <= 0:
                return math.inf
            step = min(need, target_total - total)
            t += step / rate
            total += step
            xp += step
            if xp >= sp_xp_to_next(L) - 1e-9:
                L, xp = L + 1, 0.0
        return math.inf

    def cycle_time(self, pct: float, seed_income_s: float, prestige=None) -> float:
        """Seconds of feeding for a full loop after a rebirb: 1 sparrow -> max count -> next rebirb."""
        p = self.prestige + 1 if prestige is None else prestige
        t, c, level = 0.0, 1, 1
        while True:
            t += self.time_to_level(level, 0.0, self.req(c, p), pct, seed_income_s, p)
            if c >= self.max_count or t == math.inf:
                return t
            c, level = min(self.max_count, c * 2), 0


# ================================================================ seagull
MIGRATION_MILESTONES = [(1, "Frenzy"), (3, "second seagull"), (5, "Ancestral Wisdom (gull XP feeds the Sparrow)"),
                        (10, "Instinct"), (15, "Echo Catch (8% double catch)"), (30, "third seagull (specialist)"),
                        (50, "Daily Legendary + Seagull Auto-Rebirb"), (75, "Moonlit Waters"), (100, "Alpha Seagull (x2 Rebirb bonuses)")]


def gull_xp_to_next(level: int) -> float:
    return math.floor(100 * 1.12 ** (max(1, level) - 1))


def gull_cum_xp(level: int, xp: float = 0.0) -> float:
    return sum(gull_xp_to_next(l) for l in range(1, max(1, int(level)))) + xp


def migration_req(count: int) -> int:   # game hM
    return 100 if count >= 50 else (50 if count >= 10 else 25)


def gull_interval(level: int, migrations: int) -> float:  # game O6
    return 10 * 0.99 ** level / (1 + 0.02 * min(100, migrations))


@dataclass
class Seagull:
    discovered: bool = False
    level: int = 1
    xp: float = 0.0
    migrations: int = 0
    reborn: bool = False
    auto_rebirb: bool = False
    doctrines: list = field(default_factory=list)
    evo: int = 0

    @classmethod
    def from_save(cls, save: dict) -> "Seagull":
        g = save.get("seagull") or {}
        return cls(discovered=bool(g.get("discovered")), level=int(_n(g.get("level")) or 1), xp=_n(g.get("xp")),
                   migrations=int(_n(g.get("migrationCount"))), reborn=g.get("hasReborn") is True,
                   auto_rebirb=g.get("autoRebirbEnabled") is True,
                   doctrines=[x.get("doctrine") for x in g.get("gulls") or []], evo=int(_n(save.get("evolutionCount"))))

    def max_level(self) -> int:
        return 100 if self.reborn else 50

    def req(self) -> int:
        return migration_req(self.migrations)

    def can_migrate(self) -> bool:   # game Zhe
        if self.migrations >= 100 or self.level < self.req():
            return False
        return not (self.migrations == 9 and not self.reborn and self.evo < 4)

    def total_xp(self) -> float:
        return gull_cum_xp(self.level, self.xp)

    def next_milestone(self):
        return next(((m, d) for m, d in MIGRATION_MILESTONES if m > self.migrations), None)


def sp_feed_sim(sp: Sparrow, level: int, xp: float, pct: float, seed_income_s: float, seconds: float,
                prestige=None) -> tuple[int, float, float]:
    """Feed for `seconds`: returns (level, xp, seeds spent). Level-by-level, fine for a few hours."""
    L, t, spent = max(0, level), 0.0, 0.0
    xps = sp.xp_per_seed(prestige)
    cpx, share, income_xp = sp.seed_cost_mult() / xps, pct / 100, seed_income_s * xps
    while t < seconds:
        rate = share * min(income_xp, 0.25 * sp_xp_to_next(L))      # feed_xp_rate, constants taken out of the loop
        if rate <= 0:
            break
        need = sp_xp_to_next(L) - xp
        dt = need / rate
        if t + dt > seconds:
            gained = rate * (seconds - t)
            return L, xp + gained, spent + gained * cpx
        t += dt
        spent += need * cpx
        L, xp = L + 1, 0.0
    return L, xp, spent


DRAIN_GAIN = .05   # drain once it adds this much: within a few % of the best timing for new and old Resonance alike


def speed_cap_level(sp: Sparrow) -> int:
    """Sparrow level where flying speed (150 + 2 per level, game hxe) reaches its cap (2048, x1.5 with Hive Mind)."""
    return 1 + math.ceil((2048 * (1.5 if sp.has("d_hive_mind") else 1) - 150) / 2)


def _feed_seconds(sp: Sparrow, target: float, pct: float, seed_income_s: float) -> float:
    """time_to_level in one step, for tens of thousands of levels: 1/4 level per second at 100% while seeds allow it, then
    limited by the seed income."""
    income_xp, share = seed_income_s * sp.xp_per_seed(), pct / 100
    if income_xp <= 0 or share <= 0:
        return math.inf
    lo, hi = 1, 10 ** 7                                   # first level where seeds are the limit
    while lo < hi:
        mid = (lo + hi) // 2
        lo, hi = (lo, mid) if 0.25 * sp_xp_to_next(mid) >= income_xp else (mid + 1, hi)
    end = sp_level_for(target)
    fast = max(0, min(end, lo) - sp.level) * 4 / share
    return fast + max(0.0, target - max(sp.total_xp(), sp_cum_xp(lo))) / (income_xp * share)


def drain_plan(sp: Sparrow, seed_income_s: float, pct: float = 100) -> dict:
    """Draining without a Rebirb, for a full flock whose spawn bonus is maxed: bank the XP above the speed-cap level (rounded
    up to 100). gain = Resonance now; eta_s = feeding time until it's worth DRAIN_GAIN; secs = how long the drain takes."""
    stop = math.ceil(speed_cap_level(sp) / 100) * 100
    r0, dm, base = sp.resonance, sp.drain_mult(), sp_cum_xp(stop)
    gain = resonance_mult(r0 + dm * max(0.0, sp.total_xp() - base)) / resonance_mult(r0) - 1
    need_r = 5000 * (math.exp((resonance_mult(r0) * (1 + DRAIN_GAIN) - 1) * math.log(40.6) / 2.5) - 1)
    target = base + (need_r - r0) / dm
    eta = 0.0 if gain >= DRAIN_GAIN else _feed_seconds(sp, target, pct, seed_income_s)
    # the drain empties 10% of the level per second (game: max(2, level / 10) levels/s)
    return {"stop": stop, "gain": gain, "eta_s": eta, "at_level": sp_level_for(target), "secs": 10 * math.log(max(1.0, sp.level / stop))}


def sparrow_plan(sp: Sparrow, seed_income_s: float, pct: float = 100, bank_hours: float = 1.0) -> dict:
    """Compare 'drain surplus + rebirb now' with 'feed `bank_hours` more at max count, then drain + rebirb'."""
    req = sp.req()
    l_star = sp_level_for(req)
    dm = sp.drain_mult()
    r0 = sp.resonance
    now_surplus = max(0.0, sp.total_xp() - req)
    res_now = resonance_mult(r0 + dm * now_surplus) / resonance_mult(r0) - 1
    cyc = sp.cycle_time(pct, seed_income_s)
    sp_gain = spawn_mult(sp.prestige + 1) / spawn_mult(sp.prestige) - 1
    L2, x2, seeds = sp_feed_sim(sp, sp.level, sp.xp, pct, seed_income_s, bank_hours * 3600)
    bank_surplus = max(0.0, sp_cum_xp(L2, x2) - req)
    res_bank = resonance_mult(r0 + dm * bank_surplus) / resonance_mult(r0) - 1
    return {"req": req, "drain_to_level": l_star, "res_gain_now": res_now, "rebirb_spawn_gain": sp_gain,
            "cycle_s": cyc, "bank_level": L2, "bank_seeds": seeds, "res_gain_bank": res_bank,
            "res_mult": resonance_mult(r0)}


def best_bank_hours(sp: Sparrow, seed_income_s: float, pct: float = 100, step_h: float = 0.25,
                    max_h: float = 8.0, max_seed_share: float = 0.5) -> float:
    """How long to keep feeding a max-count flock before 'drain to the rebirb level + rebirb'.
    Keep banking while the Resonance gain per extra hour (popcorn; seeds come on top) beats what a rebirb cycle
    gives per hour (field popcorn spawn), and feeding costs at most `max_seed_share` of seed income."""
    if sp.count < sp.max_count or seed_income_s <= 0:
        return 0.0
    cyc_h = sp.cycle_time(pct, seed_income_s) / 3600
    rebirb_rate = (spawn_mult(sp.prestige + 1) / spawn_mult(sp.prestige) - 1) / cyc_h if sp.prestige < SPAWN_MAX_PRESTIGE and cyc_h > 0 else 0.0
    req, dm, r0 = sp.req(), sp.drain_mult(), sp.resonance
    h, L, xp = 0.0, sp.level, sp.xp
    prev = resonance_mult(r0 + dm * max(0.0, sp_cum_xp(L, xp) - req))
    while h < max_h:
        if sp.feed_seed_cost(L, pct, seed_income_s) > max_seed_share * seed_income_s:
            break
        L2, x2, _ = sp_feed_sim(sp, L, xp, pct, seed_income_s, step_h * 3600)
        nxt = resonance_mult(r0 + dm * max(0.0, sp_cum_xp(L2, x2) - req))
        if (nxt / prev - 1) / step_h <= rebirb_rate:
            break
        h, L, xp, prev = h + step_h, L2, x2, nxt
    return h
