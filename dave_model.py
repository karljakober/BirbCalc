"""Dave (Collared Dove, Desert companion) model, ported from game-D_StoraD.js (getDave*, performDaveRebirb,
purchaseDaveSeedTraining, calculateGoldenPopcornGainPerDrop, updateCollaredDove).

Key mechanics
- Dave's level multiplies ALL Golden Popcorn per drop (yours too): x(1 + min(10, 0.01 * level)).
- Dave Rebirb: needs level >= 100. Keeps the excess (level -> level - 100, XP kept proportionally), +1 instinct point,
  max 100 Rebirbs. Points can be refunded and respent for free (refundDaveRebirbInstincts).
  Instincts (per point n):
    gilded     Golden Popcorn per drop x(1 + n)                 (all Golden Popcorn, certain)
    scavenger  Dave move speed and sweep velocity x(1 + 0.3 n)  (Dave's pickups only)
    sweep      pickups per peck 1 + n, sweep size 8 + 20 n, forage radius 48 (1 + n/100)
- Each Dave Rebirb also speeds up Desert popcorn spawning: / min(10, 1 + 0.9 sqrt(rebirbs)).
- Milestones (total Rebirbs): 1 firstHop (bigger catch range), 3 quickFeet (x1.18 speed), 5 sharpEyes (better targeting),
  10 davesSons (2 helper doves), 25 workRhythm (chains sweeps without idling), 50 fieldSense (bigger scan range),
  75 davesFamily (3 helpers), 100 masterForager (x1.25 speed).
- Seed Training (costs seeds, really spent even with Nature's Subsidy): cost 25000 * 4e10^(L/50).
  Per level: XP gain / pick rate x(1 + 0.08 L), speed x(1 + 0.02 min(50, L)).
- XP per level: same curve as the Sparrow (40 n up to 100, then 40 (100 + (n-100)^2)).
- The skill-point upgrades (scan/sweep/instinct/storm) are disabled in this game version (purchaseDaveUpgrade -> false).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import carpentry_model as cpm

REBIRB_LEVEL, MAX_REBIRBS = 100, 100
MILESTONES = [(1, "First Hop", "longer dive range"), (3, "Quick Feet", "x1.18 Dave speed"),
              (5, "Sharp Eyes", "better targeting, x1.2 golden priority"), (10, "Dave's Sons", "2 helper doves collect too"),
              (25, "Work Rhythm", "chains sweeps without idling"), (50, "Field Sense", "bigger scan range"),
              (75, "Dave's Family", "3 helper doves"), (100, "Master Forager", "x1.25 Dave speed")]


def _n(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def xp_to_next(level: int) -> float:
    n = max(1, int(level))
    return 40 * n if n <= 100 else 40 * (100 + (n - 100) ** 2)


def xp_between(a: int, xp_a: float, b: int) -> float:
    """XP to go from (level a, xp_a) to level b."""
    return sum(xp_to_next(L) for L in range(max(1, a), b)) - xp_a if b > a else 0.0


def training_cost(level: int) -> float:
    return math.floor(25e3 * 4e10 ** (max(0, level) / 50))


@dataclass
class Dave:
    owned: bool = False
    level: int = 0
    xp: float = 0.0
    rebirbs: int = 0
    unspent: int = 0
    training: int = 0
    instincts: dict = field(default_factory=lambda: {"scavenger": 0, "sweep": 0, "gilded": 0})
    auto_rebirb: bool = False
    auto_instinct: str | None = None
    home: bool = False        # Dave's finished Nest home: x1.05 speed

    @classmethod
    def from_save(cls, save: dict) -> "Dave":
        d = save.get("collaredDove") or {}
        ins = d.get("instincts") or {}
        return cls(owned=int(_n((save.get("sunflowerUpgrades") or {}).get("d_desert_collared_dove"))) >= 1,
                   level=int(_n(d.get("level"))), xp=_n(d.get("xp")), rebirbs=int(_n(d.get("rebirbCount"))),
                   unspent=int(_n(d.get("unspentRebirbPoints"))), training=int(_n(d.get("seedTrainingLevel"))),
                   instincts={k: int(_n(ins.get(k))) for k in ("scavenger", "sweep", "gilded")},
                   auto_rebirb=d.get("autoRebirbEnabled") is True, auto_instinct=d.get("autoRebirbInstinct"),
                   home=cpm.home_done(save, "dave"))

    # multipliers
    def level_mult(self, level: int | None = None) -> float:
        return 1 + min(10.0, 0.01 * (self.level if level is None else level))

    def gilded_mult(self, n: int | None = None) -> float:
        return 1 + (self.instincts["gilded"] if n is None else n)

    def gp_mult(self) -> float:
        """Dave's factor on every Golden Popcorn drop."""
        return self.level_mult() * self.gilded_mult()

    def speed_mult(self, training: int | None = None, scav: int | None = None) -> float:
        t = self.training if training is None else training
        s = self.instincts["scavenger"] if scav is None else scav
        return (1 + 0.02 * min(50, t)) * (1 + 0.3 * s) * (1.18 if self.rebirbs >= 3 else 1) * (1.25 if self.rebirbs >= 100 else 1) \
            * (1.05 if self.home else 1)

    def xp_mult(self, training: int | None = None) -> float:
        return 1 + 0.08 * max(0, self.training if training is None else training)

    def spawn_mult(self, rebirbs: int | None = None) -> float:
        n = self.rebirbs if rebirbs is None else rebirbs
        return min(10.0, 1 + 0.9 * math.sqrt(max(0, min(MAX_REBIRBS, n))))

    def xp_to_rebirb(self) -> float:
        return max(0.0, xp_between(self.level, self.xp, REBIRB_LEVEL))

    def can_rebirb(self) -> bool:
        return self.owned and self.rebirbs < MAX_REBIRBS and self.level >= REBIRB_LEVEL

    def next_milestone(self):
        return next((m for m in MILESTONES if m[0] > self.rebirbs), None)

    def total_xp(self) -> float:
        """Cumulative XP for income tracking (Rebirbs count a full 1..100 climb)."""
        return self.rebirbs * xp_between(1, 0, REBIRB_LEVEL) + xp_between(1, 0, max(1, self.level)) + self.xp


def instinct_gains(d: Dave) -> dict[str, float]:
    """Multiplier from one more point in each instinct. Gilded is on all Golden Popcorn; scavenger/sweep only on what
    Dave picks up, and only while Dave (not the spawn rate) is the limit."""
    g, s, w = d.instincts["gilded"], d.instincts["scavenger"], d.instincts["sweep"]
    return {"gilded": (2 + g) / (1 + g), "scavenger": (1 + 0.3 * (s + 1)) / (1 + 0.3 * s), "sweep": (2 + w) / (1 + w)}


# confidence that a Dave-only pickup boost turns into Golden Popcorn 1:1 (he may be spawn- or density-limited)
CONFIDENCE = {"gilded": 1.0, "scavenger": 0.6, "sweep": 0.45}


def best_instinct(d: Dave) -> tuple[str, dict[str, float]]:
    gains = instinct_gains(d)
    best = max(gains, key=lambda k: CONFIDENCE[k] * math.log(gains[k]))
    return best, gains
