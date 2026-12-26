"""Desert popcorn / Golden Popcorn model + value of every Desert-tree upgrade.

Ported from game-D_StoraD.js (getDesertGoldenPopcornChance, calculateGoldenPopcornGainPerDrop,
getPopcornCollectionMultiplier, updateDesertSandstorm, yL/bL/wL).

Key mechanics
- Desert popcorn spawns like field popcorn (same p_speed / Respawn Mult interval and cap; Dave rebirbs replace the
  Sparrow-prestige speedup). With max Faster Popcorns + Respawn Mult it refills ~12/s, so your *collection speed*
  is the limit -> spawn-rate upgrades (Bloom Netting) barely matter; chance and per-drop multipliers scale 1:1.
- Each Desert popcorn is golden with chance 5% (+2.5% per chance upgrade). It only spawns while you're in the
  Desert, unless Dave (d_desert_collared_dove) collects it in the background.
- Golden per drop = Golden Popcorn Value level x Rebirb-shop Golden Popcorn Mult x fish buff, then (each floored)
  x2 Treasured Harvest, x1.5 Gold Rush, x1.5 Signal Smoke, x(1+L/3) Gilded Margins, x Dune Bloom (seeds),
  x1.35 Bloom Reservoir, x Dave, x Bountiful (3) x Feathered Harvest (feathers), x2 at Evolution 6.
- Sandstorm (30 s, then 840 s cooldown, then 0.01%/s while in the Desert): every popcorn is golden.
- Gourmet: 25% of golden popcorn give x2.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

BASE_CHANCE, CHANCE_STEP = 0.05, 0.025
CHANCE_UPGRADES = ["d_desert_golden_popcorn_chance", "d_desert_golden_popcorn_chance_2", "d_desert_golden_popcorn_chance_3",
                   "d_desert_golden_popcorn_chance_4", "d_desert_golden_popcorn_chance_5"]
SEED_X2 = ["d_desert_seed_generation_x2", "d_desert_seed_generation_x5", "d_desert_seed_generation_x2_plus",
           "d_desert_bountiful_harvest"]
STORM_S, STORM_COOLDOWN_S, STORM_CHANCE_PER_S = 30.0, 840.0, 1e-4


def _f(x: float) -> float:
    return max(1.0, math.floor(x))


def dune_bloom_mult(seeds: float) -> float:
    if seeds <= 0:
        return 1.0
    return 1 + math.log10(seeds + 1) * 2 / math.log10(400000000000001)


def feathered_harvest_mult(feathers: float) -> float:
    t = 1 + 11 / 17 * math.log10(max(0.0, feathers) / 1e10 + 1)
    return t if t <= 12 else 12 + math.log1p(t - 12)


@dataclass
class DesertState:
    sun: dict = field(default_factory=dict)
    gp_value_lvl: int = 1
    gp_mult_lvl: int = 0          # Rebirb shop GOLDEN POPCORN MULT (2^(L-1))
    seeds: float = 0.0
    feathers: float = 0.0
    evo: int = 0
    popcorn_cap: float = 0.0

    @classmethod
    def from_save(cls, save: dict) -> "DesertState":
        up = save.get("upgrades") or {}
        res = save.get("resources") or {}
        return cls(sun=dict(save.get("sunflowerUpgrades") or {}),
                   gp_value_lvl=int(up.get("p_golden_popcorn_value") or 1),
                   gp_mult_lvl=int(up.get("pr_golden_popcorn_mult") or 0),
                   seeds=float(res.get("sunflowerSeeds") or 0), feathers=float(res.get("goldenFeathers") or 0),
                   evo=int(save.get("evolutionCount") or 0),
                   popcorn_cap=2 * float(up.get("p_capacity") or 0) + 2 * float(up.get("p_auric_silo") or 0))

    def has(self, uid: str) -> bool:
        return (self.sun.get(uid) or 0) >= 1

    def with_(self, uid: str) -> "DesertState":
        s = DesertState(**{**self.__dict__, "sun": dict(self.sun)})
        s.sun[uid] = (s.sun.get(uid) or 0) + 1
        return s

    # ---------------------------------------------------------------- golden popcorn
    def chance(self) -> float:
        if not self.has("d_desert_core_mockup"):
            return 0.0
        return min(1.0, BASE_CHANCE + CHANCE_STEP * sum(self.has(u) for u in CHANCE_UPGRADES))

    def per_drop(self) -> float:
        t = _f(self.gp_value_lvl * (2 ** max(0, self.gp_mult_lvl - 1) if self.gp_mult_lvl else 1))
        if self.has("d_desert_golden_popcorn_x2"):
            t *= 2
        if self.has("d_desert_golden_popcorn_gain_2"):
            t = _f(1.5 * t)
        if self.has("d_desert_signal_smoke"):
            t = _f(1.5 * t)
        lv = int(self.sun.get("d_desert_field_notes_plus") or 0)
        if lv > 0:
            t = _f(t * (1 + lv / 3))
        if self.has("d_desert_popcorn_spawn_rate"):
            t = _f(t * dune_bloom_mult(self.seeds))
        if self.has("d_desert_bloom_reservoir"):
            t = _f(1.35 * t)
        y = (3 if self.has("d_desert_bountiful_harvest") else 1) * \
            (feathered_harvest_mult(self.feathers) if self.has("d_desert_feathered_harvest") else 1)
        return _f(t * y) * (2 if self.evo >= 6 else 1)

    def storm_share(self) -> float:
        """Fraction of Desert time inside a sandstorm."""
        if not self.has("d_desert_sandstorm"):
            return 0.0
        return STORM_S / (STORM_S + STORM_COOLDOWN_S + 1 / STORM_CHANCE_PER_S)

    def gp_per_collect(self) -> float:
        """Expected Golden Popcorn per Desert popcorn collected (ignores constant quest/nest multipliers)."""
        f = self.storm_share()
        ch = (1 - f) * self.chance() + f
        car = 1.25 if self.has("d_desert_gourmet_golden_popcorn") else 1.0
        return ch * self.per_drop() * car

    def seed_mult(self) -> float:
        return 2.0 ** sum(self.has(u) for u in SEED_X2)

    def popcorn_mult(self) -> float:
        # game getPopcornCollectionMultiplier: Sandstorm Harvest x2 applies to ALL collected popcorn (only Desert
        # Fever's x5 is Desert-only)
        return 2.0 if self.has("d_desert_popcorn_gain_x2") else 1.0

    def desert_popcorn_mult(self) -> float:
        return self.popcorn_mult() * (5 if self.has("d_desert_fever") else 1)


# what each upgrade does that ISN'T captured by the stream ratios above: (stream, multiplier, note)
FIXED: dict[str, tuple[str, float, str]] = {
    "d_desert_quest_merchant": ("unlock", 1, "unlocks the Quest Merchant"),
    "d_desert_expedition_points": ("parrot_sp", 2, "x2 Parrot skill points"),
    "d_desert_rebirb_golden_feathers": ("feathers", 2, "x2 Golden Feathers from Rebirb"),
    "d_desert_rebirb_parrot_vitality": ("parrot_hp", 1.25, "+25% Parrot Vitality"),
    "d_desert_field_notes": ("parrot_sp", 1.1, "+1 Parrot SP/s, also offline"),
    "d_desert_scout_gull": ("unlock", 1, "Seagulls can fish Expedition floors (Parrot-buff fish for breeding)"),
    "d_desert_tackle_crate": ("unlock", 1, "dispatched seagull fishes 35% faster"),
    "d_desert_guarded_plumage": ("parrot_hp", 1.15, "+15% Parrot HP"),
    "d_desert_salvage_rights": ("expedition", 1.25, "+25% Expedition loot value"),
    "d_desert_auric_bargain": ("gp_spend", 1 / 0.75, "-25% price on Golden Popcorn shop upgrades"),
    "d_desert_blossom_route": ("expedition", 1.05, "+5% Spirit Aura chance"),
    "d_desert_aura_trail": ("expedition", 1.25, "+25% Aura drop chance"),
    "d_desert_dune_scouts": ("expedition", 1.5, "+50% Expedition loot value"),
    "d_desert_combat_regen_penalty": ("parrot_hp", 1.1, "-20% Parrot combat regen penalty"),
    "d_desert_collared_dove": ("gp_passive", 2.0, "Dave collects Desert popcorn while you're elsewhere: Golden Popcorn stops being manual-only"),
    "d_desert_dave_golden_xp": ("unlock", 1, "Dave x2 XP from golden popcorn"),
    "d_desert_dave_popcorn_xp": ("unlock", 1, "Dave x2 XP from popcorn"),
    "d_desert_golden_popcorn_mult_unlock": ("gp", 2.0, "unlocks GOLDEN POPCORN MULT in the Rebirb shop: x2 Golden Popcorn per level from level 2, paid in feathers"),
    "d_desert_auric_blueprints": ("unlock", 1, "unlocks AURIC SILO (+2 popcorn cap per level, Golden Popcorn)"),
    "d_desert_oasis_recovery": ("parrot_hp", 1.1, "+10% Health Regen"),
    "d_desert_warpath": ("parrot_dmg", 1.1, "+10% Expedition damage"),
    "d_desert_muad_birb": ("parrot_sp", 1.2, "Golden Popcorn boosts Expedition skill points"),
    "d_desert_auto_potion": ("unlock", 1, "auto-use expedition potions"),
    "d_desert_shiny_enemies": ("parrot_sp", 1.1, "1% Shiny enemies (10x SP)"),
    "d_desert_bloom_netting": ("gp", 1.0, "+15% Desert spawn rate (you're collection-limited, so ~no gain)"),
    "d_spirit_scouting": ("parrot_dmg", None, "+10% Parrot damage per level"),
    "d_spirit_shell": ("parrot_hp", None, "+10% Parrot max HP per level"),
    "d_spirit_momentum": ("parrot_speed", None, "+2% Parrot attack/move speed per level"),
}
SPIRIT_STEP = {"d_spirit_scouting": .10, "d_spirit_shell": .10, "d_spirit_momentum": .02}
STREAM_NAME = {"gp": "Golden Popcorn", "seeds": "seeds", "popcorn": "popcorn", "desert_popcorn": "Desert popcorn",
               "feathers": "Golden Feathers", "parrot_sp": "Parrot SP", "parrot_dmg": "Parrot damage",
               "parrot_hp": "Parrot survivability", "parrot_speed": "Parrot speed", "expedition": "Expedition loot",
               "gp_spend": "Golden Popcorn spending",
               "gp_passive": "Golden Popcorn while away", "unlock": ""}


def effects(st: DesertState, uid: str) -> tuple[dict[str, float], str]:
    """Multiplier per income stream from buying one more level of `uid`, plus a note."""
    after = st.with_(uid)
    out: dict[str, float] = {}
    note = ""
    r = after.gp_per_collect() / st.gp_per_collect() if st.gp_per_collect() > 0 else 1
    if r > 1.0005:
        out["gp"] = r
    for name, fn in (("seeds", DesertState.seed_mult), ("popcorn", DesertState.popcorn_mult),
                     ("desert_popcorn", DesertState.desert_popcorn_mult)):
        m = fn(after) / fn(st)
        if m > 1.0005 and not (name == "desert_popcorn" and "popcorn" in out and abs(m - out["popcorn"]) < 1e-9):
            out[name] = m
    if uid in FIXED:
        stream, m, note = FIXED[uid]
        if m is None:  # spirit levels: additive steps
            lv = int(st.sun.get(uid) or 0)
            m = (1 + SPIRIT_STEP[uid] * (lv + 1)) / (1 + SPIRIT_STEP[uid] * lv)
        if stream not in out:
            out[stream] = m
    return out, note


def effect_txt(eff: dict[str, float], note: str = "") -> str:
    parts = [f"x{m:.2f} {STREAM_NAME[s]}" for s, m in eff.items() if s != "unlock" and m > 1.0005
             and not (note and s in ("gp_spend",))]
    if note and not parts:
        return note
    return ", ".join(parts) + (f" ({note})" if note and not note.startswith("+") and not note.startswith("x") else "")
