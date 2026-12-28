"""Best Parrot artifact loadouts at every stage of the game.

Rules (game code): 3 artifact slots, +1 at Parrot Rebirb I and +1 at Rebirb II (w0 = 3 + min(2, rebirbs)); only 2 copies
of the same artifact count (h0); mythic relics (Heart of the Veil / Watcher's Oath) use their own relic slot,
and the search tries each set with every relic you own. Floor 1 drops
only commons, Floor 2 up to uncommon, Floor 3+ everything up to legendary (rollRarity).

Objectives, all scored with the hit-by-hit fight simulator in artifact_sim.py (your current gear, SP and buffs):
  boss    - toughest single boss the set beats.
  packs   - toughest enemies it clears as 3 groups of 4.
  singles - toughest enemies it clears as 4 lone enemies, one after another.
  farm    - SP per minute (3 groups of 4) at the best spot that set survives, up to your highest floor.
Search: every possible set when there are few (your own artifacts), otherwise a beam search with a quick score, a full
re-score of the best ones and single-swap polish. Checked against a full search on a live save.
"""
from __future__ import annotations

import itertools
import math
from concurrent.futures import ProcessPoolExecutor

import artifact_sim as sim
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
OBJECTIVES = ("boss", "packs", "singles", "farm")
FIGHT_EFFECTS = pm.EFFECT_DUEL | {"splitter_haste"}
CHAIN_EFFECTS = {"storm_chain", "hunter_momentum"}      # only do something when there's another enemy
BEAM, FINALISTS, FULL_SEARCH = 24, 30, 2500
ALT_TOL = .03


def _keys(objective: str) -> tuple:
    return STAT_KEYS if objective == "boss" else STAT_KEYS + ("moveSpeed",)


def _useful(a: dict, objective: str) -> bool:
    st, eff = a.get("stats") or {}, pm._eff_key(a.get("effect"))
    if any(st.get(k) for k in STAT_KEYS) or eff in FIGHT_EFFECTS:
        return True
    if objective == "boss":
        return False
    return eff in CHAIN_EFFECTS or bool(st.get("moveSpeed")) or (objective == "farm" and bool(eff))


def _prune(cands: list[dict], objective: str) -> list[dict]:
    """Drop artifacts whose stats at least 3 plain-stat ones beat or tie (2 copies of each already fill 5 slots) and
    whose effect does nothing for the objective."""
    def live(a):
        eff = pm._eff_key(a.get("effect"))
        return eff in FIGHT_EFFECTS or (objective != "boss" and eff in CHAIN_EFFECTS) or (objective == "farm" and bool(eff))
    keys, keep = _keys(objective), []
    for a in cands:
        sa = a.get("stats") or {}
        dom = 0 if live(a) else sum(
            1 for b in cands if b is not a
            and all((b.get("stats") or {}).get(k, 0) >= sa.get(k, 0) for k in keys)
            and any((b.get("stats") or {}).get(k, 0) > sa.get(k, 0) for k in keys))
        if dom < 3:
            keep.append(a)
    return keep


def _inf_cap(a: dict) -> int:
    return len(pm.INFUSE_COST[a["rarity"]])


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
        self.awake = pm.relics_awakened(save)
        relic = pm.equipped_relic(par, self.awake)
        self.current = pm.equipped_items(par, self.arts) + relic
        # best copy of each relic you own, the equipped one first so it wins ties
        lv: dict[str, int] = {}
        for it in par.get("artifactInventory") or []:
            if it.get("name") in pm.RELICS:
                lv[it["name"]] = max(lv.get(it["name"], 0), int(it.get("infusionLevel") or 0))
        worn = relic[0][0]["name"] if relic else None
        self.relics = sorted(lv.items(), key=lambda x: (x[0] != worn, x[0]))
        self.ex = sim.extras(save)
        self.bands = sorted(((fl, b, pm.band_health(fl, b)) for fl in range(1, self.floor + 1) for b in range(5)),
                            key=lambda x: x[2], reverse=True)
        self.farm_band = self.farm(self.current, self.floor)[1]
        inf = [i for a, i in self.current if not a.get("relic")]
        self.ideal_inf = round(sum(inf) / len(inf)) if inf else 0      # compare "ideal" sets at your usual infusion

    def farm(self, items: list, floor: int) -> tuple[float, tuple[int, int]]:
        """(SP per minute, (floor, band)) at the best spot for this set: deeper pays more, but the set has to survive there,
        and slow kills can make a shallower spot better. Depth Chronicle counts the floor you're on, not your highest."""
        best, spot, fastest, on, f = 0.0, (1, 0), None, None, None
        mult = pm.artifact_set_bonus(items, floor)["sp_mult"]
        for fl, b, h in self.bands:
            if fl > floor:
                continue
            if fl != on:
                f, on = self.fighter(items, fl), fl
            pay = 60 * mult * pm.sp_per_kill_raw(h)
            gap = sim.PACK_GAP / (sim.SPEED * f.move)              # flight to the next groups
            if best:                                               # could even one-hit kills here beat the best so far?
                if fastest is None:
                    fastest = sim.clear_time(f, f.d * 1e-6, "packs")
                if pay / (fastest + gap) <= best:
                    break
            t = sim.clear_time(f, h, "packs")
            if pay / (t + gap) > best:
                best, spot = pay / (t + gap), (fl, b)
        return best, spot

    # ---- scoring
    def fighter(self, items: list, floor: int, boss: bool = False) -> "sim.Fighter":
        return sim.fighter(self.p, self.ex, items, floor, boss)

    def score(self, items: list, objective: str, floor: int, quick: bool = False,
              guess: float | None = None) -> float:
        """quick: one enemy attack rate and a coarse limit, good enough to rank candidates."""
        if objective == "farm":
            return self.farm(items, floor)[0]
        f = self.fighter(items, floor, objective == "boss")
        if quick:
            return sim.toughest(f, objective, guess, .01)
        return sim.power(f, objective, guess)

    # ---- search
    def best_set(self, objective: str, slots: int, max_rar: int, floor: int, owned_only: bool, inf: int = 0,
                 relic: tuple | None = None) -> tuple[float, list]:
        """relic: (name, infusion) worn with every set."""
        worn = [pm.relic_item(*relic, self.awake)] if relic else []
        pool = []
        for a in self.by_name.values():
            if a["rarity"] not in RAR or RAR.index(a["rarity"]) > max_rar or not _useful(a, objective):
                continue
            if owned_only and a["name"] not in self.owned:
                continue
            pool.append(a)
        self.last_alt = None
        pool = _prune(pool, objective)
        caps = {a["name"]: (min(2, len(self.owned.get(a["name"], []))) if owned_only else 2) for a in pool}
        pool = [a for a in pool if caps[a["name"]] > 0]
        if not pool:
            return 0.0, []
        k = min(slots, sum(caps.values()))
        memo: dict = {}
        rough: dict = {}
        start = [None]          # where quick() starts looking; only set at fixed points, so results never depend on the order

        def items_of(sig):
            used: dict = {}
            out = []
            for n_ in sig:
                c = used.get(n_, 0)
                used[n_] = c + 1
                out.append((self.by_name[n_], self.owned[n_][c] if owned_only else min(inf, _inf_cap(self.by_name[n_]))))
            return out + worn

        def sc(sig):
            if sig not in memo:
                memo[sig] = self.score(items_of(sig), objective, floor, guess=rough.get(sig))
            return memo[sig]

        def quick(sig):
            if sig not in rough:
                rough[sig] = self.score(items_of(sig), objective, floor, quick=True, guess=start[0])
            return rough[sig]

        def can_add(sig, n_):
            return sig.count(n_) < caps[n_]

        names = [a["name"] for a in pool]
        sets = None
        if objective != "farm":
            start[0] = quick((max(names, key=lambda n_: (quick((n_,)), n_)),)) or None
        if math.comb(len(names) + k - 1, k) <= FULL_SEARCH:
            sets = [c for c in itertools.combinations_with_replacement(sorted(names), k)
                    if all(c.count(n_) <= caps[n_] for n_ in set(c))]
            if objective != "farm" and len(sets) > 2 * FINALISTS:
                sets = sorted(sets, key=lambda c: (-quick(c), c))[:2 * FINALISTS]
        else:                                      # grow sets one artifact at a time, keep the best partial sets
            beam = [()]
            for _ in range(k):
                nxt = {tuple(sorted(b + (n_,))) for b in beam for n_ in names if can_add(b, n_)}
                beam = sorted(nxt, key=lambda c: (-quick(c), c))[:BEAM]
                start[0] = quick(beam[0]) or None if objective != "farm" else None
            sets = sorted((c for c in rough if len(c) == k), key=lambda c: (-rough[c], c))[:FINALISTS]
        best = min(sets, key=lambda c: (-sc(c), c))
        # polish: single swaps until nothing improves
        improved = True
        while improved:
            improved = False
            for i_ in range(len(best)):
                for n_ in names:
                    if n_ == best[i_]:
                        continue
                    cand = tuple(sorted(best[:i_] + best[i_ + 1:] + (n_,)))
                    if cand.count(n_) <= caps[n_] and (cand in memo or quick(cand) > .95 * quick(best)) \
                            and sc(cand) > sc(best) * (1 + 1e-9):
                        best, improved = cand, True
                        break
                if improved:
                    break
        self.last_alt = None                       # a quite different set that is nearly as good (within ALT_TOL)
        top = sc(best)
        for sig, v in sorted(memo.items(), key=lambda kv: (-kv[1], kv[0])):
            if top <= 0 or v < top * (1 - ALT_TOL):
                break
            if len(sig) != k:
                continue
            diff = len(sig) - sum(min(sig.count(n_), best.count(n_)) for n_ in set(sig))
            if diff >= 2:
                self.last_alt = (v / top - 1, items_of(sig))
                break
        return top, items_of(best)

    def search(self, job: tuple) -> tuple:
        """best_set(*job) plus its near-tie alternative."""
        sc, items = self.best_set(*job)
        return sc, items, self.last_alt

    def plan(self, workers: int = 0) -> dict:
        cur = {o: self.score(self.current, o, self.floor) for o in OBJECTIVES}
        rows, jobs = [], []
        for label, slots, rar, fl in STAGES:
            mr = min(rar, self.access)
            now = slots == self.slots and (rar == 4 or self.floor <= fl)
            floor = self.floor if now else fl
            rows.append({"label": label, "slots": slots, "maxRarity": RAR[mr], "floor": floor, "current": now})
            for obj in OBJECTIVES if now else ("boss", "packs"):
                for relic in (self.relics or [None]) if now else [None]:
                    jobs.append((len(rows) - 1, (obj, slots, mr, floor, False, self.ideal_inf if now else 0, relic)))
                    if now:
                        jobs.append((len(rows) - 1, (obj, slots, mr, floor, True, 0, relic)))
        found: dict = {}                           # one result per row, objective and own / ideal: the best relic's
        for (i, job), res in zip(jobs, _run(self, [j for _, j in jobs], workers)):
            k = (i, job[0], job[4])
            if k not in found or res[0] > found[k][1][0] * (1 + 1e-9):
                found[k] = (job, res)
        for (i, _, _), (job, (sc, items, alt)) in found.items():
            row, obj, owned = rows[i], job[0], job[4]
            gain = sc / cur[obj] - 1 if cur[obj] > 0 and items else None
            if obj == "farm" and items:
                row["farmOwnedSpot" if owned else "farmSpot"] = self.farm(items, row["floor"])[1]
            if owned:
                row[obj + "Owned"], row[obj + "OwnedGain"] = _names(items), gain
                if alt:
                    row[obj + "OwnedAlt"] = {"items": _names(alt[1]), "vs": alt[0]}
            else:
                row[obj] = _names(items)
                if row["current"]:
                    row[obj + "IdealGain"] = gain
        stages = rows
        return {"slots": self.slots, "access": RAR[self.access], "floor": self.floor, "equipped": _names(self.current),
                "farmBand": {"floor": self.farm_band[0], "band": self.farm_band[1]}, "idealInfusion": self.ideal_inf,
                "stages": stages}


_WORKER: "Optimizer | None" = None


def _init_worker(save: dict) -> None:
    global _WORKER
    _WORKER = Optimizer(save)


def _work(job: tuple) -> tuple:
    return _WORKER.search(job)


def _run(o: Optimizer, jobs: list[tuple], workers: int) -> list[tuple]:
    """Every search, in separate processes when workers > 1 (faster, and the web page stays responsive)."""
    if workers > 1:
        try:
            with ProcessPoolExecutor(workers, initializer=_init_worker, initargs=(o.save,)) as ex:
                return list(ex.map(_work, jobs))
        except (OSError, RuntimeError):      # processes can't start here: do it in this one
            pass
    return [o.search(j) for j in jobs]


def _relic_text(a: dict, inf: int) -> str | None:
    label = {"damage": "damage", "attackSpeed": "attack speed", "maxHealth": "max HP", "lifeRegenMult": "regen"}
    return ", ".join(f"\u00d7{m:.2f} {label[k]}" for k, m in pm.relic_mult([(a, inf)]).items()) \
        + (" (awakened)" if a.get("awake") else "") if a.get("relic") else None


def _names(items: list) -> list[dict]:
    out = {}
    for a, inf in items:
        k = (a["name"], inf)
        out[k] = out.get(k, 0) + 1
    return [{"name": n, "infusion": inf, "count": c,
             "relic": next(_relic_text(a, i) for a, i in items if (a["name"], i) == (n, inf)), "rarity": next(a["rarity"] for a, _ in items if a["name"] == n),
             "effect": next(a.get("effect") for a, _ in items if a["name"] == n)} for (n, inf), c in out.items()]


_CACHE: dict = {}


def _key(save: dict) -> str:
    """What affects the answer: artifacts, gear, floor, and the Parrot's strength. Only the balance between the skills
    and the rough size of the total matter, so plain SP growth doesn't trigger a new search every minute."""
    par = save.get("parrot") or {}
    sk = [pm._num((par.get("skills") or {}).get(k)) for k in ("hp", "damage", "lifeRegen")]
    free = pm._num(par.get("skillPoints"))
    tot = max(1.0, sum(sk) + free)
    return repr((sorted(repr((i.get("name"), i.get("count"), i.get("infusionLevel"))) for i in par.get("artifactInventory") or []
                        if "Aura" not in str(i.get("name"))),
                 par.get("equippedArtifacts"), par.get("relicSlot"), pm.relics_awakened(save), par.get("equipmentUpgrades"), [round(x / tot, 1) for x in sk], round(free / tot, 1),
                 round(math.log2(tot)), {k: round(v, 1) for k, v in sim.extras(save).items()},
                 em.parrot_rebirbs(save), em.highest_floor(save), pm.temper_levels(save)))


def cached(save: dict) -> dict | None:
    """The plan if it's already computed for this save's artifacts and Parrot, else None."""
    return _CACHE.get(_key(save))


def plan(save: dict, p: "pm.Parrot | None" = None, workers: int = 0) -> dict:
    """Cached on _key(save)."""
    key = _key(save)
    res = _CACHE.get(key)
    if res is None:
        res = Optimizer(save, p).plan(workers)
        _CACHE.clear()
        _CACHE[key] = res
    return res
