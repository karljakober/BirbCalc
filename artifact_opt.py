"""Best Parrot artifact loadouts at every stage of the game.

Rules (game code): 3 artifact slots, +1 at Parrot Rebirb I and +1 at Rebirb II (w0 = 3 + min(2, rebirbs)); only 2 copies
of the same artifact count (h0); mythic relics (Heart of the Veil / Watcher's Oath) use their own relic slot. Floor 1 drops
only commons, Floor 2 up to uncommon, Floor 3+ everything up to legendary (rollRarity).

Two objectives, both scored with the app's Parrot model (your current gear, SP and buffs, SP split re-optimised per set):
  push - toughest boss you can beat in a duel (parrot_model.Parrot.best(boss=True)).
  farm - SP per minute on your farm band: kill speed (damage incl. Storm Locket chains and Lone Strider momentum, which only
         help in packs / between kills) x SP gain (books, Tempest Harp, Point Hoard), while still beating that band.
Search: beam search over sets (top 60 partial sets per slot) + single-swap polish, over the artifacts that matter for
the objective (clearly dominated plain-stat ones pruned). Checked against a full search on a live save: same sets.
"""
from __future__ import annotations

import math

import expedition_model as em
import parrot_model as pm

RAR = pm.RARITY
STAGES = [  # (label, slots, max rarity index that drops, floor the stage starts at)
    ("Floor 1", 3, 0, 1),
    ("Floor 2", 3, 1, 2),
    ("Floor 3+ (before Parrot Rebirb I)", 3, 4, 3),
    ("After Parrot Rebirb I (4 slots)", 4, 4, 3),
    ("After Parrot Rebirb II (5 slots)", 5, 4, 6),
]
STAT_KEYS = ("damage", "maxHealth", "lifeRegenMult", "maxHealthAdd", "lifeRegen", "attackSpeed")
BEAM = 60
ALT_TOL = .03
FARM_PACK = 2            # assumption: other enemies within Storm Locket's chain radius while farming
FARM_MOMENTUM_UP = .8    # assumption: share of farming time Lone Strider's post-kill +20% attack speed is active


def _useful(a: dict, objective: str) -> bool:
    st = a.get("stats") or {}
    combat = any(st.get(k) for k in STAT_KEYS)
    eff = pm._eff_key(a.get("effect"))
    if objective == "push":
        return combat or eff in pm.EFFECT_DUEL
    return combat or bool(eff)


def _prune(cands: list[dict]) -> list[dict]:
    """Drop plain-stat artifacts (no effect) that at least 3 other plain-stat ones beat or tie on every stat
    (with 2 copies each, those already fill 5 slots)."""
    keep = []
    for a in cands:
        if a.get("effect"):
            keep.append(a)
            continue
        sa = a.get("stats") or {}
        dom = sum(1 for b in cands if b is not a and not b.get("effect")
                  and all((b.get("stats") or {}).get(k, 0) >= sa.get(k, 0) for k in STAT_KEYS)
                  and any((b.get("stats") or {}).get(k, 0) > sa.get(k, 0) for k in STAT_KEYS))
        if dom < 3:
            keep.append(a)
    return keep


def _farm_bonus(art: dict, items: list) -> float:
    """Extra kill-speed factor from pack/kill effects while farming."""
    n = {}
    pw = {}
    for a, inf in pm._capped(items):
        k = pm._eff_key(a.get("effect"))
        if k:
            n[k] = n.get(k, 0) + 1
            pw.setdefault(k, []).append(1 + .04 * inf)
    f = 1.0
    if "storm_chain" in pw:
        p = sorted(pw["storm_chain"], reverse=True) + [0]
        ratio = .9 * p[0] + .1 * p[1]
        f *= 1 + ratio * min(FARM_PACK, 2 + n["storm_chain"] - 1) / 6
    if "hunter_momentum" in n:
        f *= (1 + art["attackSpeed"] + .2 * n["hunter_momentum"] * FARM_MOMENTUM_UP) / (1 + art["attackSpeed"])
    return f


class Optimizer:
    def __init__(self, save: dict, p: "pm.Parrot | None" = None):
        self.save = save
        self.p = p or pm.Parrot(save)
        self.arts = pm.load_artifacts()
        self.by_name = pm.artifact_by_name(self.arts)
        par = save.get("parrot") or {}
        self.slots = 3 + min(2, em.parrot_rebirbs(save))
        self.floor = max(1, em.highest_floor(save))
        # owned: per artifact name, infusion levels of the copies you have (best first)
        self.owned: dict[str, list[int]] = {}
        for it in par.get("artifactInventory") or []:
            a = self.by_name.get(it.get("name"))
            if a:
                self.owned.setdefault(a["name"], []).extend([int(it.get("infusionLevel") or 0)] * int(it.get("count") or 1))
        for v in self.owned.values():
            v.sort(reverse=True)
        disc = set(par.get("discoveredArtifacts") or []) | set(self.owned)
        seen = [RAR.index(a["rarity"]) for n_, a in self.by_name.items() if n_ in disc and a["rarity"] in RAR]
        self.access = max(seen) if seen else 0
        self.current = pm.equipped_items(par, self.arts)
        self.farm_band = self.p.best_farm()

    # ---- scoring
    def _variant(self, items: list, floor: int) -> "pm.Parrot":
        q = self.p.variant()
        q.art = pm.artifact_set_bonus(items, floor)
        return q

    def score(self, items: list, objective: str, floor: int) -> float:
        q = self._variant(items, floor)
        if objective == "push":
            return q.best(0, boss=True)[0]
        f, b, h = self.farm_band
        if q.best(0)[0] < h:
            return 0.0
        d, _, _ = q.stats()
        return d * _farm_bonus(q.art, items) * q.art["sp_mult"]

    # ---- search
    def best_set(self, objective: str, slots: int, max_rar: int, floor: int, owned_only: bool) -> tuple[float, list]:
        pool = []
        for a in self.by_name.values():
            if a["rarity"] not in RAR or RAR.index(a["rarity"]) > max_rar or not _useful(a, objective):
                continue
            if owned_only and a["name"] not in self.owned:
                continue
            pool.append(a)
        pool = _prune(pool)
        caps = {a["name"]: (min(2, len(self.owned.get(a["name"], []))) if owned_only else 2) for a in pool}
        pool = [a for a in pool if caps[a["name"]] > 0]
        if not pool:
            return 0.0, []
        k = min(slots, sum(caps.values()))
        memo: dict = {}

        def items_of(sig):
            used: dict = {}
            out = []
            for n_ in sig:
                c = used.get(n_, 0)
                used[n_] = c + 1
                out.append((self.by_name[n_], self.owned[n_][c] if owned_only else 0))
            return out

        def sc(sig):
            if sig not in memo:
                memo[sig] = self.score(items_of(sig), objective, floor)
            return memo[sig]

        def can_add(sig, n_):
            return sig.count(n_) < caps[n_]

        names = [a["name"] for a in pool]
        # beam search: grow sets one artifact at a time, keep the best partial sets
        beam = [()]
        for _ in range(k):
            nxt = {tuple(sorted(b + (n_,))) for b in beam for n_ in names if can_add(b, n_)}
            beam = sorted(nxt, key=sc, reverse=True)[:BEAM]
        best = beam[0]
        # polish: single swaps until nothing improves
        improved = True
        while improved:
            improved = False
            for i_ in range(len(best)):
                for n_ in names:
                    if n_ == best[i_]:
                        continue
                    cand = tuple(sorted(best[:i_] + best[i_ + 1:] + (n_,)))
                    if cand.count(n_) <= caps[n_] and sc(cand) > sc(best) * (1 + 1e-9):
                        best, improved = cand, True
                        break
                if improved:
                    break
        self.last_alt = None                       # a quite different set that is nearly as good (within ALT_TOL)
        top = sc(best)
        for sig, v in sorted(memo.items(), key=lambda kv: -kv[1]):
            if len(sig) != k or v < top * (1 - ALT_TOL):
                break
            diff = len(sig) - sum(min(sig.count(n_), best.count(n_)) for n_ in set(sig))
            if diff >= 2:
                self.last_alt = (v / top - 1, items_of(sig))
                break
        return top, items_of(best)

    def plan(self) -> dict:
        cur_push = self.score(self.current, "push", self.floor)
        cur_farm = self.score(self.current, "farm", self.floor)
        stages = []
        for label, slots, rar, fl in STAGES:
            mr = min(rar, self.access)
            now = slots == self.slots and (rar == 4 or self.floor <= fl)
            floor = self.floor if now else fl
            row = {"label": label, "slots": slots, "maxRarity": RAR[mr], "floor": floor, "current": now}
            for obj in ("push", "farm"):
                sc, items = self.best_set(obj, slots, mr, floor, owned_only=False)
                row[obj] = _names(items)
                if now:
                    osc, oitems = self.best_set(obj, slots, mr, floor, owned_only=True)
                    cur = cur_push if obj == "push" else cur_farm
                    row[obj + "Owned"] = _names(oitems)
                    if self.last_alt:
                        row[obj + "OwnedAlt"] = {"items": _names(self.last_alt[1]), "vs": self.last_alt[0]}
                    row[obj + "OwnedGain"] = osc / cur - 1 if cur > 0 else None
                    row[obj + "IdealGain"] = sc / cur - 1 if cur > 0 else None
            stages.append(row)
        return {"slots": self.slots, "access": RAR[self.access], "floor": self.floor, "equipped": _names(self.current),
                "farmBand": {"floor": self.farm_band[0], "band": self.farm_band[1]}, "stages": stages}


def _names(items: list) -> list[dict]:
    out = {}
    for a, inf in items:
        k = (a["name"], inf)
        out[k] = out.get(k, 0) + 1
    return [{"name": n, "infusion": inf, "count": c, "rarity": next(a["rarity"] for a, _ in items if a["name"] == n),
             "effect": next(a.get("effect") for a, _ in items if a["name"] == n)} for (n, inf), c in out.items()]


_CACHE: dict = {}


def _key(save: dict) -> str:
    """What affects the answer: inventory, equipped set, gear, skills, rebirbs, floor."""
    par = save.get("parrot") or {}
    return repr((sorted(repr((i.get("name"), i.get("count"), i.get("infusionLevel"))) for i in par.get("artifactInventory") or []),
                 par.get("equippedArtifacts"), par.get("equipmentUpgrades"), par.get("skills"), par.get("skillPoints"),
                 em.parrot_rebirbs(save), em.highest_floor(save), pm.temper_levels(save)))


def cached(save: dict) -> dict | None:
    """The plan if it's already computed for this save's artifacts and Parrot, else None."""
    return _CACHE.get(_key(save))


def plan(save: dict, p: "pm.Parrot | None" = None) -> dict:
    """Cached on _key(save)."""
    key = _key(save)
    res = _CACHE.get(key)
    if res is None:
        res = Optimizer(save, p).plan()
        _CACHE.clear()
        _CACHE[key] = res
    return res
