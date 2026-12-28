"""Expedition progression model, ported from game v0.12.0.

Rules (game-D_StoraD.js):
- Floors 1-10 each have one boss (HW table). The portal to the next floor only opens while that floor's
  boss is dead, i.e. during its respawn cooldown (syncNextFloorPortalWithBossCooldown).
- Respawn: boss 480 s, elite group 300 s (n6.BOSS/ELITE_RESPAWN_SECONDS); halved once you have
  Parrot Rebirb II (getEffectiveEnemyRespawnDelaySeconds). Cooldowns persist in the save as absolute
  timestamps: expedition.enemyRespawnCooldowns["boss:<mapId>:<floor>:primary"] = ms epoch.
- Elites give x4.5 SP and x9.5 XP of a normal enemy.
- First Floor-2 Witch kill awards the Legendary Key (= Strange Key -> Unlock The Desert Tree)
  (tryAwardLegendaryKeyFromFloor2WitchBoss).
- Parrot Rebirb I: Evolution >= 4 and highest floor >= 3. II: floor >= 6. III: defeat the Archivist (floor 9).
  SP multiplier x2 / x4 / x8 (b0).
- Castle monster (needed for Evolution VI) can only be rescued after the Archivist is defeated (dS).
- Enemy HP per floor (getFloorDepthHealthMultiplier): 1, 1.2K, 250K, 300M, 60B, 18T, 5.4Qa, 1.19Qi, ...
"""

from __future__ import annotations

import time

FLOORS = [  # floor, mapId, boss type, boss display name
    (1, 6, "cobra", "Cobra"),
    (2, 7, "witch", "Witch"),
    (3, 10, "anubis", "Anubis"),
    (4, 11, "fishfolk-brute", "Fishfolk Brute"),
    (5, 12, "fishfolk-horror", "Fishfolk Horror"),
    (6, 13, "frosty-slime", "Frosty Slime"),
    (7, 23, "frogfolk-chieftain", "Frogfolk Chieftain"),
    (8, 27, "giant-black-pudding", "Giant Black Pudding"),
    (9, 28, "the-archivist", "The Archivist"),
    (10, 32, "?", "Floor 10 boss"),
]
FLOOR = {f[0]: f for f in FLOORS}
# Floor 10 is the night Expedition: three areas, each with its own boss (kills in nightQuestStats, not questStats)
NIGHT_BOSSES = [(32, "ice-fire-guardian", "Ice Fire Guardian"), (33, "flame-golem", "Flame Golem"),
                (34, "black-knight-c", "Black Knight")]
BOSS_RESPAWN_S, ELITE_RESPAWN_S = 480, 300
HP_MULT = {1: 1, 2: 1200, 3: 25e4, 4: 3e8, 5: 6e10, 6: 18e12, 7: 54e14, 8: 1188e15, 9: 1188e15 * 800,
           10: 1188e15 * 800 * 400}
REBIRB_FLOOR = {1: 3, 2: 6}  # rebirb number -> highest floor needed (III needs the Archivist)
REBIRB_SP_MULT = {0: 1, 1: 2, 2: 4, 3: 8}


def _n(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def exp_state(save: dict) -> dict:
    return save.get("expedition") or {}


def highest_floor(save: dict) -> int:
    return max(1, int(_n(exp_state(save).get("highestFloorReached")) or 1))


def boss_clears(save: dict) -> dict[int, int]:
    raw = ((exp_state(save).get("questStats") or {}).get("bossClearsByFloor")) or {}
    out = {int(k): int(_n(v)) for k, v in raw.items()}
    night = ((exp_state(save).get("nightQuestStats") or {}).get("bossClearsByFloor")) or {}
    for k, v in night.items():                                # Floor 10 is counted apart from Floors 1-9
        out[int(k)] = out.get(int(k), 0) + int(_n(v))
    return out


def night_boss_kills(save: dict, typ: str) -> int:
    e = exp_state(save)
    n = int(_n(((e.get("nightQuestStats") or {}).get("killsByEnemyType") or {}).get(typ)))
    return max(n, 1) if typ == "black-knight-c" and e.get("lavaKingDefeated") is True else n


def parrot_rebirbs(save: dict) -> int:
    return int(_n((save.get("parrot") or {}).get("rebirbCount")))


def archivist_defeated(save: dict) -> bool:
    e = exp_state(save)
    return int(_n(e.get("archivistEncounterVersion"))) >= 1 and e.get("archivistDefeated") is True


def respawn_seconds(save: dict, base: float) -> float:
    return base * (0.5 if parrot_rebirbs(save) >= 2 else 1)


def has_desert(save: dict) -> bool:
    return _n((save.get("sunflowerUpgrades") or {}).get("d_unlock_desert_tree")) > 0


def strange_keys(save: dict) -> int:
    """Strange/Legendary Key artifacts in the Parrot inventory (game getStrangeKeyCount / Yk)."""
    inv = (save.get("parrot") or {}).get("artifactInventory") or []
    return sum(int(_n(a.get("count") or 1)) for a in inv
               if str(a.get("name") or "").strip().lower() in ("strange key", "legendary key"))


def has_key(save: dict) -> bool:
    return strange_keys(save) > 0


def boss_timers(save: dict, now_ms: float | None = None) -> list[dict]:
    """One row per floor you can reach: boss name, clears, ready-at timestamp, elite groups on cooldown."""
    now_ms = now_ms if now_ms is not None else time.time() * 1000
    cds = exp_state(save).get("enemyRespawnCooldowns") or {}
    clears = boss_clears(save)
    hi = highest_floor(save)
    out = []
    rows = [r + (clears.get(r[0], 0),) for r in FLOORS if r[0] != 10] \
        + [(10, mid, typ, name, night_boss_kills(save, typ)) for mid, typ, name in NIGHT_BOSSES]
    for f, mid, typ, name, kills in rows:
        if f > hi:
            break
        boss_at = max([_n(v) for k, v in cds.items() if k.startswith(f"boss:{mid}:{f}:")] or [0])
        elites = [_n(v) for k, v in cds.items() if k.startswith(f"elite:{mid}:{f}:") and _n(v) > now_ms]
        if f == 9 and archivist_defeated(save):
            name = "Infernal Lord"
        out.append({"floor": f, "boss": name, "clears": kills,
                    "bossReadyAt": boss_at if boss_at > now_ms else 0,
                    "elitesCooling": len(elites), "elitesNextAt": min(elites) if elites else 0})
    return out


def farm_rates(save: dict) -> dict[int, dict]:
    """Recent measured kills/min and base SP/min per floor (questMerchant.flockFarmSamples)."""
    qm = exp_state(save).get("questMerchant") or {}
    out = {}
    for f, samples in (qm.get("flockFarmSamples") or {}).items():
        if not samples:
            continue
        kpm = sum(_n(s.get("killsPerMinute")) for s in samples) / len(samples)
        spm = sum(_n(s.get("baseSkillPointsPerMinute")) for s in samples) / len(samples)
        out[int(f)] = {"killsPerMinute": kpm, "spPerMinute": spm, "lastAt": max(_n(s.get("at")) for s in samples)}
    return out
