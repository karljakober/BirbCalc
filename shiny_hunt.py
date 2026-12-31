"""Shiny fish still missing from the Aquarium: where to hunt them and what to wear.

Used once every species is donated, or is one to keep back (hold): the page's Aquarium list and the hunt steps switch over.
A hunt catches whatever turns shiny, so a setup is ranked by how soon it should give ANY shiny you still need:
  chance per catch  = sum over the pool of p(fish) x its shiny chance (legendary and mythic have half the base chance),
                      with your lure, shiny bait, Aquarium bonus, contracts and pity (fishing_model.shiny_base / _pity)
  which fish it is  = in proportion to p(fish) x that chance.

Rare fish: Shiny Hooks (Fish Market workshop, game jN / iQ). A hook works while Hook Memory targets its fish and gives each
catch of it a SECOND shiny roll, which lures, bait, pity and contracts don't touch. It grows with every miss and resets on a
shiny. So a rare shiny needs a handful of catches of that fish, and what counts is catching it often:
  - not donated yet: Pro Lure (weight x3 until housed) beats Legend Lure (x1.5 on the small normal roll only), so don't
    donate a regular one first. The shiny houses the species too, for full points (hold).
  - donated: nothing raises its weight any more, so Legend Lure.
Time per catch goes with 1/sqrt(chance) under Hook Memory, so Pro Lure's x3 is about x1.7 faster, not x3.
"""
from __future__ import annotations

import math

import fishing_model as fm

MINE_FLOOR = 10001
BAIT_HOURS = 24              # recommend shiny bait only when you can pay for this many hours of it


# Shiny Hook per rarity: regular fish it costs, first chance, step per miss, cap (game jN); the four phantoms count as mythic
HOOK = {"common": (50, 1e-4, 1e-5, .001), "uncommon": (25, 5e-4, 1e-4, .005), "rare": (10, .001, 2e-4, .01),
        "epic": (5, .005, .001, .05), "legendary": (2, .02, .01, .1), "mythic": (1, .05, .05, .25)}
HOOK_MYTHIC = {"exp_f1_worldroot_phantom", "exp_f2_nebulashade_phantom", "exp_f4_mythic_mariana_phantom",
               "exp_f6_absolute_zero_phantom"}
HOOK_MIN_H = 10              # without a hook the shiny takes at least this long (90% odds), else it turns up on the way
SHINY_BAIT_SAVES = .1       # for a Shiny Hook hunt, shiny bait has to cut the wait by this much
HOLD_RARITIES = ("legendary", "mythic")
HOLD_SAVES_H = 5             # keep a fish undonated when Pro Lure finds its shiny this many hours sooner (average)


def hook_tier(f: dict) -> tuple:
    return HOOK["mythic" if f["id"] in HOOK_MYTHIC else f["rarity"]]


def usable(s: fm.Setup, save: dict, fid: str) -> int:
    """Copies the workshop takes (game zN): not shiny, not locked, not needed by an accepted contract."""
    if fid in s.locked_fish:
        return 0
    asked = sum(max(0, int(r.get("count") or 0)) for c in (((save.get("aquarium") or {}).get("market") or {}).get("acceptedContracts") or [])
                for r in c.get("requirements") or [] if r.get("fishId") == fid and not r.get("shiny"))
    return max(0, s.inventory.get(fid, 0) - s.shiny_inventory.get(fid, 0) - asked)


def _hooks(save: dict) -> dict:
    return (((save.get("fishing") or {}).get("abyssalWorkshop")) or {}).get("shinyHooks") or {}


def _gap_moments(p: float, g: float) -> tuple[float, float]:
    """Mean and variance of the catches until the next copy, at chance p x (1 + g x other catches since the last one)."""
    x = p / (2 * g) if g > 0 else math.inf
    if x > 100:
        return 1 / p, 1 / p ** 2
    m = math.sqrt(math.pi / (2 * p * g)) * math.exp(x) * math.erfc(math.sqrt(x))
    return m, max(0.0, 2 * (1 - p * m) / (p * g) - m * m)


def hook_hunt(s: fm.Setup, save: dict, f: dict, b: dict) -> dict:
    """Your own fishing until a shiny f with setup b ({rod, bait, hook, lure, p, fph}), Hook Memory on f and its Shiny Hook
    bought as soon as you have the fish: {mean, hours (90% odds), cost, have, owned, chance (next catch with the hook), b}."""
    cost, c0, step, cap = hook_tier(f)
    hm, hooks, have = fm.hm_state(save), _hooks(save), usable(s, save, f["id"])
    owned = f["id"] in hooks
    k, need = int(hooks.get(f["id"]) or 0), 0 if owned else max(0, cost - have)
    a, post = fm.shiny_base(s, save, f["id"], b["bait"], b["lure"])
    base = min(1.0, a * post)
    base = min(1.0, 1 / fm._catches_to_shiny(float(f"{base:.3g}"), 0.0)) if base > 0 else 0.0     # average pity included
    m, v = _gap_moments(b["p"], hm["gain"])
    w = 1 + hm["gain"] * hm["misses"] if hm["target"] == f["id"] else 1.0            # bonus already built up
    m1, v1 = _gap_moments(b["p"] * w, hm["gain"] / w)
    alive, pmf, en, n = 1.0, [], 0.0, 0
    while alive > 1e-3 and n < 5000:
        n += 1
        h = min(cap, c0 + step * (k + n - 1 - need)) if n > need else 0.0
        q = alive * (1 - (1 - base) * (1 - h))
        pmf.append(q)
        en += alive
        alive -= q
    cdf = lambda t: sum(q * .5 * math.erfc((m1 + i * m - t) / math.sqrt(2 * (v1 + i * v) + 1e-9)) for i, q in enumerate(pmf))
    lo, hi = 0.0, m1 + len(pmf) * m * 1.5
    for _ in range(14):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if cdf(mid) < .9 else (lo, mid)
    return {"mean": (m1 + (en - 1) * m) / b["fph"], "hours": hi / b["fph"], "cost": cost, "have": have, "owned": owned,
            "chance": min(cap, c0 + step * k), "cap": cap, "catches": en, "b": b}


def baited_hunt(s: fm.Setup, save: dict, f: dict, b: dict) -> dict:
    """hook_hunt with regular bait or the shiny one of f's type, whichever is worth it: shiny bait bites just the same and only
    raises the normal shiny roll, so it has to save SHINY_BAIT_SAVES of the wait (and you must afford BAIT_HOURS of it).
    "alt" = the comparison: {shiny: its id, use: True when it's picked, plain_h, shiny_h, afford}; None without a shiny bait."""
    h, typ = hook_hunt(s, save, f, b), f.get("type")
    sb = fm.SHINY_BAIT_BY_TYPE.get(typ)
    if not sb or (sb.get("evolutionRequired") or 0) > s.evolution or not (b.get("floor") or fm.bait_type(b["bait"]) == typ):
        return {**h, "alt": None}
    h2 = hook_hunt(s, save, f, {**b, "bait": sb["id"]})
    afford = sb["cost"][0]["count"] * b["fph"] * min(BAIT_HOURS, h2["mean"]) <= s.moneta
    use = afford and h2["mean"] <= (1 - SHINY_BAIT_SAVES) * h["mean"]
    return {**(h2 if use else h), "alt": {"shiny": sb["id"], "use": use, "plain": b["bait"], "plain_h": h["mean"],
                                          "shiny_h": h2["mean"], "afford": afford}}


def _own_setup(s: fm.Setup, fid: str, lure: str) -> dict | None:
    rows = fm.expedition_setup_for(s, fid) if (fm.FISH[fid].get("expeditionFloor") or 0) > 0 else fm.best_setup_for(s, fid)
    r = next((r for r in rows if r["lure"] == lure), None)
    return r and {**{k: r.get(k) for k in ("rod", "bait", "hook", "lure", "loc", "floor", "p")}, "fph": r["per_hour"] / r["p"]}


def hold(s: fm.Setup, save: dict) -> dict[str, dict]:
    """Species to keep undonated until you have their shiny: {fish id: hook_hunt with Pro Lure, plus "saves" (hours, average)}.
    Legendary or mythic, not donated, no Aquarium milestone left that its points would help reach, Hook Memory and Pro Lure
    owned, and Pro Lure at least HOLD_SAVES_H sooner than donating first and using Legend Lure."""
    return fm._memo(("shinyhold", s.fp(), id(save)), lambda: (_hold(s, save), save))[0]


def _hold(s: fm.Setup, save: dict) -> dict[str, dict]:
    if not fm.hm_state(save)["owned"] or "lure_pro" not in (s.unlocked_lures or []) \
            or fm.aquarium_points(s) < max(m["pointsRequired"] for m in fm.AQ["milestones"]):
        return {}
    out = {}
    for f in fm.GD["fish"]:
        i = f["id"]
        if f["rarity"] not in HOLD_RARITIES or i in s.in_aquarium or i in s.housed_flag or s.shiny_inventory.get(i, 0):
            continue
        b = _own_setup(s, i, "lure_pro")
        if not b:
            continue
        # donated, with Legend Lure (or, without it, the same gear at a third of the weight)
        b2 = _own_setup(s, i, "lure_legend") or {**b, "p": b["p"] / 3}
        keep, give = baited_hunt(s, save, f, b), baited_hunt(s, save, f, b2)
        if give["mean"] - keep["mean"] >= HOLD_SAVES_H:
            out[i] = {**keep, "saves": give["mean"] - keep["mean"], "donated": give["mean"]}
    return out


def ready(s: fm.Setup, save: dict) -> bool:
    """Every species is donated, worth keeping back, or has its shiny in the bag: time for the shinies."""
    left = [f["id"] for f in fm.GD["fish"] if f["id"] not in s.in_aquarium and not s.shiny_inventory.get(f["id"], 0)]
    return not left or all(i in hold(s, save) for i in left)


def hook_hunts(s: fm.Setup, save: dict, keep=()) -> list[dict]:
    """Rare shinies worth a Shiny Hook, soonest first: [{fish, floor, hold, **hook_hunt}]. Only the ones to keep back
    until ready()."""
    kept, rows = hold(s, save), []
    if ready(s, save):
        rows = [{"fish": x["fish"], **x["rare"]} for g in groups(s, save, keep) for x in g["fish"] if x.get("rare")]
    else:
        rows = [{"fish": fm.FISH[i], **h} for i, h in kept.items()]
    return sorted(({**r, "hold": r["fish"]["id"] in kept, "floor": int(r["fish"].get("expeditionFloor") or 0)} for r in rows),
                  key=lambda r: r["hours"])


def missing(s: fm.Setup, keep=()) -> list[dict]:
    """Species whose shiny isn't donated and isn't in the bag ready to donate (keep: last copies you want to hold on to)."""
    ready = {x["fish"]["id"] for x in fm.shiny_donatable(s)} - set(keep)
    return [f for f in fm.GD["fish"] if f["id"] not in s.shiny_released and f["id"] not in ready]


def _half(f: dict) -> float:
    return .5 if f["rarity"] in ("legendary", "mythic") else 1.0


def groups(s: fm.Setup, save: dict, keep=()) -> list[dict]:
    """One hunt per bait (Bridge, Nest River) and per floor (Expedition, Mine Pond), soonest new shiny first:
    [{loc | floor, rod, bait, hook, lure, next_h, bait_per_hour, fish: [{fish, hours (90% odds), one_in, alone, other, rare}]}]
    rare = hook_hunt when a Shiny Hook finds it sooner (hours is then for that).
    alone = the setup that finds just that shiny much sooner; other = the group's setup can't catch it, so hours and one_in
    are for alone. The last group, without a rod, holds what you can't catch at all."""
    miss = missing(s, keep)
    key = ("shinyhunt", s.fp(), id(save), tuple(f["id"] for f in miss))
    return fm._memo(key, lambda: (_groups(s, save, miss), save))[0]


def _groups(s: fm.Setup, save: dict, miss: list[dict]) -> list[dict]:
    want = {f["id"]: f for f in miss}
    rods, baits, hooks, lures = fm.gear_options(s)
    lures = ["lure_legend"] if "lure_legend" in lures else lures          # the only lure that raises the shiny chance
    prog, aq = fm.progression_fish(s), fm.aquarium_shiny_mult(s, save)
    k0 = float(save.get("shinyPityCatches") or 0)
    tier = fm.ROD[s.rod_id]["tier"] if s.rod_id in fm.ROD else None
    memo: dict = {}

    def gap(h, k):                                     # catches until the next shiny, at pity k
        h = float(f"{h:.3g}")
        if (h, k) not in memo:
            memo[h, k] = fm._catches_to_shiny(h, k)
        return memo[h, k]

    typed = {fm.bait_type(b) for b in baits} - {None}      # no bait at all only for fish that have no bait of their type
    spots = [{"loc": l, "bait": b, "floor": 0} for l in fm.locations(s) for b in baits
             if any(fm.fish_at(f, l) and (fm.bait_type(b) == f.get("type") or not fm.bait_type(b) and f.get("type") not in typed)
                    for f in miss)]
    spots += [{"loc": None, "bait": None, "floor": fl} for fl in sorted({int(f.get("expeditionFloor") or 0) for f in miss} - {0})]
    out, solo, often = [], {}, {}                      # often: the setup that catches each fish most often
    for sp in spots:
        typ = "expedition" if sp["floor"] else fm.bait_type(sp["bait"])
        sb = fm.SHINY_BAIT_BY_TYPE.get(typ)
        sb = sb if sb and (sb.get("evolutionRequired") or 0) <= s.evolution else None
        # a fish of the bait's type with the common base chance (_half does the legendaries): shiny bait only helps its type
        rep = next((f["id"] for f in fm.GD["fish"] if f.get("type") == typ and _half(f) == 1), "")
        best = None
        for h in hooks:
            for l in lures:
                fph = fm.cycle_seconds(s, hook_id=h, lure_id=l, bait_id=sp["bait"])["fish_per_hour"]
                price = sb["cost"][0]["count"] if sb else 0
                bait = sb["id"] if sb and price * fph * BAIT_HOURS <= s.moneta else sp["bait"]
                a, post = fm.shiny_base(s, save, rep, bait, l, aq)
                sticky = 1 + fm.STICKY * ((h == s.hook_id) + (l == s.lure_id))
                for r in rods:
                    rows = (fm.expedition_catch_table(s, sp["floor"], r, h, l, prog) if sp["floor"] else
                            fm.catch_table(s, r, sp["bait"], h, l, prog, sp["loc"]))
                    if typ and not sp["floor"] and any(x["fish"].get("type") != typ for x in rows):
                        continue                       # nothing of the bait's type in this rod's pool
                    w = {x["fish"]["id"]: x["p"] * _half(x["fish"]) for x in rows}
                    hit = sum(v for i, v in w.items() if i in want)
                    if not hit:
                        continue
                    tot = sum(w.values())
                    # shinies come about every gap() catches and gap grows slower than 1/chance, so compare real times
                    c = {"rod": r, "bait": bait, "hook": h, "lure": l, "loc": sp["loc"], "floor": sp["floor"], "fph": fph,
                         "w": w, "tot": tot, "unit": a * post, "share": hit / tot,
                         "bait_per_hour": (fm.ITEM[bait]["cost"][0]["count"] * fph) if bait and fm.ITEM[bait].get("cost") else 0}
                    each = gap(tot * c["unit"], 0.0) / fph
                    v = c["share"] / each * sticky * (1 + fm.STICKY * (fm.ROD[r]["tier"] == tier))
                    if best is None or v > best[0]:
                        best = (v, c)
                    for i in w.keys() & want.keys():
                        rate = w[i] / _half(want[i]) * fph
                        if i not in often or rate > often[i][0]:
                            often[i] = (rate, {"rod": r, "bait": sp["bait"], "hook": h, "lure": l, "loc": sp["loc"],
                                               "floor": sp["floor"], "p": rate / fph, "fph": fph})
                        q = w[i] / tot / each
                        if i not in solo or q > solo[i][0]:
                            solo[i] = (q, {**c, "spot": len(out)})
        if best:
            out.append(best[1])                        # solo's "spot" is this index: a spot has solos only if it has a best

    def hours(c, share, odds=None):                    # to a shiny that is one of `share`: on average, or with these odds
        n = 1 / share if odds is None else max(1.0, math.log(1 - odds) / math.log(1 - min(share, 1 - 1e-9)))
        h = c["tot"] * c["unit"]
        return (gap(h, k0) + (n - 1) * gap(h, 0.0)) / c["fph"]

    owner: dict[str, tuple] = {}                       # each fish goes to the hunt that finds its shiny soonest
    for c in out:
        for i in c["w"].keys() & want.keys():
            t = hours(c, c["w"][i] / c["tot"], .9)
            if i not in owner or t < owner[i][0]:
                owner[i] = (t, c)
    for i, (_, c) in solo.items():                     # only bites with other gear: listed under its spot's hunt
        if i not in owner:
            owner[i] = (hours(c, c["w"][i] / c["tot"], .9), out[c["spot"]])
    hm, kept = fm.hm_state(save)["owned"], hold(s, save)

    def rare(i, t):                                    # a Shiny Hook, when it beats waiting for a normal shiny
        h = kept.get(i) or (baited_hunt(s, save, want[i], often[i][1]) if hm and t >= HOOK_MIN_H else None)
        return h if h and (i in kept or h["hours"] <= .8 * t) else None
    res = []
    for c in out:
        fish = []
        for i, (t, g) in owner.items():
            if g is not c:
                continue
            o, other = solo[i][1], i not in c["w"]
            t1 = hours(o, o["w"][i] / o["tot"], .9)
            u = o if other else c
            hk = rare(i, min(t, t1))
            fish.append({"fish": want[i], "hours": hk["hours"] if hk else t, "rare": hk, "one_in": gap(u["tot"] * u["unit"], 0.0) / (u["w"][i] / u["tot"]),
                         "other": other, "alone": {**o, "hours": t1} if other or (t1 * 1.25 <= t and t - t1 >= 1) else None})
        if fish:
            fish.sort(key=lambda x: (bool(x["rare"]), x["other"], x["hours"], x["fish"]["name"]))
            res.append({**{k: c[k] for k in ("rod", "bait", "hook", "lure", "loc", "floor", "bait_per_hour")}, "fish": fish,
                        "next_h": hours(c, c["share"])})
    res.sort(key=lambda g: g["next_h"])
    none = [{"fish": f} for f in miss if f["id"] not in owner]
    return res + ([{"rod": None, "fish": none}] if none else [])
