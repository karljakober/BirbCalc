"""Hit-by-hit Expedition fight simulator, used to compare artifact sets (artifact_opt.py).

Ported from the game's parrot combat (updateParrotAttack / resolveParrotAttackHit / applyParrotRegeneration, enemy update):
- Attack cycle 0.5 s / M: the hit lands 0.1 s / M after the swing starts (game combat time runs at 2x). After a kill the
  Parrot skips the 0.3 s / M wait and flies to the next target. M = attack speed multiplier.
- Damage per hit = damage x Blood Beak (24% + 12%, ramping from 70% down to 20% HP) x Predator Instinct (45% + 22.5%, only
  the FIRST hit on each enemy, while it is >= 85% HP) x Relentless Hunter (+4% per earlier hit on the same enemy, max 7,
  lost when you change target).
- Venom Tart: every 5th hit gives +30% attack speed per copy for 3 s. Lone Strider: a kill gives +20% attack and move speed
  per copy for 3 s. Both add to M after the other multipliers.
- Storm Locket: every 6th hit also deals 90% (+10% with 2) of its damage to the nearest 2 (3 with 2) other enemies.
- Regen is halved while anything hit the Parrot in the last 3 s; Divine Symbol and the Desert talent shrink that penalty.
  Echo Shell: up to +50% + 25% regen, ramping from 60% down to 20% HP.
- Every enemy hits on its own timer (0.8-0.95 s for most types, 1.3 s and up for big ones); enemy attack = health / 25, x1.12 for bosses.

Assumptions, not read from the code: only the pack you're fighting attacks; a pack stands within Storm Locket's 110 px;
packs are 230 px apart (game minimum 210-220) and pack members 58 px; enemy health inside a pack varies by +-25% like the
game's depth bands; no potions, dodging, poison or special boss attacks.
"""
from __future__ import annotations

import math

import breeding_model as bm
import fishing_model as fm
import parrot_model as pm

SCENARIOS = {   # packs of enemies, boss?
    "boss": ((1,), True),
    "packs": ((4, 4, 4), False),
    "singles": ((1, 1, 1, 1), False),
}
SPREAD = (.75, 1.1, .9, 1.25)          # health of the 1st, 2nd, ... enemy relative to the average
PERIODS = (.78, .84, .9, .96, 1.1, 1.3)   # seconds between one enemy's attacks; most types 0.78-0.95, big brutes / bosses 1.3+
STEP, CLEAR_RUN = 1.01, 6              # health step and streak limit() uses
ENEMY_WINDUP = .1
SPEED = 90 * 1.1 * 2                   # px per second at move speed x1
PACK_GAP, MEMBER_GAP = 230 - 40, 58    # flight distance to the next pack (it stops ~40 px short) / next pack member
TIME_LIMIT = {"boss": 120.0, "packs": 120.0, "singles": 120.0}


class Fighter:
    """A Parrot with one artifact set: everything the fight needs."""
    __slots__ = ("d", "hp", "regen", "speed", "move", "relief", "pw", "n")

    def __init__(self, d, hp, regen, speed, move, relief, pw, n):
        self.d, self.hp, self.regen, self.speed, self.move, self.relief, self.pw, self.n = d, hp, regen, speed, move, relief, pw, n


def extras(save: dict) -> dict:
    """Combat bonuses the simple Parrot model leaves out (game getQuestMerchantExpeditionBonuses, Ng, sacrifice profile)."""
    su = save.get("sunflowerUpgrades") or {}
    st = fm.Setup.from_save(save)
    h = bm.active_hybrid(save)
    he = bm.hybrid_effects(h, fm.FISH) if h else {}
    ex = save.get("expedition") or {}

    def fish(eff):
        return fm.active_buff_mult(st, eff) * fm.aquarium_modifier(st, eff) * he.get(eff, 1.0)
    has = lambda k: float(su.get(k) or 0) >= 1
    qmb, mk = pm._quest_bonus(save), pm.market_buffs(save)
    q_hp = 1 + qmb.get("expedition_hp_mult", 0) + mk.get("expedition_hp_mult", 0)
    q_dm = 1 + qmb.get("expedition_damage_mult", 0) + mk.get("expedition_damage_mult", 0)
    final = 1.2 if pm._num((ex.get("mythicSacrifice") or {}).get("level")) >= 1 else 1.0
    sac = pm._num((ex.get("sacrifice") or {}).get("skillPointsSacrificed")) >= 2e13        # milestone XV
    mom = 1 + .02 * pm._num(su.get("d_spirit_momentum"))
    return {
        "damage": fish("parrot_damage_mult") * (q_dm + .1 * pm._num(su.get("d_desert_warpath"))) / q_dm * final,
        "hp": fish("parrot_hp_mult") * (q_hp + (.25 if has("d_desert_rebirb_parrot_vitality") else 0)
                                        + (.15 if has("d_desert_guarded_plumage") else 0)) / q_hp * final,
        "regen": fish("parrot_life_regen_mult"),
        "speed": mom * fish("parrot_attack_speed_mult") * (1 + mk.get("expedition_attack_speed_mult", 0) + (.2 if sac else 0)),
        "move": mom * fish("parrot_move_speed_mult") * (1 + mk.get("expedition_move_speed_mult", 0) + (.2 if sac else 0)),
        "relief": .2 if has("d_desert_combat_regen_penalty") else 0.0,
    }


def fighter(p: "pm.Parrot", ex: dict, items: list, floor: int, boss: bool = False) -> Fighter:
    """Parrot p wearing items (unspent SP split the way that suits the set)."""
    q = p.variant()
    q.art = pm.artifact_set_bonus(items, floor)
    pw: dict = {}
    move = sp = 0.0
    for a, inf in pm._capped(items):
        s = a.get("stats") or {}
        sp += s.get("attackSpeed", 0) * (1 + .12 * inf)
        move += s.get("moveSpeed", 0) * (1 + .12 * inf)
        k = pm._eff_key(a.get("effect"))
        if k:
            pw.setdefault(k, []).append(1 + .04 * inf)
    n = {k: min(2, len(v)) for k, v in pw.items()}
    pw = {k: tuple((sorted(v, reverse=True) + [0.0])[:2]) for k, v in pw.items()}
    pool = q.unspent
    a = q.best(0, boss)[1] if pool > .02 * (q.hp_sk + q.dmg_sk + q.regen_sk) else (1 / 3, 1 / 3, 1 / 3)
    rl = pw.get("combat_regen_relief", (0, 0))
    d = (100 + q.dmg_sk + a[1] * pool) * q.eq_mult("beak") * q.m_dmg
    h = (100 + q.hp_sk + a[0] * pool + q.art["maxHealthAdd"]) * q.eq_mult("armor") * q.m_hp
    r = (q.regen_sk + a[2] * pool + q.art["lifeRegenAdd"]) * q.eq_mult("aura") * q.m_regen
    sp = (1 + sp) * pm.relic_mult(items).get("attackSpeed", 1) - 1      # its damage, HP and regen are already in q.art
    return Fighter(d * ex["damage"], h * ex["hp"], r * ex["regen"], (1 + sp) * ex["speed"], (1 + move) * ex["move"],
                   min(1.0, ex["relief"] + .2 * sum(rl)), pw, n)


def fight(f: Fighter, H: float, scenario: str, period: float = .85) -> tuple[bool, float, float]:
    """(won, seconds, lowest HP share) for a scenario whose enemies average H health."""
    packs, boss = SCENARIOS[scenario]
    pw, n = f.pw, f.n
    red, op = pw.get("redline_fury"), pw.get("opening_strike")
    foc, st, ech = pw.get("focused_assault"), pw.get("storm_chain"), pw.get("resonant_recovery")
    r1 = .24 * red[0] + .12 * red[1] if red else 0.0
    o1 = 1 + .45 * op[0] + .225 * op[1] if op else 1.0
    f1 = .04 * (foc[0] + .5 * foc[1]) if foc else 0.0
    s1 = .9 * st[0] + .1 * st[1] if st else 0.0
    s_n = n["storm_chain"] + 1 if st else 0
    e1 = .5 * ech[0] + .25 * ech[1] if ech else 0.0
    ven, mom = .3 * n.get("splitter_haste", 0), .2 * n.get("hunter_momentum", 0)
    D, HP, base, mv = f.d, f.hp, f.speed, f.move
    regen_c, limit = f.regen * (1 - .5 * (1 - f.relief)), TIME_LIMIT[scenario]
    k = (1.12 if boss else 1.0) / 25
    hp = low = HP
    t, hits, ven_t, mom_t = 0.0, 0, -1.0, -1.0
    last = -9.0                                     # last time something hit the Parrot
    for pi, size in enumerate(packs):
        if pi:
            t2 = t + PACK_GAP / (SPEED * (mv + (mom if t < mom_t else 0)))
            hp = min(HP, hp + f.regen * (t2 - t) * (1 if last < t - 3 else regen_c / f.regen if f.regen else 1))
            t = t2
        full = [H * (SPREAD[i % 4] if not boss else 1.0) for i in range(size)] if size > 1 else [H]
        cur = full[:]
        alive = list(range(size))
        nxt = [t + ENEMY_WINDUP + period * i / size for i in range(size)]      # when each enemy's next hit lands
        while alive:
            tgt = alive[0]
            focus = 0
            fresh = True
            wait = 0.0
            while cur[tgt] > 0:
                M = base + (ven if t < ven_t else 0) + (mom if t < mom_t else 0)
                t_hit = t + (wait + .1) / M
                # enemies swing until the Parrot's hit lands
                while True:
                    e = min(alive, key=nxt.__getitem__) if len(alive) > 1 else tgt
                    te = nxt[e]
                    stop = te if te < t_hit else t_hit
                    if hp < HP:
                        rr = regen_c
                        if e1:
                            x = (.6 - hp / HP) / .4
                            if x > 0:
                                rr *= 1 + e1 * (x if x < 1 else 1)
                        hp += rr * (stop - t)
                        if hp > HP:
                            hp = HP
                    t = stop
                    if te >= t_hit:
                        break
                    hp -= full[e] * k
                    last = t
                    nxt[e] = te + period
                    if hp < low:
                        low = hp
                        if hp <= 0:
                            return False, t, 0.0
                if t > limit:
                    return False, t, low / HP
                hits += 1
                dmg = D
                if r1:
                    x = (.7 - hp / HP) / .5
                    if x > 0:
                        dmg *= 1 + r1 * (x if x < 1 else 1)
                if fresh:
                    if cur[tgt] >= .85 * full[tgt]:
                        dmg *= o1
                    fresh = False
                if f1:
                    dmg *= 1 + f1 * focus
                    if focus < 7:
                        focus += 1
                cur[tgt] -= dmg
                if ven and hits % 5 == 0:
                    ven_t = t + 3
                killed = cur[tgt] <= 0
                if s_n and hits % 6 == 0 and len(alive) > 1:
                    for j in [j for j in alive if j != tgt][:s_n]:
                        cur[j] -= dmg * s1
                        killed = killed or cur[j] <= 0
                    alive = [j for j in alive if j == tgt or cur[j] > 0]
                if killed and mom:
                    mom_t = t + 3
                wait = .4
            alive.remove(tgt)
            if alive:                                # rest of the swing + the flight; enemies keep hitting meanwhile
                gap = .1 / (base + (ven if t < ven_t else 0) + (mom if t < mom_t else 0)) \
                    + MEMBER_GAP / (SPEED * (mv + (mom if t < mom_t else 0)))
                t2 = t + gap
                for e in alive:
                    while nxt[e] < t2:
                        hp -= full[e] * k
                        last = nxt[e]
                        nxt[e] += period
                if hp < low:
                    low = hp
                    if hp <= 0:
                        return False, t, 0.0
                hp = min(HP, hp + regen_c * gap)
                t = t2
    return True, t, low / HP


def toughest(f: Fighter, scenario: str, guess: float | None = None, tol: float = .002, period: float = .85) -> float:
    """Largest average enemy health the Parrot can clear the scenario at (without dying, within TIME_LIMIT)."""
    win = lambda x: fight(f, x, scenario, period)[0]
    lo = guess or f.d * 4
    step = 1.06 if guess else 1.6                   # a good guess needs only a narrow bracket; widen it as we go
    if win(lo):
        hi = lo * step
        while win(hi):
            step = min(4.0, step * step)
            lo, hi = hi, hi * step
    else:
        hi, lo = lo, lo / step
        while not win(lo):
            step = min(4.0, step * step)
            hi, lo = lo, lo / step
            if lo <= 0 or hi < 1e-9:
                return 0.0
    while hi / lo > 1 + tol:
        m = math.sqrt(lo * hi)
        if win(m):
            lo = m
        else:
            hi = m
    return lo


def limit(f: Fighter, scenario: str, guess: float | None = None, period: float = .85) -> float:
    """toughest(), smoothed. Close to the limit wins and losses alternate with the hit timing (an enemy dies just before or
    just after its next hit), so count the 1% health steps won across that zone instead of trusting one edge of it."""
    g = toughest(f, scenario, guess, .02, period)
    if g <= 0:
        return 0.0
    win = lambda i: fight(f, STEP ** i, scenario, period)[0]
    mid = round(math.log(g) / math.log(STEP))
    lo, run, won = mid, 0, 0
    while run < CLEAR_RUN:                          # down until it wins CLEAR_RUN steps in a row
        run = run + 1 if win(lo) else 0
        won += run > 0
        lo -= 1
    hi, run = mid + 1, 0
    while run < CLEAR_RUN:                          # up until it loses CLEAR_RUN steps in a row
        w = win(hi)
        run = 0 if w else run + 1
        won += w
        hi += 1
    return STEP ** (lo + won)


def power(f: Fighter, scenario: str, guess: float | None = None) -> float:
    """limit(), averaged over how fast enemies attack, so a set can't win just by lucky hit timing."""
    tot, g = 0.0, guess
    for per in PERIODS:
        g = limit(f, scenario, g, per)
        if g <= 0:
            return 0.0
        tot += math.log(g)
    return math.exp(tot / len(PERIODS))


def clear_time(f: Fighter, H: float, scenario: str) -> float:
    """Average seconds to clear the scenario against enemies with H health, or inf if the Parrot dies."""
    tot = 0.0
    for per in PERIODS:
        won, t, _ = fight(f, H, scenario, per)
        if not won:
            return math.inf
        tot += t
    return tot / len(PERIODS)
