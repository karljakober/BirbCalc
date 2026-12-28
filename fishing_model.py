"""Bridge fishing model, ported from Birb's game code (v0.12.0, game-D_StoraD.js).

CATCH PICK (game fn F8; used both for the Fishdex and real rolls)
  pool   = fish with no expeditionFloor and minTier <= rod.tier + 1
  bait   = type bait FILTERS the pool to that fish type (consumes 1 bait per catch)
  weight = fish.weight
         * 0.15               if fish.minTier > rod.tier
         * hook profile       bronze x2 uncommon | iron x2.5 rare | gold x3 epic | diamond x4 legendary
                              ancient 1.5/2.5/4 rare/epic/legendary | cursed x3 common
         * lure x3            basic: next-rod/upgrade fish still needed | advanced: undiscovered
                              pro: not housed (aquarium.housedFish flag)
         * 1.15               Precision Cast (d_rod_chance) on basic-lure progression fish
         * contract bonus     non-common fish, Fish Market 'fishing_luck_mult' contract (default 0)
  Deep Dive ("+20% rare fish chance") is not referenced by the catch code in this build.

TIMING (fastest OWNED rod sets speed, not the equipped one)
  cast     = 0.5 s
  reel     = 4*(0.35+0.65*clamp(speedBonus,.05,1)) * 0.75[Fast Reeling] / reelMult, min 0.2
             Critical Cast: 10% of reels are instant -> expected reel * 0.9
  cooldown = max(.25, 3*speedBonus) / (reelMult * 1.33[Fast Reeling] * 1.25[Fish Frenzy])
             * (1 - min(.9, (fishingLevel-1)*0.02)), min 0.05; Omega = 0
  Double Catch: 10% chance of a 2nd fish (rolled with same gear, no extra bait)

REEL MULT (game getFishMultiplier('reel_speed_mult'))
  = activeFishBuffs * aquariumModifier * (1 + contractBonus) * equipped item effects (Wooden Hook 1.05)
  activeFishBuffs = 1 + sum(scaled-1); scaled = 1+3(v-1) for an active shiny, else 1+(v-1)*normalMult
  normalMult      = product of aquarium 'normal_fish_buff_mult' milestones (Aquarium Harmony x1.25)
  aquariumModifier= 1 + (ocean biome tiers * 0.02 + milestone bonuses) * aquarium_buff_mult
  slots           = min(3, 1 + Extra Stomach + aquarium 'fish_buff_slot' milestones)
Not modelled: nest hybrid multipliers, hook memory, seagulls, expedition fishing.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).parent
RARITIES = ["common", "uncommon", "rare", "epic", "legendary", "mythic"]
CAST_SECONDS = 0.5


def load_game_data(path: Path = HERE / "data/game_data.json") -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


GD = load_game_data()
FISH = {f["id"]: f for f in GD["fish"]}
RODS = GD["rods"]
ROD = {r["id"]: r for r in RODS}
ITEM = {i["id"]: i for i in GD["items"]}
UPG = {u["id"]: u for u in GD["upgrades"]}
AQ = GD["aquarium"]
BRIDGE, NEST_RIVER = "bridge", "nest-river"
LOC_NAME = {BRIDGE: "the Bridge", NEST_RIVER: "the Nest River"}
LOC_HOW = {BRIDGE: "fish from the Bridge", NEST_RIVER: "fish from the river bank (or bridge) in the Nest"}


def fish_at(f: dict, loc: str) -> bool:
    """Game ty: a fish with exclusiveLocation bites only there; otherwise the Bridge has every non-Expedition fish
    and the Nest River only river and freshwater fish."""
    if (f.get("expeditionFloor") or 0) > 0 or f.get("type") == "expedition":
        return False
    if f.get("exclusiveLocation"):
        return f["exclusiveLocation"] == loc
    return loc == BRIDGE or f.get("type") in ("river", "freshwater")


BRIDGE_FISH = [f for f in GD["fish"] if fish_at(f, BRIDGE)]
NEST_FISH = [f for f in GD["fish"] if fish_at(f, NEST_RIVER)]
LOCAL_FISH = BRIDGE_FISH + [f for f in NEST_FISH if f not in BRIDGE_FISH]   # everything Birb can catch outside Expeditions
LOC_POOL = {BRIDGE: BRIDGE_FISH, NEST_RIVER: NEST_FISH}
BAITS = [i for i in GD["items"] if i["effect"]["type"] == "type_boost"]


def base_id(fid: str) -> str:
    return fid[:-7] if fid.endswith("__shiny") else fid


def name(fid: str) -> str:
    f = FISH.get(base_id(fid))
    return str(f["name"]) if f else fid


# ===================================================================== state
@dataclass
class Setup:
    rod_id: str = "rod_simple"
    bait_id: str | None = None
    hook_id: str | None = None
    lure_id: str | None = "lure_basic"
    owned_rods: list[str] = field(default_factory=lambda: ["rod_simple"])
    inventory: dict[str, int] = field(default_factory=dict)        # base id -> count (incl. shiny)
    shiny_inventory: dict[str, int] = field(default_factory=dict)  # base id -> shiny count
    discovered: set[str] = field(default_factory=set)
    housed_flag: set[str] = field(default_factory=set)   # aquarium.housedFish true (Pro Lure uses this)
    in_aquarium: set[str] = field(default_factory=set)   # housed OR released shiny OR researched (game TR)
    shiny_released: set[str] = field(default_factory=set)
    legacy_milestones: int = 0
    upgrades: set[str] = field(default_factory=set)
    evolution: int = 0
    level: int = 1
    active_fish: list[str] = field(default_factory=list)
    active_buff_times: dict[str, float] = field(default_factory=dict)  # fish id -> activatedAt ms
    third_slot_flag: bool = False
    contract_reel_bonus: float = 0.0
    contract_luck_bonus: float = 0.0
    unlocked_hooks: list[str] = field(default_factory=list)
    unlocked_lures: list[str] = field(default_factory=lambda: ["lure_basic"])
    moneta: float = 0.0
    locked_fish: set[str] = field(default_factory=set)
    timing_fish: list[str] | None = None  # override active buffs for timing (e.g. best loadout)
    nest_river: bool = False   # the Nest is open, so Birb can fish the Nest River (game: fishing in the Nest map)

    @classmethod
    def from_save(cls, save: dict) -> "Setup":
        fi = save.get("fishing", {})
        inv: dict[str, int] = {}
        shiny: dict[str, int] = {}
        for e in save.get("fishInventory", []):
            b, n = base_id(e["fishId"]), max(0, int(e.get("count") or 0))
            inv[b] = inv.get(b, 0) + n
            if e["fishId"].endswith("__shiny"):
                shiny[b] = shiny.get(b, 0) + n
        aq = save.get("aquarium", {}) or {}
        housed = {k for k, v in (aq.get("housedFish") or {}).items() if v is True}
        released = {base_id(k) for k, v in (aq.get("releasedShinyFishes") or {}).items() if v is True}
        researched = {base_id(k) for k, v in (aq.get("researchedFishCounts") or {}).items() if (v or 0) >= 1}
        return cls(
            rod_id=fi.get("equippedRodId", "rod_simple"),
            bait_id=fi.get("equippedBaitId"),
            hook_id=fi.get("equippedHookId"),
            lure_id=fi.get("equippedLureId"),
            owned_rods=fi.get("ownedRods", ["rod_simple"]),
            inventory=inv,
            shiny_inventory=shiny,
            discovered=set(save.get("discoveredFish", [])),
            housed_flag=housed,
            in_aquarium=housed | released | researched,
            shiny_released=released,
            legacy_milestones=int(aq.get("legacyResonanceMilestoneCount") or 0),
            upgrades={k for k, v in (save.get("sunflowerUpgrades") or {}).items() if (v or 0) >= 1},
            evolution=int(save.get("evolutionCount") or 0),
            level=int(fi.get("level", 1)),
            active_fish=list(save.get("activeFishIds") or ([save["activeFishId"]] if save.get("activeFishId") else [])),
            active_buff_times={k: float(v.get("activatedAt") or 0) for k, v in (save.get("activeFishBuffs") or {}).items()},
            third_slot_flag=bool(save.get("fishBuffThirdSlotUnlocked")),
            unlocked_hooks=fi.get("unlockedHooks", []),
            unlocked_lures=fi.get("unlockedLures", ["lure_basic"]),
            moneta=float((save.get("resources") or {}).get("monetariaMoneta") or 0),
            nest_river=bool((save.get("nest") or {}).get("unlocked")),
            locked_fish=set(save.get("lockedFish") or []),
        )

    def __setattr__(self, k, v) -> None:     # reassigning a field (the CLI sets timing_fish) drops the fingerprint
        self.__dict__.pop("_fp", None)
        self.__dict__.pop("_tk", None)
        object.__setattr__(self, k, v)

    def fp(self) -> tuple:
        """Content fingerprint for the memo caches. Several model modules each build their own Setup from the same
        save, so caching by object identity missed; equal content now shares catch tables and timings. Cached per
        object and dropped when a field is reassigned (fields' contents are never modified in place)."""
        f = self.__dict__.get("_fp")
        if f is None:
            f = self.__dict__["_fp"] = (
                self.rod_id, self.bait_id, self.hook_id, self.lure_id, tuple(self.owned_rods),
                frozenset(self.inventory.items()), frozenset(self.shiny_inventory.items()), frozenset(self.discovered),
                frozenset(self.housed_flag), frozenset(self.in_aquarium), frozenset(self.shiny_released),
                self.legacy_milestones, frozenset(self.upgrades), self.evolution, self.level, tuple(self.active_fish),
                frozenset(self.active_buff_times.items()), self.third_slot_flag, self.contract_reel_bonus,
                self.contract_luck_bonus, tuple(self.unlocked_hooks), tuple(self.unlocked_lures), self.moneta,
                frozenset(self.locked_fish), None if self.timing_fish is None else tuple(self.timing_fish),
                self.nest_river)
        return f


_MEMO: dict = {}   # (kind, Setup fingerprint, args) -> result; shared read-only results, cleared when it grows


def _memo(key, fn):
    hit = _MEMO.get(key)
    if hit is None:
        if len(_MEMO) > 20000:
            _MEMO.clear()
        hit = _MEMO[key] = fn()
    return hit


_TABLES: dict = {}   # catch tables keyed only by what changes them, so they survive new saves (inventory, buffs, ...)


def _table(key, fn):
    hit = _TABLES.get(key)
    if hit is None:
        if len(_TABLES) > 30000:
            _TABLES.clear()
        hit = _TABLES[key] = fn()
    return hit


def _table_key(s: "Setup", lure_id: str | None, prog) -> tuple:
    """The parts of a Setup a catch table depends on besides the gear: the lure's fish list, Rod Chance and luck."""
    ks = s.__dict__.get("_tk")
    if ks is None:
        ks = s.__dict__["_tk"] = {"lure_advanced": frozenset(s.discovered), "lure_pro": frozenset(s.housed_flag),
                                  "prec": "d_rod_chance" in s.upgrades}
    return (frozenset(prog) if lure_id == "lure_basic" else ks.get(lure_id), ks["prec"], s.contract_luck_bonus)


# ================================================================== aquarium
def aquarium_points(s: Setup) -> int:
    # hot (tens of thousands of calls per refresh): memoized by Setup content
    return _memo(("aqpts", s.fp()), lambda: sum(AQ["rarityPoints"][f["rarity"]] * (2 if f["id"] in s.shiny_released else 1)
                                               for f in GD["fish"] if f["id"] in s.in_aquarium))


def aquarium_milestones(s: Setup) -> list[dict]:
    pts = aquarium_points(s)
    ms = AQ["milestones"]
    legacy = max(0, min(len(ms), s.legacy_milestones))
    return [m for i, m in enumerate(ms) if i < legacy or pts >= m["pointsRequired"]]


def _mprod(s: Setup, reward: str) -> float:
    p = 1.0
    for m in aquarium_milestones(s):
        if m["rewardType"] == reward:
            p *= max(1, m["rewardValue"])
    return p


def normal_buff_mult(s: Setup) -> float:
    return _mprod(s, "normal_fish_buff_mult")


def shiny_buff_duration_ms(s: Setup) -> float:
    return 864e5 + sum(3600e3 * max(0, m["rewardValue"]) for m in aquarium_milestones(s)
                       if m["rewardType"] == "shiny_buff_duration_hours")


def biome_status(s: Setup, biome: dict) -> dict:
    members = [f for f in GD["fish"] if f.get("type") in biome["fishTypes"]]
    housed = [f for f in members if f["id"] in s.in_aquarium]
    shiny = [f for f in housed if f["id"] in s.shiny_released]
    ratio = len(housed) / len(members) if members else 0
    tiers = sum(1 for t in AQ["biomeTierThresholds"] if ratio >= t)
    prestige = bool(members) and len(housed) == len(members) and len(shiny) == len(members)
    return {"id": biome["id"], "modifier": biome["modifierType"], "housed": len(housed), "total": len(members),
            "ratio": ratio, "tiers": tiers + (1 if prestige else 0)}


def aquarium_modifier(s: Setup, effect: str) -> float:
    if effect == "sell_mult":
        return 1.0
    i = sum(biome_status(s, b)["tiers"] * AQ["biomeBonusPerTier"][b["id"]] for b in AQ["biomes"] if b["modifierType"] == effect)
    i += sum(max(0, m["rewardValue"] - 1) for m in aquarium_milestones(s) if m["rewardType"] == effect)
    return 1 + i * _mprod(s, "aquarium_buff_mult")


def buff_slots(s: Setup) -> int:
    extra = 1 if "d_double_fish_buff" in s.upgrades else 0
    if extra and (s.third_slot_flag or len(s.active_fish) >= 3):
        return 3
    bonus = sum(int(m["rewardValue"]) for m in aquarium_milestones(s) if m["rewardType"] == "fish_buff_slot")
    return max(1, min(3, 1 + extra + bonus))


# ===================================================================== buffs
def scaled_buff(s: Setup, fid: str, now_ms: float | None = None, assume_fresh_shiny: bool = False) -> float:
    f = FISH.get(base_id(fid))
    if not f or not f.get("effect"):
        return 1.0
    d = f["effect"]["value"] - 1
    if fid.endswith("__shiny"):
        t0 = time.time() * 1000 if assume_fresh_shiny else s.active_buff_times.get(fid, 0)
        now = now_ms or time.time() * 1000
        if t0 > 0 and t0 + shiny_buff_duration_ms(s) > now:
            return 1 + 3 * d
    return 1 + d * normal_buff_mult(s)


def active_buff_mult(s: Setup, effect: str, fish_ids: list[str] | None = None, fresh_shiny: bool = False) -> float:
    tot = 0.0
    for fid in (s.active_fish if fish_ids is None else fish_ids):
        f = FISH.get(base_id(fid))
        if f and f.get("effect", {}).get("type") == effect:
            tot += scaled_buff(s, fid, assume_fresh_shiny=fresh_shiny) - 1
    return max(0.0, 1 + tot)


def item_mult(effect: str, *item_ids: str | None) -> float:
    m = 1.0
    for iid in item_ids:
        it = ITEM.get(iid or "")
        if it and it["effect"]["type"] == effect:
            m *= it["effect"]["value"]
    return m


def reel_mult(s: Setup, fish_ids: list[str] | None = None, hook_id: str | None = "__keep",
              lure_id: str | None = "__keep", bait_id: str | None = "__keep", fresh_shiny: bool = False) -> float:
    hook_id = s.hook_id if hook_id == "__keep" else hook_id
    lure_id = s.lure_id if lure_id == "__keep" else lure_id
    bait_id = s.bait_id if bait_id == "__keep" else bait_id
    return (active_buff_mult(s, "reel_speed_mult", fish_ids, fresh_shiny) * aquarium_modifier(s, "reel_speed_mult")
            * (1 + s.contract_reel_bonus) * item_mult("reel_speed_mult", bait_id, lure_id, hook_id))


def buff_catalogue(s: Setup) -> dict[str, list[dict]]:
    """Every fish buff grouped by effect type, best first, with your ownership/aquarium status."""
    nm = normal_buff_mult(s)
    out: dict[str, list[dict]] = {}
    for f in GD["fish"]:
        e = f.get("effect")
        if not e:
            continue
        d = e["value"] - 1
        out.setdefault(e["type"], []).append({
            "id": f["id"], "name": f["name"], "rarity": f["rarity"], "type": f.get("type"),
            "value": e["value"], "normal_value": 1 + d * nm, "shiny_value": 1 + 3 * d,
            "owned": s.inventory.get(f["id"], 0), "owned_shiny": s.shiny_inventory.get(f["id"], 0),
            "in_aquarium": f["id"] in s.in_aquarium, "bridge": f in BRIDGE_FISH, "minTier": f.get("minTier", 0),
        })
    for v in out.values():
        v.sort(key=lambda x: -x["value"])
    return out


def best_buff_loadout(s: Setup, effect: str = "reel_speed_mult", owned_only: bool = True) -> list[str]:
    """Buffs stack additively, so the best loadout is simply the top-N values."""
    cands = [b for b in buff_catalogue(s).get(effect, []) if not owned_only or b["owned"] > 0]
    return [b["id"] for b in cands[: buff_slots(s)]]


# ================================================================ catch odds
def next_rod(owned: list[str], evolution: int | None = None) -> dict | None:
    rest = sorted((r for r in RODS if r["id"] not in set(owned)
                   and (evolution is None or (r.get("evolutionRequired") or 0) <= evolution)), key=lambda r: r["tier"])
    return rest[0] if rest else None


def max_rod_tier(s: "Setup") -> int:
    return max((ROD[r]["tier"] for r in s.owned_rods if r in ROD), default=0)


def rods_to_tier(s: "Setup", tier: int) -> list[dict] | None:
    """Unowned rods to craft, in order, until you own one of `tier` (None = evolution-locked)."""
    out = []
    for r in sorted((r for r in RODS if r["id"] not in set(s.owned_rods)), key=lambda r: r["tier"]):
        if max_rod_tier(s) >= tier or (out and out[-1]["tier"] >= tier):
            break
        if (r.get("evolutionRequired") or 0) > s.evolution:
            return None
        out.append(r)
    return out


SEAGULL_FLOORS = (1, 2, 4, 6)       # game seagull routes expedition_f1/f2/f4/f6; other floors' fish are manual only
FLOOR_TITLE = {10: "Vigil Woods"}   # game aQ: floor 10 = Night mode, needs Parrot Rebirb III (sn: rebirbCount >= 3)
VIGIL_FLOOR, VIGIL_REBIRBS = 10, 3


HM_ID = "d_archivist_hook_memory"   # Archivist tree W2, after Abyssal Workshop (W1); 2M Moneta
HM_MIN_SPEEDUP = 2.0                # a fish is a Hook Memory target when the bonus at least halves its time


def hm_state(save: dict) -> dict:
    """Game qN/QN/GN: Hook Memory's target, misses since it was last caught, and gain per miss
    (+0.01%; Prismatic Lens +0.02% plus +0.002% per Lens Polish)."""
    ws = ((save.get("fishing") or {}).get("abyssalWorkshop")) or {}
    owned = ((save.get("sunflowerUpgrades") or {}).get(HM_ID) or 0) >= 1
    lens = ws.get("lensCrafted") is True
    gain = 2e-4 + 2e-5 * int(ws.get("lensPolish") or 0) if lens else 1e-4
    tgt = ws.get("memoryTargetId") if isinstance(ws.get("memoryTargetId"), str) else None
    return {"owned": owned, "target": tgt if owned else None, "misses": int(ws.get("memoryMisses") or 0) if tgt else 0,
            "gain": gain}


def hm_casts(p0: float, gain: float, misses: int = 0, n: int = 1, q: float = 0.9) -> float:
    """Casts (in the target's pool) to catch n with ~q odds while Hook Memory targets it: the weight grows by
    `gain` per other catch, w = 1 + gain*misses, and resets on each catch. For rare fish the hazard is ~p0*w, so the
    cumulative hazard after N casts is p0*(N*(1 + gain*m) + gain*N^2/2); solved for -ln(1-q) (one catch) or for 1 per
    catch (several, scaled by casts_for's spread)."""
    if p0 <= 0:
        return math.inf
    if gain <= 0:
        return casts_for(n, p0, q)

    def solve(H, m):
        a, b = p0 * gain / 2, p0 * (1 + gain * m)
        return (-b + math.sqrt(b * b + 4 * a * H)) / (2 * a)
    if n <= 1:
        return solve(-math.log(1 - q), misses)
    each = solve(1.0, 0)
    return (solve(1.0, misses) + each * (n - 1)) * casts_for(n, p0, q) * p0 / n


def luck_buffs(save: dict, now_ms: float | None = None) -> list[tuple[float, float]]:
    """Active Fish Market Fishing Luck contract buffs as [(hours left, luck bonus while at least that long)], longest
    last: bonuses add across contracts (game getUncommonPlusWeightMultiplier: uncommon+ weight x(1 + sum))."""
    now = time.time() * 1000 if now_ms is None else now_ms
    mk = (save.get("aquarium") or {}).get("market") or {}
    lst = (mk.get("activeContractBuffs") or {}).get("fishing_luck_mult") or []
    bufs = sorted(((float(b["expiresAt"]) - now) / 3.6e6, float(b.get("value") or 0))
                  for b in (lst if isinstance(lst, list) else [lst])
                  if b and float(b.get("expiresAt") or 0) > now and float(b.get("value") or 0) > 0)
    out = []
    for i, (h, _) in enumerate(bufs):
        out.append((h, sum(v for _, v in bufs[i:])))
    return out


def setup_p(s: "Setup", b: dict, fish_id: str, luck: float) -> float:
    """Per-cast chance of fish_id with setup row b (from best_setup_for / expedition_setup_for) at a given luck bonus."""
    if abs(luck - s.contract_luck_bonus) < 1e-12:
        return b["p"]
    s2 = Setup(**{k: v for k, v in s.__dict__.items() if not k.startswith("_")})
    s2.contract_luck_bonus = luck
    rows = (expedition_catch_table(s2, b["floor"], b["rod"], b["hook"], b["lure"]) if b.get("floor") else
            catch_table(s2, b["rod"], b.get("bait"), b["hook"], b["lure"], None, b.get("loc") or BRIDGE))
    return next((x["p"] for x in rows if x["fish"]["id"] == fish_id), b["p"])


def casts_segments(segs: list[tuple[float, float]], gain: float, misses: int = 0, q: float = 0.9) -> float:
    """Casts for ~q odds of one catch when the per-cast chance changes over time: segs = [(chance, casts it lasts)],
    the last one open-ended. With Hook Memory (gain > 0) the weight grows by gain per cast across segments, so the
    hazard is p_i*(1 + gain*(misses + N)); without it, p_i."""
    H, done = -math.log(1 - q), 0.0
    for i, (p, n) in enumerate(segs):
        last = i == len(segs) - 1
        if p <= 0:
            if last:
                return math.inf
            done += n
            continue
        w0 = 1 + gain * (misses + done)                      # hazard over x more casts: p*(w0*x + gain*x^2/2)
        need = H
        if gain > 0:
            a, bq = p * gain / 2, p * w0
            x = (-bq + math.sqrt(bq * bq + 4 * a * need)) / (2 * a)
        else:
            x = need / p
        if last or x <= n:
            return done + x
        H -= p * (w0 * n + gain * n * n / 2)
        done += n
    return math.inf


def hm_speedup(p0: float, gain: float, n: int = 1) -> float:
    return casts_for(n, p0) / max(1e-9, hm_casts(p0, gain, 0, n))


def floor_label(fl: int) -> str:
    return f"{FLOOR_TITLE[fl]} (Expedition floor {fl})" if fl in FLOOR_TITLE else f"Expedition Floor {fl}"


def manual_floor(fish_id: str) -> int | None:
    """Expedition floor of a fish that seagulls can't fetch (you fish it yourself on that floor), else None."""
    f = FISH.get(fish_id) or {}
    fl = int(f.get("expeditionFloor") or 0)
    return fl if f.get("type") == "expedition" and 0 < fl < 1000 and fl not in SEAGULL_FLOORS else None


def expedition_setup_for(s: "Setup", fish_id: str) -> list[dict]:
    """Manual fishing on a fish's Expedition floor: every owned rod/hook/lure, best per hour first. No bait row: no
    bait boosts Expedition catches (Shiny Expedition Bait only raises the shiny chance). Memoized; copies returned."""
    return [dict(x) for x in _memo(("exp_best", s.fp(), fish_id), lambda: _expedition_setup_for(s, fish_id))]


def _expedition_setup_for(s: "Setup", fish_id: str) -> list[dict]:
    fl = int((FISH.get(fish_id) or {}).get("expeditionFloor") or 0)
    if not fl:
        return []
    rods, _, hooks, lures = gear_options(s)
    prog, res = progression_fish(s), []
    per_hour = {(h, l): cycle_seconds(s, hook_id=h, lure_id=l)["fish_per_hour"] for h in hooks for l in lures}
    for r in rods:
        for h in hooks:
            for l in lures:
                p = next((x["p"] for x in expedition_catch_table(s, fl, r, h, l, prog) if x["fish"]["id"] == fish_id), 0)
                if p > 0:
                    res.append({"rod": r, "bait": None, "hook": h, "lure": l, "p": p, "floor": fl,
                                "per_hour": p * per_hour[h, l]})
    cur_tier = ROD[s.rod_id]["tier"] if s.rod_id in ROD else None

    def keep(x):
        m = (ROD[x["rod"]]["tier"] == cur_tier) + (x["hook"] == s.hook_id) + (x["lure"] == s.lure_id)
        return x["per_hour"] * (1 + STICKY * m)
    return sorted(res, key=lambda x: -keep(x))


def catch_block(s: "Setup", fish_id: str) -> str | None:
    """Why you can't catch fish_id yourself right now (None = catchable)."""
    f = FISH.get(fish_id)
    if not f:
        return "unknown fish"
    if manual_floor(fish_id):
        return (f"{floor_label(manual_floor(fish_id))} fish: seagulls can't fish there, so catch it yourself "
                f"on an Expedition run to that floor")
    if f.get("type") == "expedition":
        return (f"Expedition Floor {f.get('expeditionFloor')} fish: send a seagull to that floor "
                f"(needs Scout Gull and the floor reached)")
    if best_setup_for(s, fish_id):
        return None
    mt = int(f.get("minTier") or 0)
    if mt > max_rod_tier(s) + 1:
        return f"needs a tier-{mt - 1}+ rod to appear (you have tier {max_rod_tier(s)})"
    return "not catchable with your gear"


def upgrade_fish_needed(s: Setup) -> set[str]:
    """Fish used as cost by unbought upgrades whose prerequisite you own (approximates 'visible & unlocked')."""
    need = set()
    for u in GD["upgrades"]:
        cur, cost = u.get("costCurrency"), u.get("cost")
        if cur not in FISH or u["id"] in s.upgrades or not cost:
            continue
        if u.get("requires") and u["requires"] not in s.upgrades:
            continue
        if (u.get("evolutionRequired") or 0) > s.evolution:
            continue
        if s.inventory.get(cur, 0) < cost:
            need.add(cur)
    return need


def needed_counts(s: Setup) -> dict[str, int]:
    """fish id -> count still required by next rod / unlocked upgrades (total needed, not remaining).
    The next rod ignores its Evolution gate: its fish can be collected ahead of time (e.g. Echo's Expedition fish)."""
    need: dict[str, int] = {}
    r = next_rod(s.owned_rods)
    for c in (r["cost"] if r else []):
        need[c["fishId"]] = max(need.get(c["fishId"], 0), c["count"])
    for u in GD["upgrades"]:
        cur = u.get("costCurrency")
        if cur in FISH and u["id"] not in s.upgrades and u.get("cost") and (not u.get("requires") or u["requires"] in s.upgrades):
            need[cur] = max(need.get(cur, 0), u["cost"])
    return need


def reserved_count(s: Setup, fish_id: str) -> int:
    """Port of game getFishReservedCountForPendingUnlocks: copies held back for ALL unowned rods,
    locked hooks/lures and currently-needed fish-cost sunflower upgrades."""
    n = 0
    for r in RODS:
        if r["id"] not in s.owned_rods:
            n += sum(c["count"] for c in r["cost"] if c["fishId"] == fish_id)
    for it in GD["items"]:
        if it["type"] == "hook" and it["id"] in s.unlocked_hooks or it["type"] == "lure" and it["id"] in s.unlocked_lures:
            continue
        if it["type"] in ("hook", "lure"):
            n += sum(c["count"] for c in it["cost"] if c.get("type") == "fish" and c.get("id") == fish_id)
    for u in GD["upgrades"]:
        if u.get("costCurrency") != fish_id:
            continue
        lv, mx = (1 if u["id"] in s.upgrades else 0), (u.get("maxLevel") or 1)
        if lv >= mx or (u.get("evolutionRequired") is not None and s.evolution < u["evolutionRequired"]):
            continue
        if u.get("requires") and u["requires"] not in s.upgrades:
            continue
        n += math.ceil(u.get("cost") or u.get("baseCost") or 0) * max(1, mx - lv)
    return n




def donation_status(s: Setup, fish_id: str) -> dict:
    """Mirrors the game's donate preview for a normal (non-shiny) copy."""
    normal = s.inventory.get(fish_id, 0) - s.shiny_inventory.get(fish_id, 0)
    reserved = reserved_count(s, fish_id)
    usable = max(0, normal - reserved)
    if fish_id in s.in_aquarium:
        reason = "already housed"
    elif fish_id in s.locked_fish:
        reason = "locked"
    elif usable <= 0:
        reason = f"reserved: have {normal}, {reserved} held for unlocks" if normal > 0 else "none owned"
    else:
        reason = ""
    return {"normal": normal, "reserved": reserved, "usable": usable, "can_donate": not reason, "reason": reason,
            "copies_needed": 0 if not reason else (reserved + 1 - normal if normal > 0 and fish_id not in s.in_aquarium else None)}


def shiny_donatable(s: Setup) -> list[dict]:
    """Port of the game's shiny donate preview: a shiny copy can be donated once per species, even if the normal one
    is already housed. It counts double (points 2x rarity instead of 1x) and also houses the species."""
    out = []
    for f in GD["fish"]:
        fid = f["id"]
        if s.shiny_inventory.get(fid, 0) <= 0 or fid in s.shiny_released or fid + "__shiny" in s.locked_fish:
            continue
        r = AQ["rarityPoints"][f["rarity"]]
        before = r if fid in s.in_aquarium else 0
        out.append({"fish": f, "points": 2 * r - before, "was_housed": fid in s.in_aquarium})
    return out


def progression_fish(s: Setup) -> set[str]:
    return _memo(("prog", s.fp()), lambda: _progression_fish(s))   # shared: callers must not modify it


def _progression_fish(s: Setup) -> set[str]:
    r = next_rod(s.owned_rods, s.evolution)
    need = {c["fishId"] for c in (r["cost"] if r else []) if s.inventory.get(c["fishId"], 0) < c["count"]}
    return need | upgrade_fish_needed(s)


HOOK_PROFILE = {
    "hook_bronze": {"uncommon": 2}, "hook_iron": {"rare": 2.5}, "hook_gold": {"epic": 3},
    "hook_diamond": {"legendary": 4}, "hook_ancient": {"legendary": 4, "epic": 2.5, "rare": 1.5},
    "hook_cursed": {"common": 3},
}


def bait_type(bait_id: str | None) -> str | None:
    it = ITEM.get(bait_id or "")
    if it and it["type"] == "consumable" and it["effect"]["type"] in ("type_boost", "shiny_type_boost"):
        return it["effect"].get("targetType")
    return None


def locations(s: Setup) -> list[str]:
    return [BRIDGE] + ([NEST_RIVER] if s.nest_river else [])


def catch_table(s: Setup, rod_id: str | None = None, bait_id: str | None = "__keep",
                hook_id: str | None = "__keep", lure_id: str | None = "__keep",
                _prog: set[str] | None = None, loc: str = BRIDGE) -> list[dict]:
    """Rows are shared between callers (memoized): read them, don't modify them."""
    prog = progression_fish(s) if _prog is None else _prog
    rod_id = rod_id or s.rod_id
    bait_id = s.bait_id if bait_id == "__keep" else bait_id
    hook_id = s.hook_id if hook_id == "__keep" else hook_id
    lure_id = s.lure_id if lure_id == "__keep" else lure_id
    return _table(("catch", rod_id, bait_id, hook_id, lure_id, loc, _table_key(s, lure_id, prog)),
                  lambda: _catch_table(s, rod_id, bait_id, hook_id, lure_id, prog, loc))


def _pool(loc: str, tier: int, bt: str | None) -> list[dict]:
    """Fish that can bite at loc with a rod of this tier and a bait for type bt (all of them if none has that type)."""
    def build():
        pool = [f for f in LOC_POOL[loc] if (f.get("minTier") or 0) <= tier + 1]
        return ([f for f in pool if f.get("type") == bt] or pool) if bt else pool
    return _table(("pool", loc, tier, bt), build)


def _catch_table(s: Setup, rod_id, bait_id, hook_id, lure_id, _prog, loc) -> list[dict]:
    rod = ROD[rod_id or s.rod_id]
    bait_id = s.bait_id if bait_id == "__keep" else bait_id
    hook_id = s.hook_id if hook_id == "__keep" else hook_id
    lure_id = s.lure_id if lure_id == "__keep" else lure_id
    pool = _pool(loc, rod["tier"], bait_type(bait_id))
    prog = progression_fish(s) if _prog is None else _prog
    prec = 1.15 if "d_rod_chance" in s.upgrades else 1.0
    hp = HOOK_PROFILE.get(hook_id or "", {})
    luck = max(1.0, 1 + s.contract_luck_bonus)
    rows = []
    for f in pool:
        w = max(1e-12, float(f.get("weight") or 0))
        if (f.get("minTier") or 0) > rod["tier"]:
            w *= 0.15
        w *= hp.get(f["rarity"], 1)
        if (lure_id == "lure_basic" and f["id"] in prog) or (lure_id == "lure_advanced" and f["id"] not in s.discovered) \
                or (lure_id == "lure_pro" and f["id"] not in s.housed_flag):
            w *= 3
        if lure_id == "lure_basic" and f["id"] in prog:
            w *= prec
        if f["rarity"] != "common":
            w *= luck
        rows.append({"fish": f, "weight": max(1e-12, w)})
    tot = sum(r["weight"] for r in rows)
    for r in rows:
        r["p"] = r["weight"] / tot if tot else 0
    rows.sort(key=lambda r: -r["p"])
    return rows


RARITY_MIN_TIER = {"common": 0, "uncommon": 2, "rare": 4, "epic": 6, "legendary": 8, "mythic": 8}   # game xB / CB


def expedition_catch_table(s: Setup, floor: int, rod_id: str | None = None, hook_id: str | None = "__keep",
                           lure_id: str | None = "__keep", _prog: set[str] | None = None) -> list[dict]:
    prog = progression_fish(s) if _prog is None else _prog
    rod_id = rod_id or s.rod_id
    hook_id = s.hook_id if hook_id == "__keep" else hook_id
    lure_id = s.lure_id if lure_id == "__keep" else lure_id
    return _table(("exp", floor, rod_id, hook_id, lure_id, _table_key(s, lure_id, prog)),
                  lambda: _expedition_catch_table(s, floor, rod_id, hook_id, lure_id, prog))


def _expedition_catch_table(s: Setup, floor: int, rod_id: str | None = None, hook_id: str | None = "__keep",
                            lure_id: str | None = "__keep", _prog: set[str] | None = None) -> list[dict]:
    """Game F8 with location {kind: expedition, floor}: that floor's Expedition fish, weighted by
    expeditionCatchChance; the rod must reach the rarity's tier (no 0.15 'too deep' penalty like the bridge);
    hook profile, lure objective, Rod Chance and luck as on the bridge. No bait (no Expedition-type baits exist)."""
    rod = ROD[rod_id or s.rod_id]
    hook_id = s.hook_id if hook_id == "__keep" else hook_id
    lure_id = s.lure_id if lure_id == "__keep" else lure_id
    pool = [f for f in GD["fish"] if f.get("expeditionFloor") == floor and (f.get("expeditionCatchChance") or 0) > 0
            and rod["tier"] >= RARITY_MIN_TIER.get(f["rarity"], 8)]
    prog = progression_fish(s) if _prog is None else _prog
    prec = 1.15 if "d_rod_chance" in s.upgrades else 1.0
    hp = HOOK_PROFILE.get(hook_id or "", {})
    luck = max(1.0, 1 + s.contract_luck_bonus)
    rows = []
    for f in pool:
        w = max(1e-12, float(f.get("expeditionCatchChance") or 0)) * hp.get(f["rarity"], 1)
        if (lure_id == "lure_basic" and f["id"] in prog) or (lure_id == "lure_advanced" and f["id"] not in s.discovered)                 or (lure_id == "lure_pro" and f["id"] not in s.housed_flag):
            w *= 3
        if lure_id == "lure_basic" and f["id"] in prog:
            w *= prec
        if f["rarity"] != "common":
            w *= luck
        rows.append({"fish": f, "weight": max(1e-12, w)})
    tot = sum(r["weight"] for r in rows)
    for r in rows:
        r["p"] = r["weight"] / tot if tot else 0
    rows.sort(key=lambda r: -r["p"])
    return rows


# ==================================================================== timing
def fastest_owned_rod(owned: list[str]) -> dict:
    best = RODS[0]
    for r in RODS:
        if r["id"] in owned and r["speedBonus"] < best["speedBonus"]:
            best = r
    return best


def cycle_seconds(s: Setup, rm: float | None = None, **reel_kw) -> dict:
    k = tuple(sorted((a, tuple(v) if isinstance(v, (list, set, tuple)) else v) for a, v in reel_kw.items()))
    return dict(_memo(("cyc", s.fp(), rm, k), lambda: _cycle_seconds(s, rm, **reel_kw)))


def _cycle_seconds(s: Setup, rm: float | None = None, **reel_kw) -> dict:
    rod = fastest_owned_rod(s.owned_rods)
    sb = float(rod["speedBonus"])
    if s.timing_fish is not None and "fish_ids" not in reel_kw:
        reel_kw["fish_ids"] = s.timing_fish
    rm = reel_mult(s, **reel_kw) if rm is None else rm
    fast = "d_fast_reeling" in s.upgrades
    if sb == 0:
        cd = 0.0
    else:
        div = rm * (1.33 if fast else 1) * (1.25 if "d_fish_frenzy" in s.upgrades else 1)
        cd = max(0.05, max(0.25, 3 * sb) / div * (1 - min(0.9, max(0, (max(1, s.level) - 1) * 0.02))))
    reel = 4 * (0.35 + 0.65 * max(0.05, min(1, sb))) * (0.75 if fast else 1)
    reel = max(0.2, reel / rm)
    reel_exp = reel * (0.9 if "d_critical_reel" in s.upgrades else 1)
    cyc = CAST_SECONDS + reel_exp + cd
    fish_per_cycle = 1.1 if "d_double_catch" in s.upgrades else 1.0
    return {"speed_rod": rod["name"], "reel_mult": rm, "cast": CAST_SECONDS, "reel": reel, "reel_expected": reel_exp,
            "cooldown": cd, "cycle": cyc, "casts_per_hour": 3600 / cyc, "fish_per_hour": 3600 / cyc * fish_per_cycle}


# ============================================================ optimizers
def gear_options(s: Setup, include_locked_lures: bool = False):
    baits = [None] + [b["id"] for b in BAITS if (b.get("evolutionRequired") or 0) <= s.evolution]
    hooks = s.unlocked_hooks or [None]
    lures = list(s.unlocked_lures or [None])
    if include_locked_lures:
        lures += [i["id"] for i in GD["items"] if i["type"] == "lure" and i["id"] not in lures]
    # rods of equal tier give identical pools: keep one representative per tier (highest owned)
    by_tier: dict[int, str] = {}
    for r in RODS:
        if r["id"] in s.owned_rods:
            by_tier[r["tier"]] = r["id"]
    return list(by_tier.values()), baits, hooks, lures


def best_setup_for(s: Setup, fish_id: str) -> list[dict]:
    """Every gear setup that can catch fish_id, best per hour first (memoized by Setup content; copies returned)."""
    return [dict(x) for x in _memo(("best", s.fp(), fish_id), lambda: _best_setup_for(s, fish_id))]


def _best_setup_for(s: Setup, fish_id: str) -> list[dict]:
    rods, baits, hooks, lures = gear_options(s)
    prog, res = progression_fish(s), []
    f0 = FISH.get(fish_id) or {}
    for loc in locations(s):
        if not fish_at(f0, loc):
            continue
        for r in rods:
            for b in baits:
                if not any(f["id"] == fish_id for f in _pool(loc, ROD[r]["tier"], bait_type(b))):
                    continue        # it can't bite with this rod and bait: no need to build the tables
                for h in hooks:
                    for l in lures:
                        tab = _table(("ptab", r, b, h, l, loc, _table_key(s, l, prog)),   # fish id -> chance, shared across targets
                                     lambda: {x["fish"]["id"]: x["p"] for x in catch_table(s, r, b, h, l, prog, loc)})
                        p = tab.get(fish_id, 0)
                        if p > 0:
                            t = cycle_seconds(s, hook_id=h, lure_id=l, bait_id=b)
                            res.append({"rod": r, "bait": b, "hook": h, "lure": l, "p": p, "loc": loc,
                                        "per_hour": p * t["fish_per_hour"]})
    # near-ties keep what you have equipped (rod tier, bait, hook, lure): no flip-flopping between equal setups
    cur_tier = ROD[s.rod_id]["tier"] if s.rod_id in ROD else None

    def keep(x):
        m = (ROD[x["rod"]]["tier"] == cur_tier) + (x["bait"] == s.bait_id) + (x["hook"] == s.hook_id) + (x["lure"] == s.lure_id)
        return x["per_hour"] * (1 + STICKY * m)
    return sorted(res, key=lambda x: -keep(x))


STICKY = 0.03   # a gear change must be >3% better per slot to be suggested over what's equipped


def casts_for(n: int, p: float, q: float = 0.9) -> float:
    """Casts needed to catch n more of a fish with per-cast chance p, with probability ~q (normal approx. of the
    Poisson count; q=0.9 -> z 1.28)."""
    if n <= 0:
        return 0.0
    if p <= 0:
        return math.inf
    if n == 1:                      # exact for one catch: 1 - (1-p)^N >= q
        return -math.log(1 - q) / p
    z = 1.2816 if q == 0.9 else 1.645
    return (n + z * math.sqrt(n) + 0.5 * z * z) / p


def expected_time_to_collect_all(rates: list[float]) -> float:
    """E[time] to catch at least one of each (Poisson rates/hour): integral of 1 - prod(1-exp(-r t))."""
    rates = [r for r in rates if r > 0]
    if not rates:
        return math.inf
    rmin = min(rates)
    t_end = 12 / rmin  # P(missing) < ~6e-6 per fish beyond this
    n = 600
    tot, prev_t, prev_v = 0.0, 0.0, 1.0
    neg, exp = [-r for r in rates], math.exp
    for i in range(1, n + 1):
        t = t_end * (i / n) ** 2  # denser near 0
        p = 1.0
        for r in neg:
            p *= 1 - exp(r * t)
        v = 1 - p
        tot += (v + prev_v) / 2 * (t - prev_t)
        prev_t, prev_v = t, v
    return tot


def aquarium_plan(s: Setup, include_locked_lures: bool = True) -> dict:
    """For each bait type: best gear to collect every bridge fish you have not put in the aquarium yet."""
    local = LOCAL_FISH if s.nest_river else BRIDGE_FISH
    missing = [f for f in local if f["id"] not in s.in_aquarium and s.inventory.get(f["id"], 0) == 0]
    in_inventory = [f for f in local if f["id"] not in s.in_aquarium and s.inventory.get(f["id"], 0) > 0]
    # any species can be housed, including Expedition fish (caught on floors, not by the bridge pools)
    owned_new = [f for f in GD["fish"] if f["id"] not in s.in_aquarium and s.inventory.get(f["id"], 0) > 0]
    shiny = shiny_donatable(s)
    shiny_ids = {x["fish"]["id"] for x in shiny}
    donatable = [f for f in owned_new if donation_status(s, f["id"])["can_donate"] and f["id"] not in shiny_ids]
    reserved = [f for f in owned_new if not donation_status(s, f["id"])["can_donate"] and f["id"] not in shiny_ids]
    rods, baits, hooks, lures = gear_options(s, include_locked_lures)
    prog = progression_fish(s)
    missing_ids = {f["id"] for f in missing}
    groups = []
    for loc in locations(s):     # one group per (location, bait): the Nest River's own fish never show up on the Bridge
        for b in baits:
            bt = bait_type(b)
            if not any(fish_at(f, loc) and (not bt or f.get("type") == bt) for f in missing):
                continue                # nothing you still need bites here with this bait
            cands = []
            for r in rods:
                for h in hooks:
                    for l in lures:
                        tbl = catch_table(s, r, b, h, l, prog, loc)
                        if bt and any(x["fish"].get("type") != bt for x in tbl):
                            continue  # bait filter fell through (no fish of this type in pool)
                        tgt = [x for x in tbl if x["fish"]["id"] in missing_ids]
                        if not tgt:
                            continue
                        cyc = cycle_seconds(s, hook_id=h, lure_id=l, bait_id=b)
                        fph = cyc["fish_per_hour"]
                        rates = [x["p"] * fph for x in tgt]
                        cands.append((1 / min(rates), len(cands), rates,
                                      {"bait": b, "rod": r, "hook": h, "lure": l, "targets": tgt, "hit_rate": sum(rates),
                                       "hours_all": math.inf, "fish_per_hour": fph, "loc": loc,
                                       "bait_cost_per_hour": (ITEM[b]["cost"][0]["count"] * cyc["casts_per_hour"]) if b else 0,
                                       "locked_lure": l not in (s.unlocked_lures or [])}))
            # collecting them all takes at least as long as the slowest fish (1 / its rate): check setups in that order
            # and stop once the bound (with 1% slack for the numeric integral) is worse than the best. Ties: first setup.
            best = best_key = None
            for bound, i, rates, cand in sorted(cands, key=lambda x: x[:2]):
                if best is not None and bound * 0.99 > best["hours_all"]:
                    break
                cand["hours_all"] = expected_time_to_collect_all(rates)
                key = (cand["hours_all"], -cand["hit_rate"], i)
                if best is None or key < best_key:
                    best, best_key = cand, key
            if best:
                groups.append(best)
    # a fish catchable in both places is only a target of the faster group
    owner: dict[str, tuple] = {}
    for g in groups:
        for x in g["targets"]:
            r = x["p"] * g["fish_per_hour"]
            if x["fish"]["id"] not in owner or r > owner[x["fish"]["id"]][0]:
                owner[x["fish"]["id"]] = (r, id(g))
    for g in groups:
        g["targets"] = [x for x in g["targets"] if owner[x["fish"]["id"]][1] == id(g)]
        rates = [x["p"] * g["fish_per_hour"] for x in g["targets"]]
        g["hit_rate"], g["hours_all"] = sum(rates), expected_time_to_collect_all(rates)
    groups = [g for g in groups if g["targets"]]
    return {"missing": missing, "in_inventory_not_donated": in_inventory, "donatable": donatable,
            "reserved": reserved, "groups": groups, "shiny": shiny}


# ======================================================================= CLI
def _fmt_h(h: float) -> str:
    if h == math.inf:
        return "never"
    return f"{h*60:.0f}m" if h < 1 else f"{h:.1f}h"


def _iname(i: str | None) -> str:
    return ITEM[i]["name"] if i in ITEM else "-"


def cmd_status(s: Setup, a) -> None:
    t = cycle_seconds(s, a.reel_mult)
    print(f"Rod {ROD[s.rod_id]['name']} (tier {ROD[s.rod_id]['tier']}) | hook {_iname(s.hook_id)} | lure {_iname(s.lure_id)} "
          f"| bait {_iname(s.bait_id)} | fishing lvl {s.level} | evo {s.evolution}")
    print(f"Timing via {t['speed_rod']}: cast {t['cast']:.2f}s + reel {t['reel_expected']:.2f}s + cooldown {t['cooldown']:.2f}s "
          f"= {t['cycle']:.2f}s -> {t['fish_per_hour']:.0f} fish/h (reel mult x{t['reel_mult']:.3f})")
    rows = catch_table(s)
    nr = next_rod(s.owned_rods, s.evolution)
    need = progression_fish(s)
    if nr:
        print(f"\nNext rod {nr['name']}: " + ", ".join(f"{name(c['fishId'])} {s.inventory.get(c['fishId'],0)}/{c['count']}" for c in nr["cost"]))
    for r in rows:
        if r["fish"]["id"] in need:
            print(f"  {r['fish']['name']}: {r['p']*100:.2f}%/catch, ~{r['p']*t['fish_per_hour']:.1f}/h")
    print(f"\nTop {a.top} catches ({len(rows)} fish in pool):")
    for r in rows[: a.top]:
        f = r["fish"]
        print(f"  {r['p']*100:6.2f}%  {f['name'][:26]:26} {f['rarity']:9} {f['type']:11} sell {f['sellValue']}")


def cmd_reel(s: Setup, a) -> None:
    slots = buff_slots(s)
    print(f"Aquarium: {aquarium_points(s)} pts, milestones: {', '.join(m['id'] for m in aquarium_milestones(s)) or '-'}")
    print(f"Buff slots {slots} | normal buff mult x{normal_buff_mult(s):.2f} | shiny buff duration {shiny_buff_duration_ms(s)/3.6e6:.0f}h")
    ocean = next(biome_status(s, b) for b in AQ["biomes"] if b["id"] == "ocean")
    print(f"Ocean biome {ocean['housed']}/{ocean['total']} housed -> {ocean['tiers']} tiers -> aquarium reel x{aquarium_modifier(s, 'reel_speed_mult'):.2f}"
          f" (next tier at {math.ceil(next((th for th in AQ['biomeTierThresholds'] if ocean['ratio'] < th), 1)*ocean['total'])} housed)")
    up = {u: u in s.upgrades for u in ("d_fast_reeling", "d_fish_frenzy", "d_critical_reel", "d_double_catch", "d_double_fish_buff")}
    print("Upgrades: " + ", ".join(f"{UPG[k]['name']} {'Y' if v else 'n'}" for k, v in up.items()))
    cur = cycle_seconds(s)
    print(f"\nCurrent buffs {[name(x) for x in s.active_fish]}: reel x{cur['reel_mult']:.3f}, cycle {cur['cycle']:.2f}s, {cur['fish_per_hour']:.0f} fish/h")
    best = best_buff_loadout(s)
    b = cycle_seconds(s, fish_ids=best)
    print(f"Best owned reel loadout {[name(x) for x in best]}: reel x{b['reel_mult']:.3f}, cycle {b['cycle']:.2f}s, "
          f"{b['fish_per_hour']:.0f} fish/h ({(b['fish_per_hour']/cur['fish_per_hour']-1)*100:+.0f}%)")
    sh = [x for x in buff_catalogue(s)["reel_speed_mult"] if x["owned_shiny"] > 0]
    if sh:
        ids = [x["id"] + "__shiny" for x in sh[:slots]]
        c = cycle_seconds(s, fish_ids=ids, fresh_shiny=True)
        print(f"With owned shiny reel fish {[x['name'] for x in sh[:slots]]} (temporary): {c['fish_per_hour']:.0f} fish/h")
    print(f"\nReel Speed fish (normal value uses x{normal_buff_mult(s):.2f}; shiny = 3x bonus):")
    for x in buff_catalogue(s)["reel_speed_mult"][: a.top]:
        flag = ("own %d" % x["owned"] if x["owned"] else "-") + (f" ({x['owned_shiny']} shiny)" if x["owned_shiny"] else "")
        print(f"  +{(x['normal_value']-1)*100:5.1f}%  shiny +{(x['shiny_value']-1)*100:5.1f}%  {x['name'][:24]:24} {x['rarity']:9} "
              f"{str(x['type']):11} tier {x['minTier']}  {flag:16} {'aquarium' if x['in_aquarium'] else ''}")


def cmd_buffs(s: Setup, a) -> None:
    for eff, lst in sorted(buff_catalogue(s).items()):
        owned = [x for x in lst if x["owned"]]
        print(f"\n{eff}  ({len(lst)} fish, {len(owned)} owned) best owned: " +
              ", ".join(f"{x['name']} +{(x['normal_value']-1)*100:.0f}%" for x in owned[:3]))
        for x in lst[: a.top]:
            print(f"   +{(x['value']-1)*100:5.1f}%  {x['name'][:24]:24} {x['rarity']:9} {str(x['type']):11} own {x['owned']}")


def cmd_aquarium(s: Setup, a) -> None:
    plan = aquarium_plan(s)
    inv, don, res = plan["in_inventory_not_donated"], plan["donatable"], plan["reserved"]
    print(f"Bridge species not in aquarium: {len(plan['missing']) + len(inv)}")
    print(f"  Donatable now ({len(don)}): " + (", ".join(f["name"] for f in don) or "-"))
    if res:
        print(f"  Held back by the game for future rods/hooks/lures/upgrades ({len(res)}) - you need one spare copy beyond the reserve:")
        for f in res:
            d = donation_status(s, f["id"])
            print(f"     {f['name']:24} have {d['normal']:3}, reserved {d['reserved']:3} -> catch {d['copies_needed']} more")
    pro = ITEM["lure_pro"]
    if "lure_pro" not in s.unlocked_lures:
        c = pro["cost"][0]
        print(f"  Pro Lure (x3 on species not housed) costs {c['count']}x {name(c['id'])}: you have {s.inventory.get(c['id'],0)}")
    print(f"  Moneta on hand: {s.moneta:,.0f}")
    print(f"Still to catch: {len(plan['missing'])}. Best gear per bait (minimises expected time to catch them all):\n")
    groups = sorted(plan["groups"], key=lambda g: (g["bait"] is None, -len(g["targets"])))
    for g in groups:
        lock = "  [Pro Lure not owned yet]" if g["locked_lure"] else ""
        print(f"{_iname(g['bait']):16} rod {ROD[g['rod']]['name']:13} hook {_iname(g['hook']):12} lure {_iname(g['lure'])}{lock}")
        print(f"   {len(g['targets'])} targets, {g['hit_rate']:.1f} new/h, all in ~{_fmt_h(g['hours_all'])}"
              + (f", bait ~{g['bait_cost_per_hour']:,.0f} Moneta/h (~{g['bait_cost_per_hour']*min(g['hours_all'],1e9):,.0f} total)" if g["bait"] else ""))
        for x in sorted(g["targets"], key=lambda x: -x["p"]):
            r = x["p"] * g["fish_per_hour"]
            print(f"      {x['p']*100:6.2f}%  ~{_fmt_h(1/r if r else math.inf):>6} each  {x['fish']['name'][:26]:26} {x['fish']['rarity']}")
    unreachable = [f for f in plan["missing"] if not any(f["id"] == x["fish"]["id"] for g in plan["groups"] for x in g["targets"])]
    if unreachable:
        print(f"\nNot catchable with your rods yet ({len(unreachable)}): " + ", ".join(f"{f['name']} (tier {f['minTier']})" for f in unreachable[:15]))


def cmd_target(s: Setup, a) -> None:
    q = a.target.lower()
    f = next((f for f in GD["fish"] if q in (f["id"].lower(), str(f["name"]).lower())), None) or \
        next((f for f in GD["fish"] if q in f["id"].lower() or q in str(f["name"]).lower()), None)
    if not f:
        raise SystemExit(f"no fish matching {a.target!r}")
    print(f"Best gear for {f['name']} [{f['id']}, {f['rarity']}, {f['type']}, minTier {f['minTier']}]:")
    for r in best_setup_for(s, f["id"])[: a.top]:
        print(f"  {r['p']*100:7.3f}%  {r['per_hour']:6.2f}/h  {ROD[r['rod']]['name']:14} {_iname(r['bait']):16} {_iname(r['hook']):12} {_iname(r['lure'])}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Birb bridge fishing calculator")
    ap.add_argument("command", nargs="?", default="status", choices=["status", "reel", "buffs", "aquarium", "target"])
    ap.add_argument("target", nargs="?", help="fish name/id for 'target'")
    ap.add_argument("--save", default=str(HERE / "save.json"))
    ap.add_argument("--live", action="store_true", help="read the running game's save directly")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--reel-mult", type=float, help="override total Reel Speed multiplier")
    ap.add_argument("--best-buffs", action="store_true", help="time everything as if your best owned reel fish were eaten")
    ap.add_argument("--contract-reel", type=float, default=0, help="active Fish Market contract reel bonus, e.g. 0.2")
    a = ap.parse_args()
    if a.live:
        from birb_save import load_save
        save = load_save()
    else:
        save = json.loads(Path(a.save).read_text(encoding="utf-8"))
    s = Setup.from_save(save)
    s.contract_reel_bonus = a.contract_reel
    if a.best_buffs:
        s.timing_fish = best_buff_loadout(s)
        print(f"(timing with best reel buffs: {', '.join(name(x) for x in s.timing_fish)})")
    {"status": cmd_status, "reel": cmd_reel, "buffs": cmd_buffs, "aquarium": cmd_aquarium, "target": cmd_target}[a.command](s, a)


if __name__ == "__main__":
    main()



# ------------------------------------------------------------------ shiny chance (Dec 25 build)
# Port of the game's Fishdex shiny evaluator (getFishdexShinyChanceEvaluator) for Birb's own fishing:
#   a      = base x Aquarium shiny mult x pity x Prismatic Badge x Lake Guardian x shiny bait (its type only, <=3)
#            x Legend lure 1.5;  base 2e-5, legendary/mythic 1e-5
#   chance = softcap(a) x Moonlit Waters x (1 + contract shiny buff);  softcap: a<=0.1 ? a : 0.1(1+((a/.1)^.9-1)/.9)
#   pity   = min(50, 1 + (catches since last shiny / 2000)^2)  (game AEe; resets on any shiny)
# Moonlit Waters (seagull migration 75: +0.4 per hour since your last shiny) is left out: it resets with every
# shiny, so counting it would overstate a hunt. Shiny Hooks (Abyssal Workshop) are not counted yet.
SHINY_BAIT_BY_TYPE = {i["effect"]["targetType"]: i for i in GD["items"] if i["effect"]["type"] == "shiny_type_boost"}
PITY_K, PITY_CAP = 2000.0, 50.0


def aquarium_shiny_mult(s: Setup, save: dict | None = None) -> float:
    """Game aquariumManager.getShinyChanceMultiplier (memoized: thousands of calls per refresh; the save is kept
    alive in the cache entry so its id can't be reused)."""
    return _memo(("aqshiny", s.fp(), id(save)), lambda: (_aquarium_shiny_mult(s, save), save))[0]


def _aquarium_shiny_mult(s: Setup, save: dict | None = None) -> float:
    members = [f for f in GD["fish"] if f["id"] in s.in_aquarium]
    t = 1.0
    for m in aquarium_milestones(s):
        if m["rewardType"] == "shiny_chance_mult":
            t *= m["rewardValue"]
        elif m["rewardType"] == "shiny_chance_per_fish":
            t *= 1 + max(0.0, m["rewardValue"]) * len(members)
    pts = sum(AQ["shinyChancePoints"][f["rarity"]] * (2 if f["id"] in s.shiny_released else 1) for f in members)
    d = _mprod(s, "aquarium_buff_mult")
    stored = 0.0
    if save:
        w: dict[str, float] = {}
        for r in save.get("fishWeightRecords") or []:
            if r.get("fishId") and r["fishId"] not in w and float(r.get("weightKg") or 0) > 0:
                w[r["fishId"]] = float(r["weightKg"])
        stored = sum(w.get(fid, 1.0) / 100 * 0.01 for fid in s.shiny_released)
    return 1 + (max(0.0, t - 1) + pts) * d + stored * d


def _pity(k: float) -> float:
    return min(PITY_CAP, 1 + (max(0.0, k) / PITY_K) ** 2)


def shiny_base(s: Setup, save: dict, fish_id: str, bait_id: str | None = None, lure_id: str | None = None,
               aq: float | None = None) -> tuple[float, float]:
    """(a without pity, post-softcap multiplier) for one setup; chance(k) = min(1, softcap(a*pity(k)) * post)."""
    f = FISH.get(fish_id) or {}
    base = 1e-5 if f.get("rarity") in ("legendary", "mythic") else 2e-5
    badge = 1 + 0.1 * max((r["tier"] for r in RODS if r["id"] in s.owned_rods), default=0) if "d_shiny_scale" in s.upgrades else 1
    g = active_buff_mult(s, "guardian_shiny_mult")
    it = ITEM.get(bait_id) if bait_id else None
    rx = 1.0
    if it and it["effect"]["type"] == "shiny_type_boost" and it["effect"].get("targetType") in (None, f.get("type")):
        rx = max(1.0, min(3.0, float(it["effect"]["value"])))
    a = base * (aquarium_shiny_mult(s, save) if aq is None else aq) * badge * (g if g > 1 else 1) * rx \
        * (1.5 if lure_id == "lure_legend" else 1)
    contract, now = 1.0, time.time() * 1000
    for typ, lst in ((((save.get("aquarium") or {}).get("market") or {}).get("activeContractBuffs")) or {}).items():
        if typ == "shiny_chance_mult":
            for b in (lst if isinstance(lst, list) else [lst]):
                if b and float(b.get("expiresAt") or 0) > now:
                    contract += max(0.0, float(b.get("value") or 0))
    return a, contract


def shiny_chance(s: Setup, save: dict, fish_id: str, bait_id=None, lure_id=None, pity_catches=None) -> float:
    a, post = shiny_base(s, save, fish_id, bait_id, lure_id)
    k = float(save.get("shinyPityCatches") or 0) if pity_catches is None else pity_catches
    x = a * _pity(k)
    soft = x if x <= 0.1 else 0.1 * (1 + ((x / 0.1) ** 0.9 - 1) / 0.9)
    return min(1.0, soft * post)


def _catches_to_shiny(h: float, k0: float) -> float:
    """Average catches until the next shiny, at chance h * pity(k) per catch with pity counter k starting at k0 (no softcap:
    a << 0.1): the sum over k of the chance that no shiny has come yet."""
    if h <= 0:
        return math.inf
    alive, total, k = 1.0, 0.0, k0
    step = max(1.0, min(25.0, 0.02 / h))
    while alive > 1e-5:
        rate = h * _pity(k + step / 2)
        left = alive * math.exp(-rate * step)
        total += (alive - left) / rate
        alive, k = left, k + step
        if k > PITY_K * 7:                               # pity is at its cap: the rest is a constant rate
            return total + alive / (h * PITY_CAP)
    return total


def catches_for_shinies(save: dict, n: int, p_target: float, a: float, post: float, rarity: str = "") -> float:
    """Expected Birb catches (all fish) for n target shinies. ANY shiny resets pity, and each one is the target species with
    chance p_target, so n / p_target shinies are needed. a/post from shiny_base, for the target; the fish caught along with a
    legendary or mythic target mostly have twice its base chance."""
    if n <= 0:
        return 0.0
    if p_target <= 0:
        return math.inf
    mix = 2 - p_target if rarity in ("legendary", "mythic") else 1.0
    h = a * post * mix
    shinies = max(1.0, n * mix / p_target)
    return _catches_to_shiny(h, float(save.get("shinyPityCatches") or 0)) + (shinies - 1) * _catches_to_shiny(h, 0.0)


def best_shiny_setup(s: Setup, save: dict, fish_id: str, n: int = 1) -> dict | None:
    """Fastest Birb setup for n shinies of fish_id, comparing each setup with the matching shiny bait (same pool as
    the type bait, x shiny chance, 1 bait per catch) and without."""
    f = FISH.get(fish_id)
    rows = best_setup_for(s, fish_id) if f else []
    if not rows:
        return None
    sb = SHINY_BAIT_BY_TYPE.get(f.get("type"))
    sb_ok = sb is not None and (sb.get("evolutionRequired") or 0) <= s.evolution
    aq = aquarium_shiny_mult(s, save)
    # at the same catches per hour the higher shiny hazard always wins, so only the best row per (speed, shiny bait)
    # needs the slow catches_for_shinies solve
    tops, bases = {}, {}
    for r in rows:
        fph = r["per_hour"] / r["p"]                       # all catches per hour with this setup
        opts = [r["bait"]]
        if sb_ok and r["bait"] and (ITEM.get(r["bait"]) or {}).get("effect", {}).get("targetType") == f.get("type"):
            opts.append(sb["id"])                          # shiny bait filters exactly like the type bait
        for b in opts:
            if (b, r["lure"]) not in bases:
                bases[b, r["lure"]] = shiny_base(s, save, fish_id, b, r["lure"], aq)
            a, post = bases[b, r["lure"]]
            k, h = (fph, bool(sb) and b == sb["id"]), r["p"] * a * post
            if k not in tops or h > tops[k][0]:
                tops[k] = (h, r, b, a, post)
    cands = []
    for (fph, is_sb), (_, r, b, a, post) in tops.items():
        c = catches_for_shinies(save, n, r["p"], a, post, f.get("rarity"))
        if c == math.inf:
            continue
        price = ITEM[b]["cost"][0]["count"] if b and ITEM.get(b, {}).get("cost") else 0
        cands.append({**r, "bait": b, "hours": c / fph, "catches": c, "bait_cost": price * c,
                      "chance_now": shiny_chance(s, save, fish_id, b, r["lure"]), "shiny_bait": is_sb})
    if not cands:
        return None
    best = min(cands, key=lambda x: x["hours"])
    plain = min((x for x in cands if not x["shiny_bait"]), key=lambda x: x["hours"], default=None)
    return {"best": best, "plain": plain, "shiny_bait": sb if sb_ok else None}
