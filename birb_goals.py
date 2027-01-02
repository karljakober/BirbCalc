"""Goal engine: turns a Birb save into a ranked checklist of next things to do.

Each goal has a stable id and a `check` spec. The app remembers goals it has shown; when a goal
disappears from the generated list, its check is re-evaluated against the new save to decide
whether you completed it (-> 'completed') or it was simply superseded.

ETAs come from (a) measured income rates (resource snapshots over time, see IncomeTracker) for
currency costs, and (b) the fishing model for fish goals.
"""

from __future__ import annotations

import copy
import json
import math
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import fishing_model as fm
import focus_model as fo
import nest_model as nm
import expedition_model as em
import companions_model as cm
import breeding_model as bm
import desert_model as dm
import quest_model as qm
import parrot_model as pm
import portal_model as ptm
import rebirb_model as rbm
import dave_model as dvm
import market_model as mkm
import seagull_model as sgm
import carpentry_model as cpm
import shiny_hunt as sh
import mine_model as mnm

HERE = Path(__file__).parent
GD = fm.GD
UPG = {u["id"]: u for u in GD["upgrades"]}
LVL = {u["id"]: u for u in GD["levelUpgrades"]}
for _uid, _fix in mnm.SHOP_FIX.items():                  # constants imported from main that the extractor can't resolve
    if _uid in LVL:
        LVL[_uid].update(_fix)
CURRENCY_NAMES = {
    "popcorn": "Popcorn", "goldenFeathers": "Golden Feathers", "sunflowerSeeds": "Seeds",
    "goldenPopcorn": "Golden Popcorn", "monetariaMoneta": "Moneta", "echoPopcorn": "Echo Popcorn",
    "twigs": "Twigs", "bruteOre": "Brute Ore", "gold_ore": "Gold Ore", "strange_key": "Strange Key",
    "echoSeeds": "Echo Seeds", "archivist_book": "Archivist's Book",
    "corruptedFeathers": "Corrupted Feathers",
}
CATEGORY = {"popcorn": "Popcorn", "goldenFeathers": "Feathers", "sunflowerSeeds": "Seeds",
            "goldenPopcorn": "Golden Popcorn", "monetariaMoneta": "Fishing", "bruteOre": "Mine", "twigs": "Nest",
            "echoPopcorn": "Echo Field", "echoSeeds": "Echo Field"}


def num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# the game's number units (main.js Ef), one per factor 1,000
UNITS = ("K M B T Qa Qi Sx Sp Oc No Dc UDc DDc TDc QaDc QiDc SxDc SpDc OcDc NoDc Vg UVg DVg TVg QaVg QiVg SxVg SpVg OcVg NoVg "
         "Tg UTg DTg").split()
_FMT_UNITS = [(float(f"1e{3 * i}"), s) for i, s in enumerate(UNITS, 1)][::-1]


def fmt(n: float) -> str:
    if n is None or (isinstance(n, float) and math.isnan(n)):
        return "?"
    a = abs(n)
    if a >= 1e102:
        return f"{n:.2e}".replace("e+", "e")
    for div, suf in _FMT_UNITS:
        if a >= div:
            return f"{n/div:.2f}{suf}"
    return f"{n:.0f}" if a >= 10 else f"{n:.2f}".rstrip("0").rstrip(".")


# ============================================================ income rates
def sp_total(save: dict) -> float:
    """All SP ever earned this Parrot life: unspent + in skills + sacrificed (so spending/sacrificing isn't a drop)."""
    p = save.get("parrot") or {}
    sk = p.get("skills") or {}
    sac = (save.get("__expeditionPersistent") or {}).get("sacrifice") or (save.get("expedition") or {}).get("sacrifice") or {}
    return (num(p.get("skillPoints")) + sum(num(sk.get(k)) for k in ("hp", "damage", "lifeRegen"))
            + num(sac.get("skillPointsSacrificed")))


def sp_rate_h(rates: dict) -> float:
    """Measured SP income per hour (total earned, falls back to unspent-SP gains)."""
    return max(rates.get("sp_total") or 0, rates.get("sp") or 0)


class IncomeTracker:
    """Keeps resource snapshots (one per save revision) and estimates gain per hour.
    Only positive increments count, so spending and rebirb resets don't produce negative rates."""

    KEYS = ["popcorn", "goldenFeathers", "sunflowerSeeds", "goldenPopcorn", "monetariaMoneta", "echoPopcorn", "twigs", "bruteOre",
            "wood", "plank"]

    def __init__(self, path: Path = HERE / "data/history.jsonl", window_s: float = 3600):
        self.path, self.window = path, window_s
        self.rows: list[dict] = []
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines()[-2000:]:
                try:
                    self.rows.append(json.loads(line))
                except ValueError:
                    pass

    def add(self, save: dict, revision: float | None) -> None:
        if self.rows and revision is not None and self.rows[-1].get("rev") == revision:
            return
        res = dict(save.get("resources", {}))
        res["twigs"] = ((save.get("nest") or {}).get("resources") or {}).get("twigs", res.get("twigs"))
        nest = save.get("nest") or {}
        res["wood"] = (nest.get("resources") or {}).get("wood")
        res["plank"] = ((((nest.get("carpentry") or {}).get("production") or {}).get("stock")) or {}).get("plank")
        row = {"t": time.time(), "rev": revision, "evo": int(num(save.get("evolutionCount"))),
               **{k: num(res.get(k)) for k in self.KEYS},
               "fish": num(save.get("totalFishCaught")),
               "gullxp": cm.Seagull.from_save(save).total_xp(), "sparrowxp": cm.Sparrow.from_save(save).total_xp(),
               "sp": num((save.get("parrot") or {}).get("skillPoints")), "sp_total": sp_total(save),
               "aura": pm.aura_common_equiv(save),
               "gpc": dm.DesertState.from_save(save).gp_per_collect(), "davexp": dvm.Dave.from_save(save).total_xp(),
               "wpxp": cpm.wp_total_xp(cpm.Carpentry(save)),
               **_mine_row(save)}
        self.rows.append(row)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")

    def rates(self) -> dict[str, float]:
        now = time.time()
        rows = [r for r in self.rows if now - r["t"] <= self.window]
        rows = self._this_run(rows)
        out: dict[str, float] = {}
        if len(rows) < 2:
            return out
        dt = rows[-1]["t"] - rows[0]["t"]
        if dt < 60:
            return out
        for k in self.KEYS + ["fish", "sp", "sp_total", "gullxp", "sparrowxp", "aura", "davexp", "ore_run", "crowxp", "goldOre", "minedmg", "wpxp"]:
            gain = sum(max(0.0, b[k] - a[k]) for a, b in zip(rows, rows[1:]) if k in a and k in b)
            out[k] = gain / dt * 3600
        # Brute Ore held drops whenever you buy something; "earned this collapse run" only goes up
        out["bruteOre"] = max(out.get("bruteOre", 0.0), out.get("ore_run", 0.0))
        out.update(self.mine_calib(rows))
        out.update(self.active_rates())
        out.update(self.sp_trend())
        return out

    @staticmethod
    def mine_calib(rows: list[dict], max_gap_s: float = 600) -> dict[str, float]:
        """Measured Brute Ore earned / the model's Crow-only income at the time, over steps where ore was earned:
        covers Birb's clicks, golden veins and anything else the model leaves out ('mine_k')."""
        gain = exp = 0.0
        for a, b in zip(rows, rows[1:]):
            d, step = b.get("ore_run", 0) - a.get("ore_run", 0), b["t"] - a["t"]
            if "ore_run" in a and "ore_run" in b and d > 0 and 0 < step <= max_gap_s and a.get("ore_mdl"):
                gain, exp = gain + d, exp + a["ore_mdl"] * step / 3600
        return {"mine_k": gain / exp} if exp > 0 and gain > 0 else {}

    def sp_trend(self, max_age_s: float = 6 * 3600) -> dict[str, float]:
        """How Parrot SP income grows with total SP, from your own history: fit rate = e^a * T^alpha over active
        farming steps (idle steps, e.g. Parrot not on the Expedition, are dropped) since the last Parrot Rebirb.
        More SP -> stronger Parrot -> deeper / faster kills -> more SP, which the game model alone underrates."""
        now = time.time()
        rows = [r for r in self.rows if now - r["t"] <= max_age_s and r.get("sp_total") is not None]
        for i in range(len(rows) - 1, 0, -1):          # a Parrot Rebirb resets the total: use what came after
            if rows[i]["sp_total"] < rows[i - 1]["sp_total"] * 0.5:
                rows = rows[i:]
                break
        pts = []
        for x, y in zip(rows, rows[1:]):
            dt = y["t"] - x["t"]
            if 60 <= dt <= 900 and y["sp_total"] > x["sp_total"] > 0:
                pts.append(((x["sp_total"] + y["sp_total"]) / 2, (y["sp_total"] - x["sp_total"]) / dt * 60))
        if len(pts) < 8:
            return {}
        rs = sorted(r for _, r in pts)
        act = [(t, r) for t, r in pts if r >= 10 * rs[len(rs) // 5]] or pts
        if len(act) < 6 or max(t for t, _ in act) < 2 * min(t for t, _ in act):
            return {}
        xs, ys = [math.log(t) for t, _ in act], [math.log(r) for _, r in act]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx <= 0:
            return {}
        al = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
        al = max(0.0, min(1.0, al))
        return {"sp_trend_a": my - al * mx, "sp_trend_alpha": al, "sp_trend_tmax": max(t for t, _ in act),
                "sp_trend_n": float(len(act))}

    @staticmethod
    def _this_run(rows: list[dict]) -> list[dict]:
        """An Evolution resets the run (resources and income start over): keep only rows since the last one.
        Rows logged before rows were tagged ("evo" missing) count as a different run."""
        if not rows:
            return rows
        ev, i = rows[-1].get("evo"), len(rows)
        while i > 0 and rows[i - 1].get("evo") == ev:
            i -= 1
        return rows[i:]

    def active_rates(self, keys=("goldenPopcorn",), max_gap_s: float = 600) -> dict[str, float]:
        """Income per hour *while you're actively earning it*: only save-to-save steps where the resource went up
        (and the gap is short) count. For manual-only income like Golden Popcorn (spawns only while you're in the
        Desert, until Dave), this is the rate per hour of Desert play. Keys: '<key>_active', '<key>_active_h'."""
        out: dict[str, float] = {}
        rows = self._this_run(self.rows)
        for k in keys:
            gain = dt = 0.0
            for a, b in zip(rows, rows[1:]):
                d, step = b.get(k, 0) - a.get(k, 0), b["t"] - a["t"]
                if k in a and k in b and d > 0 and 0 < step <= max_gap_s:
                    gain, dt = gain + d, dt + step
            if dt >= 120:
                out[k + "_active"], out[k + "_active_h"] = gain / dt * 3600, dt / 3600
        # Golden Popcorn normalised by the modelled Golden Popcorn per collect at the time ("collects"/h), so the
        # rate stays right after you buy a Golden Popcorn upgrade
        gain = dt = 0.0
        gpc, nxt = [], None
        for r in reversed(rows):      # rows logged before "gpc" existed borrow the next known value
            nxt = r.get("gpc") or nxt
            gpc.append(nxt)
        gpc.reverse()
        for i, (a, b) in enumerate(zip(rows, rows[1:])):
            d, step = b.get("goldenPopcorn", 0) - a.get("goldenPopcorn", 0), b["t"] - a["t"]
            if d > 0 and 0 < step <= max_gap_s and gpc[i]:
                gain, dt = gain + d / gpc[i], dt + step
        if dt >= 120:
            out["goldenPopcorn_cph"] = gain / dt * 3600
        return out


def _mine_row(save: dict) -> dict:
    """History columns for the Mine: ore earned this collapse run and the model's Crow income at that moment."""
    m = save.get("mine") or {}
    row = {"ore_run": num(m.get("runBruteOreEarned")), "crowxp": mnm.crow_total_xp(m), "goldOre": num(m.get("goldOre"))}
    row["minedmg"] = sum(num(v) for v in ((m.get("campaign") or {}).get("areaDamage") or {}).values())  # milestone damage
    if save.get("floorOneMineEntranceOpened") is True:
        try:
            row["ore_mdl"] = mnm.MineStats(mnm.Mine(save)).rate_h
        except Exception:
            pass
    return row


# =================================================================== goals
@dataclass
class Goal:
    id: str
    category: str
    title: str
    detail: str = ""
    progress: float = 0.0            # 0..1
    eta_s: float | None = None       # None = unknown, 0 = can do now
    action_now: bool = False         # free / affordable right now
    score: float = 0.0
    check: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)


def ctx_from_save(save: dict) -> dict:
    s = fm.Setup.from_save(save)
    _BARGAIN["on"] = int(((save.get("sunflowerUpgrades") or {}).get("d_desert_auric_bargain")) or 0) >= 1
    return {"save": save, "setup": s, "res": save.get("resources", {}), "sun": save.get("sunflowerUpgrades") or {},
            "lvl": save.get("upgrades") or {}, "evo": int(save.get("evolutionCount") or 0)}


def free_seeds(ctx: dict) -> bool:
    """Nature's Subsidy (d_free_seeds): seed-cost upgrades (shop levels and Sunflower tree) only need the seeds, they
    don't spend them (game: purchaseUpgrade / sunflower buy skip deductCurrency for sunflowerSeeds). Feeding still spends."""
    return int((ctx.get("sun") or ctx["save"].get("sunflowerUpgrades") or {}).get("d_free_seeds") or 0) >= 1


def have_amount(ctx: dict, currency: str) -> float:
    if currency in fm.FISH:
        return ctx["setup"].inventory.get(currency, 0)
    if currency in ("twigs", "wood"):
        return num(((ctx["save"].get("nest") or {}).get("resources") or {}).get(currency))
    if currency == "plank":
        return num(((((ctx["save"].get("nest") or {}).get("carpentry") or {}).get("production") or {}).get("stock") or {}).get("plank"))
    r = ctx["res"]
    if currency in r:
        return num(r[currency])
    if currency == "strange_key":
        return em.strange_keys(ctx["save"])
    if currency == "gold_ore":          # Mine Gold Ore lives in mine.goldOre, not in resources
        return num((ctx["save"].get("mine") or {}).get("goldOre"))
    if currency == "archivist_book":   # quest artifact from defeating the Archivist (Floor 9)
        inv = ((ctx["save"].get("parrot") or {}).get("artifactInventory")) or []
        return sum(num(i.get("count") or 1) for i in inv if i.get("name") == "Archivist's Book")
    return num(ctx["save"].get(currency) or 0)


_BARGAIN = {"on": False}   # Auric Bargain owned in the save being planned (set by ctx_from_save)


def discounted(u: dict, c: float) -> float:
    """Game getDiscountedUpgradeCost: with Auric Bargain every Golden Popcorn upgrade (tree talents and P/S shop
    levels; Cooperation nodes are priced separately) costs max(1, floor(0.75 x price))."""
    if _BARGAIN["on"] and c and c > 0 and c != math.inf and u.get("costCurrency") == "goldenPopcorn":
        return max(1, math.floor(0.75 * c))
    return c


def level_cost(u: dict, level: int) -> float:
    """Cost to buy the level after `level`, after Auric Bargain."""
    return discounted(u, _level_cost_raw(u, level))


def _level_cost_raw(u: dict, level: int) -> float:
    """Port of game uB(): cost to buy the level after `level` (anchors / tree formula)."""
    if u["id"] == "p_value":
        return level if level < 5 else math.floor(4 * 1.3312 ** (level - 4))
    if u["id"] == "p_echo_value":                     # game maps st(): its own 3-piece curve, capped at 999
        t = max(1, min(999, int(level)))
        return math.floor(10 * 1.35 ** min(24, t - 1) * 1.114 ** min(75, max(0, t - 25)) * 1.14 ** max(0, t - 100))
    if u.get("tree") == "M" and mnm.shop_cost(u["id"], level) is not None:
        return mnm.shop_cost(u["id"], level)          # game dt(): Mine shop has its own cost tables
    base = u.get("baseCost") if u.get("baseCost") is not None else (u.get("cost") or 0)
    mult = u.get("costMultiplier") or 1
    if isinstance(base, str) or isinstance(mult, str):  # unresolved extraction placeholder
        return math.inf
    anchors = sorted(u.get("costAnchors") or [], key=lambda a: a["level"])
    if anchors:
        e = max(1, level)
        for a in anchors:
            if a["level"] == e:
                return a["cost"]
        if e < anchors[0]["level"]:
            return anchors[0]["cost"]
        lo, hi = anchors[-2] if len(anchors) >= 2 else anchors[0], anchors[-1]
        for i in range(1, len(anchors)):
            if e < anchors[i]["level"]:
                lo, hi = anchors[i - 1], anchors[i]
                break
        span = max(1, hi["level"] - lo["level"])
        lg = math.log(lo["cost"]) + (math.log(hi["cost"]) - math.log(lo["cost"])) * (e - lo["level"]) / span
        return max(1, math.floor(math.exp(lg)))
    if u.get("tree") in ("P", "PR", "S", "M"):
        init = u.get("initialLevel")
        return math.floor(base * mult ** max(0, level - (1 if init is None else init)))   # game: initialLevel ?? 1
    return math.floor(base * mult ** level)


def gp_manual(ctx: dict) -> bool:
    """Golden Popcorn only comes in while you're in the Desert until Dave (the desert companion) is bought."""
    return int(ctx["sun"].get("d_desert_collared_dove") or 0) < 1


def rate_of(ctx: dict, currency: str, rates: dict) -> float:
    """Income/h used for ETAs. Golden Popcorn without Dave: per hour of *active Desert farming*."""
    if currency == "goldenPopcorn" and gp_manual(ctx):
        if rates.get("goldenPopcorn_cph"):
            return rates["goldenPopcorn_cph"] * dm.DesertState.from_save(ctx["save"]).gp_per_collect()
        return rates.get("goldenPopcorn_active") or 0
    if currency == "gold_ore":
        return rates.get("goldOre") or 0
    return rates.get(currency) or 0


def eta_for(ctx: dict, currency: str, need: float, rates: dict) -> float | None:
    have = have_amount(ctx, currency)
    if have >= need:
        return 0.0
    r = rate_of(ctx, currency, rates)
    return (need - have) / r * 3600 if r > 0 else None


def gp_time_note(ctx: dict, rates: dict) -> str:
    if not gp_manual(ctx):
        return ""
    r = rate_of(ctx, "goldenPopcorn", rates)
    if not r:
        return (" Golden Popcorn only drops while you're in the Desert (no companion collects it yet), and the app hasn't"
                " seen you farm it — spend a few minutes in the Desert with the app open to get time estimates.")
    return (f" Golden Popcorn times are hours of active Desert farming (you earn ~{fmt(r)}/h there, measured over "
            f"{_h(rates.get('goldenPopcorn_active_h', 0) * 3600)}); nothing collects it while you're away until Dave.")


TREE = GD.get("treeRules", {})
STATIONS = set(TREE.get("stationIds") or [])


def sun_level(ctx: dict, uid: str) -> int:
    """Effective Sunflower level, like game getSunflowerUpgradeLevel: the Sparrow upgrades
    (Resonance, Mitosis, Legacy, Lineage) count as owned once the Sparrow feature is unlocked."""
    lv = int(ctx["sun"].get(uid) or 0)
    if uid in (TREE.get("autoOwnedWithSparrow") or []):
        if (ctx["save"].get("sparrow") or {}).get("unlocked") or ctx["evo"] >= 1:
            lv = max(1, lv)
    return lv


def sun_parents(u: dict) -> list[str]:
    ov = (TREE.get("parentOverrides") or {}).get(u["id"])
    ps = list(ov) if ov else ([u["requires"]] if u.get("requires") else [])
    if u.get("extraParent"):
        ps.append(u["extraParent"])
    return ps


def sunflower_lock_reason(ctx: dict, u: dict) -> str | None:
    """Port of isSunflowerUpgradeUnlocked (minus nest-cooperation and mine-boss gates). None = unlocked."""
    uid, save = u["id"], ctx["save"]
    if STATIONS and uid not in STATIONS:
        return "not in any upgrade tree"
    if uid.startswith("d_desert_") and sun_level(ctx, "d_unlock_desert_tree") < 1:
        return "Desert tree locked (needs Unlock The Desert Tree)"
    chain = TREE.get("spiritChain") or []
    if uid in chain and chain.index(uid) > 0:
        prev = chain[chain.index(uid) - 1]
        if sun_level(ctx, prev) < 5:
            return f"needs {UPG.get(prev, {}).get('name', prev).title()} at level 5"
    if (u.get("evolutionRequired") or 0) > ctx["evo"]:
        return f"needs Evolution {u['evolutionRequired']}"
    if (u.get("mineAreaRequired") or 0) > num((save.get("mine") or {}).get("highestArea")):
        return f"needs mine area {u['mineAreaRequired']}"
    if (u.get("nestTierRequired") or 0) > num((save.get("nest") or {}).get("tier")) + 1:
        return f"needs nest tier {u['nestTierRequired']}"
    if (u.get("parrotRebirbRequired") or 0) > num((save.get("parrot") or {}).get("rebirbCount")):
        return f"needs {u['parrotRebirbRequired']} Parrot rebirb(s)"
    extra = (TREE.get("extraRequires") or {}).get(uid)   # game Wt(): also needs this one owned (no chain check)
    if extra and sun_level(ctx, extra) < 1:
        return f"needs {UPG.get(extra, {}).get('name', extra).title()}"
    parents = sun_parents(u)
    if parents:
        memo: dict = {}
        ok = [sun_level(ctx, p) >= 1 and _chain_connected(ctx, p, memo) for p in parents]
        need_all = _needs_all_parents(u)
        if not (all(ok) if need_all else any(ok)):
            missing = []
            for p, o in zip(parents, ok):
                if o:
                    continue
                if sun_level(ctx, p) >= 1:   # owned, but its own chain was reset (e.g. by Evolution): re-buy the gap
                    missing.append(_reconnect_txt(ctx, p))
                else:
                    missing.append(UPG.get(p, {}).get("name", p).title())
            return "needs " + (" and " if need_all else " or ").join(missing)
    return None


def _needs_all_parents(u: dict) -> bool:
    return u["id"] in (TREE.get("requiresAllParents") or []) or bool(u.get("extraParent"))


def _chain_connected(ctx: dict, uid: str, memo: dict) -> bool:
    """Port of isChainConnected: an owned parent only counts if its own parents chain back to a root. Owned
    Archivist echo nodes, and owned permanent nodes gated by a mine area (or the Archivist unlock), always count."""
    if uid in memo:
        return memo[uid]
    owned = sun_level(ctx, uid) >= 1
    if uid.startswith("d_archivist_echo_") and owned:
        return True
    u = UPG.get(uid)
    if not u:
        memo[uid] = False
        return False
    memo[uid] = False   # cycle guard
    ps = sun_parents(u)
    if u.get("permanent") and (u.get("mineAreaRequired") or uid == "d_unlock_archivist_tree") and owned:
        r = True
    elif not ps:
        r = True
    else:
        f = all if _needs_all_parents(u) else any
        r = f(sun_level(ctx, p) >= 1 and _chain_connected(ctx, p, memo) for p in ps)
    memo[uid] = r
    return r


def _reconnect_txt(ctx: dict, uid: str) -> str:
    """'Tackle Crate (to reconnect your Collared Dove; 6 buys: Desert Fever -> ... -> Tackle Crate)'."""
    memo = ctx.setdefault("_chain_memo", {})
    gap = _chain_gap(ctx, uid, memo)
    owned = {u["id"] for u in GD["upgrades"] if sun_level(ctx, u["id"]) >= 1}
    pm_: dict = {}
    steps: list[str] = []
    for g in gap:
        sp = _path(ctx, g, owned, pm_)
        if sp:
            steps += [x for x in sp if x not in steps]
    nm_ = lambda x: UPG.get(x, {}).get("name", x).title()
    route = (f"; {len(steps)} buys: " + " → ".join(nm_(x) for x in steps)) if len(steps) > 1 else ""
    return " and ".join(nm_(g) for g in gap) + f" (to reconnect your {nm_(uid)} upgrade{route})"


def _chain_gap(ctx: dict, uid: str, memo: dict) -> list[str]:
    """Unowned ancestors to re-buy, nearest first, to reconnect an owned node's chain."""
    u = UPG.get(uid) or {}
    out = []
    for p in sun_parents(u):
        if sun_level(ctx, p) < 1:
            out.append(p)
        elif not _chain_connected(ctx, p, memo):
            out += _chain_gap(ctx, p, memo)
        else:
            return []          # one connected parent is enough for an any-parent node
        if not _needs_all_parents(u) and out:
            break
    return out


def sunflower_unlocked(ctx: dict, u: dict) -> bool:
    return sunflower_lock_reason(ctx, u) is None


def _sun_desc(ctx: dict, u: dict) -> str:
    """Upgrade description, with what it's worth for you where the game text leaves it abstract."""
    d = u["description"]
    if u["id"] == "d_shiny_scale":   # game R8: x(1 + .1 x tier of your best owned rod) on every shiny roll
        owned = set((ctx["save"].get("fishing") or {}).get("ownedRods") or [])
        tier = max((r.get("tier") or 0 for r in GD.get("rods") or [] if r["id"] in owned), default=0)
        d = (f"x{1 + .1 * tier:.2f} shiny fish chance for you (your best rod is tier {tier}); applies to Birb's and "
             f"seagulls' catches. Game text: {d}")
    elif u["id"] == "d_archivist_golden_ascension":   # game maps Xt: x(1 + Ya(Echo Popcorn held) / 4)
        ep = num((ctx["save"].get("resources") or {}).get("echoPopcorn"))
        after = max(0.0, ep - (u.get("cost") or 0))
        m = lambda x: f"x{rbm.ascension_mult(ctx['save'], x):.2f}"
        d = (f"Multiplies every Rebirb's Golden Feathers by the Echo Popcorn you hold: {m(1e5)} at 100K, {m(1e6)} at 1M, "
             f"{m(1e9)} at 1B (max ~x2.5); spending Echo Popcorn lowers it. Right after buying you'd hold "
             f"{fmt(after)} ({m(after)}). Game text: {d}")
    return d


BUY_N_RE = re.compile(r" \(\+\d+ levels?\)")


def buy_n(k: int) -> str:
    """Title suffix that says how many levels a step buys: ' (+4 levels)', ' (+1 level)'."""
    return f" (+{k} level{'s' if k > 1 else ''})" if k > 0 else ""


def affordable_levels(cost_at, lv: int, mx: float, have: float, free: bool = False, cap: int = 500) -> list[float]:
    """Costs of the next levels from lv that `have` covers when bought one after another (stops at mx, at an unknown
    cost, or after cap levels). free: buying doesn't spend (Nature's Subsidy), so each level only has to be <= have."""
    costs, spent = [], 0.0
    while lv + len(costs) < mx and len(costs) < cap:
        c = cost_at(lv + len(costs))
        if c is None or (c if free else spent + c) > have:
            break
        spent += c
        costs.append(c)
    return costs


def _lvl_name(name: str) -> str:
    """Road step 'X lvl 3-6' (or 'X lvl 3') as a title: 'X → lvl 6 (+4 levels)'."""
    m = re.search(r" lvl (\d+)(?:-(\d+))?$", name)
    return name[:m.start()] + f" → lvl {m.group(2) or m.group(1)}" + buy_n(int(m.group(2) or m.group(1)) - int(m.group(1)) + 1) if m else name


def sun_levels_affordable(ctx: dict, u: dict, lv: int, have: float) -> tuple[int, float]:
    """Multi-level talent: how many of the next levels the balance covers (and their total), like the shop levels.
    With Nature's Subsidy, seed-cost buys don't consume seeds, so every level only has to be <= the balance."""
    costs = affordable_levels(lambda l: _sun_cost(u, l), lv, u.get("maxLevel") or 1, have,
                              free=u.get("costCurrency") == "sunflowerSeeds" and free_seeds(ctx))
    return len(costs), sum(costs)


def sun_lvl_txt(lv: int, n: int, mx: int) -> str:
    """' → lvl 5/10 (+4 levels)' for a multi-level talent, '' for one-level ones."""
    if mx <= 1:
        return ""
    return f" → lvl {lv + max(1, n)}/{mx}" + buy_n(max(1, n))


def gen_sunflower(ctx: dict, rates: dict) -> list[Goal]:
    out = []
    for u in GD["upgrades"]:
        if is_desert(u["id"]):
            continue  # ranked by gen_desert
        if u["id"] in ("d_unlock_archivist_tree", ECHO_FIELD):
            continue  # gen_echo
        lv = sun_level(ctx, u["id"])
        mx = u.get("maxLevel") or 1
        if lv >= mx or not sunflower_unlocked(ctx, u):
            continue
        cur = u.get("costCurrency")
        if not cur:
            continue
        if u.get("cost") is None and u.get("baseCost") is None:
            continue  # cost formula not extracted
        cost = discounted(u, u["cost"]) if mx == 1 and u.get("cost") is not None else level_cost(u, lv)
        if cost is None or cost == math.inf:
            continue
        if cost == 0:   # free node (e.g. a tree root): just buy it
            out.append(Goal(id=f"sun:{u['id']}:{lv + 1}", category=CATEGORY.get(cur, "Upgrades"),
                            title=f"Buy {_nm(u)} (free)", detail=_sun_desc(ctx, u), progress=1.0, eta_s=0.0,
                            action_now=True, check={"kind": "sun_level", "id": u["id"], "level": lv + 1},
                            extra={"bonus": 20, "cost": 0, "free": True}))
            continue
        have = have_amount(ctx, cur)
        cname = fm.name(cur) if cur in fm.FISH else CURRENCY_NAMES.get(cur, cur)
        eta = eta_for(ctx, cur, cost, rates)
        fish_cost = cur in fm.FISH
        if fish_cost and have < cost:
            best = fm.best_setup_for(ctx["setup"], cur)
            if best:
                eta = (cost - have) / best[0]["per_hour"] * 3600 if best[0]["per_hour"] > 0 else None
        n, tot = sun_levels_affordable(ctx, u, lv, have) if mx > 1 and not fish_cost else (0, 0.0)
        cost_txt = (f"{n} levels cost {fmt(tot)} {cname}" if n > 1 else f"costs {fmt(cost)} {cname}")
        out.append(Goal(
            id=f"sun:{u['id']}:{lv + 1}", category="Fishing" if u["id"] in GD["fishingUpgradeIds"] else CATEGORY.get(cur, "Upgrades"),
            title=f"Buy {u['name'].title()}{sun_lvl_txt(lv, n, mx)}", detail=f"{_sun_desc(ctx, u)} — {cost_txt} (have {fmt(have)})",
            progress=min(1, have / cost), eta_s=eta, action_now=have >= cost,
            check={"kind": "sun_level", "id": u["id"], "level": lv + max(1, n)},
            extra={"cost": tot if n > 1 else cost, "currency": cur, **({"level": lv, "levels_affordable": n} if mx > 1 else {})}))
    return out


# Extra unlock conditions for levelled (shop-tab) upgrades. The game lets you buy any of them once its tab is open,
# except: m_pickaxe / m_rupture never (game C2), m_charged_strike needs Precise Peck; and these need a Sunflower unlock.
LVL_UNLOCK = {"p_golden_popcorn_value": "d_unlock_desert_tree", "p_auric_silo": "d_desert_auric_blueprints"}
LVL_NEVER = {"m_pickaxe", "m_rupture"}


def lvl_available(ctx: dict, uid: str) -> bool:
    """Is this levelled upgrade buyable now (even at level 0, i.e. not in the save yet)?"""
    u, save = LVL.get(uid), ctx["save"]
    if not u or uid in LVL_NEVER:
        return False
    if int(ctx["lvl"].get(uid) or 0) > 0:
        return True
    if uid in LVL_UNLOCK and sun_level(ctx, LVL_UNLOCK[uid]) < 1:
        return False
    if u.get("unlockedBy") and sun_level(ctx, u["unlockedBy"]) < 1:   # Echo shop levels (game isShopUpgradeUnlocked)
        return False
    if uid == "m_charged_strike" and not any("precise_peck" in k and (v or 0) >= 1 for k, v in ctx["sun"].items()):
        return False
    tree = u.get("tree")
    if tree == "P":
        return True
    if tree == "PR":
        return int(save.get("rebirthCount") or 0) >= 1
    if tree == "S":
        return any(int(ctx["lvl"].get(k) or 0) > 0 for k in LVL if LVL[k].get("tree") == "S") or             have_amount(ctx, "sunflowerSeeds") > 0
    if tree == "M":
        return bool(save.get("hasSeenMineTab") or save.get("floorOneMineEntranceOpened")) or have_amount(ctx, "bruteOre") > 0
    return have_amount(ctx, u.get("costCurrency") or "") > 0     # unknown tab: once you've earned its currency


def popcorn_cap(ctx: dict, auric: int | None = None) -> float:
    """Game getMaxCapacity: (Popcorn Cap effect + Auric Silo effect if Blueprints) x2 Popcorn Cap upgrade x1.1 Void Silo."""
    cap = 2 * int(ctx["lvl"].get("p_capacity") or 0)
    if sun_level(ctx, "d_desert_auric_blueprints") >= 1:
        cap += 2 * (int(ctx["lvl"].get("p_auric_silo") or 0) if auric is None else auric)
    m = (2 if sun_level(ctx, "d_popcorn_cap") >= 1 else 1) * (1.1 if sun_level(ctx, "d_void_silo") >= 1 else 1)
    return math.floor(cap * m)


def gen_levelled(ctx: dict, rates: dict) -> list[Goal]:
    out = []
    items = {uid: int(ctx["lvl"].get(uid) or 0) for uid in LVL if lvl_available(ctx, uid)}
    for uid, lv in items.items():
        u = LVL.get(uid)
        if not u or not u.get("costCurrency") or uid == GPM:   # GPM: gen_gp_mult
            continue
        lv = int(lv)
        if u.get("maxLevel") and lv >= u["maxLevel"] and uid != "p_value":
            continue
        cur = u["costCurrency"]
        have = have_amount(ctx, cur)
        cost = level_cost(u, lv)
        # how many levels are affordable right now
        n = len(affordable_levels(lambda l: level_cost(u, l), lv, max(u["maxLevel"], lv + 1) if u.get("maxLevel") else math.inf,
                                  have, free=cur == "sunflowerSeeds" and free_seeds(ctx)))
        title = f"{u['name'].title()} → lvl {lv + max(1, n)}" + buy_n(max(1, n))
        detail = (f"{u['description']} — next level " + (f"{fmt(cost)} {CURRENCY_NAMES.get(cur, cur)}" if cost else "free")
                  + f" (have {fmt(have)})")
        if uid == "p_auric_silo":
            c0, c1 = popcorn_cap(ctx), popcorn_cap(ctx, lv + max(1, n))
            detail = (f"Max popcorn on screen {fmt(c0)} → {fmt(c1)} (+{(c1 / max(c0, 1) - 1) * 100:.1f}%). " + detail
                      + ". Paid in Golden Popcorn and wiped by every popcorn Rebirb (P tree), like Golden Popcorn Value; "
                        "a bigger cap mostly helps while popcorn piles up faster than you and your companions collect it")
        if uid == "p_golden_popcorn_value":
            # (the gain to the final level is added by apply_value, after the shared budget sets that level)
            detail = (detail + f". Wiped by every popcorn Rebirb (rebuying lvl {lv} costs {fmt(_gpv_rebuild_cost(lv))} Golden "
                        f"Popcorn); early levels are cheap and pay back in seconds while you farm the Desert.")
        out.append(Goal(
            id=f"lvl:{uid}:{lv + 1}", category=CATEGORY.get(cur, "Upgrades"), title=title,
            detail=detail,
            progress=min(1, have / cost) if cost else 1, eta_s=eta_for(ctx, cur, cost, rates), action_now=have >= cost,
            check={"kind": "lvl_level", "id": uid, "level": lv + max(1, n)},   # done when the title's level is reached
            extra={"effectDescSrc": u.get("effectDescSrc"), "level": lv, "levels_affordable": n}))
    return out


def gear_txt(b: dict) -> str:
    """'Bone rod + Prism Flakes + Iron Hook + Advanced Lure (13.6%/cast)' for a best_setup_for() row."""
    parts = [f"{fm.ROD[b['rod']]['name']} rod"] if b.get("rod") in fm.ROD else []
    parts += [fm._iname(b["bait"]) if b.get("bait") else "no bait",
              fm._iname(b["hook"]) if b.get("hook") else "no hook",
              fm._iname(b["lure"]) if b.get("lure") else "no lure"]
    at = (f" in {fm.floor_label(b['floor'])}" if b.get("floor") else
          f" at {fm.LOC_NAME.get(b.get('loc') or fm.BRIDGE, 'the Bridge')}")
    odds = f"{b['p'] * 100:.2f}%/cast" if b["p"] >= 1e-4 else f"1 in {fmt(1 / b['p'])} casts"
    return " + ".join(parts) + f"{at} ({odds})"


def gear_item(fid: str | None, b: dict, label: str | None = None) -> dict:
    """Structured gear for a fishing goal (extra["gear"]): what to fish, with which setup, where."""
    return {"fish": label or (fm.name(fid) if fid else ""), "gear": gear_txt(b),
            "where": fm.floor_label(b["floor"]) if b.get("floor") else fm.LOC_NAME.get(b.get("loc") or fm.BRIDGE, "the Bridge")}


def gear_line(gear: list[dict]) -> str:
    """'Gear: Bone rod + … (2.1%/cast) for X at the Nest River; …' — one setup per target, same setups merged."""
    by: dict[tuple, list[str]] = {}
    for g in gear:
        by.setdefault((g["gear"], g["where"]), []).append(g["fish"])
    return "Gear: " + "; ".join(f"{gr}" + (f" for {', '.join(x for x in fs if x)}" if any(fs) else "")
                                + (f" at {w}" if w and " at " not in gr and w not in gr else "")
                                for (gr, w), fs in by.items()) + "."


def gen_fishing(ctx: dict, rates: dict) -> list[Goal]:
    s: fm.Setup = ctx["setup"]
    out = []
    # 1. eat best reel-speed fish
    best = fm.best_buff_loadout(s)
    cur_t, best_t = fm.cycle_seconds(s), fm.cycle_seconds(s, fish_ids=best)
    gain = best_t["fish_per_hour"] / cur_t["fish_per_hour"] - 1
    if gain > 0.05:
        out.append(Goal(id="fish:eat-reel:" + ",".join(sorted(best)), category="Fishing",
                        title="Eat your best Reel Speed fish: " + ", ".join(fm.name(x) for x in best),
                        detail=f"{fmt(cur_t['fish_per_hour'])} → {fmt(best_t['fish_per_hour'])} fish/h ({gain*100:+.0f}%). Free.",
                        eta_s=0, action_now=True, check={"kind": "reel_mult_at_least", "value": best_t["reel_mult"] * 0.97}))
    tph = best_t["fish_per_hour"]
    # 2. next rod
    def rod_fish(r):
        need = [(c["fishId"], c["count"], s.inventory.get(c["fishId"], 0)) for c in r["cost"]]
        prog = sum(min(h, n) for _, n, h in need) / sum(n for _, n, _ in need) if need else 1.0
        parts, eta = [], 0.0
        rod_gear.clear()
        rod_setups.clear()
        for fid, n, h in need:
            if h >= n:
                continue
            bs = fm.best_setup_for(s, fid)
            mfl = fm.manual_floor(fid)
            if bs:
                b = bs[0]
                rate = b["per_hour"]
                eta = max(eta, (n - h) / rate * 3600 if rate else math.inf)
                parts.append(f"{fm.name(fid)} {h}/{n} — use {gear_txt(b)}")
                rod_gear.append(gear_item(fid, b))
                rod_setups.append((fid, b))
            elif mfl:
                es, gate = fm.expedition_setup_for(s, fid), floor_gate(ctx, mfl)
                if es and not gate:
                    b = es[0]
                    eta = max(eta, fm.casts_for(n - h, b["p"]) * b["p"] / b["per_hour"] * 3600 if b["per_hour"] else math.inf)
                    parts.append(f"{fm.name(fid)} {h}/{n} — fish it yourself (seagulls can't go there): {gear_txt(b)}")
                    rod_gear.append(gear_item(fid, b))
                    rod_setups.append((fid, b))
                else:
                    eta = math.inf
                    parts.append(f"{fm.name(fid)} {h}/{n} (only in {fm.floor_label(mfl)}, fished by hand; first: {gate})")
            else:
                eta = math.inf
                blk = fm.catch_block(s, fid)
                parts.append(f"{fm.name(fid)} {h}/{n} ({blk})" if "seagull" in (blk or "") else
                             f"{fm.name(fid)} {h}/{n} (can't catch it yet: {blk})")
        return prog, parts, eta

    rod_gear: list[dict] = []
    rod_setups: list[tuple[str, dict]] = []
    nr = fm.next_rod(s.owned_rods, s.evolution)
    if nr:
        prog, parts, eta = rod_fish(nr)
        ctx["_rod_setups"] = list(rod_setups)            # for the Hook Memory target (apply_hook_memory)
        out.append(Goal(id=f"fish:rod:{nr['id']}", category="Fishing", title=f"Craft the {nr['name']} rod (tier {nr['tier']})",
                        detail=("; ".join(parts) + (". Older rods have fewer fish in the pool, so the target is likelier; "
                                                    "reel speed always comes from your fastest owned rod."
                                                    if any("Expedition" not in x["where"] for x in rod_gear) else
                                                    "." if parts else ""))
                               or "All fish collected — craft it!", progress=prog,
                        eta_s=None if eta == math.inf else eta, action_now=not parts,
                        check={"kind": "rod_owned", "id": nr["id"]}, extra={"gear": list(rod_gear)} if rod_gear else {}))
    # 2b. roadmap: every later rod, incl. evolution-locked ones (their fish can be collected ahead of time)
    later = sorted((r for r in fm.RODS if r["id"] not in set(s.owned_rods) and r is not nr),
                   key=lambda r: (r["tier"], r.get("evolutionRequired") or 0))
    prev = nr
    for r in later:
        prog, parts, _ = rod_fish(r)
        evo = int(r.get("evolutionRequired") or 0)
        locks = ([f"Evolution {ROMAN[evo] if evo < len(ROMAN) else evo}"] if evo > s.evolution else [])             + ([f"the {prev['name']} rod"] if prev else [])
        lead = f"Reel time x{r['speedBonus']:g} (lower is faster) and {r['monetaPerCatch']} Moneta per catch."
        out.append(Goal(id=f"fish:rod:{r['id']}:locked", category="Fishing",
                        title=f"Craft the {r['name']} rod (tier {r['tier']}, after {' and '.join(locks)})",
                        detail=(lead + (" Fish you can collect now: " + "; ".join(parts) if parts else
                                        " You already have all its fish.") + " Rods are crafted in order."),
                        progress=prog, eta_s=None, action_now=False,
                        check={"kind": "rod_owned", "id": r["id"]}, extra={"penalty": 10, "held": "locked"}))
        prev = r
    # 3. donate fish to aquarium
    plan = fm.aquarium_plan(s)
    hold = sh.hold(s, ctx["save"])                                # keep these until their shiny (Pro Lure)
    safe, shiny = [f for f in plan["donatable"] if f["id"] not in hold], plan.get("shiny") or []
    keep = roles(ctx).keep_shinies() if shiny else set()          # last copies for Portal record attempts
    kept = [x["fish"]["name"] for x in shiny if x["fish"]["id"] in keep]
    shiny = [x for x in shiny if x["fish"]["id"] not in keep]
    if safe or shiny:
        pts = sum(GD["aquarium"]["rarityPoints"][f["rarity"]] for f in safe) + sum(x["points"] for x in shiny)
        parts = []
        if safe:
            parts.append(f"{len(safe)} new species")
        if shiny:
            parts.append(f"{len(shiny)} shin{'y' if len(shiny) == 1 else 'ies'}")
        detail = ", ".join(f["name"] for f in safe)
        if shiny:
            detail += ("; " if detail else "") + "shiny: " + ", ".join(
                f"{x['fish']['name']} (+{x['points']} pts{', upgrades the housed normal one' if x['was_housed'] else ''})"
                for x in shiny)
            detail += (". Pick the shiny version when you donate: it counts double and raises the aquarium's shiny "
                       "chance bonus. (A shiny can also be eaten for a long buff, but the donation is permanent.)")
        if kept:
            detail += f" Not listed: your last shiny {_join_and(kept)}, kept for Portal record attempts."
        out.append(Goal(id="aq:donate:" + ",".join(sorted([f["id"] for f in safe] + [x["fish"]["id"] + "*" for x in shiny])),
                        category="Aquarium", title=f"Donate {' + '.join(parts)} to the Aquarium (+{pts} pts)",
                        detail=detail, eta_s=0, action_now=True,
                        check={"kind": "in_aquarium", "ids": [f["id"] for f in safe],
                               "shiny": [x["fish"]["id"] for x in shiny]}))
    # 4. next aquarium milestone
    pts = fm.aquarium_points(s)
    nxt = sorted((m for m in GD["aquarium"]["milestones"] if m["pointsRequired"] > pts), key=lambda m: m["pointsRequired"])
    if nxt:
        m = nxt[0]
        out.append(Goal(id=f"aq:milestone:{m['id']}", category="Aquarium",
                        title=f"Reach {m['pointsRequired']} aquarium points ({m['id'].replace('_', ' ').title()})",
                        detail=f"{pts}/{m['pointsRequired']} pts. Reward: {m['rewardType']} {m['rewardValue']}. "
                               f"New species: common 1 … mythic 6 pts, shiny release doubles.",
                        progress=pts / m["pointsRequired"], check={"kind": "aq_points", "value": m["pointsRequired"]}))
    # 5. catch missing species (best bait groups)
    for g in sorted(plan["groups"], key=lambda g: g["hours_all"])[:4]:
        if g["bait"] is None:
            continue
        ids = [x["fish"]["id"] for x in g["targets"] if x["fish"]["id"] not in hold]
        if not ids:
            continue
        lock = " (needs Pro Lure)" if g["locked_lure"] else ""
        loc = g.get("loc") or fm.BRIDGE
        at = f" at {fm.LOC_NAME[loc]}" if loc != fm.BRIDGE else ""
        out.append(Goal(id=f"aq:catch:{g['bait']}" + (f":{loc}" if at else ""), category="Aquarium",
                        title=f"Catch {len(ids)} new species with {fm._iname(g['bait'])}{at}",
                        detail=(f"Only there: {fm.LOC_HOW[loc]}; these never bite at the Bridge. " if at else "")
                               + f"Rod {fm.ROD[g['rod']]['name']}, {fm._iname(g['hook'])}, {fm._iname(g['lure'])}{lock}: "
                               + ", ".join(fm.name(i) for i in ids) + f". Bait ~{fmt(g['bait_cost_per_hour']*min(g['hours_all'], 1e6))} Moneta.",
                        eta_s=g["hours_all"] * 3600, check={"kind": "have_or_housed", "ids": ids},
                        extra={"gear": [{"fish": ", ".join(fm.name(i) for i in ids), "where": fm.LOC_NAME.get(loc, "the Bridge"),
                                         "gear": " + ".join([f"{fm.ROD[g['rod']]['name']} rod", fm._iname(g["bait"]),
                                                             fm._iname(g["hook"]) if g["hook"] else "no hook",
                                                             fm._iname(g["lure"]) if g["lure"] else "no lure"]) + lock}]}))
    # 5b. every species donated (or kept back): hunt the shinies, where a new one comes soonest, and the rare ones by hook
    out += _no_bait_goal(ctx) + _hook_hunt_goal(ctx) + _shiny_hunt_goal(ctx)
    # 6. unlock hooks / lures paid in fish, with their prerequisites (previous hook, rod tier, fishing level, Aquarium)
    owned_items = set(s.unlocked_hooks + s.unlocked_lures)
    leads_to: dict[str, list[str]] = {}
    for it in GD["items"]:
        if it.get("requiredHookId") and it["id"] not in owned_items:
            leads_to.setdefault(it["requiredHookId"], []).append(it["name"])
    for it in GD["items"]:
        if it["type"] not in ("hook", "lure") or it["id"] in owned_items:
            continue
        pre = item_prereqs(ctx, it)
        if pre["hard"]:
            continue
        c = it["cost"][0] if it.get("cost") else {}
        if c.get("type") != "fish":
            continue
        h = s.inventory.get(c["id"], 0)
        bs = fm.best_setup_for(s, c["id"])
        cb = fm.catch_block(s, c["id"]) if h < c["count"] else None
        own_eta = 0.0 if h >= c["count"] else ((c["count"] - h) / bs[0]["per_hour"] * 3600 if bs and bs[0]["per_hour"] > 0 else None)
        blocked = bool(pre["steps"])
        eta = own_eta
        if blocked:
            eta = None if pre["eta"] is None or own_eta is None else pre["eta"] + own_eta
        lead = leads_to.get(it["id"])
        detail = (f"{it['description']} — costs {c['count']}x {fm.name(c['id'])} (have {h})"
                  + (f"; use {gear_txt(bs[0])}" if bs and h < c["count"] else "")
                  + (f"; can't catch it yet: {cb}" if cb else ""))
        if blocked:
            detail = (f"First: {'; '.join(pre['steps'])}. " + detail
                      + (". You can collect the fish in advance." if not cb and h < c["count"] else "."))
        if lead:
            detail += f" Needed before {', '.join(lead)}."
        out.append(Goal(id=f"fish:item:{it['id']}", category="Fishing",
                        title=f"Unlock {it['name']}" + (f" (after {pre['short']})" if blocked else ""),
                        detail=detail, progress=min(1, h / c["count"]) * (0.5 if blocked else 1), eta_s=eta,
                        action_now=h >= c["count"] and not blocked,
                        check={"kind": "item_unlocked", "id": it["id"]},
                        extra={"penalty": 10 if blocked else 0, "bonus": 5 if lead else 0, "requires": pre["ids"],
                               **({"gear": [gear_item(c["id"], bs[0])]} if bs and h < c["count"] else {})}))
    return out


HOLD_WHY = ("Why not donate it now? Pro Lure makes fish you haven't donated bite 3x as often, and donating a regular one ends "
            "that. A rare shiny mostly comes from its Shiny Hook, a separate roll on every catch of that fish that Legend Lure "
            "doesn't help, so catching it more often is what counts. The shiny fills both spots, for full points.")


def _hook_hunts(ctx: dict) -> list[dict]:
    """shiny_hunt.hook_hunts you can fish for now; the Hook Memory target first once you've put work into it."""
    if "_hookhunts" not in ctx:
        s, hm = ctx["setup"], fm.hm_state(ctx["save"])
        mine = ctx["save"].get("floorOneMineEntranceOpened") is True
        hs = [h for h in sh.hook_hunts(s, ctx["save"], roles(ctx).keep_shinies()) if
              (mine if h["floor"] == sh.MINE_FLOOR else not h["floor"] or not floor_gate(ctx, h["floor"]))]
        ctx["_hookhunts"] = sorted(hs, key=lambda h: h["fish"]["id"] != hm["target"] or
                                   not (hm["misses"] or h["owned"] or h["have"] >= h["cost"]))
    return ctx["_hookhunts"]


def hook_step(ctx: dict, f: dict, h: dict) -> str:
    """The next thing to do for a shiny by Shiny Hook."""
    on = fm.hm_state(ctx["save"])["target"] == f["id"]
    first = "" if on else "set Hook Memory to it, "
    if h["owned"]:
        return first + "keep fishing until it's shiny (you have its Shiny Hook)"
    if h["have"] >= h["cost"]:
        return first + f"buy its Shiny Hook for {h['cost']} regular (have {h['have']})" + ", then keep fishing"
    return first + f"catch {h['cost'] - h['have']} more for its Shiny Hook ({h['have']}/{h['cost']})"


def bait_txt(h: dict) -> str:
    """Shiny bait or not for a Shiny Hook hunt (sh.baited_hunt), and why."""
    a = h.get("alt")
    if not a:
        return ""
    sb, pl = fm._iname(a["shiny"]), fm._iname(a["plain"]) if a["plain"] else "no bait"
    cut = f"the wait from ~{hours_txt(a['plain_h'])} to ~{hours_txt(a['shiny_h'])}"
    if a["use"]:
        return f"Buy the shiny bait, {sb}: it cuts {cut}."
    if a["shiny_h"] <= (1 - sh.SHINY_BAIT_SAVES) * a["plain_h"]:
        return f"{sb} would cut {cut}, but you can't pay for enough of it yet."
    lead = f"Regular {pl} is enough, don't buy {sb}" if a["plain"] else f"No bait needed, don't buy {sb}"
    if hours_txt(a["plain_h"]) == hours_txt(a["shiny_h"]):
        return f"{lead}: it would hardly shorten the wait, because the Shiny Hook's roll ignores bait."
    return f"{lead}: it would only cut {cut}, because the Shiny Hook's roll ignores bait."


BAIT_WARN_X = 1.5            # warn about missing bait when it makes your target bite this much more often


def _no_bait_goal(ctx: dict) -> list[Goal]:
    """You ran out of bait (the game unequips it with the last one) while hunting something that needs it: which to buy,
    regular or shiny, and how much. The target is your Hook Memory fish, else the shiny hunt you'd start with."""
    s, save = ctx["setup"], ctx["save"]
    held = {x["baitId"]: int(x.get("count") or 0) for x in (save.get("fishing") or {}).get("baitInventory") or []}
    if s.bait_id and held.get(s.bait_id, 0) > 0:
        return []
    hm, hunts = fm.hm_state(save), _hook_hunts(ctx)
    tid, need, f = hm["target"], fm.needed_counts(s), None
    if hunts and hunts[0]["fish"]["id"] == tid:
        h = hunts[0]
        f, b, n, kind = h["fish"], h["b"], h["mean"] * h["b"]["fph"], bait_txt(h)
    elif tid in fm.FISH and hm["misses"] and (need.get(tid, 0) > s.inventory.get(tid, 0) or
                                              tid not in s.in_aquarium and not s.inventory.get(tid, 0)):
        r, fl = _fish_setup(ctx, tid)
        if not r or fl:
            return []
        f, b = fm.FISH[tid], r
        n = hm_time(ctx, tid, r)["h"] * r["per_hour"] / r["p"]
        kind = "Regular bait is enough: the shiny (Gleaming) one only raises the shiny chance, not how often the fish bites."
    lasts = "the hunt on average"
    if f:
        bait, name = b["bait"], f["name"]
        if not bait:
            return []
        gain = 1.0
        if not b.get("floor"):
            p0 = next((x["p"] for x in fm.catch_table(s, b["rod"], None, b["hook"], b["lure"], None, b.get("loc") or fm.BRIDGE)
                       if x["fish"]["id"] == f["id"]), 0.0)
            gain = b["p"] / p0 if p0 else math.inf
        if gain < BAIT_WARN_X and not fm.ITEM[bait].get("shiny"):
            return []
        why = (f"{name} only bites with it. " if gain == math.inf else
               f"With it {name} bites ~{fmt(gain)}x as often as with no bait. " if gain >= BAIT_WARN_X else "")
    else:
        g = next(iter(_open_groups(ctx)), None) if sh.ready(s, save) else None
        if not g or not g["bait"]:
            return []
        bait, name = g["bait"], f"the shiny hunt at {_hunt_place(g)}"
        fph = g["bait_per_hour"] / max(1, fm.ITEM[bait]["cost"][0]["count"])
        n, why, kind = fph * min(sh.BAIT_HOURS, sum(x["hours"] for x in g["fish"][:1])), "", group_bait_txt(g)
        lasts = f"until you have the first one, {g['fish'][0]['fish']['name']} (90% odds)"
    it, have = fm.ITEM[bait], held.get(bait, 0)
    label = fm._iname(bait) + (" (shiny bait)" if it.get("shiny") else " (regular bait)")
    extra = {"bonus": 40, "budget_first": True}
    if have > 0:
        title, now, eta, more = f"Equip {label} for {name}: you have no bait on", True, 0.0, f" You have {fmt(have)}."
    else:
        each, mon = it["cost"][0]["count"], have_amount(ctx, "monetariaMoneta")
        n = max(100, math.ceil(n))
        k = min(n, max(100, int(mon // each)))
        title, now, eta = f"Out of bait: buy ~{fmt(k)} {label} for {name}", mon >= k * each, 0.0 if mon >= k * each else None
        more = (f" ~{fmt(n)} should last {lasts} (1 per catch, {fmt(each)} Moneta each, ~{fmt(n * each)} in all; you have "
                f"{fmt(mon)}).")
        extra.update(cost=k * each, currency="monetariaMoneta")
    return [Goal(id=f"fish:bait:{bait}", category="Fishing", title=title, detail=f"No bait is equipped. {why}{kind}{more}",
                 action_now=now, eta_s=eta, check={"kind": "bait_on"}, extra=extra)]


def _hook_hunt_goal(ctx: dict) -> list[Goal]:
    s, hunts = ctx["setup"], _hook_hunts(ctx)
    if not hunts:
        return []
    h = hunts[0]
    f, b, on = h["fish"], h["b"], fm.hm_state(ctx["save"])["target"] == h["fish"]["id"]
    where = "the Mine Pond" if h["floor"] == sh.MINE_FLOOR else fm.floor_label(h["floor"]) if h["floor"] else fm.LOC_NAME[b["loc"] or fm.BRIDGE]
    gear = " + ".join([f"{fm.ROD[b['rod']]['name']} rod", *(fm._iname(b[k]) for k in ("bait", "hook", "lure") if b[k])])
    buy = not h["owned"] and h["have"] >= h["cost"]
    if buy:
        stage, title = "buy", f"Buy the Shiny Hook for {f['name']}" + (" (don't donate it yet)" if h["hold"] else "")
        check = {"kind": "shiny_hook", "id": f["id"]}
    elif h["owned"]:
        stage, title = "shiny", f"Fish for a shiny {f['name']} with its Shiny Hook" + (" (don't donate a regular one)" if h["hold"] else "")
        check = {"kind": "shiny_caught", "id": f["id"]}
    else:
        n = h["cost"] - h["have"]
        stage, title = "catch", f"Catch {n} {f['name']} for its Shiny Hook" + (" (keep it, don't donate it)" if h["hold"] else "")
        check = {"kind": "fish_at_least", "counts": {f["id"]: s.inventory.get(f["id"], 0) + n}}
    after = [x for x in hunts[1:] if x["hours"] <= 8760][:5]
    detail = (f"Next: {hook_step(ctx, f, h)}. The hook only works while Hook Memory is on {f['name']}. The next catch then has a "
              f"{h['chance'] * 100:.3g}% chance to be shiny, more after every miss, up to {h['cap'] * 100:g}%. Expect the shiny after "
              f"~{hours_txt(h['mean'])} of your own fishing ({hours_txt(h['hours'])} for 90% odds), ~{h['catches']:.0f} catches. "
              f"Wear {gear} at {where}. " + (f"{bait_txt(h)} " if bait_txt(h) else "")
              + (f"{HOLD_WHY} For {f['name']} that's ~{hours_txt(h['mean'])} instead of ~{hours_txt(h['donated'])}. "
                 if h["hold"] else "")
              + ("After that: " + ", ".join(f"{x['fish']['name']} (~{hours_txt(x['mean'])}{', keep it too' if x['hold'] else ''})"
                                            for x in after) + "." if after else ""))
    eta = 0.0 if buy else (h["mean"] if h["owned"] else h["mean"] * (h["cost"] - h["have"]) / max(1.0, h["catches"])) * 3600
    return [Goal(id=f"aq:hook:{f['id']}:{stage}", category="Aquarium", title=title, detail=detail, eta_s=eta, action_now=buy and on,
                 check=check, extra={"eta_bonus": 15, "gear": [{"fish": f["name"], "where": where, "gear": gear}]})]


def _hook_reserve(ctx: dict, reserved: dict) -> dict:
    """Breeding leaves the regular fish a Shiny Hook costs: those you keep back, and the one you're hunting."""
    out = dict(reserved)
    for k, h in enumerate(_hook_hunts(ctx)):
        if (h["hold"] or k == 0) and not h["owned"]:
            out[h["fish"]["id"]] = out.get(h["fish"]["id"], 0) + h["cost"]
    return out


def _open_groups(ctx: dict) -> list[dict]:
    """shiny_hunt.groups at places you can fish now."""
    mine_open = ctx["save"].get("floorOneMineEntranceOpened") is True
    return [g for g in sh.groups(ctx["setup"], ctx["save"], roles(ctx).keep_shinies()) if g["rod"] and (
        not g["floor"] or (mine_open if g["floor"] == sh.MINE_FLOOR else not floor_gate(ctx, g["floor"])))]


def _hunt_place(g: dict) -> str:
    return "the Mine Pond" if g["floor"] == sh.MINE_FLOOR else fm.floor_label(g["floor"]) if g["floor"] else fm.LOC_NAME[g["loc"]]


def group_bait_txt(g: dict) -> str:
    """Shiny bait or not for a hunt of shiny_hunt.groups."""
    it = fm.ITEM.get(g["bait"] or "")
    if it and it.get("shiny"):
        return f"Buy the shiny bait, {it['name']}: x{it['effect']['value']:g} shiny chance on every catch."
    return (f"Regular {it['name']} for now: shiny bait would be better, but it isn't unlocked or you can't pay for a day of it yet."
            if it else "")


def _shiny_hunt_goal(ctx: dict) -> list[Goal]:
    s: fm.Setup = ctx["setup"]
    if not sh.ready(s, ctx["save"]):
        return []
    hunts = _open_groups(ctx)
    if not hunts:
        return []
    g, total, have = hunts[0], len(GD["fish"]), len(s.shiny_released)
    where = _hunt_place(g)
    easy = [x for x in g["fish"] if not x["other"] and not x["rare"]] or g["fish"][:1]
    near = [x for x in easy if x["hours"] <= LONG_SHOT_H] or easy[:1]
    names = ", ".join(f"{x['fish']['name']} (~{hours_txt(x['hours'])})" for x in near[:6])
    gear = " + ".join([f"{fm.ROD[g['rod']]['name']} rod", *(fm._iname(g[k]) for k in ("bait", "hook", "lure") if g[k])])
    ids = [x["fish"]["id"] for x in near]
    return [Goal(id=f"aq:shiny:{g['floor'] or g['loc']}:{g['bait'] or 'none'}", category="Aquarium",
                 title=f"Hunt shiny fish at {where}" + (f" with {fm._iname(g['bait'])}" if g["bait"] else "")
                       + f" ({len(near)} within reach there)",
                 detail=f"Your regular fish are done, so now it's the shinies: {have}/{total} donated. Each one doubles its Aquarium "
                        f"points and raises your shiny chance. This spot gives a new one soonest, every ~{hours_txt(g['next_h'])} at "
                        f"first: {names}{' and more' if len(near) > 6 else ''} (90% odds each). Wear {gear}."
                        + (f" {group_bait_txt(g)}" if group_bait_txt(g) else "")
                        + (f" The bait costs ~{fmt(g['bait_per_hour'])} Moneta an hour." if g["bait_per_hour"] else "")
                        + " The Aquarium section lists every shiny you're missing.",
                 progress=have / total, eta_s=max(x["hours"] for x in near) * 3600,
                 check={"kind": "in_aquarium", "ids": [], "shiny": ids},
                 extra={"eta_bonus": 15, "gear": [{"fish": "shiny " + ", ".join(x["fish"]["name"] for x in near), "where": where, "gear": gear}]})]


def hours_txt(h: float) -> str:
    """0.4 -> '24 min', 3.2 -> '3.2 h', 900 -> '38 days'."""
    if h < 1:
        return f"{max(1, round(h * 60))} min"
    return f"{h:.1f} h" if h < 10 else f"{h:.0f} h" if h < 72 else f"{fmt(h / 24)} days"


def hm_time(ctx: dict, fid: str, b: dict, n: int = 1, gain: float | None = None) -> dict:
    """Hours of your own fishing for n more of fid with setup b (90% odds), without and with Hook Memory targeting
    it (from its current misses if it's the target already; `gain` overrides the per-catch gain, e.g. with the
    Prismatic Lens). Running Fishing Luck contract buffs count for the hours they have left (one-off catches).
    worth = the bonus at least halves the time."""
    hm = fm.hm_state(ctx["save"])
    g = hm["gain"] if gain is None else gain
    cph = max(1e-9, b["per_hour"] / b["p"])                  # casts per hour
    m = hm["misses"] if hm["target"] == fid else 0
    luck = fm.luck_buffs(ctx["save"]) if n == 1 else []
    if luck:
        segs, prev = [], 0.0
        for h_left, L in luck:
            segs.append((fm.setup_p(ctx["setup"], b, fid, L), (h_left - prev) * cph))
            prev = h_left
        segs.append((b["p"], math.inf))
        h0, h1 = fm.casts_segments(segs, 0) / cph, fm.casts_segments(segs, g, m) / cph
        base0 = fm.casts_for(1, b["p"]) / cph
        worth = base0 >= fm.HM_MIN_SPEEDUP * fm.hm_casts(b["p"], g) / cph and base0 > 1
    else:
        h0 = fm.casts_for(n, b["p"]) / cph
        h1 = fm.hm_casts(b["p"], g, m, n) / cph
        worth = h0 >= fm.HM_MIN_SPEEDUP * h1 and h0 > 1
    return {"h0": h0, "h1": h1, "worth": worth, "owned": hm["owned"], "is_target": hm["target"] == fid,
            "luck_h": luck[-1][0] if luck else 0.0, "h": h1 if hm["owned"] and worth else h0}


def hm_txt(t: dict) -> str:
    """'~72 h with Hook Memory on it (~1.42K h without)' / '... once Hook Memory is unlocked'."""
    lk = (f", counting your Fishing Luck buff (~{hours_txt(t['luck_h'])} left)"
          if t.get("luck_h") else "")
    if not t["worth"]:
        return f"~{hours_txt(t['h0'])} of your own fishing for 90% odds" + lk
    if t["owned"]:
        return (f"~{hours_txt(t['h1'])} of your own fishing for 90% odds with Hook Memory "
                f"{'on it' if t['is_target'] else 'set to it'} (~{hours_txt(t['h0'])} without){lk}")
    return f"~{hours_txt(t['h0'])} of your own fishing for 90% odds (~{hours_txt(t['h1'])} once Hook Memory is unlocked){lk}"


def _fish_setup(ctx: dict, fid: str) -> tuple[dict | None, int]:
    """Best own setup for fid and its Expedition floor (0 = Bridge / Nest River)."""
    s: fm.Setup = ctx["setup"]
    f = fm.FISH.get(fid) or {}
    fl = int(f.get("expeditionFloor") or 0) if f.get("type") == "expedition" and (f.get("expeditionFloor") or 0) < 1000 else 0
    rows = fm.expedition_setup_for(s, fid) if fl else fm.best_setup_for(s, fid)
    return (rows[0] if rows else None), fl


def fish_source(ctx: dict, fid: str, need: int) -> tuple[str, float | None]:
    """Where to get `need` more of a cost fish: best own setup with odds and time for 90% odds (with Hook Memory
    once it's unlocked and worth it), plus the Seagull route when one exists. Returns (text, hours or None;
    None also while the fish is only worth farming with Hook Memory and it isn't unlocked)."""
    s: fm.Setup = ctx["setup"]
    f = fm.FISH.get(fid) or {}
    b, fl = _fish_setup(ctx, fid)
    if not b:
        return (f"can't catch {fm.name(fid)} yet: {fm.catch_block(s, fid)}", None)
    ht = hm_time(ctx, fid, b, need)
    hrs = ht["h"] if (ht["owned"] or not ht["worth"]) else None
    gate = floor_gate(ctx, fl) if fl else None
    txt = (f"{fm.name(fid)} ({f.get('rarity', '')}): {gear_txt(b)}, {hm_txt(ht)}"
           + (f" (first: {gate})" if gate else ""))
    if fl in fm.SEAGULL_FLOORS:
        txt += (f"; a Seagull on the {sgm.route_name(f'expedition_f{fl}')} route fishes the same pool{'' if 'd_desert_scout_gull' in s.upgrades else ' (needs Scout Gull)'}, "
                f"but the Seagull panel only sends one there when it beats the Bridge targets")
    return txt, hrs


def hm_candidates(ctx: dict) -> list[dict]:
    """Fish you still need (a new Aquarium species with no copy, or a crafting cost) that Hook Memory at least halves
    the time for, fastest-with-Hook-Memory first. Each: fid, name, b (setup), where, n, t (hm_time)."""
    if "_hm" in ctx:
        return ctx["_hm"]
    s: fm.Setup = ctx["setup"]
    need = fm.needed_counts(s)
    out = []
    for f in fm.GD["fish"]:
        fid = f["id"]
        if (f.get("expeditionFloor") or 0) >= 1000:
            continue
        left = max(0, need.get(fid, 0) - s.inventory.get(fid, 0))
        new = fid not in s.in_aquarium and s.inventory.get(fid, 0) == 0 and not fm.reserved_count(s, fid)
        n = left or (1 if new else 0)
        if not n:
            continue
        b, fl = _fish_setup(ctx, fid)
        if not b or (fl and floor_gate(ctx, fl)):
            continue
        ht = hm_time(ctx, fid, b, n)
        if ht["worth"]:
            out.append({"fid": fid, "name": f["name"], "b": b, "where": gear_item(fid, b)["where"], "n": n, "t": ht,
                        "why": f"need {left} more for crafting" if left else "new Aquarium species"})
    out.sort(key=lambda c: c["t"]["h1"])
    craft = [c for c in out if c["why"].startswith("need")]
    hunts = _hook_hunts(ctx)
    if hunts and sh.ready(s, ctx["save"]):               # shinies by Shiny Hook, soonest first
        out = craft
    seen = {c["fid"] for c in out}
    for h in hunts:
        fid, b = h["fish"]["id"], {**h["b"], "per_hour": h["b"]["p"] * h["b"]["fph"]}
        if fid not in seen:
            out.append({"fid": fid, "name": h["fish"]["name"], "b": b, "where": gear_item(fid, b)["where"], "n": 1,
                        "t": hm_time(ctx, fid, b), "why": "for its shiny: a Shiny Hook only works on the Hook Memory target"})
    ctx["_hm"] = out
    return out


def hm_rod_targets(ctx: dict) -> list[dict]:
    """Per fish you catch yourself for the next rod: the fish worth having Hook Memory on meanwhile, i.e. ones you still
    need that bite with that exact spot, rod and bait. Each: fish, where, opts (like hm_candidates, best first). Fish
    the bonus at least halves come first (fastest first), then the rarest others, so there's always a pick in the pool."""
    s: fm.Setup = ctx["setup"]
    need = fm.needed_counts(s)
    out = []
    for rod_fid, b in ctx.get("_rod_setups") or []:
        rows = (fm.expedition_catch_table(s, b["floor"], b["rod"], b["hook"], b["lure"]) if b.get("floor") else
                fm.catch_table(s, b["rod"], b.get("bait"), b["hook"], b["lure"], None, b.get("loc") or fm.BRIDGE))
        cph = b["per_hour"] / b["p"]
        opts = []
        for r in rows:
            fid = r["fish"]["id"]
            left = max(0, need.get(fid, 0) - s.inventory.get(fid, 0))
            new = fid not in s.in_aquarium and s.inventory.get(fid, 0) == 0 and not fm.reserved_count(s, fid)
            if r["p"] <= 0 or not (left or new or fid == rod_fid):
                continue
            b2 = {**b, "p": r["p"], "per_hour": r["p"] * cph}
            opts.append({"fid": fid, "name": r["fish"]["name"], "b": b2, "where": gear_item(fid, b)["where"],
                         "n": left or 1, "t": hm_time(ctx, fid, b2, left or 1),
                         "why": f"need {left} more for crafting" if left else "new Aquarium species"})
        opts.sort(key=lambda c: (0, c["t"]["h1"]) if c["t"]["worth"] else (1, c["b"]["p"]))
        if opts:
            out.append({"fish": fm.name(rod_fid), "where": opts[0]["where"], "opts": opts})
    return out


def apply_hook_memory(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Hook Memory (Fish Market workshop): one target fish gets +0.01% roll weight per other fish you catch where it can
    bite, reset when you catch it — huge for 1-in-millions fish, nothing for common ones. Before it's unlocked, farming
    those fish waits for it (the unlock goal lists what it speeds up); once owned, suggest the target: one in the pool
    you fish for your next rod (hm_rod_targets), else the fastest one, and keep a target that's already building."""
    cands = hm_candidates(ctx)
    spots = hm_rod_targets(ctx) if fm.hm_state(ctx["save"])["owned"] else []
    if not cands and not spots:
        return goals
    hm = fm.hm_state(ctx["save"])
    by_fid = {c["fid"]: c for c in cands}
    lst = "; ".join(f"{c['name']} at {c['where']} (~{hours_txt(c['t']['h0'])} → ~{hours_txt(c['t']['h1'])})" for c in cands[:6])
    for g in goals:
        ids = (g.check or {}).get("ids") or []
        if not g.id.startswith("aq:catch:") or not any(i in by_fid for i in ids):
            continue
        worthy = [by_fid[i] for i in ids if i in by_fid]
        if not hm["owned"]:
            if len(worthy) == len(ids):
                g.title += " (after Hook Memory)"
                g.action_now = False
                g.extra = {**(g.extra or {}), "penalty": max((g.extra or {}).get("penalty", 0), 10), "held": "locked"}
                g.detail = ("Not worth farming before Hook Memory (Fish Market workshop): it cuts "
                            + ", ".join(f"{c['name']} from ~{hours_txt(c['t']['h0'])} to ~{hours_txt(c['t']['h1'])}" for c in worthy)
                            + ". " + g.detail)
        else:
            g.detail += " With Hook Memory set to it: " + ", ".join(
                f"{c['name']} ~{hours_txt(c['t']['h1'])} (~{hours_txt(c['t']['h0'])} without)" for c in worthy) + "."
            if len(worthy) == len(ids):
                g.eta_s = max(c["t"]["h1"] for c in worthy) * 3600
    ws = ((ctx["save"].get("fishing") or {}).get("abyssalWorkshop")) or {}
    for g in goals:                                  # Prismatic Lens / Lens Polish: what the bigger gain saves
        if not g.id.startswith(("hooks:lens:", "hooks:polish:")):
            continue
        pol = int(num(ws.get("lensPolish")))
        g1 = 2e-4 if g.id.startswith("hooks:lens:") else 2e-4 + 2e-5 * int((g.check or {}).get("value") or pol + 1)
        g0 = 1e-4 if g.id.startswith("hooks:lens:") else 2e-4 + 2e-5 * pol
        rows = [(c, hm_time(ctx, c["fid"], c["b"], c["n"], g0)["h1"], hm_time(ctx, c["fid"], c["b"], c["n"], g1)["h1"])
                for c in cands]
        rows = sorted((r for r in rows if r[1] - r[2] >= 0.5), key=lambda r: r[2] - r[1])
        saved = sum(a_ - b_ for _, a_, b_ in rows)
        if saved <= 0:
            continue
        g.detail += (f" Payoff: Hook Memory's gain +{g0 * 100:.3g}% → +{g1 * 100:.3g}% per catch cuts your rare-fish hunts by "
                     f"~{hours_txt(saved)} in total: " + "; ".join(f"{c['name']} ~{hours_txt(a_)} → ~{hours_txt(b_)}"
                                                              for c, a_, b_ in rows[:5]) + ".")
        g.extra = {**(g.extra or {}), "bonus": (g.extra or {}).get("bonus", 0) + min(15, saved / 10)}
    if not hm["owned"]:
        ug = next((g for g in goals if g.id.startswith("hooks:memory:")), None)
        if ug:
            ug.detail += f" Fish it speeds up that you still need: {lst}."
            ug.extra = {**(ug.extra or {}), "bonus": (ug.extra or {}).get("bonus", 0) + 5}
        return goals
    # which target: one in the pool you fish for your next rod (its bonus builds while you fish there)
    cur = by_fid.get(hm["target"])
    here = None
    if cur and hm["misses"] * hm["gain"] >= 1:       # a bonus that at least doubled a rare fish's odds: only give it up
        spots = [sp for sp in spots if sp["opts"][0]["t"]["worth"]]      # for another rare fish
    if spots:
        for sp in spots:                             # don't throw away a bonus that's building in that pool
            sp["pick"] = next((c for c in sp["opts"] if c["fid"] == hm["target"] and
                               (hm["misses"] > 0 or not sp["opts"][0]["t"]["worth"])), sp["opts"][0])
        here = next((sp for sp in spots if sp["pick"]["fid"] == hm["target"]), None) or min(
            spots, key=lambda sp: (not sp["pick"]["t"]["worth"], sp["pick"]["t"]["h1"]))
        rod = next((g for g in goals if g.id.startswith("fish:rod:") and not g.id.endswith(":locked")), None)
        if rod:
            rod.detail += " Hook Memory meanwhile: " + "; ".join(
                f"{'keep it on' if sp['pick']['fid'] == hm['target'] else 'set it to'} {sp['pick']['name']}"
                + (f" while you fish for {sp['fish']}" if sp["pick"]["name"] != sp["fish"] else "") + f" ({sp['where']})"
                for sp in spots) + "."
        pick = here["pick"]
    else:
        pick = cur if cur and hm["misses"] > 0 else cands[0]
    if hm["target"] == pick["fid"]:
        return goals
    curname = fm.name(hm["target"]) if hm["target"] else "nothing"
    others = [c for c in cands if c["fid"] != pick["fid"]]
    detail = (f"Fish Market workshop → Hook Memory → choose {pick['name']} ({pick['why']}, {pick['where']}): "
              f"{hm_txt(pick['t'])}. Each other fish you catch while it can bite adds +{hm['gain'] * 100:.2g}% to its "
              f"weight, with no cap, and catching it resets the bonus, so it pays off on 1-in-millions fish, not "
              f"common ones. Now set to {curname}"
              + (f" (+{hm['misses'] * hm['gain'] * 100:.3g}% built up, lost if you switch)" if hm["misses"] else "") + ". "
              + (f"It bites in the same pool, with the same gear, as {here['fish']} for your next rod, so the bonus builds "
                 f"while you fish for that. " + ("" if pick["t"]["worth"] else "No rare fish you need bites there, so the gain is small. ")
                 if here else "")
              + ("Later targets: " + "; ".join(f"{c['name']} at {c['where']} (~{hours_txt(c['t']['h1'])})" for c in others[:6]) + "."
                 if others else ""))
    goals.append(Goal(id=f"hooks:target:{pick['fid']}", category="Fishing",
                      title=f"Fish Market workshop: set Hook Memory to {pick['name']}"
                            + (f" (while you fish for {here['fish']})" if here and here["fish"] != pick["name"] else ""),
                      detail=detail, eta_s=0.0, action_now=True, progress=0.9,
                      check={"kind": "path_eq", "path": ["fishing", "abyssalWorkshop", "memoryTargetId"], "value": pick["fid"]},
                      extra={"bonus": 20, "cost": 0, "free": True}))
    return goals


def floor_gate(ctx: dict, fl: int) -> str | None:
    """What stops you fishing on Expedition floor fl yourself (None = you can go there)."""
    sv, steps = ctx["save"], []
    if fl == fm.VIGIL_FLOOR and em.parrot_rebirbs(sv) < fm.VIGIL_REBIRBS:
        steps.append(f"Parrot Rebirb III (you've done {em.parrot_rebirbs(sv)})")
    if em.highest_floor(sv) < fl:
        steps.append(f"reach Expedition floor {fl} (best: {em.highest_floor(sv)})")
    return " and ".join(steps) or None


def gen_manual_floor_fish(ctx: dict) -> list[Goal]:
    """Species that only bite on a floor seagulls can't visit (Vigil Woods): catch one by hand for the Aquarium.
    Rod-cost fish there are handled by the rod goal; a copy already in your bag is handled by the donate goal."""
    s: fm.Setup = ctx["setup"]
    hm_owned = fm.hm_state(ctx["save"])["owned"]
    out, by_floor = [], {}
    for f in fm.GD["fish"]:
        fl = int(f.get("expeditionFloor") or 0) if f.get("type") == "expedition" else 0
        if not (0 < fl < 1000) or f["id"] in s.in_aquarium or f["id"] in s.housed_flag \
                or f["id"] in sh.hold(s, ctx["save"]):
            continue
        if s.inventory.get(f["id"], 0) > 0 or fm.reserved_count(s, f["id"]):
            continue        # a copy in the bag: the donate goal; held for a rod: the rod goal (it comes back after)
        by_floor.setdefault(fl, []).append(f)
    for fl, fish in sorted(by_floor.items()):
        manual = fl not in fm.SEAGULL_FLOORS
        gate, rows = floor_gate(ctx, fl), []
        for f in fish:
            es = fm.expedition_setup_for(s, f["id"])
            if es:
                ht = hm_time(ctx, f["id"], es[0])
                if manual or (hm_owned and ht["worth"]):   # seagull floors: by hand only with Hook Memory
                    rows.append((ht, f, es[0]))
        if not rows:
            continue
        rows.sort(key=lambda r: r[0]["h1"] if r[0]["worth"] else r[0]["h0"])
        lbl = fm.floor_label(fl)
        names = ", ".join(r[1]["name"] for r in rows)
        bits = []
        for ht, f, b in rows:
            eff = f.get("effect") or {}
            et = re.sub(r"_mult$", "", eff.get("type", "")).replace("_", " ")
            bits.append(f"{f['name']} ({f['rarity']}, {et} x{eff.get('value', 1):g}): {gear_txt(b)}, {hm_txt(ht)}")
        need_hm = not hm_owned and all(r[0]["worth"] for r in rows)
        best_h = min(r[0]["h"] for r in rows)
        quick = best_h <= LONG_SHOT_H and not need_hm
        lead = (f"Seagulls can't fish {lbl}, so these only come from your own casts there. " if manual else
                f"Seagulls fish {lbl} too, but rarely land these; by hand with Hook Memory it's much faster. ")
        detail = (lead + "; ".join(bits) + "."
                  + (" Hook Memory (Fish Market workshop) targets one fish at a time; set it before you go."
                     if hm_owned and any(r[0]["worth"] for r in rows) else "")
                  + (" Not worth farming before Hook Memory: unlock it first." if need_hm else
                     "" if quick else " A long shot: worth it only while you're fishing there anyway."))
        if gate:
            detail = f"First: {gate}. " + detail
        after = [x for x in (gate, "Hook Memory" if need_hm else None) if x]
        out.append(Goal(id=f"fish:manual-floor:{fl}", category="Aquarium",
                        title=f"{lbl}: catch {len(rows)} new species by hand for the Aquarium ({names})"
                              + (f" (after {' and '.join(after)})" if after else ""),
                        detail=detail, eta_s=None if after else best_h * 3600, action_now=False,
                        check={"kind": "have_or_housed", "ids": [r[1]["id"] for r in rows]},
                        extra={"penalty": 10 if (after or not quick) else 0, **({"held": "locked"} if (need_hm or not quick) else {}),
                               "gear": [gear_item(r[1]["id"], r[2]) for r in rows]}))
    return out


def item_prereqs(ctx: dict, it: dict) -> dict:
    """Unmet prerequisites of a hook/lure (game requiredHookId / rodTierRequired / fishingLevelRequired /
    aquariumRequired / evolutionRequired). hard = can't be worked toward now (evolution-locked)."""
    s: fm.Setup = ctx["setup"]
    owned = set(s.unlocked_hooks + s.unlocked_lures)
    steps, ids, short, eta, hard = [], [], [], 0.0, False
    if (it.get("evolutionRequired") or 0) > s.evolution:
        return {"hard": True, "steps": [f"Evolution {it['evolutionRequired']}"], "ids": [], "short": "", "eta": None}
    chain, cur = [], it.get("requiredHookId")
    while cur and cur not in owned:            # walk back to the first hook you don't own
        chain.insert(0, cur)
        cur = (fm.ITEM.get(cur) or {}).get("requiredHookId")
    for hid in chain:
        hi = fm.ITEM.get(hid) or {}
        sub = item_prereqs(ctx, {**hi, "requiredHookId": None})   # its own gates (rod tier / level / evo)
        if sub["hard"]:
            hard = True
        cc = (hi.get("cost") or [{}])[0]
        have = s.inventory.get(cc.get("id"), 0)
        bs = fm.best_setup_for(s, cc["id"]) if cc.get("type") == "fish" else []
        e = 0.0 if have >= cc.get("count", 0) else ((cc["count"] - have) / bs[0]["per_hour"] * 3600 if bs and bs[0]["per_hour"] else None)
        steps += sub["steps"]
        steps.append(f"unlock {hi.get('name', hid)} ({cc.get('count')}x {fm.name(cc.get('id', ''))}, have {have})")
        ids.append(hid)
        short.append(hi.get("name", hid))
        eta = None if eta is None or e is None or sub["eta"] is None else eta + e + sub["eta"]
    rt = int(it.get("rodTierRequired") or 0)
    if rt > fm.max_rod_tier(s):
        rods = fm.rods_to_tier(s, rt)
        if rods is None:
            hard = True
            steps.append(f"a tier-{rt} rod (evolution-locked)")
        else:
            steps.append(f"a tier-{rt} rod: craft " + " → ".join(r["name"] for r in rods))
            short.append(f"a tier-{rt} rod")
            ids += [r["id"] for r in rods]
            eta = None                      # rod crafting time beyond the next rod isn't modelled
    lv = int(it.get("fishingLevelRequired") or 0)
    if lv > s.level:
        steps.append(f"fishing level {lv} (you're {s.level})")
        short.append(f"fishing level {lv}")
        eta = None
    if it.get("aquariumRequired") and not ctx["save"].get("aquarium"):
        steps.append("the Aquarium")
        short.append("the Aquarium")
        eta = None
    return {"hard": hard, "steps": steps, "ids": ids, "short": " + ".join(short), "eta": eta}


def _sac_tradeoff(ctx: dict, need: float) -> str:
    """Sacrificed SP can't go into Parrot skills: say what that costs while the Parrot is still weak."""
    try:
        p = ctx.get("_parrot") or pm.Parrot(ctx["save"])
        ctx["_parrot"] = p
        spm = p.sp_per_min()
        rd = readiness(ctx, "boss", 1)
    except Exception:
        return ""
    if spm <= 0:
        return ""
    delay = need / spm * 60
    weak = not rd["ready"]
    return (f" Trade-off: sacrificed SP doesn't go into Parrot skills; that's ~{_h(delay)} of grinding at "
            f"{fmt(spm)} SP/min." + (" Your Parrot is still weak (can't beat the Cobra yet) — get it strong enough for "
                                     "your dailies first, then sacrifice." if weak else ""))


SAC_KEYS = {"popcornMultiplier": "popcorn", "seedMultiplier": "seeds", "skillPointMultiplier": "SP",
            "auraQuantityMultiplier": "aura amount"}
SAC_WEIGHT = {"popcornMultiplier": 1.0, "seedMultiplier": 1.0, "skillPointMultiplier": 1.5, "auraQuantityMultiplier": 0.5}


def sac_gain(prev: dict | None, m: dict) -> tuple[float, str]:
    """(value in weighted doublings, 'popcorn x2, seeds x2') of milestone m over the one you have."""
    val, parts = 0.0, []
    for k, name in SAC_KEYS.items():
        a, b = (prev or {}).get(k, 1), m.get(k, 1)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and b > a > 0:
            val += SAC_WEIGHT[k] * math.log2(b / a)
            parts.append(f"{name} x{b / a:.3g}")
    return val, ", ".join(parts)


def sac_next(ctx: dict, rates: dict) -> dict | None:
    """Next sacrifice milestone you can reach: SP still needed, value, hours of SP income to get there."""
    save = ctx["save"]
    sac = (save.get("__expeditionPersistent") or {}).get("sacrifice") or (save.get("expedition") or {}).get("sacrifice") or {}
    done, ms = num(sac.get("skillPointsSacrificed")), GD["sacrificeMilestones"]
    max_lvl = len(ms) if em.parrot_rebirbs(save) >= 1 else (6 if sac.get("commonMilestoneExpansionUnlocked") else 3)
    reached = sum(1 for m in ms if done >= m["threshold"])
    if reached >= min(len(ms), max_lvl):
        return None
    m, prev = ms[reached], (ms[reached - 1] if reached else None)
    sp = num((save.get("parrot") or {}).get("skillPoints"))
    need = m["threshold"] - done
    r = sp_rate_h(rates)
    p = ctx.get("_parrot")
    if p is not None:
        try:
            r = max(r, p.sp_per_min() * 60)
        except Exception:
            pass
    val, txt = sac_gain(prev, m)
    return {"m": m, "done": done, "need": need, "sp": sp, "rate_h": r, "value": val, "gains": txt,
            "hours": 0.0 if sp >= need else ((need - sp) / r if r > 0 else None)}


def gen_expedition(ctx: dict, rates: dict) -> list[Goal]:
    save, out = ctx["save"], []
    sac = (save.get("__expeditionPersistent") or {}).get("sacrifice") or (save.get("expedition") or {}).get("sacrifice") or {}
    done = num(sac.get("skillPointsSacrificed"))
    ms = GD["sacrificeMilestones"]
    # game: Parrot expansion = Parrot Rebirb >= 1 (hasParrotMilestoneExpansionUnlocked); common expansion = Spirit Aura purchase
    max_lvl = len(ms) if em.parrot_rebirbs(save) >= 1 else (6 if sac.get("commonMilestoneExpansionUnlocked") else 3)
    reached = sum(1 for m in ms if done >= m["threshold"])
    sp = num((save.get("parrot") or {}).get("skillPoints"))
    if reached < len(ms):
        m = ms[reached]
        boosts = ", ".join(f"{k.replace('Multiplier', '')} x{v:g}" for k, v in m.items()
                           if k.endswith("Multiplier") and not k.startswith("aura") and isinstance(v, (int, float)))
        if reached >= max_lvl:
            out.append(Goal(id=f"exp:sac-expansion:{max_lvl}", category="Expedition",
                            title=f"Unlock the next sacrifice milestone tier (milestone {m['label']})",
                            detail=(f"Milestones above 6 unlock with Parrot Rebirb I (reach Floor 3). " if max_lvl >= 6 else
                                    f"Milestones above 3 need the common milestone expansion (paid in Spirit Aura at the sacrifice altar). ")
                                   + 
                                   f"{m['label']} would give {boosts}.",
                            check={"kind": "sac_max_at_least", "value": max_lvl + 1}))
        else:
            nx = sac_next(ctx, rates)
            need, val, hrs = nx["need"], nx["value"], nx["hours"]
            # milestones multiply popcorn/seeds/SP for good: worth a lot more than their ETA alone says
            bonus = min(45.0, 15 * val)
            eco = any(k in nx["gains"] for k in ("popcorn", "seeds"))
            out.append(Goal(id=f"exp:sac:{m['label']}", category="Expedition",
                            title=f"Sacrifice SP to milestone {m['label']} ({nx['gains'] or boosts})",
                            detail=f"{fmt(done)}/{fmt(m['threshold'])} SP sacrificed; you hold {fmt(sp)} SP"
                                   + (f", need {fmt(need - sp)} more (~{_h(hrs * 3600)} at {fmt(nx['rate_h'] / 60)} SP/min "
                                      f"measured)" if hrs else "") + ". "
                                   + (f"Permanent until a Parrot Rebirb: {nx['gains']} on top of what you have"
                                      + (" — one of the biggest multipliers you can get right now; hold SP for it "
                                         "instead of spending it on skills." if eco else ".") if nx["gains"] else "")
                                   + _sac_tradeoff(ctx, need),
                            progress=done / m["threshold"], action_now=sp >= need,
                            eta_s=None if hrs is None else hrs * 3600,
                            check={"kind": "sac_at_least", "value": m["threshold"]},
                            extra={"bonus": bonus, "eta_bonus": bonus, "sac_value": val}))
    out += gen_expedition_progress(ctx, rates) + _mythic_goals(ctx, rates)
    return out


MYTHIC_AURA = "Mythic Spirit Aura"
# game MYTHIC SACRIFICE: (SP, Mythic Aura, what it gives); opens at sacrifice milestone XVIII + Parrot Rebirb III
MYTHIC_STAGES = [(2e15, 1200, "Parrot damage and HP +20% for good"),
                 (4e15, 3600, "opens the Mythic relic slot and Mythic Chests"),
                 (8e15, 9000, "awakens the relics: doubles their stat bonuses")]
RELIC_ORDER = ["Heart of the Veil", "Watcher's Oath"]           # Mythic Chests give them in turn (game relicDrops)
MYTHIC_CHEST_KILLS, MYTHIC_BOSS_KILLS = 12, 4                    # night elites on Floor 10; a boss counts as 4


def mythic_aura_held(save: dict) -> int:
    return sum(int(it.get("count") or 1) for it in (save.get("parrot") or {}).get("artifactInventory") or []
               if it.get("name") == MYTHIC_AURA)


def _mythic_goals(ctx: dict, rates: dict) -> list[Goal]:
    """The next Mythic Sacrifice stage, and Mythic Chests while one of the two relics is missing (more copies of a relic do
    nothing: relics only get stronger through infusion)."""
    save, exp = ctx["save"], em.exp_state(ctx["save"])
    sac = (save.get("__expeditionPersistent") or {}).get("sacrifice") or exp.get("sacrifice") or {}
    if em.parrot_rebirbs(save) < 3 or num(sac.get("skillPointsSacrificed")) < GD["sacrificeMilestones"][-1]["threshold"]:
        return []
    ms, out = exp.get("mythicSacrifice") or {}, []
    lv = int(num(ms.get("level")))
    if lv < len(MYTHIC_STAGES):
        sp_all, aura_all, gives = MYTHIC_STAGES[lv]
        paid = ((ms.get("contributions") or []) + [None] * 3)[lv] or {}
        sp_need, aura_need = max(0, sp_all - num(paid.get("skillPoints"))), max(0, aura_all - num(paid.get("aura")))
        sp, aura = num((save.get("parrot") or {}).get("skillPoints")), mythic_aura_held(save)
        ok, r = sp >= sp_need and aura >= aura_need, sp_rate_h(rates)
        hrs = 0.0 if ok else (sp_need - sp) / r if aura >= aura_need and r > 0 else None
        out.append(Goal(id=f"mythic:sacrifice:{lv + 1}", category="Expedition",
                        title=f"Mythic Sacrifice {'I' * (lv + 1)}: {gives}",
                        detail=f"Still needs {fmt(sp_need)} SP (you hold {fmt(sp)}) and {fmt(aura_need)} Mythic Aura (you hold "
                               f"{fmt(aura)}). Mythic Aura drops on Floor 10 from Parrot Rebirb III on, or refine 50 Legendary "
                               f"Aura into 1.",
                        progress=min(1.0, sp / sp_need if sp_need else 1.0, aura / aura_need if aura_need else 1.0),
                        action_now=ok, eta_s=None if hrs is None else hrs * 3600,
                        check={"kind": "path_at_least", "path": ["expedition", "mythicSacrifice", "level"], "value": lv + 1},
                        extra={"bonus": 20, "eta_bonus": 10, "priority": 25, "spend": {"parrot_sp": sp_need, MYTHIC_AURA: aura_need}}))
    if lv < 2:
        return out
    owned = {it.get("name") for it in (save.get("parrot") or {}).get("artifactInventory") or []}
    missing = [n for n in RELIC_ORDER if n not in owned]
    if not missing:
        return out
    opened = int(num(ms.get("relicDrops")))
    want = min(missing, key=lambda n: (RELIC_ORDER.index(n) - opened) % 2)
    chests = (RELIC_ORDER.index(want) - opened) % 2 + 1
    held = int(num((exp.get("equipmentChests") or {}).get("mythic")))
    turn = f"Mythic Chests give {_join_and(RELIC_ORDER)} in turn; {want} is in your {'next' if chests == 1 else 'second'} one."
    done = {"kind": "relic_owned", "name": want}
    if held >= chests:
        out.append(Goal(id=f"mythic:open:{want}", category="Expedition",
                        title=f"Open {chests} Mythic Chest{'s' if chests > 1 else ''} for {want}",
                        detail=f"You have {held} unopened. {turn} Then put it in the relic slot and infuse it with Mythic Aura.",
                        progress=1.0, eta_s=0.0, action_now=True, check=done, extra={"bonus": 20, "spend": {}}))
    else:
        have = num(ms.get("eliteKills"))
        total = (chests - held) * MYTHIC_CHEST_KILLS
        out.append(Goal(id=f"mythic:farm:{want}", category="Expedition",
                        title=f"Beat {total - have:.0f} night elites on Floor 10 for a Mythic Chest ({want})",
                        detail=f"Every {MYTHIC_CHEST_KILLS} elites in the Vigil Woods at night give a Mythic Chest; a boss counts as "
                               f"{MYTHIC_BOSS_KILLS}. {turn}",
                        progress=min(1.0, have / total), check=done, extra={"priority": 30}))
    return out


def _mins(sec: float) -> str:
    return f"{sec / 60:.0f} min" if sec >= 60 else f"{sec:.0f}s"


def _rebirb_reset_note(save: dict, farm: dict, n: int) -> str:
    sac = ((save.get("__expeditionPersistent") or {}).get("sacrifice") or (em.exp_state(save).get("sacrifice")) or {})
    done = num(sac.get("skillPointsSacrificed"))
    if done <= 0:
        return ""
    reached = [m for m in GD["sacrificeMilestones"] if done >= m["threshold"]]
    txt = f" Note: a Parrot Rebirb resets your SP-sacrifice total ({fmt(done)}) to 0"
    if reached:
        txt += f", so milestone {reached[-1]['label']}'s bonuses drop until you re-sacrifice"
    best = max(farm.values(), key=lambda r: r["spPerMinute"], default=None)
    if best and best["spPerMinute"] > 0:
        mins = done / (best["spPerMinute"] * em.REBIRB_SP_MULT[n] / em.REBIRB_SP_MULT[n - 1])
        txt += f" — about {_mins(mins * 60)} of farming at your best measured rate"
    return txt + "."


def gen_expedition_progress(ctx: dict, rates: dict) -> list[Goal]:
    """Floor/boss progression: next boss to beat, next floor, Parrot rebirbs, Legendary Key, Archivist, castle monster."""
    save, out = ctx["save"], []
    if not em.exp_state(save).get("unlocked"):
        return out
    hi, clears, reb, evo = em.highest_floor(save), em.boss_clears(save), em.parrot_rebirbs(save), ctx["evo"]
    resp = em.respawn_seconds(save, em.BOSS_RESPAWN_S)
    timers = {t["floor"]: t for t in em.boss_timers(save)}
    farm = em.farm_rates(save)
    # 1. first boss you haven't beaten on a floor you can reach
    nxt = next((f for f in range(1, min(hi, 9) + 1) if clears.get(f, 0) == 0 and not (f == 9 and em.archivist_defeated(save))), None)
    if nxt:
        _, _, _, name = em.FLOOR[nxt]
        why = [f"opens the portal to Floor {nxt + 1} for {_mins(resp)} after the kill (it closes when the boss respawns)"]
        if nxt == 2 and not em.has_key(save) and not em.has_desert(save):
            why.insert(0, "drops the Legendary Key → Unlock The Desert Tree (Cooperation, Dave, Quest Merchant, all Desert upgrades)")
        if nxt == 9:
            why = ["unlocks Parrot Rebirb III (SP x8) and the castle-monster rescue (Evolution VI)"]
        if qm.unlocked(save):
            bq = [q for q in qm.mains(save, hi) if q["family"] == "boss_clear" and q["floor"] == nxt]
            why += [f"counts toward main quest {q['name']} ({int(q['progress'])}/{q['target']} → {qm.reward_txt(q)})" for q in bq]
        f_hp = f"Floor {nxt} enemies have x{fmt(em.HP_MULT[nxt])} base HP"
        fr = farm.get(nxt)
        out.append(Goal(id=f"exp:boss:{nxt}", category="Expedition", title=f"Beat the Floor {nxt} boss: {name}",
                        detail="; ".join(why) + f". {f_hp}" + (f"; you farm this floor at ~{fr['killsPerMinute']:.0f} kills/min." if fr else ".")
                               + " If the fight is too hard: spend SP on Parrot damage/HP and upgrade beak/armor at the Forge first.",
                        check={"kind": "boss_cleared", "floor": nxt},
                        extra={"priority": 55 if nxt == 2 and not em.has_desert(save) else 45}))
    elif hi < 10:
        # every reachable boss beaten -> walk through the portal on the top floor
        t = timers.get(hi, {})
        ready = not t.get("bossReadyAt")
        newq = qm.future_mains(save, hi).get(hi + 1, []) if qm.unlocked(save) else []
        out.append(Goal(id=f"exp:floor:{hi + 1}", category="Expedition", title=f"Reach Floor {hi + 1}",
                        detail=(f"Kill the Floor {hi} boss and take the portal within {_mins(resp)} (before it respawns)."
                                if ready else f"Floor {hi} boss is dead right now — the portal is open, go through it!")
                               + (" Opens main quests: " + "; ".join(f"{q['name']} ({qm.objective_txt(q)} → {qm.reward_txt(q)})"
                                                                  for q in newq) + "." if newq else ""),
                        action_now=not ready, eta_s=0 if not ready else None,
                        check={"kind": "floor_at_least", "value": hi + 1}, extra={"priority": 45}))
    # 3. Parrot rebirbs
    if reb < 3:
        n = reb + 1
        if n <= 2:
            need_floor = em.REBIRB_FLOOR[n]
            ok = hi >= need_floor and (n != 1 or evo >= 4)
            req = f"reach Floor {need_floor}" + (" at Evolution IV+" if n == 1 else "")
        else:
            ok, req = em.archivist_defeated(save), "defeat the Archivist on Floor 9"
        extra = {2: " Also halves boss/elite respawn timers (boss 8 → 4 min) and unlocks Cooperation (with the Desert tree)."}.get(n, "")
        out.append(Goal(id=f"exp:parrot-rebirb:{n}", category="Expedition",
                        title=f"Parrot Rebirb {'I' * n} (Parrot SP x{em.REBIRB_SP_MULT[n]})",
                        detail=(f"Ready — use the rebirb table in the Expedition. " if ok else f"Requires: {req} (highest floor: {hi}). ")
                               + f"Raises the Parrot SP multiplier from x{em.REBIRB_SP_MULT[reb]} to x{em.REBIRB_SP_MULT[n]}.{extra}"
                               + (" Unlocks sacrifice milestones VII+." if n == 1 else "")
                               + _rebirb_reset_note(save, farm, n),
                        action_now=ok, eta_s=0 if ok else None,
                        check={"kind": "path_at_least", "path": ["parrot", "rebirbCount"], "value": n}, extra={"priority": 30}))
    return out


def _rate_txt(per_s: float) -> str:
    return f"{fmt(per_s * 3600)}/h"


def _dur_txt(sec: float) -> str:
    return f"{sec:.0f}s" if sec < 90 else (f"{sec / 60:.0f} min" if sec < 5400 else f"{sec / 3600:.1f}h")


SP_TRAIN_BASE, SP_TRAIN_GROWTH, SP_TRAIN_MAX = 5e12, 1.5, 999   # game Vw.training / zw
SP_TRAIN_HOURS = 2.0   # suggest a level while it costs at most this many hours of seed income


def _sp_training_goals(ctx: dict, rates: dict, coop: dict, L: int, lock: str | None, unlocked: bool,
                       pantry: bool) -> list[Goal]:
    """Training Grounds is two things in the game: the Cooperation talent (5T seeds, only held, like every
    Cooperation node) that sets trainingUnlocked, then the Seeds-menu node s_cooperation_training: level L costs
    5T x 1.5^L seeds and DOES spend them (Nature's Subsidy doesn't apply), Parrot SP x(1 + 0.1 L), 0.15 with
    Provisions Pantry. Levels are suggested while each costs at most SP_TRAIN_HOURS of seed income (seeds are otherwise only held)."""
    have = have_amount(ctx, "sunflowerSeeds")
    if not unlocked:
        return [Goal(id="nest:coop_training:1", category="Nest",
                     title=("Unlock Cooperation: Training Grounds (after " + lock[6:] + ")") if lock else
                           "Cooperation: buy Training Grounds (opens SP Training in the Seeds menu)",
                     detail=f"Unlocks the Seeds-menu Training Grounds node: Parrot SP ×1.1 per level (×1.15 with Provisions "
                            f"Pantry), up to level 999. Costs {fmt(SP_TRAIN_BASE)} Seeds (have {fmt(have)}); Cooperation "
                            f"only checks the seeds, it doesn't spend them.",
                     progress=0 if lock else min(1.0, have / SP_TRAIN_BASE), eta_s=None if lock else eta_for(ctx, "sunflowerSeeds", SP_TRAIN_BASE, rates),
                     action_now=not lock and have >= SP_TRAIN_BASE,
                     check={"kind": "nest_flag", "path": ["cooperation", "trainingUnlocked"]},
                     extra={"cost": SP_TRAIN_BASE, "currency": "sunflowerSeeds", "not_spent": True, "no_subsidy_note": True,
                            **({"penalty": 10, "held": "locked"} if lock else {"bonus": 6})})]
    if L >= SP_TRAIN_MAX:
        return []
    step = 0.15 if pantry else 0.1
    if lock:   # the game (ev "training") also needs the parent node, even with the talent kept through Evolution
        c0 = math.ceil(SP_TRAIN_BASE * SP_TRAIN_GROWTH ** L)
        return [Goal(id=f"nest:sp_training:{L + 1}", category="Expedition",
                     title=f"Unlock Seeds menu: Training Grounds (Parrot SP) → lvl {L + 1} (after {lock[6:]})",
                     detail=f"You have the Training Grounds talent; its Seeds-menu levels open again once you own {lock[6:]}. "
                            f"Each level: Parrot SP +{step:g}× (×{1 + step * L:g} → ×{1 + step * (L + 1):g}), first one {fmt(c0)} Seeds, "
                            f"×1.5 more per level, and the seeds are spent.",
                     progress=0, eta_s=None, action_now=False,
                     check={"kind": "nest_at_least", "path": ["cooperation", "levels", "training"], "value": L + 1},
                     extra={"cost": c0, "currency": "sunflowerSeeds", "not_spent": False, "penalty": 10, "held": "locked"})]
    prog = num(coop.get("trainingProgress"))
    lvl_cost = lambda l: math.ceil(SP_TRAIN_BASE * SP_TRAIN_GROWTH ** l) - (prog if l == L else 0)
    per_h = rates.get("sunflowerSeeds") or 0
    k, spent = 0, 0.0
    while L + k < SP_TRAIN_MAX:
        c = lvl_cost(L + k)
        if spent + c > have or (per_h > 0 and c > SP_TRAIN_HOURS * per_h):
            break
        spent += c
        k += 1
    n = max(1, k)
    cost = spent if k else lvl_cost(L)
    m0, m1 = 1 + step * L, 1 + step * (L + n)
    T = L                                   # target: last level that still costs <= SP_TRAIN_HOURS of seed income
    while per_h > 0 and T < SP_TRAIN_MAX and lvl_cost(T) <= SP_TRAIN_HOURS * per_h:
        T += 1
    rest = sum(lvl_cost(l) for l in range(L + n, T))
    tgt_txt = (f" Target lvl {T} (Parrot SP ×{1 + step * T:g}): ~{fmt(rest)} more seeds after this, ~{_h(rest / per_h * 3600)} of seed income."
               if T > L + n and per_h > 0 else "")
    cheap = per_h > 0 and lvl_cost(L) <= SP_TRAIN_HOURS * per_h
    eta = 0.0 if k else eta_for(ctx, "sunflowerSeeds", cost, rates)
    title = (f"Seeds menu: Training Grounds (Parrot SP) → lvl {L + n}" + buy_n(n)
             + (f", aim for lvl {T}" if T > L + n else ""))
    detail = (f"Parrot SP ×{m0:g} → ×{m1:g} (+{(m1 / m0 - 1) * 100:.1f}%). Costs {fmt(cost)} Seeds (have {fmt(have)}) and "
              f"spends them: Nature's Subsidy doesn't cover this node. Each level costs ×1.5 more; levels are suggested while "
              f"one costs at most {SP_TRAIN_HOURS:g} h of seed income" + (f" ({fmt(per_h)}/h)" if per_h else "") + ". It's a Parrot SP multiplier, so it also speeds up sacrifice milestones."
              + ("" if cheap or not per_h else f" The next level costs {fmt(lvl_cost(L))}, over {SP_TRAIN_HOURS:g} h of seeds; buy it only if SP is your bottleneck.")
              + tgt_txt)
    return [Goal(id=f"nest:sp_training:{L + n}", category="Expedition", title=title, detail=detail,
                 progress=min(1.0, have / cost) if cost else 1, eta_s=eta, action_now=k > 0,
                 check={"kind": "nest_at_least", "path": ["cooperation", "levels", "training"], "value": L + n},
                 extra={"cost": cost, "currency": "sunflowerSeeds", "not_spent": False,
                        **({"bonus": 6} if k else {"penalty": 6, "held": "seed cost > 2 h"})})]


def _coop_kids(key: str, lv: dict) -> list[str]:
    """Cooperation nodes still locked behind `key` (each needs its parent at level 1)."""
    out, cur = [], key
    while True:
        nxt = next((k for k, *_r in COOP if _r[5] == cur), None)
        if not nxt or lv.get(nxt, 0) > 0:
            return out
        out.append(nxt)
        cur = nxt


def _coop_unlock_txt(key: str, L: int, lv: dict) -> str:
    kids = _coop_kids(key, lv) if L == 0 else []
    if not kids:
        return ""
    names = dict((k, n) for k, n, *_ in COOP)
    return (f" Its first level opens {' → '.join(names[k] for k in kids)}"
            + (" (Training Grounds: Parrot SP ×1.1 per level)" if "training" in kids else "") + ".")


def gen_nest(ctx: dict, rates: dict) -> list[Goal]:
    """Nest shop: spend twigs where they add the most twig income; non-twig Nest purchases; tier progress."""
    n = nm.Nest.from_save(ctx["save"])
    if not n.unlocked or not ctx["save"].get("nest"):
        return []
    out: list[Goal] = []
    twig_rate = rates.get("twigs") or (n.background_rate() * 3600 if n.panda_away else 0)   # measured, else the Red Panda's
    reserve = UNLOCK_RESERVE(ctx)
    base_mix = n.income_rate()
    plan = nm.greedy_plan(n, budget=max(0.0, n.twigs - reserve))
    if silo_owned(ctx["save"]) and not peak_silo(ctx["save"]):
        # Grain Silo (pre-Dec 25 builds): held twigs multiply popcorn & seeds; keep only buys that beat holding (cost <= twigs x ln(1+g))
        t_left, rate_now, kept = silo_twigs(ctx["save"]), base_mix, []
        for step in plan:
            g_ = step["gain"] / max(rate_now, 1e-12)
            if step["cost"] > t_left * math.log1p(g_):
                break
            kept.append(step)
            t_left -= step["cost"]
            rate_now += step["gain"]
        plan = kept
    # 1. affordable now: one goal per shop line, in greedy order
    order: list[str] = []
    groups: dict[str, dict] = {}
    for step in plan:
        g = groups.setdefault(step["key"], {"first": step, "last": step, "n": 0, "cost": 0.0, "gain": 0.0, "steps": []})
        g["steps"].append(step)
        if step["key"] not in order:
            order.append(step["key"])
        g["last"], g["n"], g["cost"], g["gain"] = step, g["n"] + 1, g["cost"] + step["cost"], g["gain"] + step["gain"]
    end = plan[-1]["after"] if plan else n
    for rank, key in enumerate(order):
        g = groups[key]
        f, l = g["first"], g["last"]
        title = (f"Nest shop: {f['name']} → lvl {l['level']}" + buy_n(g["n"])) if key not in ("quad", "specialize", "box", "expansion") \
            else f"Nest shop: buy {g['n']}x {f['name']} (to {l['level']}/{nm.BOXES if key != 'expansion' else nm.EXPANSION_BOXES})"
        if key in nm.NATURE:
            title = f"Nest shop: {f['name']}"
        def _pay_txt(steps):
            cost_, gain_ = sum(x["cost"] for x in steps), sum(x["gain"] for x in steps)
            return (f"{pct(gain_ / max(base_mix, 1e-12))} twig income for {fmt(cost_)} twigs "
                    f"(pays for itself in {_dur_txt(cost_ / max(gain_, 1e-9))}"
                    + (" from the Red Panda's income while you're away)." if n.panda_away else " of chopping in the Nest)."))
        detail = _pay_txt(g["steps"])
        if key in nm.NATURE:
            detail = f"{nm.NATURE[key][3]}. " + detail
        if rank == 0 and reserve:
            why = [w for w, on in (("the fish breeding unlock", breeding_ready(ctx) and not bm.state(ctx["save"]).get("unlocked")),
                                   ("Cooperation: Collection Post", reserve > (bm.UNLOCK_TWIGS if breeding_ready(ctx) and not bm.state(ctx["save"]).get("unlocked") else 0))) if on]
            detail += f" (Keeping {fmt(reserve)} twigs aside for {' and '.join(why)}.)"
        if rank == 0:
            detail += (f" If all your {fmt(n.twigs)} twigs went into Nest shop upgrades: {_rate_txt(base_mix)} → {_rate_txt(end.income_rate())}"
                       + (f" from the Red Panda; then limited by {end.bottleneck()}. The plan assumes you're on other maps: Peck "
                          "upgrades only speed up your own chopping in the Nest, so they aren't suggested." if n.panda_away else
                          f" while you chop in the Nest; then limited by {end.bottleneck()}. The Red Panda isn't working while "
                          "you're away yet: that needs Nest II and its Assist mode."))
        out.append(Goal(id=f"nest:{key}:{f['level']}", category="Nest", title=title, detail=detail, progress=1,
                        eta_s=0, action_now=True, check=l["check"],
                        extra={"cost": g["cost"], "currency": "twigs", "bonus": max(0, 9 - 2 * rank),
                               "twig_gain": g["gain"] / max(base_mix, 1e-12),
                               "payback_h": g["cost"] / max(g["gain"], 1e-9) / 3600,
                               **({"level_costs": [x["cost"] for x in g["steps"]], "lvl_from": f["level"] - 1,
                                   "level_txt": [_pay_txt(g["steps"][:j + 1]) for j in range(g["n"])]}
                                  if " → lvl " in title else {})}))
    # 2. next purchases you can't afford yet (from the end state of the plan)
    spent = sum(s["cost"] for s in plan)
    left = n.twigs - spent - reserve
    first_txt = ", ".join(groups[k]["first"]["name"] for k in order)
    shop_end = {o["key"]: o for o in end.shop()}
    for o in shop_end.values():
        gain = o["after"].income_rate() / max(end.income_rate(), 1e-12) - 1
        if o["key"] in nm.NATURE:
            # nature items: twig-paid ones still count for Grain Silo; a parent also unlocks its child
            kids = [k for k, par in nm.NATURE_PARENT.items() if par == o["key"] and k in shop_end]
            nat = dict(o["after"].nature)
            for k in kids:
                nat[k] = True
            if kids:
                both = o["after"].copy(nature=nat).income_rate() / max(end.income_rate(), 1e-12) - 1
            if o.get("lock"):
                par = nm.NATURE_PARENT.get(o["key"])
                out.append(Goal(id=f"nest:{o['key']}:1", category="Nest",
                                title=f"Unlock {o['name']} (after {nm.NATURE[par][0]})",
                                detail=f"{o['desc']}. Costs {fmt(o['cost'])} {CURRENCY_NAMES.get(o['currency'], o['currency'])} "
                                       f"(have {fmt(have_amount(ctx, o['currency']))}); buy {nm.NATURE[par][0]} first."
                                       + (f" {pct(gain)} twig income." if gain > 0.001 else ""),
                                progress=0, eta_s=None, action_now=False, check=o["check"],
                                extra={"cost": o["cost"], "currency": o["currency"], "penalty": 10, "held": "locked"}))
                continue
            cur = o["currency"]
            have = (n.twigs - spent) if cur == "twigs" else have_amount(ctx, cur)
            eta = (0.0 if have >= o["cost"] else ((o["cost"] - have) / twig_rate * 3600 if twig_rate > 0 else None))                 if cur == "twigs" else eta_for(ctx, cur, o["cost"], rates)
            parts = [o["desc"] + "."]
            if o["key"] == "paths":
                parts.append(f"Red Panda twigs {_rate_txt(end.background_rate())} → {_rate_txt(o['after'].background_rate())} while you're away.")
            elif gain > 0.001:
                parts.append(f"{pct(gain)} twig income.")
            if o["key"] == "shore":
                parts.append("Hybrids hatch 25% faster (fish breeding).")
            if kids:
                parts.append(f"Needed before {', '.join(nm.NATURE[k][0] for k in kids)} "
                             f"({pct(both)} twig income for both).")
            if cur == "twigs" and silo_owned(ctx["save"]):
                parts.append("Spending twigs doesn't lower Grain Silo.")
            parts.append(f"Costs {fmt(o['cost'])} {CURRENCY_NAMES.get(cur, cur)} (have {fmt(have)})." if cur != "twigs" or not spent
                         else f"Costs {fmt(o['cost'])} Twigs. You have {fmt(n.twigs)}, but the plan spends {fmt(spent)} on "
                              f"{first_txt} first (better twig income per twig), leaving {fmt(have)}.")
            par = nm.NATURE_PARENT.get(o["key"])
            after_plan = bool(par) and not n.nature.get(par)     # its parent is bought earlier in this plan
            if after_plan:
                parts.insert(0, f"Opens once you buy {nm.NATURE[par][0]} (planned above).")
            out.append(Goal(id=f"nest:{o['key']}:1", category="Nest",
                            title=f"Nest shop: {o['name']}" + (f" (right after {nm.NATURE[par][0]})" if after_plan else ""),
                            detail=" ".join(parts), progress=max(0, min(1, have / o["cost"])), eta_s=eta,
                            action_now=have >= o["cost"] and not after_plan, check=o["check"],
                            extra={"cost": o["cost"], "currency": cur, "twig_gain": gain,
                                   "bonus": 6 if kids or o["key"] == "paths" else 3}))
            continue
        if o["key"] in ("box_evo", "box_quad_evo") and not o.get("lock"):
            # an evolution adds nothing by itself: it opens the next box line (Quad Evolution also the Compost Bin)
            nxt_o = next((x for x in o["after"].shop() if x["key"] in ("specialize", "quad")), None)
            g2 = (nxt_o["after"].income_rate() / max(end.income_rate(), 1e-12) - 1) if nxt_o else 0
            cur = o["currency"]
            have = have_amount(ctx, cur)
            quad = o["key"] == "box_quad_evo"
            out.append(Goal(id=f"nest:{o['key']}:1", category="Nest", title=f"Nest shop: buy {o['name']}",
                            detail=("Opens Quad Planting (4 trees per plot" if quad else "Opens Double Planting (2 trees per plot")
                                   + (f"; the first one adds +{g2 * 100:.1f}% twig income for {fmt(nxt_o['cost'])} twigs"
                                      if nxt_o and g2 > 0 else "") + ")"
                                   + ("; one 4-tree plot also unlocks the Riverside Compost Bin" if quad else "")
                                   + f". Costs {fmt(o['cost'])} {CURRENCY_NAMES.get(cur, cur)} (have {fmt(have)}).",
                            progress=min(1, have / o["cost"]) if o["cost"] else 1,
                            eta_s=eta_for(ctx, cur, o["cost"], rates), action_now=have >= o["cost"],
                            check=o["check"], extra={"cost": o["cost"], "currency": cur, "bonus": 6}))
            continue
        if gain <= 0.001 or o.get("lock"):
            continue
        cur = o["currency"]
        have = left if cur == "twigs" else have_amount(ctx, cur)
        if cur == "twigs":
            eta = 0.0 if have >= o["cost"] else ((o["cost"] - have) / twig_rate * 3600 if twig_rate > 0 else None)
        else:
            eta = eta_for(ctx, cur, o["cost"], rates)
        if o["key"] in groups:
            continue  # already covered by an affordable goal; next level shows up after you buy
        desc = o.get("desc") or ""
        out.append(Goal(id=f"nest:{o['key']}:{o['level']}", category="Nest",
                        title=f"Nest shop: {o['name']}" + (f" → lvl {o['level']}" + buy_n(1)
                                                                if str(o["check"].get("path", [""])[0]) == "upgrades" else
                                                                f" lvl {o['level']}" if o["level"] > 1 else ""),
                        detail=(desc + ". " if desc else "") +
                               f"+{gain * 100:.1f}% Nest twig income — costs {fmt(o['cost'])} {CURRENCY_NAMES.get(cur, cur)} (have {fmt(have)})",
                        progress=max(0, min(1, have / o["cost"])) if o["cost"] else 1, eta_s=eta, action_now=have >= o["cost"],
                        check=o["check"], extra={"cost": o["cost"], "currency": cur, "twig_gain": gain}))
    # 3. nest tier
    cap = nm.max_tier_for_evo(n.evo)
    if n.tier < len(nm.TIER_COST) and n.tier < 3:
        need = nm.TIER_COST[n.tier]
        prog = min(need, n.tier_progress)
        nxt = n.tier + 1
        mult = nm.TIER_MULT[nxt] / nm.TIER_MULT[n.tier] if nxt < len(nm.TIER_MULT) else 1
        gate = "" if nxt <= cap else f" Building it needs Evolution {'VI' if nxt >= 3 else 'III'} (you're at {n.evo})."
        eta = 0.0 if prog >= need else ((need - prog) / twig_rate * 3600 if twig_rate > 0 else None)
        out.append(Goal(id=f"nest:tier:{nxt}", category="Nest",
                        title=f"Build Nest {nm.ROMAN[nxt]} ({nm.TIER_NAMES[nxt] if nxt < len(nm.TIER_NAMES) else ''}: twigs x{mult:g})",
                        detail=f"Collect {fmt(need)} twigs at this tier: {fmt(prog)}/{fmt(need)}.{gate}"
                               + (" Also unlocks the Riverside and Carpentry." if nxt >= 3 else ""),
                        progress=prog / need, eta_s=eta if nxt <= cap else None,
                        action_now=prog >= need and nxt <= cap,
                        check={"kind": "nest_at_least", "path": ["tier"], "value": nxt}))
    out += _nest_coop_interior(ctx, rates, n)
    return out


# Cooperation (game main ml/gl/yf): sold as d_desert_cooperation_* in the Desert tree. Seed costs are only checked, not spent.
COOP = [  # key, name, currency, base, growth, max, parent, effect per level
    ("fertilizer", "Golden Fertilizer", "goldenPopcorn", 1e8, 2, 5, None, [1, 1.25, 1.5, 1.8, 2.1, 2.5], "×{} Nest twigs"),
    ("collection", "Collection Post", "twigs", 1e7, 2, 5, "fertilizer", [0, 1, 2, 3, 4, 6], "+{} pickups per Dave peck"),
    ("nutrition", "Companion Nutrition", "sunflowerSeeds", 2e13, 2, 5, "collection", [1, 1.15, 1.3, 1.5, 1.75, 2], "×{} Dave & Seagull XP"),
    ("training", "Training Grounds", "sunflowerSeeds", 5e12, 1.5, 999, "nutrition", None, "Parrot SP ×{}"),
]
# Interior (game e4/el): one purchase each. Seeds only need to be held.
INTERIOR = [
    ("table", "Flock Table", "sunflowerSeeds", 1e14, "Training Dave with seeds boosts Parrot damage by up to 25%: +5% at each of Dave's Training levels 50/65/80/95/110"),
    ("pantry", "Provisions Pantry", "goldenPopcorn", 75e7, "+50% to the Parrot SP bonus from Training Grounds levels"),
    ("projects", "Project Bookcase", "wood", 1e3, "+25% Carpentry crafting XP"),
]
DAVE_TABLE_STEPS = [50, 65, 80, 95, 110]


def _spend_txt(cur: str, ctx: dict | None = None) -> str:
    if cur != "sunflowerSeeds" or (ctx and free_seeds(ctx)):
        return ""  # with Nature's Subsidy a later pass already says the seeds aren't spent
    return " Seeds are only checked, not spent."


def _nest_coop_interior(ctx: dict, rates: dict, n) -> list[Goal]:
    save, out = ctx["save"], []
    nest = save.get("nest") or {}
    if n.evo < 5 or n.tier < 2:
        return out
    coop = nest.get("cooperation") or {}
    lv = {k: int(num((coop.get("levels") or {}).get(k))) for k, *_ in COOP}
    prb = int(num((save.get("parrot") or {}).get("rebirbCount")))
    dave = sun_level(ctx, "d_desert_collared_dove") >= 1
    notes = sun_level(ctx, "d_desert_field_notes") >= 1
    training_on = bool(coop.get("trainingUnlocked")) or lv["training"] > 0 or num(coop.get("trainingProgress")) > 0
    pantry = int(num(((nest.get("interior") or {}).get("levels") or {}).get("pantry"))) >= 1
    if prb < 2:
        first = "; ".join(f"{nm_} ({e.format(f[1]) if f else e.format(f'{1 + (0.15 if pantry else 0.1):g}')}) "
                          f"{fmt(b)} {CURRENCY_NAMES.get(c, c)}" for _, nm_, c, b, g, mx, par, f, e in COOP)
        out.append(Goal(id="nest:coop:locked", category="Nest", title="Unlock Nest Cooperation (after Parrot Rebirb II)",
                        detail=f"Cooperation needs 2 Parrot Rebirbs (you have {prb}). Then, in order: {first}. "
                               f"Golden Fertilizer alone is ×1.25 → ×2.5 Nest twigs.",
                        progress=prb / 2, eta_s=None, action_now=False, check={"kind": "never"},
                        extra={"penalty": 10, "held": "locked"}))
    else:
        for key, name, cur, base, growth, mx, par, fx, eff in COOP:
            L = lv[key]
            if L >= mx:
                continue
            lock = None
            if par and lv[par] < 1:
                lock = f"needs {dict((k, nm_) for k, nm_, *_ in COOP)[par]}"
            elif L == 0 and not dave:
                lock = "needs Dave"
            elif key == "fertilizer" and not _chain_connected(ctx, "d_desert_collared_dove", ctx.setdefault("_chain_memo", {})):
                # its Desert-tree parent is Collared Dove, which only counts while its own chain is intact
                # (a permanent node kept through Evolution isn't): the game hides it until the gap is re-bought
                lock = "needs " + _reconnect_txt(ctx, "d_desert_collared_dove")
            elif key == "training" and not notes:
                lock = "needs Field Notes"
            if key == "training":
                out += _sp_training_goals(ctx, rates, coop, L, lock, training_on, pantry)
                continue
            cost = math.ceil(base * growth ** L)
            have = have_amount(ctx, cur)
            seeds = cur == "sunflowerSeeds"             # only checked, not spent: every level the balance covers
            costs = [] if lock else affordable_levels(lambda l: math.ceil(base * growth ** l), L, mx, have, free=seeds)
            costs = costs or [cost]
            k = len(costs)
            to = L + k
            gain = (fx[to] / fx[L] - 1) if key == "fertilizer" else 0
            title = (f"Unlock Cooperation: {name} (after {lock[6:]})" if lock
                     else f"Cooperation: {name} → lvl {to}" + (f"/{mx}" if mx < 999 else "")
                     + buy_n(k))
            cost = costs[-1] if seeds else sum(costs)   # seeds: the dearest level is what the balance must reach
            txt = [f"{eff.format(fx[L])} → {eff.format(fx[L + j])}. "
                   + (f"{j} levels cost" if j > 1 and not seeds else "Costs")
                   + f" {fmt(costs[j - 1] if seeds else sum(costs[:j]))} {CURRENCY_NAMES.get(cur, cur)} (have {fmt(have)})."
                   for j in range(1, k + 1)]
            out.append(Goal(id=f"nest:coop_{key}:{L + 1}", category="Nest", title=title,
                            detail=txt[-1]
                                   + _coop_unlock_txt(key, L, lv)
                                   + _spend_txt(cur, ctx)
                                   + (" Spending twigs doesn't lower Grain Silo." if cur == "twigs" else ""),
                            progress=0 if lock else min(1.0, have / cost) if cost else 1,
                            eta_s=None if lock else eta_for(ctx, cur, cost, rates),
                            action_now=not lock and have >= cost,
                            check={"kind": "nest_at_least", "path": ["cooperation", "levels", key], "value": to},
                            extra={"cost": cost, "currency": cur, "twig_gain": gain, "not_spent": seeds,
                                   **({"level_costs": costs, "level_txt": txt, "lvl_base": f"Cooperation: {name}", "lvl_from": L}
                                      if k > 1 and not seeds else {}),
                                   **({"penalty": 10, "held": "locked"} if lock else
                                      {"bonus": 6 if key in ("fertilizer", "training") or (L == 0 and _coop_kids(key, lv)) else 3})}))
    # Interior
    ilv = (nest.get("interior") or {}).get("levels") or {}
    dave_tr = max(int(num((save.get("collaredDove") or {}).get("seedTrainingLevel"))),
                  int(num((nest.get("interior") or {}).get("daveTrainingReached"))))
    workshop = bool((((nest.get("carpentry") or {}).get("production")) or {}).get("workshopUnlocked"))
    for key, name, cur, cost, desc in INTERIOR:
        if num(ilv.get(key)) >= 1:
            continue
        lock = {"pantry": None if training_on and notes else "Training Grounds",
                "table": None if dave else "Dave",
                "projects": None if workshop else "the Carpentry Workshop (Evolution VI)"}[key]
        if key == "projects" and n.evo < 6:
            lock = "the Carpentry Workshop (Evolution VI)"
        have = have_amount(ctx, cur) if cur != "wood" else num((nest.get("resources") or {}).get("wood"))
        extra_txt = ""
        if key == "table":
            done = sum(1 for x in DAVE_TABLE_STEPS if dave_tr >= x)
            nxt = next((x for x in DAVE_TABLE_STEPS if x > dave_tr), None)
            extra_txt = (f" Now: +{5 * done}% (Dave's Training {dave_tr})"
                         + (f"; reaching {nxt} adds +5%." if nxt else ".")
                         + (" Worth buying now while you hold the seeds: the bonus starts as soon as Dave reaches 50." if not done else ""))
        bonus = 5 if key == "table" else 3
        out.append(Goal(id=f"nest:interior_{key}:1", category="Nest",
                        title=f"Unlock Nest Interior: {name} (after {lock})" if lock else f"Nest Interior: {name}",
                        detail=f"{desc}.{extra_txt} Costs {fmt(cost)} {CURRENCY_NAMES.get(cur, cur)} (have {fmt(have)})."
                               + _spend_txt(cur, ctx),
                        progress=0 if lock else min(1.0, have / cost),
                        eta_s=None if lock else (0.0 if have >= cost else (eta_for(ctx, cur, cost, rates) if cur != "wood"
                                                                                  else ((cost - have) / rates["wood"] * 3600 if rates.get("wood") else None))),
                        action_now=not lock and have >= cost,
                        check={"kind": "nest_at_least", "path": ["interior", "levels", key], "value": 1},
                        extra={"cost": cost, "currency": cur, "not_spent": cur == "sunflowerSeeds",
                               **({"penalty": 10, "held": "locked"} if lock else {"bonus": bonus})}))
    return out


CARP_UNITS = {"twigs": "twigs", "wood": "wood", "plank": "planks"}
CARP_AREA_INTRO = {
    "Riverside": "Riverside shop (Nest IV + Evolution VI)",
    "Sawmill": "Carpentry Sawmill (needs the Riverside Wood Workshop)",
    "Colony": "Carpenter's Clearing (needs Workbench III, Tools 15/15 and Advanced Sawmill)",
}


def _carp_shop(area: str, item: dict) -> str:
    """The Nest shop tab an item is in: the game lists what's paid in planks under PROJECTS, twig items under SHOP."""
    if area == "Sawmill":
        return "Sawmill"
    return "Nest projects" if area == "Colony" or item["cost"].get("plank") else "Nest shop"


def _carp_cost_txt(cost: dict, have: dict | None = None) -> str:
    parts = []
    for k in ("twigs", "wood", "plank"):
        v = cost.get(k) or 0
        if v:
            parts.append(f"{fmt(v)} {CARP_UNITS[k]}" + (f" (have {fmt(have.get(k, 0))})" if have is not None else ""))
    return " + ".join(parts) or "free"


def gen_carpentry(ctx: dict, rates: dict) -> list[Goal]:
    """Riverside, Sawmill and Carpenter's Clearing: every item, from game data. While the whole area is gated
    (Nest IV / Evolution VI, or the colony's sawmill gate) it is one roadmap goal listing every item and its cost."""
    save = ctx["save"]
    if not (save.get("nest") or {}).get("unlocked", True):
        return []
    c = cpm.Carpentry(save)
    out: list[Goal] = []
    twig_rate = rates.get("twigs") or 0
    phase = cpm.twig_phase(c, silo_twigs(save) if silo_owned(save) and peak_silo(save) else 0.0, twig_rate)
    wplan = cpm.sawmill_plan(c, rates.get("wood") or 0, twig_rate, phase)
    reserve, plank_first = cpm.plank_reserve(c)
    ppw = cpm.planks_per_wood(c)
    wood_r = rates.get("wood") or 0
    planks_free = c.res.get("plank", 0)
    for area, items in (("Riverside", c.riverside()), ("Sawmill", c.sawmill()), ("Colony", c.colony_items())):
        if not items:
            if area == "Colony":
                out += _legacy_goal(c, rates)
            continue
        if area == "Colony" and not c.gate and cpm.woodpecker_unlocked(c):
            out += _projects_goal(c, items, rates)              # one main goal instead of a step per building
            continue
        gated = c.gate if area != "Colony" else (c.gate or (items[0]["lock"] if all(i["lock"] == items[0]["lock"] for i in items) else None))
        if area == "Sawmill" and not c.gate and not c.rl("lumberyard"):
            gated = "the Riverside Wood Workshop"
        if gated:
            def _line(i):
                if i.get("total"):
                    return f"{i['name']} – {i['desc']} ({fmt(i['total'])} planks in 3 stages)"
                n_left = i["max"] - i["level"] + 1
                return (f"{i['name']}" + (f" ×{n_left}" if 1 < n_left and i["max"] < 999 else "")
                        + f" – {i['desc']} ({_carp_cost_txt(i['cost'])}" + (" for the next level)" if i["max"] > 1 else ")"))
            lines = "; ".join(_line(i) for i in items)
            prog = None
            if "Nest IV" in gated:
                prog = min(1.0, nm.Nest.from_save(save).tier_progress / nm.TIER_COST[2]) if c.tier == 2 else 0
            out.append(Goal(id=f"carp:{area.lower()}:locked", category="Nest",
                            title=f"Unlock {CARP_AREA_INTRO[area].split(' (')[0]} (after {gated})",
                            detail=f"{CARP_AREA_INTRO[area]}. Once open: {lines}.",
                            progress=prog or 0, eta_s=None, action_now=False, check={"kind": "never"},
                            extra={"penalty": 10, "held": "locked"}))
            continue
        if area == "Sawmill":
            out += _manual_sawing_goals(c, ctx, wood_r)
            out += _woodpecker_road_goal(c, ctx, rates)
            out += _woodpecker_rebirb_goal(c, rates)
        for i in items:
            if i["key"] == "saw" and phase and phase["save"] and not i["lock"]:
                out.append(_twig_save_goal(c, silo_twigs(save), phase["save"], twig_rate))
                continue
            wp = wplan.get(i["key"]) if area == "Sawmill" and not i["lock"] else None
            final = bool(wp) and wp["target"] > wp["from"]       # there are levels worth buying
            if wp and i["key"] in ("forestry", "timber") and wp["now"] == wp["from"] \
                    and c.res.get("wood", 0) >= i["cost"]["wood"] and (not c.workshop or reserve or phase):
                continue    # affordable only with the wood kept for the Sawmill workshop / Reinforced planks / a better level: not now
            if wp and not final and wood_r and (twig_rate or i["key"] != "saw"):
                continue    # at its final level: the next one costs more than it's worth at today's income
            n_now = wp["now"] - wp["from"] if final else 0
            if final:                                           # every level you can afford now, else the next one
                to = wp["from"] + max(1, n_now)
                i = {**i, "level": to, "cost": wp["cost"] if n_now else wp["next"], "check": {**i["check"], "value": to}}
            costs, i0 = [i["cost"]], i                          # Riverside: every level you can afford, not one at a time
            if not i["lock"] and len(i.get("costs") or []) > 1:
                left = {**c.res, "plank": planks_free}
                k = len(affordable_levels(lambda l: i0["costs"][l - i0["level"]]["plank"] or i0["costs"][l - i0["level"]]["twigs"],
                                          i["level"], i["level"] + len(i["costs"]), left["plank" if i["cost"]["plank"] else "twigs"]))
                while k > 1 and sum(x["wood"] for x in i["costs"][:k]) > left["wood"]:
                    k -= 1
                if k > 1:
                    costs = i["costs"][:k]
                    i = {**i, "level": i["level"] + k - 1, "cost": {u: sum(x[u] for x in costs) for u in i["cost"]},
                         "check": {**i["check"], "value": i["check"]["value"] + k - 1}}
            short = c.short_of(i["cost"])
            if final and not n_now:                             # what's missing after the buys planned before this one
                short = {k: v - wp["left"][k] for k, v in i["cost"].items() if v > wp["left"][k]} or short
            cur = "twigs" if i["cost"].get("twigs") else ("plank" if i["cost"].get("plank") else "wood")
            total = sum(i["cost"].values()) or 1
            have_frac = min((min(1.0, c.res.get(k, 0) / v) for k, v in i["cost"].items() if v), default=1.0)
            lvl = f" → lvl {i['level']}" if i["max"] > 1 and i["max"] < 999 else (f" → lvl {i['level']}" if i["max"] >= 999 else "")
            if i.get("total"):
                lvl = f" (stage {i['level']}/3)"
            gain = 0.0
            if i["key"] == "forestry":
                f0 = wp["from"] if wp else i["level"] - 1
                gain = cpm.forestry_mult(f0 + max(1, n_now), c.expansion) / cpm.forestry_mult(f0, c.expansion) - 1
            prod_gain = {"pollinator": 0.25}.get(i["key"], 0.0)
            if i["lock"]:
                title = f"Unlock {i['name']}{lvl} (after {i['lock']})"
            else:
                title = f"{_carp_shop(area, i)}: {i['name']}{lvl}"
            wtxt = ""
            if wp:
                wr = rates.get("wood") or 0
                hrs = f"{cpm.LEGACY_WOOD_HOURS if phase else cpm.WOOD_HOURS:g} h of "
                if i["key"] == "tools":
                    wtxt = (f" Final tier {wp['target']}: " + ("the last one; all 15 are needed for the Advanced Sawmill"
                            if wp["target"] == len(cpm.TOOLS) else "the highest your Sawmill skill and Workbench allow today"))
                elif i["key"] == "saw" and phase:
                    wtxt = (" Spend all your twigs here: Legacy projects need the planks, and Grain Silo keeps the most twigs "
                            "you've ever held, so your popcorn and seeds don't drop")
                elif i["key"] == "saw":
                    inc = f"wood ({fmt(wr)}/h) and twig ({fmt(twig_rate)}/h) income"
                    wtxt = (f" Final lvl {wp['target']}: a level is worth it while it costs at most {hrs}{inc}, less as its "
                            "gain shrinks (each adds +10% of the base planks)" if final else
                            " Wood or twig income isn't measured yet, so there's no final level to aim for")
                else:
                    wtxt = (f" Final lvl {wp['target']}: a level is worth it while it costs at most {hrs}wood income ({fmt(wr)}/h)"
                            if final else f" A level is worth it while it costs at most {hrs}wood income"
                            "; wood income isn't measured yet, so there's no final level to aim for")
                    wtxt += ("; Forest Management and Timber Recovery are planned together, with 600 wood kept for the Sawmill "
                             "workshop (needs both at 5)" if not c.workshop else "")
                    wtxt += (f"; {fmt(reserve)} wood is kept to saw the planks for "
                             + " and ".join(p["name"] for p in plank_first) + " first (they multiply popcorn/seeds)"
                             if c.workshop and reserve else "")
                if final and n_now and wp["target"] > wp["now"]:
                    wtxt += f". After this, {_carp_cost_txt(wp['rest'])} more to lvl {wp['target']}"
                elif final and not n_now and wp["target"] > wp["from"] + 1:
                    wtxt += f". All {wp['target'] - wp['from']} levels cost {_carp_cost_txt(wp['rest'])}"
                wtxt += "."
            eta = None
            if not i["lock"]:
                if not short:
                    eta = 0.0
                else:   # slowest of the missing currencies (wood/planks measured like twigs)
                    rs = [rates.get(k) or 0 for k in short]
                    if all(r > 0 for r in rs):
                        eta = max(v / r * 3600 for v, r in zip(short.values(), rs))
            detail = (f"{i['desc'][0].upper() + i['desc'][1:]}. "
                      + (f"Lvl {wp['from']} → {wp['now']} now costs" if n_now else
                         f"Next level ({wp['from'] + 1}) costs" if final else
                         f"{len(costs)} levels cost" if len(costs) > 1 else "Costs")
                      + f" {_carp_cost_txt(i['cost'], c.res)}."
                      + (f" Paid {fmt(i['paid'])}/{fmt(i['total'])} planks; each stage is 30/70/100%." if i.get("total") else "")
                      + (f" +{gain * 100:.0f}% twig gains." if gain else "") + wtxt)
            level_ex = {}
            if len(costs) > 1:                                  # lets the shared budget trim it to fewer levels
                txt = [(f"{j} levels cost" if j > 1 else "Costs")
                       + f" {_carp_cost_txt({u: sum(x[u] for x in costs[:j]) for u in i['cost']}, c.res)}." for j in range(1, len(costs) + 1)]
                level_ex = {"level_costs": [x[cur] for x in costs], "level_spend": costs, "level_txt": txt,
                            "lvl_base": f"{_carp_shop(area, i)}: {i['name']}", "lvl_from": i0["level"] - 1}
            bonus = 8 if prod_gain else 10 if i["key"] in ("bench", "tools", "mastery") else 4   # road to the Woodpecker
            action = not i["lock"] and not short
            cost_v = i["cost"].get(cur) or total
            spend = dict(i["cost"])                             # every currency it takes, for the final budget
            first = False
            if i["key"] == "workshop" and not i["lock"]:
                bonus = 16
                detail = ("Opens everything paid in planks — buy it before more Forest Management / Timber Recovery. "
                          + detail + " " + _workshop_unlocks_txt(c, ppw))
            elif i["key"] in cpm.PLANK_FIRST and not i["lock"]:
                miss = max(0.0, i["cost"]["plank"] - planks_free)
                planks_free = max(0.0, planks_free - i["cost"]["plank"])   # the next one can't reuse these planks
                wood_need = miss / ppw
                bonus = 12
                if miss:
                    enough = c.res.get("wood", 0) >= wood_need
                    title += f" — saw {fmt(miss)} planks first (~{fmt(wood_need)} wood)"
                    action = enough
                    cur, cost_v = "wood", wood_need + (i["cost"].get("wood") or 0)   # what you actually spend (shared budget)
                    spend = {**spend, "wood": cost_v, "plank": i["cost"]["plank"] - miss}
                    first = True
                    eta = 0.0 if enough else ((wood_need - c.res.get("wood", 0)) / wood_r * 3600 if wood_r else eta)
                    detail = (f"{detail} Planks come from wood at the Sawmill: 1 wood → {ppw:.2f} planks now "
                              f"(Workbench, Precision Cutting and tool tiers raise it). "
                              + (f"AUTO saws 1 wood per second only while you stand in the Carpentry workshop room "
                                 f"(~{_h(wood_need * cpm.AUTO_SAW_S)} for this). " if c.skill >= cpm.AUTO_SKILL else
                                 f"Until Sawmill skill {cpm.AUTO_SKILL} you saw by hand (see the hand-sawing goal). ")
                              + ("You have the wood: saw it now, then buy. " if enough else
                                 f"You need ~{fmt(wood_need - c.res.get('wood', 0))} more wood"
                                 + (f" (~{_h(eta)} at {fmt(wood_r)}/h). " if eta else ". "))
                              + "Worth more than Forest Management / Timber Recovery levels, so that wood is kept for this.")
            out.append(Goal(id=f"carp:{i['key']}:{i0['level']}", category="Nest", title=title, detail=detail,
                            progress=0 if i["lock"] else have_frac, eta_s=eta,
                            action_now=action, check=i["check"],
                            extra={"cost": cost_v, "currency": cur, "twig_gain": gain, "prod_gain": prod_gain, "spend": spend, **level_ex,
                                   **({"budget_first": True} if first else {}),
                                   **({"penalty": 10, "held": "locked"} if i["lock"] else {"bonus": bonus})}))
    return out


def _projects_road(c: "cpm.Carpentry") -> tuple[str, bool]:
    """(next step towards opening the Nest projects, doable now): Workbench III, all tool tiers, Advanced Sawmill."""
    items = {i["key"]: i for i in c.sawmill() if i["key"] in ("bench", "tools", "mastery")}
    nm_ = lambda i: (f"Workbench {i['level']}" if i["key"] == "bench" else f"Sawmill tools tier {i['level']}"
                     if i["key"] == "tools" else i["name"])
    nxt = next((items[k] for k in ("bench", "tools", "mastery") if k in items and not items[k]["lock"]), None)
    if nxt:
        miss = c.short_of(nxt["cost"])
        if not miss:
            return f"buy {nm_(nxt)}", True
        return f"get " + ", ".join(f"{fmt(v)} more {CARP_UNITS[k]}" for k, v in miss.items()) + f" for {nm_(nxt)}", False
    skill = (cpm.BENCH[c.workbench - 1][0] if c.workbench <= len(cpm.BENCH) else
             cpm.TOOLS[c.tools][0] if c.tools < len(cpm.TOOLS) else cpm.MASTERY_SKILL)
    if c.workbench <= len(cpm.BENCH) and c.tools < len(cpm.TOOLS):
        skill = min(skill, cpm.TOOLS[c.tools][0]) if cpm.TOOLS[c.tools][1] <= c.workbench else skill
    return f"saw planks to Sawmill skill {skill} (now {c.skill})", c.res.get("wood", 0) >= 1


def _projects_goal(c: "cpm.Carpentry", items: list[dict], rates: dict) -> list[Goal]:
    """Main goal: the Nest projects (Carpenter's Clearing buildings and companion homes, paid in planks). First the road
    that opens them, then every stage you can start now, cheapest project first: projects build side by side, each one
    stage at a time, and the planks go when a stage starts."""
    pre, path = "Main goal: Nest projects — ", ["carpentry", "colony"]
    nm_ = lambda i: f"{i['name']} (stage {i['level']}/3)"
    owed = lambda i: i["total"] - max(i["paid"], (i["building"] or {}).get("paid_to", 0))
    items = sorted(items, key=lambda i: i["total"])
    planks, left = c.res.get("plank", 0), sum(owed(i) for i in items)
    n_all, rate = len(cpm.BUILDINGS) + len(cpm.OPEN_HOMES), rates.get("plank") or 0
    total = sum(b[2] for b in cpm.BUILDINGS) + sum(h[1] for h in cpm.OPEN_HOMES)
    lines = "; ".join(f"{i['name']} – {i['desc']} ({fmt(owed(i))} planks left)" for i in items)
    ppw, wood = cpm.planks_per_wood(c), c.res.get("wood", 0)
    ex = {"main": True, "bonus": 25, "eta_bonus": 20}
    if not c.colony.get("unlocked") and (c.workbench < 3 or c.tools < len(cpm.TOOLS) or not c.mastery):
        step, ok = _projects_road(c)
        done = [f"Workbench III ({'done' if c.workbench >= 3 else f'now {c.workbench}'})",
                f"tools {len(cpm.TOOLS)}/{len(cpm.TOOLS)} (now {c.tools})", "the Advanced Sawmill"]
        return [Goal(id=f"carp:projects:road:{c.workbench}:{c.tools}:{c.skill}", category="Main", title=pre + step,
                     detail=f"The projects open with {', '.join(done[:2])} and {done[2]}. The steps themselves are bought in the "
                            f"Sawmill. Once open: {lines}.",
                     progress=(min(3, c.workbench) + c.tools) / (4 + len(cpm.TOOLS)), eta_s=None, action_now=ok,
                     check={"kind": "nest_flag", "path": ["carpentry", "production", "advancedSawmillUnlocked"]},
                     extra={**ex, "not_spent": True})]
    busy = [i for i in items if i["building"]]
    free = [i for i in items if not i["building"] and not i["lock"]]
    start, spent = [], 0.0
    for i in free:
        if spent + i["cost"]["plank"] <= planks:
            start.append(i)
            spent += i["cost"]["plank"]
    mins = lambda i: f"{_h(i['building']['left_s'])} left" if i["building"]["left_s"] > 0 else "done: visit the Nest to finish it"
    busy_txt = "Building: " + ", ".join(f"{nm_(i)}, {mins(i)}" for i in busy) + ". " if busy else ""
    eta, tag, ready = 0.0, "start", bool(start)
    if start:
        title = "start " + " and ".join(filter(None, [", ".join(nm_(i) for i in start[:-1]), nm_(start[-1])]))
        how = (f"Costs {fmt(spent)} planks (have {fmt(planks)}): "
               + ", ".join(f"{i['name']} {fmt(i['cost']['plank'])}" for i in start) + ". ")
        checks, pay = start, spent
    elif busy:
        first = min(busy, key=lambda i: i["building"]["left_s"])
        tag, eta, checks, pay = "wait", first["building"]["left_s"], [first], 0.0
        ready = eta <= 0
        title, how = f"visit the Nest to finish {nm_(first)}" if ready else f"{nm_(first)} is being built", ""
    else:
        first = free[0]
        need = first["cost"]["plank"] - planks
        tag, checks, pay = "save", [first], first["cost"]["plank"]
        eta = need / rate * 3600 if rate else None
        title = f"saw {fmt(need)} more planks for {nm_(first)}"
        how = f"Costs {fmt(pay)} planks (have {fmt(planks)}). "
    saw = max(0.0, left - planks)
    saw_txt = "" if not saw else (
        f" You still have to saw {fmt(saw)} planks: ~{fmt(saw / ppw)} wood at {ppw:.0f} planks each (have {fmt(wood)} wood). "
        + ("You have enough wood, so set the Woodpecker to sawing. " if wood >= saw / ppw
           and (c.colony.get("woodpecker") or {}).get("task") == "woodcutting" else "")
        + f"The Woodpecker saws at least {fmt(3600 * cpm.woodpecker_boards_s(c) * ppw)} planks/h, AUTO ~{fmt(3600 / cpm.AUTO_SAW_S * ppw)}/h while you stand in the workshop room"
        + (f"; you've been making {fmt(rate)}/h." if rate else "."))
    return [Goal(id=f"carp:projects:{tag}:" + "-".join(f"{i['key']}{i['level']}" for i in checks), category="Main",
                 title=pre + title,
                 detail=(f"{busy_txt}{how}Start stages in the Nest shop's PROJECTS tab. Projects build side by side, one stage of each at a "
                         f"time, and helping at the site halves the time. Cheapest first. {n_all - len(items)}/{n_all} projects done, "
                         f"{fmt(left)} planks left for the rest.{saw_txt} Still to build: {lines}."),
                 progress=max(0.0, min(1.0, 1 - left / total)), eta_s=eta, action_now=ready,
                 check={"kind": "all", "checks": [i["check"] for i in checks]},
                 extra={**ex, "cost": pay, "currency": "plank", "spend": {"plank": pay}})]


def _twig_save_goal(c: "cpm.Carpentry", peak: float, mark: float, rate: float) -> Goal:
    """Legacy open and below the last twig peak: save to the next one (Grain Silo), then spend it all on Precision Cutting."""
    have, lv = c.res.get("twigs", 0), int(cpm._n(c.up.get("saw")))
    k = cpm.saw_levels(lv, mark)
    m, m2 = silo_mult(peak), silo_mult(mark)
    more = (1 + .1 * (lv + k)) / (1 + .1 * lv) - 1
    return Goal(id=f"carp:saw:save:{mark:.0f}", category="Nest",
                title=f"Save twigs to {fmt(mark)}, then buy Precision Cutting → ~lvl {lv + k} for Legacy projects",
                detail=f"Have {fmt(have)}. Grain Silo counts the most twigs you've ever held ({fmt(peak)}): holding {fmt(mark)} once "
                       f"raises it x{m:.2f} → x{m2:.2f} ({pct(m2 / m - 1)} popcorn and seeds) for good. Then spend them all: "
                       f"~{k} Precision Cutting levels, {pct(more)} planks. The Silo doesn't drop when you spend, and saving first "
                       f"hardly slows Legacy down.",
                progress=min(1.0, have / mark), eta_s=max(0.0, mark - have) / rate * 3600, action_now=False,
                check={"kind": "nest_at_least", "path": ["resources", "twigsPeak"], "value": mark}, extra={"bonus": 4})


def _legacy_goal(c: "cpm.Carpentry", rates: dict) -> list[Goal]:
    """Legacy projects, once every building and open home is done: they only add planks, so they're never a main goal."""
    lg = c.legacy()
    if not lg:
        return []
    need, have, rate = lg["cost"] - lg["paid"], c.res.get("plank", 0), rates.get("plank") or 0
    rest = sum((k + 3) ** 2 for k in range(lg["n"], cpm.LEGACY_MAX + 1)) * cpm.LEGACY_PLANKS - lg["paid"]
    other = [i for i in c.riverside() if i["cost"]["plank"] and not i["lock"]]
    ready = have >= need and not other
    return [Goal(id=f"carp:legacy:{lg['n']}", category="Nest",
                 title=f"Nest projects: Legacy project {lg['n']}/{cpm.LEGACY_MAX} (+{lg['bonus']:g}% planks)",
                 detail=f"Every project you can build is done (the Parrot and Crow homes are \"Coming soon\" in the game). Legacy project "
                        f"{lg['n']} costs {fmt(lg['cost'])} planks, {fmt(need)} still to deliver (have {fmt(have)}). You can deliver part of "
                        f"it at any time and it's saved. "
                        + ("Buy the Riverside items that cost planks first. " if other else "Nothing else needs your planks now. ")
                        + "It only makes more planks: +1% each for the first 10 projects, then +0.25%. It survives Evolution. "
                        + f"All projects to {cpm.LEGACY_MAX} take {fmt(rest)} more planks; Precision Cutting is the best way to speed "
                          "them up.",
                 progress=min(1.0, (lg["paid"] + have) / lg["cost"]),
                 eta_s=0.0 if ready else (max(0.0, need - have) / rate * 3600 if rate else None), action_now=ready,
                 check={"kind": "nest_at_least", "path": ["carpentry", "colony", "legacy", "completed"], "value": lg["n"]},
                 extra={"cost": need, "currency": "plank", "spend": {"plank": need}, "priority": -5})]


def _woodpecker_rebirb_goal(c: "cpm.Carpentry", rates: dict) -> list[Goal]:
    """Woodpecker Rebirbs by hand until Rebirb 5 opens its AUTO button, then turning AUTO on; nothing after that."""
    if not cpm.woodpecker_unlocked(c):
        return []
    r = cpm.woodpecker_rebirb(c)
    n, path = r["count"], ["nest", "carpentry", "colony", "woodpecker", "rebirb"]
    if r["auto"] or n >= cpm.WP_REBIRB_MAX:
        return []
    if n >= cpm.WP_AUTO:
        return [Goal(id="carp:woodpecker-auto:on", category="Nest", title="Turn Woodpecker Auto-Rebirb ON",
                     detail=f"The AUTO button in the Woodpecker's window (open since Rebirb {cpm.WP_AUTO}) claims every Rebirb the "
                            f"moment it's ready, including any its {fmt(r['xp'])} XP already pays for. A Rebirb costs only that XP and "
                            f"adds +0.25% wood and planks, so there's nothing to hold back for. You're at {n}/{cpm.WP_REBIRB_MAX}.",
                     progress=1.0, eta_s=0.0, action_now=True, check={"kind": "flag_is", "path": path + ["auto"], "value": True},
                     extra={"bonus": 6})]
    k = r["ready"]
    to, rate = n + max(1, k), rates.get("wpxp") or 0
    cost = cpm.wp_rebirb_cost(n)
    to_auto = max(0.0, sum(cpm.wp_rebirb_cost(i) for i in range(n, cpm.WP_AUTO)) - r["xp"])
    opens = "; ".join(f"Rebirb {m} opens {t}" for m, t in cpm.WP_MILESTONES.items() if n < m <= to)
    detail = ((f"Press REBIRB {f'{k} times ' if k > 1 else ''}in the Woodpecker's window: its {fmt(r['xp'])} XP covers it. " if k else
               f"{fmt(r['xp'])}/{fmt(cost)} XP. It earns {cpm.WP_TREE_XP} XP per tree chopped and {cpm.WP_LOG_XP} per log sawn"
               + (f" (~{fmt(rate)} XP/h now). " if rate else ". "))
              + "A Rebirb keeps both its levels, leftover XP carries over, and each one adds +0.25% wood and planks."
              + (f" {opens}." if opens else "")
              + (f" Turn AUTO on right after Rebirb {cpm.WP_AUTO}: from then on it Rebirbs by itself." if to >= cpm.WP_AUTO else
                 f" Rebirb by hand until Rebirb {cpm.WP_AUTO}, which opens AUTO: {fmt(to_auto)} more XP"
                 + (f" (~{_h(to_auto / rate * 3600)})" if rate else "") + "."))
    return [Goal(id=f"carp:woodpecker-rebirb:{n + 1}", category="Nest",
                 title=(f"Rebirb the Woodpecker now (#{n + 1}{f' to #{to}' if k > 1 else ''})" if k else
                        f"Woodpecker Rebirb #{n + 1} ({fmt(r['xp'])}/{fmt(cost)} XP)"),
                 detail=detail, progress=1.0 if k else min(1.0, r["xp"] / cost),
                 eta_s=0.0 if k else (cost - r["xp"]) / rate * 3600 if rate else None, action_now=k > 0,
                 check={"kind": "path_at_least", "path": path + ["count"], "value": to}, extra={"bonus": 6} if k else {})]


def _woodpecker_road_goal(c: "cpm.Carpentry", ctx: dict, rates: dict) -> list[Goal]:
    """The Sawmill only saws while you're in the workshop room; the Woodpecker saws or chops while you're away and
    starts working at Workbench II + Sawmill skill 20 (game QL). One roadmap goal with the road and what it costs."""
    if not c.workshop:
        return []
    r = cpm.woodpecker_road(c)
    if not r:
        return []
    boards = r["boards"]
    wood = boards + r["wood_items"]
    wr, tr = rates.get("wood") or 0, rates.get("twigs") or 0
    tr_est = not tr
    if not tr:                                   # unmeasured: the Red Panda's background rate (conservative)
        nn = nm.Nest.from_save(ctx["save"])
        tr = nn.background_rate() * 3600 if nn.unlocked else 0
    have_w, have_t = c.res.get("wood", 0), have_amount(ctx, "twigs")
    eta_w = max(0.0, wood - have_w) / wr * 3600 if wr else None
    eta_t = max(0.0, r["twigs"] - have_t) / tr * 3600 if tr else None
    eta = None if eta_w is None or eta_t is None else max(eta_w, eta_t)
    twig_txt = (f" Twigs: {fmt(r['twigs'])} for the road (have {fmt(have_t)})"
                + (f", ~{_h(eta_t)} at {'the Red Panda’s ~' if tr_est else ''}{fmt(tr)}/h" if eta_t else "")
                + (" — likely the longest part, so twig income upgrades (Nest plan) speed up the Woodpecker too." if eta_t and (eta_w is None or eta_t > eta_w) else ".")
                if r["twigs"] > have_t else "")
    # the next concrete step on the road: buy the next road item, or saw the planks it needs
    items = {i["key"]: i for i in c.sawmill() + c.colony_items()}
    nxt = next((items[k] for k in ("bench", "tools") if k in items and not items[k]["lock"]
                and not (k == "bench" and c.workbench >= cpm.WOODPECKER_BENCH)), None)
    ppw = cpm.planks_per_wood(c)
    if nxt:
        cost = nxt["cost"]
        short_p = max(0.0, cost["plank"] - c.res.get("plank", 0))
        n_b = math.ceil(short_p / max(ppw, 1e-9))
        wood_need = n_b + cost["wood"]
        nm_ = (f"Workbench {c.workbench + 1}" if nxt["key"] == "bench" else
               nxt["name"] + (f" tier {nxt['level']}" if nxt["key"] == "tools" else ""))
        if n_b == 0 and c.short_of(cost) == {}:
            step, ready = f"buy {nm_} now", True
        elif n_b:
            step = f"saw ~{fmt(n_b)} boards in the workshop (~{_h(n_b * cpm.AUTO_SAW_S)} of AUTO) for {nm_}"
            ready = have_w >= 1
            if have_w < wood_need:
                step += f" — needs {fmt(wood_need)} wood, have {fmt(have_w)}"
        else:
            miss = c.short_of(cost)
            step = f"{nm_}: get " + ", ".join(f"{fmt(v)} more {k}" for k, v in miss.items())
            ready = False
    else:
        gate = next((i["lock"] for i in (items.get("bench"), items.get("tools")) if i and i["lock"]), None)
        step = (f"saw boards in the workshop with AUTO on to Sawmill skill {cpm.WOODPECKER_SKILL} (now {c.skill})"
                + (f" (next: {gate})" if gate and f"skill {cpm.WOODPECKER_SKILL} " not in gate + " " else ""))
        ready = have_w >= 1
    return [Goal(id=f"carp:woodpecker-road:{c.skill}:{c.tools}:{c.workbench}", category="Main",
                 title=f"Main goal: the Woodpecker (saws and chops while you're away) — {step}",
                 detail=(f"Whole road: ~{fmt(wood)} wood (have {fmt(have_w)}), ~{_h(boards * cpm.AUTO_SAW_S)} of AUTO in the "
                         f"workshop" + (f", ~{_h(eta)} at your wood and twig income" if eta else "") + ". The Sawmill (AUTO "
                         f"included) only saws while you stand in the Carpentry workshop room; the Woodpecker saws planks or "
                         f"chops wood while you're elsewhere or offline. It starts working once you have Workbench II and "
                         f"Sawmill skill {cpm.WOODPECKER_SKILL} (Workbench II itself needs skill {cpm.BENCH[0][0]}). Road from skill "
                         f"{c.skill}: " + ("; ".join(r["steps"]) or "saw to skill " + str(cpm.WOODPECKER_SKILL)) + ". "
                         f"Totals: ~{fmt(boards)} boards (1 wood each, 1 per second of AUTO), {fmt(r['wood_items'])} wood and "
                         f"{fmt(r['twigs'])} twigs for the items. Wood comes from the Riverside forest"
                         + (f" (~{_h(eta_w)} at {fmt(wr)}/h)" if eta_w else "") + "; Forest Management and Timber Recovery levels raise it."
                         + twig_txt),
                 progress=0, eta_s=eta, action_now=ready,
                 check={"kind": "all", "checks": [
                     {"kind": "nest_at_least", "path": ["carpentry", "workbenchLevel"], "value": cpm.WOODPECKER_BENCH},
                     {"kind": "nest_at_least", "path": ["carpentry", "production", "xp"], "value": cpm.woodpecker_xp()}]},
                 extra={"main": True, "bonus": 25, "eta_bonus": 20})]


def _manual_sawing_goals(c: "cpm.Carpentry", ctx: dict, wood_r: float) -> list[Goal]:
    """Before Sawmill skill 5 every board is sawn by hand: one to-do with the boards left, and what speeds it up."""
    if not c.workshop:
        return []
    m = cpm.manual_sawing(c)
    if not m:
        return []
    wood = c.res.get("wood", 0)
    enough = wood >= m["wood"]
    helps = []
    if not m["bookcase"]:
        lock = "" if c.tier >= 2 else " (needs Nest II)"
        helps.append(f"Nest Interior Project Bookcase{lock}: +25% Carpentry XP, {m['crafts']} → {m['crafts_with_bookcase']} "
                     f"boards (costs 1.00K wood, so only worth it for later skill levels, not just for this)")
    helps.append("an Aquarium fish with a production bonus raises planks per board, and XP is per plank")
    helps.append(f"Forest Carpentry tools (+5% XP each, more planks) and Workbench II (+25% XP, bigger batches) "
                 f"only open at skill 10 / 20, after this")
    eta = 0.0 if enough else ((m["wood"] - wood) / wood_r * 3600 if wood_r else None)
    return [Goal(id=f"carp:handsaw:{cpm.AUTO_SKILL}", category="Nest",
                 title=f"Sawmill: saw {m['crafts']} boards by hand to reach skill {cpm.AUTO_SKILL} (then sawing is AUTO)"
                       + ("" if enough else f" — needs {fmt(m['wood'])} wood, have {fmt(wood)}"),
                 detail=f"Drag back and forth across the saw: every 2 strokes saw 1 wood into {m['ppw']:.2f} planks for "
                        f"{m['xp_per_board']:.1f} XP each. You need {fmt(m['xp_left'])} more XP (skill {cpm.AUTO_SKILL} is at "
                        f"{fmt(m['target_xp'])}), so ~{m['crafts']} boards = ~{2 * m['crafts']} strokes and {fmt(m['wood'])} "
                        f"wood. The planks count toward Reinforced Rows/Beds. After skill {cpm.AUTO_SKILL}, AUTO saws "
                        f"1 wood/s while you're in the Carpentry workshop room. What helps: " + "; ".join(helps) + ".",
                 progress=min(1.0, 1 - m["xp_left"] / m["target_xp"]), eta_s=eta, action_now=enough,
                 check={"kind": "nest_at_least", "path": ["carpentry", "production", "xp"], "value": m["target_xp"]},
                 extra={"bonus": 14})]


def _workshop_unlocks_txt(c: "cpm.Carpentry", ppw: float) -> str:
    """What the Sawmill workshop opens, with each item's own remaining requirement (game z4/u4 gates)."""
    river = {i["key"]: i for i in c.riverside()}
    parts = []
    for k in ("reinforcedRows", "reinforcedBeds", "coveredStorage"):
        i = river.get(k)
        if i:
            other = i["lock"] if i["lock"] and i["lock"] != "the Sawmill workshop" else None
            parts.append(f"{i['name']} ({i['desc']}; {_carp_cost_txt(i['cost'])}" + (f", also needs {other}" if other else "") + ")")
    sk, wb, tw, wd, pl = cpm.TOOLS[min(c.tools, len(cpm.TOOLS) - 1)]
    parts += [f"Forest Carpentry tools ({cpm.SAW_DESC['tools']}; first tier {_carp_cost_txt({'twigs': tw, 'wood': wd, 'plank': pl})} "
              f"at Sawmill skill {sk})",
              f"Sawmill Workbench II at skill {cpm.BENCH[0][0]} ({cpm.SAW_DESC['bench']}; the Woodpecker starts "
              f"sawing or chopping for you while you're away), then Precision Cutting",
              "the Nest Interior Project Bookcase (+25% Carpentry XP)",
              "and, with all 15 tools, Workbench III and skill 50, the Advanced Sawmill → Carpenter's Clearing "
              "(buildings, companion homes)"]
    return (f"It opens plank sawing (1 wood → {ppw:.2f} planks now; manual until Sawmill skill 5, then AUTO) and: "
            + "; ".join(parts) + ".")


MINE_INTRO = ("The Mine (the Crow Cave under Expedition Floor 1): the Crow mines Brute Ore, giant ores open new "
              "areas, the Treasure Room holds the Mine tree, and Gold Ore takes Parrot gear past Epic V to Legendary")


def _giant_ms_txt(mm) -> str:
    ms = mnm.milestone_state(mm, mm.area)
    if ms["done"] >= 4:
        return ""
    return (f" Area {mm.area + 1} milestones add +4% damage each, including in the giant fight (you have {ms['done']}/4, "
            f"next at {fmt(ms['next'])} damage; {fmt(ms['damage'])} so far).")


def gen_mine(ctx: dict, rates: dict) -> list[Goal]:
    """The Mine: open the entrance, beat each area's giant ore, buy the Mine tree; locked parts are roadmap goals."""
    save = ctx["save"]
    if not save.get("hasEnteredDungeon") and em.parrot_rebirbs(save) < 1:
        return []
    mm = mnm.Mine(save)
    out: list[Goal] = []
    tree = mm.tree_items()

    def tree_txt(items, limit=8):
        s = "; ".join(f"{i['name']} ({i['desc'].rstrip('.')}; " + (f"{fmt(i['cost'])} {mnm.CURRENCY[i['currency']]}" if i["cost"] else "free")
                      + (f", Area {i['area']}" if i.get("area") else "") + ")" for i in items[:limit])
        return s + (f"; +{len(items) - limit} more" if len(items) > limit else "")

    if not mm.opened:
        reqs = mm.entrance_reqs()
        done = sum(ok for _, ok in reqs)
        missing = [t for t, ok in reqs if not ok]
        ready = not missing
        out.append(Goal(id="mine:open", category="Expedition",
                        title="Open the Mine: break the bars at the dungeon entrance on Floor 1" if ready else
                              f"Open the Mine (Crow Cave) — needs {', '.join(m.split(' (')[0] for m in missing)}",
                        detail=(f"{MINE_INTRO}. Requirements: "
                                + "; ".join(("✓ " if ok else "✗ ") + t for t, ok in reqs) + ". "
                                + ("All met — go to the Crow's room on Floor 1 and break the bars. " if ready else
                                   "Level the missing gear in the Parrot Forge (Epic V = level 5 of epic). ")
                                + f"Inside: {tree_txt([i for i in tree if not i['free']], 4)}."),
                        progress=done / len(reqs), eta_s=0.0 if ready else None, action_now=ready,
                        check={"kind": "flag", "path": ["floorOneMineEntranceOpened"]},
                        extra={"bonus": 12} if ready else {"penalty": 4, "held": "locked"}))
        return out

    # next giant ore
    unlocks = [i for i in tree if i["lock"] == f"the Area {mm.area + 1} giant ore"]
    leg = sorted({n for n, a in mnm.LEGENDARY_AREA.items() if a == mm.area + 1})
    desert = [u["name"].title() for u in GD["upgrades"] if (u.get("mineAreaRequired") or 0) == mm.area + 1]
    gains = ([f"Legendary {'–'.join(['I', 'II', 'III', 'IV', 'V'][n - 1] for n in (leg[0], leg[-1]))} gear levels"] if leg else []) \
        + ([f"Desert tree: {', '.join(desert)}"] if desert else []) + ([f"Mine tree: {', '.join(i['name'] for i in unlocks)}"] if unlocks else [])
    a1 = mm.area + 1                                   # Temper levels this giant opens (main Aa)
    tmp = [n for n in range(1, 4) if mnm.temper_area(n) == a1]
    if a1 >= 7:
        lo = (a1 - 7) * 10 + 1
        tmp.append(f"Eternal Temper {lo}–{lo + 9}")
    if tmp:
        gains.append(" and ".join(mnm.temper_label(t) if isinstance(t, int) else t for t in tmp) + " on Legendary V gear")
    if mm.area == 0:
        gains.append("the Treasure Room")
    resp = max(0.0, num(mm.m.get("bossRespawnAt")) / 1000 - time.time())
    gp = mnm.giant_plan(mm)
    a_gain = mnm.area_gain(mm) * mine_k(ctx, rates)
    ore_rate = rate_of(ctx, "bruteOre", rates)
    have_ore = mm.ore
    if gp["ready"]:
        lead = (f"Your Crow + Birb clicking deal ~{fmt(gp['dmg'])} of its {fmt(gp['hp'])} HP in 60 s: go now"
                + (" (it's back in " + _h(resp) + ")" if resp > 0 else "") + ".")
        eta, now_ok = (resp if resp > 0 else 0.0), resp <= 0
    else:
        short = max(0.0, gp["cost"] - have_ore)
        lead = (f"Not yet: you'd deal ~{fmt(gp['dmg'])} of its {fmt(gp['hp'])} HP in 60 s; Mining Power lvl {gp['target']} "
                f"({gp['levels']} more levels, {fmt(gp['cost'])} Brute Ore) gets you there; Charged Strike and the Mine tree's "
                f"damage nodes cut that (see their 'closes x% of the gap').")
        eta = max(resp, short / ore_rate * 3600 if ore_rate > 0 else 0) if (short == 0 or ore_rate > 0) else None
        now_ok = False
    out.append(Goal(id=f"mine:area:{mm.area + 1}", category="Expedition",
                    title=f"Mine: beat the Area {mm.area + 1} giant ore" + ("" if gp["ready"] else f" (after Mining Power {gp['target']})"),
                    detail=(lead + _giant_ms_txt(mm) + (f" Farming the next area: ~+{fmt(a_gain)} Brute Ore/h." if a_gain > 0 else "")
                            + " Take the minecart below the ore and break the giant within 60 seconds (entry and retreat "
                            "are free; resources and upgrades are kept). The estimate follows the game's damage code: Crow pecks "
                            "(every 4th one charged) over ~59 s" + (", plus Birb auto-mining (one hit per Crow peck at "
                            "0.3 x 0.28 s / peck interval of a plain Crow hit); clicking faster than that adds more"
                            if gp.get("birb_auto") else "; turn on Birb's auto-mine for ~+15%") + ", with a 5% safety margin. " + (f"Unlocks: {'; '.join(gains)}. " if gains else "")),
                    progress=min(1.0, gp["dmg"] / gp["hp"]), eta_s=eta, action_now=now_ok,
                    check={"kind": "path_at_least", "path": ["mine", "highestArea"], "value": mm.area + 1},
                    extra={"bonus": 8, "priority": 40}))

    # area milestones (damage dealt to normal ores in the area you farm): Brute Ore lump + +4% mine damage there
    ms = mnm.milestone_state(mm, mm.cur_area)
    if ms["next"] is not None:
        st_ = mnm.MineStats(mm)
        m_rate = rates.get("minedmg") or st_.farm_dps * (1 + (.3 * .28 / st_.interval if st_.birb_auto else 0)
                                                        / st_.peck_mult) * 3600
        left = max(0.0, ms["next"] - ms["damage"])
        k_ = ms["done"] + 1
        giant_txt = (f" It also makes the Area {mm.area + 1} giant easier." if mm.cur_area == mm.area else
                     f" The bonus only counts while you're in Area {mm.cur_area + 1}.")
        out.append(Goal(id=f"mine:milestone:{mm.cur_area}:{k_}", category="Expedition",
                        title=f"Mine: Area {mm.cur_area + 1} milestone {k_}/4 (+{fmt(ms['reward'])} Brute Ore, +4% mine damage)",
                        detail=(f"Keep mining Area {mm.cur_area + 1}: {fmt(ms['damage'])}/{fmt(ms['next'])} damage dealt to its "
                                f"normal ores." + giant_txt + " Milestones come at 20/45/70/90% of the area's damage goal; "
                                "golden ores and the giant don't count."),
                        progress=min(1.0, ms["damage"] / ms["next"]), eta_s=left / m_rate * 3600 if m_rate > 0 else None,
                        action_now=False, check={"kind": "path_at_least",
                                                 "path": ["mine", "campaign", "areaMilestones", str(mm.cur_area)], "value": k_},
                        extra={"bonus": 4, "not_spent": True}))

    # Crow Rebirb: free (speed keeps your peak Crow level), so do it the moment it's available
    cr = mnm.crow_rebirb(mm)
    if cr and not cr["maxed"]:
        n = cr["next"]
        gains = (f"Crow income x{cr['income_x']:.2f}, giant damage x{cr['giant_x']:.2f}, Crow XP x1.25, "
                 f"+0.5% golden ore chance (game: damage x1.25 per Rebirb; speed and Ore Value bonuses only count older Rebirbs)")
        why_free = ("It resets the Crow to level 1 but keeps your peak level for speed, so nothing is lost: "
                    "the only cost is re-levelling for the next Rebirb's level requirement.")
        nxt = mnm.CROW_REQ[n] if n < len(mnm.CROW_REQ) else None
        after_txt = (f" Next one (#{n + 1}) needs Crow level {nxt[0]} and the Area {nxt[1]} giant." if nxt else "")
        if not cr["node"]:
            pass                                          # the Crow Rebirb tree node goal covers this first
        elif cr["level_ok"] and cr["giants_ok"]:
            out.append(Goal(id=f"mine:crow-rebirb:{n}", category="Expedition", title=f"Rebirb the Crow now (#{n})",
                            detail=f"Ready: {gains}. {why_free}{after_txt}",
                            progress=1, eta_s=0.0, action_now=True,
                            check={"kind": "path_at_least", "path": ["mine", "crowRebirbCount"], "value": n},
                            extra={"bonus": 14}))
        else:
            miss = []
            if not cr["level_ok"]:
                miss.append(f"Crow level {cr['level_req']} (now {cr['level']}, {fmt(cr['xp_left'])} XP to go)")
            if not cr["giants_ok"]:
                miss.append(f"the Area {cr['giants_req']} giant")
            xr = rates.get("crowxp") or 0
            eta = cr["xp_left"] / xr * 3600 if cr["giants_ok"] and xr > 0 else None
            out.append(Goal(id=f"mine:crow-rebirb:{n}", category="Expedition",
                            title=f"Rebirb the Crow (#{n}) after {' and '.join(m.split(' (')[0] for m in miss)}",
                            detail=(f"Needs {'; '.join(miss)}. Worth {gains}. {why_free} Crow XP comes from every ore "
                                    f"it breaks (x2 for golden ores, more for rarer ores and deeper areas)."),
                            progress=min(1.0, cr["level"] / cr["level_req"]) if cr["giants_ok"] else 0, eta_s=eta,
                            action_now=False,
                            check={"kind": "path_at_least", "path": ["mine", "crowRebirbCount"], "value": n},
                            extra={"bonus": 4} if cr["giants_ok"] else {"penalty": 6, "held": f"Area {cr['giants_req']} giant"}))
    elif cr and cr.get("maxed") and mm.level("d_mine_deep_mine") < 1:
        pass                                              # Deep Rebirb (tree) goal covers Rebirbs past 8

    # Crow Metal Drain (Parrot Forge > Metalwork): each track opens when its gear piece is Legendary V (game
    # isCrowDrainTargetUnlocked); Ore Bars drained into it level the track permanently.
    for slot, (track, key, eff) in (mnm.DRAIN.items() if mnm.METALWORK_AVAILABLE else ()):
        r, lv = mm.gear[slot]
        ready = r == "legendary" and lv >= 5
        tl = int(num(mm.m.get(key)))
        if ready and tl >= 1:
            continue
        out.append(Goal(id=f"mine:drain:{slot}", category="Expedition",
                        title=(f"Crow Metal Drain: drain Ore Bars into {track}" if ready else
                               f"Unlock Crow Metal Drain: {track} (after {mnm.SLOT_NAME[slot]} Legendary V)"),
                        detail=(f"Metalwork in the Parrot Forge: pick {track} as the drain target and Ore Bars level it "
                                f"permanently ({eff}). A full charge is reinforced with Legendary Spirit Aura; Gold Temper "
                                f"trades Gold Ore for a lower Aura cost. {mnm.SLOT_NAME[slot]} is {r} {lv} now."),
                        progress=0, eta_s=0.0 if ready else None, action_now=ready,
                        check={"kind": "path_at_least", "path": ["mine", key], "value": 1},
                        extra={"bonus": 4} if ready else {"penalty": 10, "held": "locked"}))

    # Mine tree: buyable nodes as goals; area-locked nodes whose parent you own as roadmap goals
    for i in tree:
        if i["lock"] and (i["lock"].startswith("the Area") or i["lock"] in ("Deep Mine",) or i["lock"].startswith("the Floor")):
            n = mnm.NODE[i["id"]]
            if n.get("parent") and mm.level(n["parent"]) < 1:
                continue                                  # deeper than the next step; the parent's goal comes first
        elif i["lock"]:
            continue
        have = mm.have(i["currency"])
        cost = i["cost"]
        lvl = f" → lvl {i['level']}" if i["multi"] else ""
        if i["lock"]:
            out.append(Goal(id=f"mine:tree:{i['id']}:{i['level']}", category="Expedition",
                            title=f"Unlock Mine tree: {i['name']}{lvl} (after {i['lock']})",
                            detail=f"{i['desc']} " + (f"Costs {fmt(cost)} {mnm.CURRENCY[i['currency']]} (have {fmt(have)})."
                                                      if cost else "Free once unlocked."),
                            progress=0, eta_s=None, action_now=False,
                            check={"kind": "sun_level", "id": i["id"], "level": i["level"]},
                            extra={"penalty": 10, "held": "locked"}))
            continue
        eta = 0.0 if have >= cost else (eta_for(ctx, "bruteOre", cost, rates) if i["currency"] == "bruteOre" else None)
        lv0, costs = i["level"] - 1, [cost]
        if i["multi"] and cost and have >= cost:        # buy up to the level the balance covers, not one at a time
            costs = affordable_levels(lambda l: mnm.node_cost(mnm.NODE[i["id"]], l), lv0, math.inf, have)
        k = len(costs) if i["multi"] and have >= cost else 0
        base = f"Mine tree: {i['name']}"
        out.append(Goal(id=f"mine:tree:{i['id']}:{i['level']}", category="Expedition",
                        title=base + (f" → lvl {lv0 + max(1, k)}" + buy_n(max(1, k))
                                      if i["multi"] else ""),
                        detail=f"{i['desc']} " + ((f"{k} levels cost {fmt(sum(costs))}" if k > 1 else f"Costs {fmt(cost)}")
                                                  + f" {mnm.CURRENCY[i['currency']]} (have {fmt(have)}). "
                                                  if cost else "Free. ") + "Bought in the Treasure Room.",
                        progress=min(1.0, have / cost) if cost else 1, eta_s=eta, action_now=have >= cost,
                        check={"kind": "sun_level", "id": i["id"], "level": lv0 + max(1, k)},
                        extra={"cost": sum(costs) if k > 1 else cost, "currency": i["currency"], "bonus": 5,
                               **({"level_costs": costs, "lvl_base": base, "lvl_from": lv0} if k >= 1 else {})}))
    return out


def mine_k(ctx: dict, rates: dict, base: "mnm.MineStats | None" = None) -> float:
    """Measured / modelled Brute Ore income. Prefers the per-step calibration (ore earned vs. the model at the time);
    until the app has seen that, uses the measured Brute Ore rate against today's model."""
    k = rates.get("mine_k")
    if not k:
        r = rates.get("bruteOre") or 0
        base = base or mnm.MineStats(mnm.Mine(ctx["save"]))
        k = r / base.rate_h if r > 0 and base.rate_h > 0 else 1.0
    return min(20.0, max(0.02, k))


def mine_values(ctx: dict, rates: dict) -> dict:
    """Brute Ore/h each Mine purchase adds: farm income in your current area (mine_model, scaled by your measured
    income) plus its share of the next giant. Beating the giant moves the farm to a richer area, so closing x% of the
    missing damage (in log terms) is worth x% of that area's extra income."""
    save = ctx["save"]
    if save.get("floorOneMineEntranceOpened") is not True:
        return {}
    mm = mnm.Mine(save)
    base = mnm.MineStats(mm)
    k = mine_k(ctx, rates, base)
    gp = mnm.giant_plan(mm)
    a_gain = mnm.area_gain(mm) * k
    gap = math.log(gp["hp"] / gp["dmg"]) if not gp["ready"] else 0.0
    out = {"_base": base, "_k": k, "_giant": gp, "_area_gain": a_gain, "_mm": mm}

    def val(st: "mnm.MineStats", cost: float) -> dict:
        farm = (st.rate_h - base.rate_h) * k
        g_st = mnm.MineStats(mm, power=st.power, value=st.value, charged=st.charged, area=mm.area,
                             add=st._add) if gap else None
        close = min(1.0, max(0.0, math.log(g_st.giant_dmg / gp["dmg"]) / gap)) if gap else 0.0
        gain = farm + close * a_gain
        return {"farm": farm, "close": close, "gain": gain, "pct": st.rate_h / base.rate_h - 1 if base.rate_h else 0,
                "payback_h": cost / gain if gain > 0 else None}

    def stats(**kw):
        st = mnm.MineStats(mm, **kw)
        st._add = kw.get("add", ())
        return st

    for uid in ("m_ore_value", "m_mining_power", "m_charged_strike"):
        lv = {"m_ore_value": base.value, "m_mining_power": base.power, "m_charged_strike": base.charged}[uid]
        if uid == "m_charged_strike" and mm.level("d_mine_precise_peck") < 1:
            continue
        kw = {{"m_ore_value": "value", "m_mining_power": "power", "m_charged_strike": "charged"}[uid]: lv + 1}
        out[uid] = val(stats(**kw), mnm.shop_cost(uid, lv))
    for i in mm.tree_items():
        if i["lock"] or i["currency"] != "bruteOre" or not i["cost"]:
            continue
        out[i["id"]] = val(stats(add=(i["id"],)), i["cost"])
    return out


def _mine_value_txt(v: dict, gp: dict) -> str:
    parts = []
    if v["farm"] > 0:
        parts.append(f"+{fmt(v['farm'])} Brute Ore/h ({v['pct'] * 100:+.0f}% Crow income)")
    if v["close"] > 0:
        parts.append(f"closes {v['close'] * 100:.0f}% of the damage gap to the Area {gp['area'] + 1} giant")
    if not parts:
        return "No effect on Brute Ore income or the next giant in the model (other benefit only)."
    pb = v.get("payback_h")
    return " and ".join(parts) + (f"; pays back in {_h(pb * 3600)}." if pb else ".")


def apply_mine_value(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Attach the Mine value model to Mine shop / tree goals: first sentence says what it's worth, ranking follows
    payback time, and the shared Brute Ore budget fills the best payback first (extra.gain_h)."""
    mv = mine_values(ctx, rates)
    if not mv:
        return goals
    gp = mv["_giant"]
    for g in goals:
        ck = g.check or {}
        uid = ck.get("id") if ck.get("kind") in ("lvl_level", "sun_level") else None
        if uid not in mv:
            continue
        v = mv[uid]
        g.detail = _mine_value_txt(v, gp) + " " + g.detail
        ex = dict(g.extra or {})
        ex["gain_h"] = v["gain"]
        pb = v.get("payback_h")
        if pb is not None:
            ex["bonus"] = ex.get("bonus", 0) + max(-6.0, min(14.0, 8 - 3 * math.log2(max(pb, 1 / 60))))
        else:
            ex["penalty"] = ex.get("penalty", 0) + 12
        if ck.get("kind") == "lvl_level":
            ex.setdefault("currency", "bruteOre")
            ex.setdefault("cost", level_cost(LVL[uid], int(ctx["lvl"].get(uid) or 0)))
        g.extra = ex
    return goals


def _h(sec: float | None) -> str:
    if sec is None or sec == math.inf:
        return "?"
    return f"{sec:.0f}s" if sec < 90 else (f"{sec / 60:.0f} min" if sec < 5400 else f"{sec / 3600:.1f} h")


def _sparrow_drain_goals(sp: "cm.Sparrow", inc: float, pct: float, res_mult: float) -> list[Goal]:
    """Full flock, spawn bonus maxed (Rebirb 36+): a Rebirb only makes feeding slightly cheaper and costs the flock, so drain
    for Resonance now and then and don't Rebirb."""
    p, d, out = sp.prestige, cm.drain_plan(sp, inc, pct), []
    stop = f"{d['stop']:,}"
    if sp.auto_rebirb:
        out.append(Goal(id="sparrow:auto-rebirb:off", category="Sparrow", title="Turn Sparrow Auto-Rebirb OFF",
                        detail=f"Your popcorn spawn bonus is maxed since Rebirb {cm.SPAWN_MAX_PRESTIGE}. More Rebirbs only make seed feeding "
                               f"slightly cheaper, and each one resets you to 1 sparrow and wipes the XP you could drain into Resonance.",
                        eta_s=0, action_now=True, check={"kind": "flag_is", "path": ["sparrowAutoRebirbEnabled"], "value": False}))
    if sp.draining:
        return out + [Goal(id="sparrow:drain-off", category="Sparrow", title=f"Turn Sparrow draining off at about lvl {stop}",
                           detail=f"The flock doesn't feed while draining. Below about lvl {cm.speed_cap_level(sp):,} your sparrows also fly slower, "
                                  f"and there's hardly any XP left to bank. You're at lvl {sp.level:,}.",
                           eta_s=0, action_now=True, check={"kind": "flag_is", "path": ["isDrainingSparrow"], "value": False}, extra={"bonus": 8})]
    why = (f"Don't Rebirb: the spawn bonus is maxed, so Rebirb #{p + 1} would only make seed feeding "
           f"{(1 - cm.feed_prestige_mult(p) / cm.feed_prestige_mult(p + 1)) * 100:.1f}% cheaper and reset you to 1 sparrow. "
           if p < cm.MAX_PRESTIGE else "")
    ready = d["gain"] >= cm.DRAIN_GAIN
    if not ready and d["eta_s"] == math.inf:
        return out
    title = f"Drain the Sparrow to about lvl {stop} (+{d['gain'] * 100:.0f}% popcorn and seeds)" if ready else \
            f"Let the flock feed ~{_h(d['eta_s'])} more, then drain to about lvl {stop}"
    now = (f"Resonance x{res_mult:.2f} → x{res_mult * (1 + d['gain']):.2f}. Turn draining on for ~{_h(d['secs'])}, then off by hand at about lvl {stop} "
           f"so feeding goes on. " if ready else
           f"At about lvl {d['at_level']:,} (now {sp.level:,}) a drain adds +{cm.DRAIN_GAIN * 100:.0f}% popcorn and seeds. Nothing to do until then: "
           f"seed feeding runs on its own. ")
    out.append(Goal(id=f"sparrow:drain:{int(20 * math.log10(1 + max(0.0, sp.resonance)))}", category="Sparrow", title=title,
                    detail=now + f"Below lvl {stop} your sparrows fly slower for almost no extra Resonance. {why}Resonance resets on Evolution.",
                    progress=min(1.0, d["gain"] / cm.DRAIN_GAIN), eta_s=d["eta_s"], action_now=ready,
                    check={"kind": "path_at_least", "path": ["sparrowResonanceXP"], "value": sp.resonance * 1.01 + 1}, extra={"bonus": 5}))
    return out


def gen_sparrow(ctx: dict, rates: dict) -> list[Goal]:
    save, out = ctx["save"], []
    sp = cm.Sparrow.from_save(save)
    if not sp.unlocked:
        return out
    inc = (rates.get("sunflowerSeeds") or 0) / 3600
    p = sp.prestige
    # 1. feed percentage
    if sp.has("d_seed_feeder") and inc > 0:
        cost100 = sp.feed_seed_cost(sp.level, 100, inc)
        share100 = cost100 / inc
        target = 100 if share100 <= 0.5 else max(1, min(100, int(50 / share100)))
        if sp.feed_pct < target:
            cur_xp, new_xp = sp.feed_xp_rate(sp.level, sp.feed_pct, inc), sp.feed_xp_rate(sp.level, target, inc)
            out.append(Goal(id=f"sparrow:feed-pct:{target}", category="Sparrow", title=f"Set Sparrow seed feeding to {target}%",
                            detail=f"{sp.feed_pct}% → {target}%: {fmt(cur_xp * 3600)} → {fmt(new_xp * 3600)} Sparrow XP/h for "
                                   f"{fmt(sp.feed_seed_cost(sp.level, target, inc) * 3600)} seeds/h ({sp.feed_seed_cost(sp.level, target, inc) / inc * 100:.1f}% of your seed income). "
                                   f"Feeding is capped at 1/4 level per second, so the % directly sets how fast the flock levels.",
                            eta_s=0, action_now=True, check={"kind": "path_at_least", "path": ["sparrowSeedFeedRatePercent"], "value": target},
                            extra={"bonus": 6}))
        if not sp.feeding and not sp.draining:
            out.append(Goal(id="sparrow:feed-on", category="Sparrow", title="Turn Sparrow seed feeding on",
                            detail="Feeding is off. Sparrow XP drives mitosis, rebirbs and Resonance (popcorn & seed multiplier).",
                            eta_s=0, action_now=True, check={"kind": "flag", "path": ["isFeedingSparrow"]}, extra={"bonus": 6}))
    pct = 100 if inc > 0 and sp.feed_seed_cost(sp.level, 100, inc) <= 0.5 * inc else sp.feed_pct
    res_mult = cm.resonance_mult(sp.resonance)
    # 2. rebirb / bank Resonance
    if sp.count >= sp.max_count and p >= cm.SPAWN_MAX_PRESTIGE and sp.evo >= 2:
        out += _sparrow_drain_goals(sp, inc, pct, res_mult)
    elif sp.count >= sp.max_count:
        req = sp.req()
        l_star = cm.sp_level_for(req)
        bank_h = cm.best_bank_hours(sp, inc, pct) if inc > 0 else 0.0
        plan = cm.sparrow_plan(sp, inc, pct, bank_h) if inc > 0 else None
        spawn = cm.spawn_mult(p + 1) / cm.spawn_mult(p) - 1
        feed_cut = 1 - cm.feed_prestige_mult(p) / cm.feed_prestige_mult(p + 1)   # seeds per XP saved by the next Rebirb
        reb_txt = (f"+{spawn * 100:.1f}% field popcorn spawn" if spawn > 0 else
                   f"{feed_cut * 100:.1f}% cheaper seed feeding (feed XP x{cm.feed_prestige_mult(p):.2f} → x{cm.feed_prestige_mult(p + 1):.2f}; spawn bonus is maxed)")
        unlock = " Unlocks Sparrow Auto-Rebirb (Loop Engine) and makes mitosis 15% cheaper." if p + 1 == 5 else ""
        cyc = f" Next loop back to {sp.max_count} sparrows takes ~{_h(plan['cycle_s'])} at {pct}% feed." if plan else ""
        if plan and bank_h > 0:
            out.append(Goal(
                id=f"sparrow:rebirb:{p + 1}", category="Sparrow",
                title=(f"Bank Resonance: let the flock feed ~{_h(bank_h * 3600)} more, then drain to lvl {l_star} and Rebirb"
                       if bank_h * 3600 >= 300 else f"Bank Resonance: drain to lvl {l_star} now, then Sparrow Rebirb #{p + 1}"),
                detail=f"Feeding to ~lvl {plan['bank_level']} ({fmt(plan['bank_seeds'])} seeds) and draining down to lvl {l_star} "
                       f"gives +{plan['res_gain_bank'] * 100:.0f}% popcorn AND seeds (Resonance x{res_mult:.2f} → x{res_mult * (1 + plan['res_gain_bank']):.2f}). "
                       f"Rebirbing right away would only add {reb_txt}. Stop draining at lvl {l_star} "
                       f"(rebirb needs {fmt(req)} XP), then Rebirb #{p + 1}.{unlock}{cyc} Resonance resets on Evolution."
                       + (" Nothing to do until then: seed feeding runs on its own." if bank_h * 3600 >= 300 else ""),
                eta_s=bank_h * 3600 if bank_h * 3600 >= 300 else 0, action_now=bank_h * 3600 < 300,
                progress=min(1.0, sp.level / max(1, plan["bank_level"])) if plan.get("bank_level") else 0.0, check={"kind": "path_at_least", "path": ["sparrowPrestigeCount"], "value": p + 1},
                extra={"bonus": 5}))
        elif sp.can_rebirb() and p < cm.MAX_PRESTIGE:
            gain = plan["res_gain_now"] if plan else 0
            out.append(Goal(
                id=f"sparrow:rebirb:{p + 1}", category="Sparrow", title=f"Drain to lvl {l_star}, then Sparrow Rebirb #{p + 1}",
                detail=f"Rebirb {p + 1}/{cm.MAX_PRESTIGE}: field popcorn spawn x{cm.spawn_mult(p):.2f} → x{cm.spawn_mult(p + 1):.2f} (+{spawn * 100:.1f}%), "
                       f"feed XP x{cm.feed_prestige_mult(p):.2f} → x{cm.feed_prestige_mult(p + 1):.2f}. Rebirbing wipes all sparrow XP, so drain "
                       f"the surplus first (+{gain * 100:.1f}% popcorn & seeds via Resonance).{unlock}{cyc}",
                eta_s=0, action_now=True, check={"kind": "path_at_least", "path": ["sparrowPrestigeCount"], "value": p + 1}))
        elif p < cm.MAX_PRESTIGE:
            eta = sp.time_to_level(sp.level, sp.xp, req, pct, inc) if inc > 0 else None
            out.append(Goal(id=f"sparrow:rebirb:{p + 1}", category="Sparrow", title=f"Level the flock to lvl {l_star} for Sparrow Rebirb #{p + 1}",
                            detail=f"{fmt(sp.total_xp())}/{fmt(req)} XP. Rebirb {p + 1}/{cm.MAX_PRESTIGE} adds {reb_txt}.{unlock}",
                            progress=min(1, sp.total_xp() / req), eta_s=eta,
                            check={"kind": "path_at_least", "path": ["sparrowPrestigeCount"], "value": p + 1}))
        # auto-rebirb advice
        if 5 <= p < cm.MAX_PRESTIGE:
            want = bank_h == 0
            if want != sp.auto_rebirb:
                out.append(Goal(id=f"sparrow:auto-rebirb:{'on' if want else 'off'}", category="Sparrow",
                                title=f"Turn Sparrow Auto-Rebirb {'ON' if want else 'OFF'}",
                                detail=("Rebirbing as soon as the flock qualifies is currently the best use of Sparrow XP."
                                        if want else "Auto-rebirb fires the moment the flock qualifies, which throws away the XP you could bank "
                                                     "as Resonance. Rebirb manually after draining (see the Bank Resonance goal)."),
                                eta_s=0, action_now=True, check={"kind": "flag_is", "path": ["sparrowAutoRebirbEnabled"], "value": want}))
    else:
        req = sp.req()
        if sp.can_mitosis() and not sp.auto_mitosis:
            out.append(Goal(id=f"sparrow:mitosis:{sp.count * 2}", category="Sparrow", title=f"Sparrow Mitosis → {min(sp.max_count, sp.count * 2)} sparrows",
                            detail="More sparrows collect more popcorn.", eta_s=0, action_now=True,
                            check={"kind": "path_at_least", "path": ["sparrowCount"], "value": sp.count * 2}))
        elif not sp.can_mitosis():
            eta = sp.time_to_level(sp.level, sp.xp, req, pct, inc) if inc > 0 else None
            out.append(Goal(id=f"sparrow:mitosis:{sp.count * 2}", category="Sparrow",
                            title=f"Sparrow Mitosis → {min(sp.max_count, sp.count * 2)} sparrows (lvl {cm.sp_level_for(req)})",
                            detail=f"{fmt(sp.total_xp())}/{fmt(req)} XP" + (" — auto-mitosis will do it." if sp.auto_mitosis else "."),
                            progress=min(1, sp.total_xp() / req), eta_s=eta,
                            check={"kind": "path_at_least", "path": ["sparrowCount"], "value": sp.count * 2}))
    if p >= 1 and not sp.auto_mitosis:
        out.append(Goal(id="sparrow:auto-mitosis", category="Sparrow", title="Turn Sparrow Auto-Mitosis ON",
                        detail="Mitosis resets level to 0, so XP above the requirement is lost; auto-mitosis splits the moment it qualifies.",
                        eta_s=0, action_now=True, check={"kind": "flag", "path": ["sparrowAutoMitosisEnabled"]}))
    return out


def gen_seagull(ctx: dict, rates: dict) -> list[Goal]:
    save, out = ctx["save"], []
    g = cm.Seagull.from_save(save)
    if not g.discovered or g.migrations >= 100:
        return out
    n = g.migrations
    ms = g.next_milestone()
    ms_txt = f" Next milestone: {ms[1]} at {ms[0]} Rebirbs ({ms[0] - n} to go)." if ms else ""
    gull_rate = (rates.get("gullxp") or 0) / 3600
    relevel = cm.gull_cum_xp(g.req())
    perm = (f"Permanent: catch speed x{(1 + 0.02 * (n + 1)) / (1 + 0.02 * n):.3f}, seagull XP x{(n + 2) / (n + 1):.2f}, "
            f"+2% below-rare reroll.")
    train = "" if "training" in g.doctrines else " Tip: the Training doctrine gives x1.45 seagull XP (x2 sparrow share) while re-leveling, at the cost of rarer catches."
    if g.can_migrate():
        after = max(1, g.level - g.req())
        slow = cm.gull_interval(after, n + 1)
        out.append(Goal(id=f"gull:migrate:{n + 1}", category="Seagull", title=f"Rebirb the Seagull (#{n + 1})",
                        detail=f"{perm} Temporary: level {g.level} → {after}, catches {cm.gull_interval(g.level, n):.1f}s → {slow:.1f}s per gull "
                               f"until re-leveled (~{fmt(relevel)} XP" + (f", ~{_h(relevel / gull_rate)}" if gull_rate > 0 else "") + "). "
                               f"Levels 1-{g.req()} are cheap; levels past {g.req()} cost far more, so Rebirbing ASAP is best.{ms_txt}{train}",
                        eta_s=0, action_now=True, check={"kind": "path_at_least", "path": ["seagull", "migrationCount"], "value": n + 1},
                        extra={"bonus": 4}))
    else:
        if n == 9 and not g.reborn and g.evo < 4:
            detail = "Seagull Rebirb #10 requires Evolution IV."
            eta = None
        else:
            need = cm.gull_cum_xp(g.req()) - g.total_xp()
            detail = f"Level {g.level}/{g.req()} ({fmt(g.total_xp())}/{fmt(cm.gull_cum_xp(g.req()))} XP). {perm}{ms_txt}{train}"
            eta = need / gull_rate if gull_rate > 0 else None
        out.append(Goal(id=f"gull:migrate:{n + 1}", category="Seagull", title=f"Level the Seagull to {g.req()} for Rebirb #{n + 1}",
                        detail=detail, progress=min(1, g.level / g.req()), eta_s=eta,
                        check={"kind": "path_at_least", "path": ["seagull", "migrationCount"], "value": n + 1}))
    if n >= 50 and not g.auto_rebirb:
        out.append(Goal(id="gull:auto-rebirb", category="Seagull", title="Turn Seagull Auto-Rebirb ON",
                        detail="Rebirbing the Seagull whenever it qualifies is always worth it.", eta_s=0, action_now=True,
                        check={"kind": "flag", "path": ["seagull", "autoRebirbEnabled"]}))
    return out


def breeding_ready(ctx: dict) -> bool:
    return ctx["evo"] >= bm.REQ_EVO and fm.aquarium_points(ctx["setup"]) >= bm.REQ_AQ_POINTS


def UNLOCK_RESERVE(ctx: dict) -> float:
    """Twigs to hold back for unlocks that beat any twig-income upgrade: Lineage Lake, and Collection Post's first
    level while it is what opens Companion Nutrition → Training Grounds (Parrot SP)."""
    save = ctx["save"]
    r = bm.UNLOCK_TWIGS if breeding_ready(ctx) and not bm.state(save).get("unlocked") else 0.0
    lv = (((save.get("nest") or {}).get("cooperation") or {}).get("levels")) or {}
    if (num(lv.get("fertilizer")) >= 1 and num(lv.get("collection")) < 1 and num(lv.get("training")) < 1
            and num((save.get("parrot") or {}).get("rebirbCount")) >= 2):
        r += next(c[3] for c in COOP if c[0] == "collection")
    return r


def _pair_txt(p: dict) -> str:
    a, b = p["a"]["fish"]["name"], p["b"]["fish"]["name"]
    return f"2x {a}" if p["a"] is p["b"] else f"{a} + {b}"


def _odds_txt(odds: dict) -> str:
    return ", ".join(f"{r} {v:g}%" for r, v in odds.items() if v)


def _parrot_power(ctx: dict):
    """power(mults) -> health of the strongest boss the Parrot beats with these hybrid multipliers (game
    getParrotBonuses: fish damage and attack speed both scale DPS, HP and regen scale their stat)."""
    if "_ppower" in ctx:
        return ctx["_ppower"]
    p = ctx.get("_parrot") or pm.Parrot(ctx["save"])
    memo: dict = {}

    def power(m: dict) -> float:
        k = tuple(sorted((e, round(v, 6)) for e, v in m.items()))
        if k not in memo:
            q = copy.copy(p)
            q._cache = {}
            q._b_dmg = p._b_dmg * m.get("parrot_damage_mult", 1) * m.get("parrot_attack_speed_mult", 1)
            q._b_hp = p._b_hp * m.get("parrot_hp_mult", 1)
            q._b_regen = p._b_regen * m.get("parrot_life_regen_mult", 1)
            memo[k] = q.best(0, boss=True)[0]
        return memo[k]
    ctx["_ppower"] = power
    return power


def _mults_txt(m: dict) -> str:
    return ", ".join(f"x{v:.2f} {bm.EFFECT_NAME.get(e, e)}" for e, v in sorted(m.items(), key=lambda t: -t[1]) if v > 1.0001)


LEGACY_TXT = "same-buff hybrids can't be bred anymore (Dec 25 update), so it's kept until a patch removes it"


def _hybrid_slot_advice(ctx: dict, st: dict, act: dict | None, act_val) -> str:
    """When the incubating hybrid would overflow your hybrid slots, say which button to press (or to wait for the
    reserve slot). Only the active hybrid counts, so an old hybrid only matters if it buffs something different."""
    save = ctx["save"]
    hybrids = st.get("hybrids") or []
    aq = fm.aquarium_points(ctx["setup"])
    cap = bm.capacity(save, aq)
    if len(hybrids) < cap:
        return ""
    new = bm.incubation_hybrid(save)
    nv = bm.hybrid_value(new, fm.FISH) if new else None
    if not nv:
        return ""
    ro = roles(ctx)
    if cap >= 3 or ro.goal:          # one hybrid per goal: replace the one that isn't the best for any of them
        keep = ro.assign(hybrids + [new])
        mine = [r for r, x in keep.items() if x["hybrid"] is new]
        if not mine:
            return "Press Discard: for every goal you already have a hybrid that's at least as good."
        spare = [h for h in hybrids if all(x["hybrid"] is not h for x in keep.values()) and not bm.is_legacy(h, fm.FISH)]
        if not spare:
            return "Press Discard: every hybrid you have is the best one for a goal or can't be bred again."
        w = min(spare, key=lambda h: (h.get("id") == st.get("activeHybridId"), _hybrid_weighted(h)))
        return (f"Press Replace on your {_pair_names(w)} hybrid ({_mults_txt(bm.hybrid_effects(w, fm.FISH))}): the new one is your "
                f"best for {_join_and([fo.NAME[r] for r in mine])}, and that one isn't the best for anything.")
    name = lambda v: f"x{v[1]:.2f} {bm.EFFECT_NAME.get(v[0], v[0])}"
    # with 2+ slots, one slot is for an Expedition (Parrot) hybrid: compare a new hybrid only with the same role
    pool = hybrids
    if cap >= 2:
        new_par = bm.is_parrot_hybrid(new, fm.FISH)
        same = [h for h in hybrids if bm.is_parrot_hybrid(h, fm.FISH) == new_par]
        if new_par:
            power = _parrot_power(ctx)
            ne = bm.hybrid_effects(new, fm.FISH)
            if not same:
                econ = [h for h in hybrids if h.get("id") != st.get("activeHybridId") and not bm.is_legacy(h, fm.FISH)]
                if not econ:
                    return (f"Press Discard: your slots hold your main hybrid and a legacy one ({LEGACY_TXT}).")
                w = min(econ, key=lambda h: bm.hybrid_score(bm.hybrid_value(h, fm.FISH)))
                return (f"Press Replace on your {name(bm.hybrid_value(w, fm.FISH))} hybrid (not the active one): the new "
                        f"Expedition hybrid ({_mults_txt(ne)}) fills your 2nd slot. Switch to it before a boss push.")
            old_h = max(same, key=lambda h: power(bm.hybrid_effects(h, fm.FISH)))
            oe = bm.hybrid_effects(old_h, fm.FISH)
            pn, po = power(ne), power(oe)
            if pn > po:
                return (f"Press Replace on your old Expedition hybrid ({_mults_txt(oe)}): the new one ({_mults_txt(ne)}) "
                        f"beats bosses {pn / po - 1:.0%} stronger."
                        + (" The old one is a same-buff hybrid that can't be bred anymore, so this is permanent."
                           if bm.is_legacy(old_h, fm.FISH) else ""))
            return (f"Press Discard: your Expedition hybrid ({_mults_txt(oe)}) is stronger than the new one "
                    f"({_mults_txt(ne)}).")
        pool = same or hybrids
    leg = [h for h in pool if bm.is_legacy(h, fm.FISH) and not bm.is_parrot_hybrid(h, fm.FISH)]
    pool = [h for h in pool if h not in leg]
    if not pool:
        lv = bm.hybrid_value(leg[0], fm.FISH)
        return (f"Press Discard: keep your legacy {name(lv) if lv else ''} hybrid ({_pair_names(leg[0])}): {LEGACY_TXT}.")
    vals = [(h, bm.hybrid_value(h, fm.FISH)) for h in pool]
    worst_h, worst_v = min(vals, key=lambda x: bm.hybrid_score(x[1]))
    gap = bm.RESERVE_SLOT_POINTS - aq
    reserve_soon = not st.get("reserveSlotUnlocked") and 0 < gap <= 100
    same_dominated = worst_v and worst_v[0] == nv[0] and worst_v[1] <= nv[1]
    if same_dominated:
        return (f"Press Replace: the new hybrid ({name(nv)}) beats your {name(worst_v)} on the same buff, and only the "
                f"active hybrid counts, so keeping the old one gains nothing. Set the new one active, then start the next "
                f"breeding."
                + (f" (The 2nd hybrid slot at {bm.RESERVE_SLOT_POINTS} Aquarium resonance — you have {aq} — is for a "
                   f"hybrid with a different buff.)" if reserve_soon else ""))
    if worst_v and worst_v[0] == nv[0]:
        return (f"Press Discard: the new hybrid ({name(nv)}) is weaker than your {name(worst_v)} on the same buff.")
    worth_keeping = bm.hybrid_score(nv) >= .25 * bm.hybrid_score(worst_v) and bm.hybrid_score(worst_v) >= .25 * bm.hybrid_score(nv)
    if reserve_soon and worth_keeping:
        return (f"Don't claim yet: you're {gap} Aquarium points from {bm.RESERVE_SLOT_POINTS} resonance, which opens a "
                f"2nd hybrid slot. Then claiming keeps both your {name(worst_v) if worst_v else 'current'} hybrid and the "
                f"new {name(nv)} one (different buffs), and you can switch which is active. Donate new species to the "
                f"Aquarium to get there; the hybrid waits in the incubator, though it blocks the next breeding.")
    if bm.hybrid_score(nv) > bm.hybrid_score(worst_v):
        return (f"Press Replace: the new {name(nv)} hybrid is worth more than your {name(worst_v) if worst_v else 'old'} one"
                + (f" ({gap} Aquarium points short of the 2nd slot, too far to wait)." if gap > 0 and not st.get("reserveSlotUnlocked") else "."))
    return (f"Press Discard: your {name(worst_v)} hybrid is worth more than the new {name(nv)} one."
            + (f" With {bm.RESERVE_SLOT_POINTS} Aquarium resonance (you have {aq}) you could keep both." if gap > 0 else ""))


def _expedition_fuse_goal(ctx, st, have, reserved, moneta, rates, power, base, best) -> list[Goal] | None:
    """Your kept Expedition hybrid can be raised by breeding its own pair again and FUSING (lineage, up to legendary).
    Returns [goal] when fusing beats starting the best new pair, [] when the kept hybrid is legendary and no new pair
    beats it, None to fall through to a new pair."""
    if not have or base <= 0:
        return None
    h = max(have, key=lambda x: power(bm.hybrid_effects(x, fm.FISH)))
    ids = [h["parentAId"], h["parentBId"]]
    if not all(i in fm.FISH for i in ids):
        return None
    a, b = fm.FISH[ids[0]], fm.FISH[ids[1]]
    cur = power(bm.hybrid_effects(h, fm.FISH)) / base - 1
    if h["rarity"] not in bm.RARITIES or h["rarity"] == "legendary" or not bm.can_pair(a, b):
        return [] if cur >= best["gain"] * .95 else None
    dom, oth = (b, a) if h.get("dominantParentId") == ids[1] else (a, b)
    leg = power(bm.effect_mults(dom, oth, "legendary", bool(h.get("shiny")))) / base - 1
    if leg < best["gain"]:
        return None     # even fully fused it stays below what a new pair gives on average
    inv = ctx["setup"].inventory
    need = {i: ids.count(i) for i in ids}
    if not all(inv.get(i, 0) - reserved.get(i, 0) >= c for i, c in need.items()):
        miss = ", ".join(fm.FISH[i]["name"] for i, c in need.items() if inv.get(i, 0) - reserved.get(i, 0) < c)
        return [Goal(id=f"breeding:exp_fuse_fish:{h['id']}", category="Nest",
                     title=f"Nest: catch {miss} to FUSE your Expedition hybrid (instead of breeding a new one)",
                     detail=(f"Your Expedition hybrid ({a['name']} + {b['name']}, {h['rarity']}, +{cur:.0%} to bosses) reaches "
                             f"+{leg:.0%} once fused to legendary, more than a new pair's ~+{best['gain']:.0%}. Breeding a "
                             f"different pair would only replace it; the same pair merges into it."),
                     eta_s=None, action_now=False, check={"kind": "breeding_busy"}, extra={"penalty": 2})]
    cost = bm.MONETA[a["rarity"]] + bm.MONETA[b["rarity"]]
    odds = bm.odds_for(a, b)
    ev_pts = sum(q / 100 * bm.LINEAGE_PTS[r] for r, q in odds.items())
    nxt = bm.RARITIES[bm.RARITIES.index(h["rarity"]) + 1]
    nxt_g = power(bm.effect_mults(dom, oth, nxt, bool(h.get("shiny")))) / base - 1
    return [Goal(id=f"breeding:exp_fuse:{h['id']}:{bm.lineage_score(h)}", category="Nest",
                 title=f"Nest: breed {a['name']} + {b['name']} again and FUSE into your Expedition hybrid "
                       f"(lineage {h.get('lineagePoints', 0)}/100)",
                 detail=(f"Your Expedition hybrid is {h['rarity']} (+{cur:.0%} to bosses). The same pair merges into it: "
                         f"~{ev_pts:.0f} lineage points per breed, at 100 it becomes {nxt} (+{nxt_g:.0%}), up to +{leg:.0%} at "
                         f"legendary — more than starting a new pair (~+{best['gain']:.0%}), which would only replace it. "
                         f"Costs {fmt(cost)} Moneta (have {fmt(moneta)}). Odds: {_odds_txt(odds)}."),
                 progress=min(1, moneta / cost), eta_s=eta_for(ctx, "monetariaMoneta", cost, rates),
                 action_now=moneta >= cost, check={"kind": "breeding_busy"},
                 extra={"cost": cost, "currency": "monetariaMoneta", "bonus": 8})]


def _reserve_slot_goal(ctx: dict, st: dict) -> list[Goal]:
    """The 2nd hybrid slot opens at 1000 Aquarium resonance (aquarium points)."""
    aq = fm.aquarium_points(ctx["setup"])
    if st.get("reserveSlotUnlocked") or aq >= bm.RESERVE_SLOT_POINTS or not st.get("hybrids"):
        return []
    return [Goal(id="breeding:reserve-slot", category="Aquarium",
                 title=f"Reach {bm.RESERVE_SLOT_POINTS} Aquarium resonance for a 2nd hybrid slot ({aq}/{bm.RESERVE_SLOT_POINTS})",
                 detail=("Resonance is your Aquarium points: donate new species (common 1 … mythic 6, shiny counts double). "
                         "The 2nd slot lets you keep a hybrid with a different buff and switch which one is active; "
                         "only the active hybrid's buff counts."),
                 progress=aq / bm.RESERVE_SLOT_POINTS, eta_s=None, action_now=False,
                 check={"kind": "aq_points", "value": bm.RESERVE_SLOT_POINTS}, extra={"bonus": 3})]


def _pair_names(h: dict) -> str:
    return " + ".join(fm.name(str(h.get(k)).removesuffix("__shiny")) for k in ("parentAId", "parentBId"))


def _hybrid_weighted(h: dict) -> float:
    """Weighted worth of a hybrid over all its effects (same weights as pair ranking)."""
    return sum(bm.EFFECT_WEIGHT.get(e, .2) * (m - 1) for e, m in bm.hybrid_effects(h, fm.FISH).items())


LONG_SHOT_H = 100          # a fish that takes more hours of your own fishing than this (90% odds) is a long shot
FISH_FIRST_GAIN = 1.05     # catch better parents first only if the hybrid gets at least this much better


def _catchable_parents(ctx: dict, reserved: dict, types=None) -> list[dict]:
    """Breedable fish you have no spare copy of but can catch yourself without it being a long shot, as candidate rows
    with "hours" and "need" (copies to catch, on top of those kept for crafting). Fish no better than a spare one you
    own (same buff, value and rarity) are left out. types: only these breeding effects."""
    inv, own, out = ctx["setup"].inventory, {}, []
    spare = bm.candidates(ctx["save"], fm.FISH, reserved)
    for x in spare:
        own.setdefault(bm.beff(x["fish"])["type"], []).append((bm.beff(x["fish"])["value"], bm.TIER[x["fish"]["rarity"]]))
    have = {fm.base_id(x["id"]) for x in spare}
    for f in GD["fish"]:
        fid, e = f["id"], bm.beff(f)
        if fid in have or not e or e["type"] not in bm.BREEDABLE or (types and e["type"] not in types):
            continue
        if any(v >= e["value"] and t >= bm.TIER[f["rarity"]] for v, t in own.get(e["type"], [])):
            continue
        b, fl = _fish_setup(ctx, fid)
        if not b or (fl and floor_gate(ctx, fl)):
            continue
        need = max(1, reserved.get(fid, 0) + 1 - int(inv.get(fid, 0)))
        ht = hm_time(ctx, fid, b, need)
        if ht["h"] <= LONG_SHOT_H and (ht["owned"] or not ht["worth"]):     # else: wait for Hook Memory
            out.append({"id": fid, "fish": f, "count": 1, "hours": ht["h"], "need": need, "setup": b})
    return out


def _fish_first_goal(ctx: dict, reserved: dict, now: dict, pairs: list[dict], value, gain_txt, what: str,
                     note: str = "", extra: dict | None = None) -> Goal | None:
    """Catch better parents before breeding `now` (the best pair you own)? pairs: ranked with _catchable_parents in the
    pool; value(pair) -> strength. Takes the quickest pair within 5% of the strongest one that isn't a long shot."""
    miss = lambda p: [x for x in (p["a"], p["b"]) if x.get("hours") is not None]
    hours = lambda p: sum(x["hours"] for x in miss(p))
    better = [p for p in pairs if miss(p) and hours(p) <= LONG_SHOT_H and value(p) >= FISH_FIRST_GAIN * value(now)]
    if not better:
        return None
    top = max(value(p) for p in better)
    p = min((q for q in better if value(q) >= top / FISH_FIRST_GAIN), key=lambda q: (hours(q), -value(q)))
    catch = miss(p)
    label = lambda x: (f"{x['need']} " if x["need"] > 1 else "") + x["fish"]["name"]
    inv = ctx["setup"].inventory
    src = ". ".join(fish_source(ctx, x["id"], x["need"])[0] for x in catch)
    kept = [x for x in catch if reserved.get(x["id"], 0)]
    keep_txt = "".join(f" You have {int(inv.get(x['id'], 0))} {x['fish']['name']}, and {reserved[x['id']]} are kept for a "
                       f"rod/hook/lure you haven't crafted, so breeding needs one on top of those." for x in kept)
    return Goal(id="breeding:catch:" + ":".join(sorted((p["a"]["id"], p["b"]["id"]))), category="Nest",
                title=f"Nest: catch {_join_and([label(x) for x in catch])} first, then breed {what}{_pair_txt(p)} ({gain_txt(p)})",
                detail=(f"{note}A better hybrid than the best pair you own now ({_pair_txt(now)}, {gain_txt(now)}), for "
                        f"~{hours_txt(hours(p))} of fishing. {src}.{keep_txt} Then breed them for {fmt(p['moneta'])} Moneta; "
                        f"both fish are consumed. Odds: {_odds_txt(p['odds'])}. Don't want to fish? Breed {_pair_txt(now)} now."),
                progress=0, eta_s=hours(p) * 3600, action_now=False,
                check={"kind": "fish_at_least", "counts": {x["id"]: int(inv.get(x["id"], 0)) + x["need"] for x in catch}},
                extra={"gear": [gear_item(x["id"], x["setup"]) for x in catch], **(extra or {})})


def _expedition_hybrid_goal(ctx: dict, st: dict, reserved: dict, moneta: float, rates: dict) -> list[Goal]:
    """Spare hybrid slot -> breed an Expedition (Parrot) hybrid to switch to before boss pushes."""
    if parrot_done(ctx["save"]):
        return []
    save = ctx["save"]
    cap = bm.capacity(save, fm.aquarium_points(ctx["setup"]))
    if cap < 2:
        return []
    power = _parrot_power(ctx)
    pairs = bm.parrot_pairs(save, fm.FISH, power, reserved)
    if not pairs:
        return []
    p = pairs[0]
    hybrids = st.get("hybrids") or []
    have = [h for h in hybrids if bm.is_parrot_hybrid(h, fm.FISH)]
    base = power({})
    cur = max((power(bm.hybrid_effects(h, fm.FISH)) / base - 1 for h in have), default=0.0) if base > 0 else 0.0
    fuse = _expedition_fuse_goal(ctx, st, have, reserved, moneta, rates, power, base, p)
    if fuse is not None:
        return fuse     # re-breeding your Expedition hybrid's pair (merge) is worth more than a new pair, or it's maxed
    if have and cur >= p["gain"] * .95:
        return []   # the Expedition hybrid you keep is already as good as anything breedable
    a, b = p["a"]["fish"], p["b"]["fish"]
    beat = 1.0
    if have and base > 0:   # chance the rolled hybrid (rarity, dominant parent) beats the one you keep
        cur_pw = (1 + cur) * base
        beat = sum(.5 * q / 100 for d, o in ((a, b), (b, a)) for r, q in p["odds"].items()
                   if q and power(bm.effect_mults(d, o, r)) > cur_pw)
        if beat < .5:
            return []   # more likely than not you'd discard it: not worth the fish and Moneta
    likely = sorted((r for r, v in p["odds"].items() if v), key=lambda r: -p["odds"][r])[:2]
    hatch_txt = " / ".join(f"{r} {_h(bm.hatch_seconds(save, r))}" for r in likely)
    alts = "; ".join(f"{_pair_txt(q)} ~+{q['gain']:.0%}" for q in pairs[1:4])
    old_leg = any(bm.is_legacy(h, fm.FISH) for h in have)
    slot_txt = (f"Replaces your Expedition hybrid (+{cur:.0%}); {beat:.0%} chance the roll beats it (if not, Discard)."
                + (" That one is a same-buff hybrid, which can't be bred anymore, so replacing it is permanent."
                   if old_leg else "")
                if have else
                "Fills your empty 2nd hybrid slot." if len(hybrids) < cap else
                "Your slots are full: when it hatches the app says which one to replace (not your main hybrid).")
    slot_note = (f"It replaces your Expedition hybrid (+{cur:.0%})"
                 + (", a same-buff one that can't be bred anymore, so that's permanent." if old_leg else ".")
                 if have else slot_txt)
    boss_left = any(em.boss_clears(save).get(f, 0) == 0 for f in range(1, 10)) or fo.goal(save) == "expedition"
    why = ("Switch to it before a boss push and back after; only the active hybrid counts and switching is free. "
           if boss_left else
           "Optional: every Floor 1–9 boss is already beaten, so this only helps if you push Floor 10 or want faster "
           "Expedition kills — while it's active your main hybrid's buff is off. Skip it otherwise. ")
    more = _catchable_parents(ctx, reserved, bm.PARROT_COMBAT)
    first = _fish_first_goal(ctx, reserved, p, bm.parrot_pairs(save, fm.FISH, power, reserved, extra=more) if more else [],
                             lambda q: 1 + q["gain"], lambda q: f"bosses ~+{q['gain']:.0%}", "an Expedition hybrid, ",
                             why + slot_note + " ", {"bonus": 8} if boss_left else {"penalty": 4, "priority": -5})
    if first:
        if not boss_left:
            first.title += " — optional"
        return [first]
    return [Goal(id=f"breeding:expedition:{a['id']}:{b['id']}", category="Nest",
                 title=f"Nest: breed an Expedition hybrid, {_pair_txt(p)} (bosses ~+{p['gain']:.0%})"
                       + ("" if boss_left else " — optional"),
                 detail=(why +
                         f"{slot_txt} A hybrid gives both parents' buffs, e.g. {_mults_txt(p['mults_epic'])} at epic with "
                         f"{p['dom']['name']} as the dominant parent. ~+{p['gain']:.0%} on average, up to +{p['gain_leg']:.0%} once "
                         f"FUSED to legendary. Costs {fmt(p['moneta'])} Moneta (have {fmt(moneta)}), consumes both fish "
                         f"(fish still needed for rods/hooks/lures are kept aside). Odds: {_odds_txt(p['odds'])}; hatch {hatch_txt}."
                         + (f" Alternatives: {alts}." if alts else "")),
                 progress=min(1, moneta / p["moneta"]), eta_s=eta_for(ctx, "monetariaMoneta", p["moneta"], rates),
                 action_now=moneta >= p["moneta"] and boss_left, check={"kind": "breeding_busy"},
                 extra={"cost": p["moneta"], "currency": "monetariaMoneta",
                        **({"bonus": 8} if boss_left else {"penalty": 4, "priority": -5})})]


def roles(ctx: dict) -> "fo.Roles":
    """Buff and hybrid ranking per goal (focus_model), one per save."""
    if "_roles" not in ctx:
        ctx["_roles"] = fo.Roles(ctx["save"], ctx["setup"], _parrot_power(ctx) if (ctx["save"].get("parrot") or {}).get("unlocked") else None)
    return ctx["_roles"]


def _fish_id_name(i: str) -> str:
    return ("shiny " if i.endswith("__shiny") else "") + fm.name(fm.base_id(i))


ROLE_FOR = {"popcorn": "popcorn, feathers and seeds", "expedition": "boss fights", "portal": "Portal runs",
            "fishing": "fishing", "mine": "the Mine"}
ROLE_GAIN = {"popcorn": "popcorn, feather and seed buffs", "expedition": "boss health you can beat", "portal": "Portal runs",
             "fishing": "fishing (mostly fish per hour)", "mine": "Crow damage and ore"}


def _role_gain_txt(ctx: dict, role: str, g: float) -> str:
    if role == "portal":
        return f"+{g:.0%} " + ("move speed × pickup range" if roles(ctx).record else "Corrupted Feathers per hour")
    return f"+{g:.0%} {ROLE_GAIN[role]}"


def _role_hybrid_goal(ctx: dict, role: str, rates: dict) -> Goal | None:
    """Breed (or FUSE) a hybrid for one goal, when you have none that comes close to the best pair you could breed."""
    save, ro, inv = ctx["save"], roles(ctx), ctx["setup"].inventory
    reserved = _hook_reserve(ctx, bm.reserved_fish(save, GD))
    moneta = have_amount(ctx, "monetariaMoneta")
    h, g = ro.best_hybrid(role)
    free = len(ro.hybrids) < ro.slots
    pairs = ro.pairs(role, reserved)
    p = pairs[0] if pairs else None
    pre, an = "breeding:role:" + role, "an" if role == "expedition" else "a"
    switch = f"Only the active hybrid counts, and switching in the Nest is free: use it for {ROLE_FOR[role]} and switch back after. "
    if h and h["rarity"] in bm.RARITIES and h["rarity"] != "legendary" and not (p and p["gain"] > g):
        ids = [h["parentAId"], h["parentBId"]]                    # raise the one you keep
        a, b = (fm.FISH.get(fm.base_id(i)) for i in ids)
        if a and b and bm.can_pair(a, b) and all(inv.get(fm.base_id(i), 0) - reserved.get(fm.base_id(i), 0) >= 1 for i in ids):
            dom, oth = (b, a) if h.get("dominantParentId") == ids[1] else (a, b)
            leg = ro.hybrid_gain(role, bm.effect_mults(dom, oth, "legendary", bool(h.get("shiny"))))
            if leg > g * 1.05:
                cost = bm.MONETA[a["rarity"]] + bm.MONETA[b["rarity"]]
                return Goal(id=f"{pre}:fuse:{h['id']}:{bm.lineage_score(h)}", category="Nest",
                            title=f"Nest: breed {a['name']} + {b['name']} again and FUSE into your {fo.NAME[role]} hybrid "
                                  f"(lineage {h.get('lineagePoints') or 0}/100)",
                            detail=f"It's {h['rarity']} now ({_role_gain_txt(ctx, role, g)}); legendary gives {_role_gain_txt(ctx, role, leg)}. The same "
                                   f"pair adds lineage points, and 100 raise it one rarity. Costs {fmt(cost)} Moneta (have {fmt(moneta)}) "
                                   f"and one of each fish.",
                            progress=min(1, moneta / cost), eta_s=eta_for(ctx, "monetariaMoneta", cost, rates), action_now=moneta >= cost,
                            check={"kind": "breeding_busy"}, extra={"cost": cost, "currency": "monetariaMoneta", "bonus": 6})
        return None
    if not p or p["gain_leg"] < .03 or g >= fo.GOOD_ENOUGH * p["gain_leg"] or p["gain"] <= g:
        return None
    if not free and not [x for x in ro.hybrids if x is not h and not bm.is_legacy(x, fm.FISH)
                         and all(y["hybrid"] is not x for y in ro.assign().values())] and not (h and not bm.is_legacy(h, fm.FISH)):
        return None                                               # every slot holds a hybrid you need
    more = _catchable_parents(ctx, reserved, set(fo.FX[role]))
    slot = (f"You have a free hybrid slot ({len(ro.hybrids)}/{ro.slots} used). " if free else
            "Your slots are full; when it hatches the app says which hybrid to replace. ")
    first = _fish_first_goal(ctx, reserved, p, ro.pairs(role, reserved, more) if more else [], lambda q: 1 + q["rank"],
                             lambda q: _role_gain_txt(ctx, role, q["gain_leg"]) + " once legendary", f"{an} {fo.NAME[role]} hybrid, ",
                             slot + switch)
    if first:
        first.id = pre + first.id.removeprefix("breeding")
        return first
    a, b = p["a"]["fish"], p["b"]["fish"]
    alts = "; ".join(f"{_pair_txt(q)} ({_role_gain_txt(ctx, role, q['gain_leg'])} at legendary)" for q in pairs[1:3])
    return Goal(id=f"{pre}:start:{a['id']}:{b['id']}", category="Nest",
                title=f"Nest: breed {an} {fo.NAME[role]} hybrid, {_pair_txt(p)} (~{_role_gain_txt(ctx, role, p['gain'])})",
                detail=f"{slot}{switch}Fused to legendary it gives {_mults_txt(p['legendary_mults'])}, or {_role_gain_txt(ctx, role, p['gain_leg'])}. "
                       f"Costs {fmt(p['moneta'])} Moneta (have {fmt(moneta)}) and both fish; copies kept for crafting aren't used. "
                       f"Odds: {_odds_txt(p['odds'])}." + (f" Alternatives: {alts}." if alts else ""),
                progress=min(1, moneta / p["moneta"]), eta_s=eta_for(ctx, "monetariaMoneta", p["moneta"], rates),
                action_now=moneta >= p["moneta"], check={"kind": "breeding_busy"},
                extra={"cost": p["moneta"], "currency": "monetariaMoneta", "bonus": 6})


def _hybrid_overview(ctx: dict) -> list[Goal]:
    """Which hybrid you keep for which goal, and what's still missing (3+ slots, or a goal is selected)."""
    ro = roles(ctx)
    if not ro.hybrids or ro.slots < 3 and not ro.goal:
        return []
    want, rows, done = ro.order()[:ro.slots], [], 0
    reserved = _hook_reserve(ctx, bm.reserved_fish(ctx["save"], GD))
    for r in want:
        h, g = ro.best_hybrid(r)
        ps = ro.pairs(r, reserved)
        if h and (not ps or g >= fo.GOOD_ENOUGH * ps[0]["gain_leg"]):
            done += 1
            rows.append(f"{fo.NAME[r]}: {_pair_names(h)}, {h['rarity']} ({_mults_txt(bm.hybrid_effects(h, fm.FISH))})"
                        + (", active now" if h is ro.active else ""))
        elif ps:
            rows.append(f"{fo.NAME[r]}: missing, breed {_pair_txt(ps[0])}")
        else:
            rows.append(f"{fo.NAME[r]}: missing, and you don't own a pair for it yet")
    if done >= len(want):
        return []
    return [Goal(id=f"breeding:roles:{done}:{len(want)}", category="Nest", title=f"Nest: keep a hybrid for every goal ({done}/{len(want)})",
                 detail=f"You have {ro.slots} hybrid slots. Only the active hybrid counts, but switching is free, so one per goal covers "
                        "everything. " + ". ".join(rows) + ".",
                 progress=done / len(want), eta_s=None, check={"kind": "never"}, extra={"info": True, "priority": 5})]


def gen_breeding(ctx: dict, rates: dict) -> list[Goal]:
    """The main and Expedition hybrids (_gen_main_hybrids), then one hybrid per goal for the other slots; the selected goal's
    hybrid comes first. One breeding at a time: the incubator only takes one pair."""
    out = _gen_main_hybrids(ctx, rates)
    st = bm.state(ctx["save"])
    if not st.get("unlocked") or not breeding_ready(ctx):
        return out
    out += _hybrid_overview(ctx)
    if st.get("incubation"):
        return out
    ro = roles(ctx)
    busy = [g for g in out if g.id.startswith(("breeding:start", "breeding:lineage", "breeding:catch", "breeding:exp"))]
    if ro.goal and (g := _role_hybrid_goal(ctx, ro.goal, rates)):
        return [x for x in out if x not in busy] + [g]
    if parrot_done(ctx["save"]):
        busy = [g for g in busy if not g.id.startswith(PARROT_POWER_IDS)]
    if not busy and (ro.slots >= 3 or ro.goal):
        for r in ro.order()[:ro.slots]:
            if r != ro.goal and (g := _role_hybrid_goal(ctx, r, rates)):
                return out + [g]
    return out


def gen_focus(ctx: dict, rates: dict) -> list[Goal]:
    """The buff set for the selected goal, and better fish to catch for it. Without a selected goal only the set for Portal
    record attempts shows (it replaces the feather set once feathers have nothing left to buy)."""
    ro, out = roles(ctx), []
    role = ro.goal or ("portal" if ro.record else "")
    if not role or not ro.open(role):
        return out
    k = ro.kit(role)
    rec = role == "portal" and ro.record
    run = role == "portal"
    if k["gain"] > .05 and (k["eat"] or k["switch"]):
        do = (["eat " + ", ".join(_fish_id_name(i) for i in k["eat"])] if k["eat"] else []) + (
            [f"switch to your {_pair_names(k['hybrid'])} hybrid"] if k["switch"] else [])
        m = ro.mults(k["fish"], True)
        hy = bm.hybrid_effects(k["hybrid"], fm.FISH) if k["hybrid"] else {}
        sh = [i for i in k["eat"] if i.endswith("__shiny")]
        tot = {e: m.get(e, 1) * hy.get(e, 1) for e in {*m, *hy} if e in fo.FX[role]}
        out.append(Goal(
            id=f"focus:setup:{role}:" + ",".join(sorted(k["eat"])) + (":" + k["hybrid"]["id"] if k["switch"] else ""),
            category="Portal" if run else "Fishing" if role == "fishing" else "Nest",
            title=(("Right before a Portal II record attempt: " if rec else "Before a Portal run: ") if run else f"Set up for {fo.NAME[role]}: ") + " and ".join(do),
            detail=f"The best set you own for {ROLE_FOR[role]}: {', '.join(_fish_id_name(i) for i in k['fish']) or 'no fish'}"
                   + (f" with the {_pair_names(k['hybrid'])} hybrid" if k["hybrid"] else "") + f". Together: {_mults_txt(tot)}. "
                   + ("Only popcorn, move speed and pickup range work in the portals, at half their bonus. " if run else "")
                   + ("Your tree is finished, so this set is picked for survival time, not feathers. " if rec else "")
                   + (f"Eat the shin{'y' if len(sh) == 1 else 'ies'} only when you're ready to play: the ×3 boost lasts "
                      f"{fm.shiny_buff_duration_ms(ctx['setup']) / 3.6e6:.0f} h from eating. " if sh else "")
                   + "Eating uses up one of each fish; switching hybrids is free."
                   + (" Switch back afterwards." if run else ""),
            eta_s=0, action_now=True, check={"kind": "never"}, extra={"info": True, "bonus": 5}))
    if not ro.goal and not rec:
        return out

    def reach(i: str) -> dict | None:
        fid = fm.base_id(i)
        if i.endswith("__shiny"):
            b = fm.best_shiny_setup(ctx["setup"], ctx["save"], fid) if (fm.FISH[fid].get("type") != "expedition") else None
            return {"hours": b["best"]["hours"], "setup": b["best"]} if b else None
        b, fl = _fish_setup(ctx, fid)
        if not b or fl and floor_gate(ctx, fl):
            return None
        return {"hours": hm_time(ctx, fid, b, max(1, fm.reserved_count(ctx["setup"], fid) + 1 - int(ctx["setup"].inventory.get(fid, 0))))["h"], "setup": b}
    w = ro.wish(role, reach)
    if w:
        names = [_fish_id_name(i) for i in w["miss"]]
        out.append(Goal(
            id=f"focus:fish:{role}:" + ",".join(sorted(w["miss"])), category="Fishing",
            title=f"Catch {_join_and(names)} for a better {fo.NAME[role]} set ({_role_gain_txt(ctx, role, w['gain'])})",
            detail=f"Then eat {', '.join(_fish_id_name(i) for i in w['fish'])} for {ROLE_FOR[role]}. "
                   + "; ".join(f"{_fish_id_name(i)}: {gear_txt(x['setup'])}, ~{hours_txt(x['hours'])}" for i, x in w["miss"].items())
                   + ". Times are for 90% odds (shinies: the shiny hunt's estimate).",
            eta_s=w["hours"] * 3600, check={"kind": "bag_at_least", "counts": {i: ctx["setup"].shiny_inventory.get(fm.base_id(i), 0) + 1
                                            if i.endswith("__shiny") else int(ctx["setup"].inventory.get(i, 0)) + 1 for i in w["miss"]}},
            extra={"gear": [gear_item(fm.base_id(i), x["setup"], _fish_id_name(i)) for i, x in w["miss"].items()], "eta_bonus": 5}))
    return out


def apply_focus(ctx: dict, goals: list[Goal]) -> list[Goal]:
    """Drop buff suggestions that contradict the selected goal's set, and rank the goal's own steps first."""
    ro = roles(ctx)
    if ro.record or ro.goal == "portal":
        if any(g.id.startswith("focus:setup:portal") for g in goals) or ro.record:
            goals = [g for g in goals if g.id != "portal:buffs"]
    if ro.goal in ("popcorn", "expedition", "fishing"):
        goals = [g for g in goals if not g.id.startswith("fish:eat-reel:") and g.id != "portal:buffs"]
    if ro.goal:
        for g in goals:
            if g.id.startswith(("focus:", "breeding:role:" + ro.goal)):
                g.extra = {**(g.extra or {}), "value_bonus": (g.extra or {}).get("value_bonus", 0) + 40}
            elif g.category in fo.CATS[ro.goal] and not (g.extra or {}).get("held"):
                g.extra = {**(g.extra or {}), "value_bonus": (g.extra or {}).get("value_bonus", 0) + 25}
    return goals


def _gen_main_hybrids(ctx: dict, rates: dict) -> list[Goal]:
    """Nest fish breeding: unlock it, keep a hybrid incubating, raise the main hybrid's lineage, the Expedition hybrid."""
    save = ctx["save"]
    if not breeding_ready(ctx) or not save.get("nest"):
        return []
    st, out = bm.state(save), []
    twigs = have_amount(ctx, "twigs")
    reserved = _hook_reserve(ctx, bm.reserved_fish(save, GD))
    pairs = bm.best_pairs(save, fm.FISH, reserved=reserved)
    if not st.get("unlocked"):
        tr = rates.get("twigs") or 0
        eta = 0.0 if twigs >= bm.UNLOCK_TWIGS else ((bm.UNLOCK_TWIGS - twigs) / tr * 3600 if tr > 0 else None)
        teaser = ""
        if pairs:
            p = pairs[0]
            teaser = (f" Your best first hybrid: {_pair_txt(p)} -> permanent ~x{p['expected']:.2f} "
                      f"{bm.EFFECT_NAME.get(p['effect'], p['effect'])} (up to x{p['legendary']:.2f} after lineage fusing).")
        out.append(Goal(id="breeding:unlock", category="Nest", title="Nest: unlock Lineage Lake (fish breeding)",
                        detail=f"Costs {fmt(bm.UNLOCK_TWIGS)} twigs (have {fmt(twigs)}). Breeding two fish gives a "
                               f"PERMANENT version of their buff, stacking with your normal fish buffs. Other Nest "
                               f"twig upgrades are put on hold until this is bought." + teaser,
                        progress=min(1, twigs / bm.UNLOCK_TWIGS), eta_s=eta, action_now=twigs >= bm.UNLOCK_TWIGS,
                        check={"kind": "nest_flag", "path": ["fishBreeding", "unlocked"]},
                        extra={"cost": bm.UNLOCK_TWIGS, "currency": "twigs", "bonus": 15, "priority": 60, "eta_bonus": 30}))
        return out

    inc = st.get("incubation")
    act = bm.active_hybrid(save)
    if act:
        # an Expedition or Portal hybrid may be switched on right now: plan the main (economy) hybrid as the one that counts
        econ = [h for h in st.get("hybrids") or [] if not bm.is_parrot_hybrid(h, fm.FISH)]
        act = max(econ, key=lambda h: (_hybrid_weighted(h), h is act), default=act)
    act_val = bm.hybrid_value(act, fm.FISH) if act else None
    if inc:
        left = bm.incubation_left_s(save) or 0
        match = next((h for h in st.get("hybrids") or []
                      if sorted([h["parentAId"], h["parentBId"]]) == sorted([inc["parentAId"], inc["parentBId"]])), None)
        what = (f"FUSE it into your matching hybrid (+{bm.LINEAGE_PTS[inc['resultRarity']]} lineage points)" if match
                else "HATCH it")
        hid = f"breeding:claim:{inc['startedAt']}"
        decide = "" if match else _hybrid_slot_advice(ctx, st, act, act_val)
        out += _reserve_slot_goal(ctx, st)
        if decide:
            head = decide.split(":")[0]
            what = head[0].lower() + head[1:] + " when it hatches (" + decide.split(":", 1)[1].split(",")[0].strip() + ")"
        if left <= 0 and decide:
            wait = decide.startswith("Don't claim yet")
            out.append(Goal(id=hid, category="Nest",
                            title=(f"Nest: {inc['resultRarity']} hybrid ready — " + decide.split(":")[0].split(". ")[0]),
                            detail=decide + (f" ({inc['resultRarity']}{' SHINY' if inc.get('resultShiny') else ''} hybrid.)"),
                            progress=1, eta_s=0 if not wait else None, action_now=not wait,
                            check={"kind": "breeding_claimed", "startedAt": inc["startedAt"]},
                            extra={"bonus": 12} if not wait else {"held": "2nd slot first", "penalty": 2}))
            return out
        if left <= 0:
            out.append(Goal(id=hid, category="Nest", title=f"Nest: {'fuse' if match else 'hatch'} the {inc['resultRarity']} hybrid (ready)",
                            detail=f"The {inc['resultRarity']}{' SHINY' if inc.get('resultShiny') else ''} hybrid is ready. "
                                   f"{what}, then start the next breeding.",
                            progress=1, eta_s=0, action_now=True,
                            check={"kind": "breeding_claimed", "startedAt": inc["startedAt"]}, extra={"bonus": 12}))
        else:
            pa, pb = fm.FISH.get(inc["parentAId"], {}), fm.FISH.get(inc["parentBId"], {})
            out.append(Goal(id=hid, category="Nest", title=f"Nest: {inc['resultRarity']} hybrid forming ({_h(left)} left)",
                            detail=f"Every fish you catch with Birb cuts 1s (2s if it shares a biome with "
                                   f"{'/'.join(dict.fromkeys([pa.get('name', '?'), pb.get('name', '?')]))}, 5s if it's that species); "
                                   f"a shiny catch cuts 40% of the remaining time. Then {what}.",
                            progress=1 - left / max(1, (inc["hatchAt"] - inc["startedAt"]) / 1000), eta_s=left,
                            check={"kind": "breeding_claimed", "startedAt": inc["startedAt"]}))
        return out

    out += _reserve_slot_goal(ctx, st)
    moneta = have_amount(ctx, "monetariaMoneta")
    # raise the active hybrid's lineage if we can re-breed the same pair
    if act and act["rarity"] != "legendary":
        ids = [act["parentAId"], act["parentBId"]]
        inv = ctx["setup"].inventory
        need = {i: ids.count(i) for i in ids}
        if (all(inv.get(i, 0) - reserved.get(i, 0) >= c for i, c in need.items()) and ids[0] in fm.FISH
                and ids[1] in fm.FISH and bm.can_pair(fm.FISH[ids[0]], fm.FISH[ids[1]])):
            a, b = fm.FISH[ids[0]], fm.FISH[ids[1]]
            cost = bm.MONETA[a["rarity"]] + bm.MONETA[b["rarity"]]
            odds = bm.odds_for(a, b)
            ev_pts = sum(p / 100 * bm.LINEAGE_PTS[r] for r, p in odds.items())
            eff, cur = act_val if act_val else ("?", 1)
            nxt = bm.RARITIES[bm.RARITIES.index(act["rarity"]) + 1]
            dom, oth = (b, a) if act.get("dominantParentId") == ids[1] else (a, b)
            nxt_mult = bm.hybrid_mult(dom, oth, nxt, bool(act.get("shiny")))
            out.append(Goal(id=f"breeding:lineage:{act['id']}:{bm.lineage_score(act)}", category="Nest",
                            title=f"Nest: breed {a['name']} + {b['name']} again and FUSE (lineage {act.get('lineagePoints', 0)}/100)",
                            detail=f"Your active {act['rarity']} hybrid gives x{cur:.2f} {bm.EFFECT_NAME.get(eff, eff)}. Each "
                                   f"re-breed of the same pair adds ~{ev_pts:.0f} lineage points on average; at 100 it becomes "
                                   f"{nxt} (x{nxt_mult:.2f}). Costs {fmt(cost)} Moneta (have {fmt(moneta)}). Odds: {_odds_txt(odds)}.",
                            progress=min(1, moneta / cost), eta_s=eta_for(ctx, "monetariaMoneta", cost, rates),
                            action_now=moneta >= cost, check={"kind": "breeding_busy"},
                            extra={"cost": cost, "currency": "monetariaMoneta", "bonus": 8}))
            return out
    # start a (better) hybrid
    if not pairs:
        out.append(Goal(id="breeding:need_fish", category="Nest", title="Nest: catch two fish with different buff types to breed",
                        detail="Breeding needs two owned fish with different effects (both are consumed).", eta_s=None,
                        check={"kind": "breeding_busy"}))
        return out
    p = pairs[0]
    if act and bm.is_legacy(act, fm.FISH) and not bm.is_parrot_hybrid(act, fm.FISH):
        return out + _expedition_hybrid_goal(ctx, st, reserved, moneta, rates)  # legacy main hybrid: keep it
    if act and act_val and _hybrid_weighted(act) >= p["score"] * 0.98:
        return out + _expedition_hybrid_goal(ctx, st, reserved, moneta, rates)  # main hybrid is as good as it gets
    if act_val:
        cur_txt = (" It goes in a free hybrid slot." if len(st.get("hybrids") or []) < bm.capacity(save, fm.aquarium_points(ctx["setup"])) else
                   f" Replaces your main x{act_val[1]:.2f} {bm.EFFECT_NAME.get(act_val[0], act_val[0])} hybrid.")
    else:
        cur_txt = ""
    more = _catchable_parents(ctx, reserved)
    first = _fish_first_goal(ctx, reserved, p, bm.best_pairs(save, fm.FISH, None, reserved, more) if more else [],
                             lambda q: q["score"], lambda q: f"permanent ~{_mults_txt(q['mults'])}", "",
                             cur_txt.strip() + " " if cur_txt else "", {"bonus": 10})
    if first:
        return out + [first]
    alts = "; ".join(f"{_pair_txt(q)} ({_mults_txt(q['mults'])})" for q in pairs[1:4])
    likely = sorted((r for r, v in p["odds"].items() if v), key=lambda r: -p["odds"][r])[:2]
    hatch_txt = " / ".join(f"{r} {_h(bm.hatch_seconds(save, r))}" for r in likely)
    out.append(Goal(id=f"breeding:start:{p['a']['id']}:{p['b']['id']}", category="Nest",
                    title=f"Nest: breed {_pair_txt(p)} (permanent ~{_mults_txt(p['mults'])})",
                    detail=f"Expected (dominant parent is a coin flip): {_mults_txt(p['mults'])}; once FUSED to legendary with "
                           f"{p['dom']['name']} dominant: {_mults_txt(p['legendary_mults'])}. Parents must have different buffs "
                           f"(Dec 25 update), and the hybrid keeps both. Costs {fmt(p['moneta'])} Moneta (have {fmt(moneta)}), "
                           f"consumes both fish. Odds: {_odds_txt(p['odds'])}; hatch time {hatch_txt} (fishing with Birb speeds it up). "
                           f"You own enough for {p['breeds']} breeding(s) (fish still needed for rods/hooks/lures are kept aside).{cur_txt}"
                           + (f" Alternatives: {alts}." if alts else ""),
                    progress=min(1, moneta / p["moneta"]), eta_s=eta_for(ctx, "monetariaMoneta", p["moneta"], rates),
                    action_now=moneta >= p["moneta"], check={"kind": "breeding_busy"},
                    extra={"cost": p["moneta"], "currency": "monetariaMoneta", "bonus": 10}))
    return out


# ================================================================ desert
def is_desert(uid: str) -> bool:
    return uid.startswith("d_desert_") or uid.startswith("d_spirit_")


def _sun_cost(u: dict, lv: int) -> float | None:
    mx = u.get("maxLevel") or 1
    c = discounted(u, u["cost"]) if mx == 1 and u.get("cost") is not None else (level_cost(u, lv) if (u.get("baseCost") is not None or u.get("cost") is not None) else None)
    return None if c is None or c == math.inf else float(c)


def _gate_ok(ctx: dict, u: dict) -> bool:
    """True if only missing parent upgrades stand in the way (sunflower_lock_reason checks gates before parents)."""
    r = sunflower_lock_reason(ctx, u)
    if r is None:
        return True
    gates = ("not in any", "Desert tree", "needs Evolution", "needs mine", "needs nest", "Parrot rebirb", "at level 5")
    return not any(g in r for g in gates)


def _path(ctx: dict, uid: str, owned: set, memo: dict) -> list[str] | None:
    """Unowned upgrades to buy (in order, ending with uid) to reach uid. None = blocked."""
    # an owned node whose own chain was reset (e.g. a permanent node kept through Evolution) doesn't count as a
    # parent until its missing ancestors are re-bought (game isChainConnected)
    broken = uid in owned and not _chain_connected(ctx, uid, ctx.setdefault("_chain_memo", {}))
    if uid in owned and not broken:
        return []
    if uid in memo:
        return memo[uid]
    memo[uid] = None  # cycle guard
    u = UPG.get(uid)
    if not u or (not broken and (not _gate_ok(ctx, u) or _sun_cost(u, sun_level(ctx, uid)) is None)):
        return None
    parents = sun_parents(u)
    need_all = uid in (TREE.get("requiresAllParents") or []) or bool(u.get("extraParent"))
    pre: list[str] = []
    if parents:
        subs = [(_path(ctx, p, owned, memo), p) for p in parents]
        if need_all:
            if any(sp is None for sp, _ in subs):
                return None
            for sp, _ in subs:
                pre += [x for x in sp if x not in pre]
        else:
            ok = [sp for sp, _ in subs if sp is not None]
            if not ok:
                return None
            pre = min(ok, key=len)
    extra = (TREE.get("extraRequires") or {}).get(uid)   # game Wt(): must also be owned (e.g. Golden Echo → Golden Ascension)
    if extra and sun_level(ctx, extra) < 1:
        sp = _path(ctx, extra, owned, memo)
        if sp is None:
            return None
        pre += [x for x in sp if x not in pre]
    memo[uid] = pre + ([] if broken else [uid])
    return memo[uid]


def _desert_weights(save: dict) -> dict:
    boss_left = not em.archivist_defeated(save)
    # with Golden Cascade, popcorn IS your feather income (payout and cascade scale 1:1 with it)
    return {"gp_passive": 1.5, "gp": .9, "popcorn": 1.6 if rbm.has_cascade(save) else 1.0, "seeds": .8, "feathers": .7, "desert_popcorn": .35, "parrot_sp": .5,
            "parrot_dmg": .6 if boss_left else .3, "parrot_hp": .5 if boss_left else .25, "parrot_speed": .4,
            "expedition": .3, "gp_spend": .45, "unlock": 0}


def desert_plan(ctx: dict, rates: dict) -> dict:
    """Rank every reachable Desert upgrade by (weighted log gain over its whole path) / (hours of income to afford it)."""
    save = ctx["save"]
    if sun_level(ctx, "d_unlock_desert_tree") < 1:
        return {"paths": [], "frontier": []}
    st0 = dm.DesertState.from_save(save)
    owned = {u["id"] for u in GD["upgrades"] if is_desert(u["id"]) and sun_level(ctx, u["id"]) >= 1}
    w = _desert_weights(save)
    memo: dict = {}
    paths = []
    for u in GD["upgrades"]:
        uid = u["id"]
        if not is_desert(uid):
            continue
        lv = sun_level(ctx, uid)
        if lv >= (u.get("maxLevel") or 1):
            continue
        steps = _path(ctx, uid, owned, memo) if lv == 0 else ([uid] if _gate_ok(ctx, u) and sunflower_unlocked(ctx, u) else None)
        if not steps:
            continue
        st, value, need, effs = st0, 0.0, {}, []
        for sid in steps:
            su = UPG[sid]
            slv = int(st.sun.get(sid) or 0)
            eff, note = dm.effects(st, sid)
            effs.append((sid, eff, note))
            value += sum(w.get(k, 0) * math.log(m) for k, m in eff.items() if m > 0) + (0.08 if "unlock" in eff else 0)
            c = _sun_cost(su, slv)
            cc = su["costCurrency"]
            need[cc] = max(need.get(cc, 0), c) if cc == "sunflowerSeeds" and free_seeds(ctx) else need.get(cc, 0) + c
            st = st.with_(sid)
        hours = 0.0
        for cur, amt in need.items():
            have = have_amount(ctx, cur)
            if have >= amt:
                continue
            r = rate_of(ctx, cur, rates)
            hours = max(hours, (amt - have) / r if r > 0 else math.inf)
        if value <= 0:
            continue
        paths.append({"target": uid, "steps": steps, "effs": effs, "value": value, "need": need, "hours": hours,
                      "score": value / (hours + 0.1) if hours != math.inf else 0.0})
    paths.sort(key=lambda p: -p["score"])
    frontier: dict[str, dict] = {}
    for p in paths:
        f = p["steps"][0]
        if f not in frontier or p["score"] > frontier[f]["best"]["score"]:
            frontier.setdefault(f, {})["best"] = p
    return {"paths": paths, "frontier": sorted(frontier.items(), key=lambda kv: -kv[1]["best"]["score"]), "state": st0}


def _need_txt(need: dict) -> str:
    return " + ".join(f"{fmt(v)} {fm.name(k) if k in fm.FISH else CURRENCY_NAMES.get(k, k)}" for k, v in need.items())


def gp_sinks(ctx: dict, rates: dict, plan: dict) -> list[dict]:
    """Every Golden Popcorn purchase you can make now, with payback time for those that raise Golden Popcorn income."""
    save, st = ctx["save"], plan.get("state") or dm.DesertState.from_save(ctx["save"])
    gp_rate = rate_of(ctx, "goldenPopcorn", rates)
    out = []

    def add(name, cost, eff, note, gid):
        m = eff.get("gp", 1)
        pay = cost / (gp_rate * (m - 1)) if gp_rate > 0 and m > 1.0005 else None
        out.append({"id": gid, "name": name, "cost": cost, "effect": dm.effect_txt(eff, note), "gp_mult": m, "payback_h": pay})
    for u in GD["upgrades"]:
        if not is_desert(u["id"]) or u.get("costCurrency") != "goldenPopcorn":
            continue
        lv = sun_level(ctx, u["id"])
        if lv >= (u.get("maxLevel") or 1) or not sunflower_unlocked(ctx, u):
            continue
        c = _sun_cost(u, lv)
        if c is None:
            continue
        eff, note = dm.effects(st, u["id"])
        add(u["name"].title() + (f" lvl {lv + 1}" if (u.get("maxLevel") or 1) > 1 else ""), c, eff, note, u["id"])
    gpv = LVL.get("p_golden_popcorn_value")
    lv = int(ctx["lvl"].get("p_golden_popcorn_value") or 0)
    if gpv and lv < (gpv.get("maxLevel") or 999):
        to = max(2, lv + 1)              # levels 0 and 1 both give 1 per drop, so from 0 buy two levels at once
        nxt = dm.DesertState(**{**st.__dict__, "gp_value_lvl": to})
        add(f"Golden Popcorn Value lvl {to}" if to == lv + 1 else f"Golden Popcorn Value lvl {lv + 1}-{to}",
            sum(level_cost(gpv, l) for l in range(lv, to)),
            {"gp": nxt.gp_per_collect() / max(st.gp_per_collect(), 1e-12)}, "", "p_golden_popcorn_value")
        out[-1]["levels"] = to - lv
    silo = LVL.get("p_auric_silo")
    if silo and sun_level(ctx, "d_desert_auric_blueprints") >= 1:
        lv = int(ctx["lvl"].get("p_auric_silo") or 0)
        add(f"Auric Silo lvl {lv + 1}", level_cost(silo, lv), {"unlock": 1}, "+2 popcorn cap (small)", "p_auric_silo")
    n = nm.Nest.from_save(save) if save.get("nest") else None
    for key, (name, cur, cost, desc) in nm.NATURE.items():
        if cur == "goldenPopcorn" and n is not None and not ((save.get("nest") or {}).get("nature") or {}).get(key):
            add(f"Nest shop: {name}", cost, {"unlock": 1}, desc, f"nest:{key}")
    out.sort(key=lambda x: (x["payback_h"] is None, x["payback_h"] or 0, x["cost"]))
    return out


DAVE = "d_desert_collared_dove"


def _sim_state(c: dict) -> "dm.DesertState":
    st = dm.DesertState.from_save(c["save"])
    return dm.DesertState(**{**st.__dict__, "sun": dict(c["sun"]),
                             "gp_value_lvl": int(c["lvl"].get("p_golden_popcorn_value") or 1),
                             "gp_mult_lvl": int(c["lvl"].get(GPM) or 0)})


GPM = "pr_golden_popcorn_mult"          # Rebirb shop GOLDEN POPCORN MULT (feathers), opened by Gilded Catalyst
GPM_UNLOCK = "d_desert_golden_popcorn_mult_unlock"


def gpm_mult(lv: int) -> int:
    return 2 ** max(0, lv - 1)          # game effectSrc: level 1 = x1 (unlock step), then x2 per level


def _gpv_rebuild_cost(lv: int) -> float:
    u = LVL.get("p_golden_popcorn_value")
    return sum(level_cost(u, l) for l in range(0, lv)) if u else 0.0


def _road_copy(S: dict) -> dict:
    c = S["c"]
    return {**S, "c": {**c, "sun": dict(c["sun"]), "lvl": dict(c["lvl"]), "res": dict(c["res"])}, "steps": list(S["steps"])}


def _road_rebirb(S: dict) -> None:
    """Apply a popcorn Rebirb to a road state: feathers + bigger cascade, popcorn 0, Golden Popcorn Value wiped."""
    x = S["k"] * S["popcorn"]
    lv = int(S["c"]["lvl"].get("p_golden_popcorn_value") or 0)
    S["fe"] += x
    S["best"] = max(S["best"], x)
    S["popcorn"] = 0.0
    S["k"], S["gilded"] = S["k"] / S.get("gilded", 1.0), 1.0      # a Rebirb uses up the Gilded Flight charges
    for k_ in RESET_ON_REBIRB_GP:
        S["c"]["lvl"][k_] = 0
    S["steps"].append({"id": "rebirb", "name": "Rebirb (popcorn)", "cost": 0, "currency": "popcorn", "at_h": S["t"],
                       "booster": False, "payout": x, "gpv_lost": lv,
                       "why": f"+{fmt(x)} feathers, Golden Cascade → {fmt(rbm.cascade_per_h(S['best']))}/h; wipes Golden "
                              f"Popcorn Value lvl {lv} ({fmt(_gpv_rebuild_cost(lv))} Golden Popcorn to rebuy)"})


def _road_run(S: dict, allow_rebirb: bool, max_steps: int = 80) -> dict:
    """Greedy road to Dave from state S (mutated). Before each step it buys a Golden Popcorn booster instead if that
    shortens the whole trip, buys Golden Popcorn Mult levels as soon as feathers allow, and (if allowed) Rebirbs when a
    look-ahead says the feathers are worth wiping Golden Popcorn Value for."""
    c = S["c"]
    owned = lambda: {u["id"] for u in GD["upgrades"] if is_desert(u["id"]) and sun_level(c, u["id"]) >= 1}

    def gp_cost(ids):
        return sum(_sun_cost(UPG[i], sun_level(c, i)) or 0 for i in ids if UPG[i].get("costCurrency") == "goldenPopcorn")

    def advance(dt):
        S["t"] += dt
        S["fe"] += (rbm.cascade_per_h(S["best"]) + S["fe_other"]) * dt
        S["popcorn"] += S["pc_rate"] * _sim_state(c).popcorn_mult() / S.get("pm0", 1.0) * dt   # Sandstorm Harvest x2

    for _ in range(max_steps):
        path = _path(c, DAVE, owned(), {})
        if not path:
            break
        st = _sim_state(c)
        rate = S["r0"] * st.gp_per_collect() / S["g0"]
        S["final_rate"] = rate
        # 1. Golden Popcorn Mult (feathers) as soon as affordable
        t_f = math.inf
        L = int(c["lvl"].get(GPM) or 0)
        if int(c["sun"].get(GPM_UNLOCK) or 0) >= 1 and GPM in LVL and L < (LVL[GPM].get("maxLevel") or 7):
            fcost = level_cost(LVL[GPM], L)
            if S["fe"] >= fcost:
                S["fe"] -= fcost
                c["lvl"][GPM] = L + 1
                S["steps"].append({"id": GPM, "name": f"Golden Popcorn Mult lvl {L + 1}", "cost": fcost,
                                   "currency": "goldenFeathers", "at_h": S["t"], "booster": True,
                                   "why": "unlock step (x1)" if L == 0 else f"x{gpm_mult(L)} → x{gpm_mult(L + 1)} Golden Popcorn, paid in feathers"})
                continue
            fr = rbm.cascade_per_h(S["best"]) + S["fe_other"]
            t_f = (fcost - S["fe"]) / fr if fr > 0 else math.inf
        # 2. Rebirb? Second pass: at the times the first pass chose. First pass: look ahead both ways.
        planned = S.get("rebirb_at")
        if planned and S["t"] >= planned[0] - 1e-9:
            planned.pop(0)
            _road_rebirb(S)
            continue
        if allow_rebirb and planned is None and S["k"] > 0 and S["k"] * S["popcorn"] > S["best"] * 1.5 and S["k"] * S["popcorn"] >= S["next_eval"] \
                and S["evals"] < 8:
            S["evals"] += 1
            no, yes = _road_copy(S), _road_copy(S)
            _road_rebirb(yes)
            t_no, t_yes = _road_run(no, False)["t"], _road_run(yes, False)["t"]
            if t_yes < t_no * 0.98:
                _road_rebirb(S)
                S["next_eval"] = 0.0
                continue
            S["next_eval"] = S["k"] * S["popcorn"] * 1.5       # re-check once the payout has grown 50%
        # 3. Golden Popcorn boosters vs the next path step
        rest = max(0.0, gp_cost(path) - S["gp"]) / rate if rate > 0 else math.inf
        pick, best_t = None, rest
        if rate > 0:
            cands = list(gp_sinks(c, {"goldenPopcorn_active": rate}, {"state": st}))
            own, memo = owned(), {}
            for u in GD["upgrades"]:
                uid = u["id"]
                if not is_desert(uid) or uid in own or uid in path:
                    continue
                bp = _path(c, uid, own, memo)
                if not bp or len(bp) < 2 or any(UPG[i].get("costCurrency") != "goldenPopcorn" for i in bp):
                    continue
                s2, m = st, 1.0
                for i in bp:
                    m *= dm.effects(s2, i)[0].get("gp", 1)
                    s2 = s2.with_(i)
                if m > 1.0005:
                    cands.append({"id": bp[0], "name": UPG[bp[0]]["name"].title(), "cost": gp_cost(bp), "gp_mult": m,
                                  "effect": f"toward {u['name'].title()} (x{m:.2f} Golden Popcorn over {len(bp)} buys)",
                                  "first_cost": _sun_cost(UPG[bp[0]], sun_level(c, bp[0])) or 0})
            t_wipe = (planned[0] - S["t"]) if planned else math.inf
            for x in cands:
                if x["gp_mult"] <= 1.0005 or x["id"] in path:
                    continue
                if x["id"] in RESET_ON_REBIRB_GP and t_wipe < math.inf and                         x["cost"] / (rate * (x["gp_mult"] - 1)) > t_wipe:
                    continue                             # wouldn't pay back before the next Rebirb wipes it
                wait = max(0.0, x["cost"] - S["gp"]) / rate
                left = max(0.0, S["gp"] - x["cost"])
                total = wait + max(0.0, gp_cost(path) - left) / (rate * x["gp_mult"])
                if total < best_t * 0.999:
                    pick, best_t = x, total
        if pick:
            sid, cost, cur, name, why = pick["id"], pick.get("first_cost", pick["cost"]), "goldenPopcorn", pick["name"], pick["effect"]
        else:
            sid = path[0]
            u = UPG[sid]
            cost, cur = _sun_cost(u, sun_level(c, sid)) or 0, u["costCurrency"]
            name, why = u["name"].title(), ("unlocks Dave" if sid == DAVE else "on the path to Dave")
        if cur == "goldenPopcorn":
            wait = max(0.0, cost - S["gp"]) / rate if rate > 0 else math.inf
        elif cur == "sunflowerSeeds":
            short = max(0.0, cost - have_amount(c, cur))
            wait = short / S["seed_rate"] if S["seed_rate"] > 0 else (math.inf if short > 0 else 0)
        else:
            wait = 0 if have_amount(c, cur) >= cost else math.inf
        t_rb = (planned[0] - S["t"]) if planned else math.inf
        if min(t_f, t_rb) < wait:                        # a Golden Popcorn Mult level / planned Rebirb comes first
            dt = min(t_f, t_rb)
            S["gp"] += rate * dt
            advance(dt)
            continue
        if wait == math.inf:
            S["steps"].append({"id": sid, "name": name, "cost": cost, "currency": cur, "why": why, "at_h": math.inf})
            S["t"] = math.inf
            break
        if cur == "goldenPopcorn":
            S["gp"] = max(0.0, S["gp"] - cost) if S["gp"] >= cost else 0.0
        else:
            if cur == "sunflowerSeeds" and not free_seeds(c):
                c["res"][cur] = max(0.0, have_amount(c, cur) - cost)
            S["gp"] += rate * wait                       # you keep farming while waiting on seeds
        advance(wait)
        pmul = dm.effects(st, sid)[0].get("popcorn", 1) if sid in UPG else 1
        if pmul > 1.0005:
            why += (f"; also x{pmul:g} ALL popcorn for good (field too) → x{pmul:g} Rebirb payouts and Golden Cascade "
                    f"feathers" if S["k"] > 0 else f"; also x{pmul:g} all popcorn")
        S["steps"].append({"id": sid, "name": name, "cost": cost, "currency": cur, "why": why, "at_h": S["t"],
                           "booster": pick is not None, "popcorn_mult": pmul})
        if sid == "p_golden_popcorn_value":
            c["lvl"][sid] = int(c["lvl"].get(sid) or 0) + ((pick or {}).get("levels") or 1)
        else:
            c["sun"][sid] = int(c["sun"].get(sid) or 0) + 1
    return S


def dave_plan(ctx: dict, rates: dict) -> dict | None:
    """Fastest route (hours of manual Desert farming) to Dave, the only thing that collects Desert popcorn for you.
    Popcorn Rebirbs are part of the plan: they fund Golden Popcorn Mult (feathers) but wipe Golden Popcorn Value."""
    if not gp_manual(ctx) or sun_level(ctx, "d_unlock_desert_tree") < 1:
        return None
    c = {**ctx, "sun": dict(ctx["sun"]), "lvl": dict(ctx["lvl"]), "res": dict(ctx["res"])}
    own0 = {u["id"] for u in GD["upgrades"] if is_desert(u["id"]) and sun_level(c, u["id"]) >= 1}
    path0 = _path(c, DAVE, own0, {})
    if not path0:
        return {"blocked": True}
    r0 = rate_of(ctx, "goldenPopcorn", rates)
    save = ctx["save"]
    casc = rbm.has_cascade(save)
    best = rbm.best(save) if casc else 0.0
    measured_fe = rates.get("goldenFeathers") or 0
    S = {"c": c, "t": 0.0, "gp": have_amount(ctx, "goldenPopcorn"), "fe": have_amount(ctx, "goldenFeathers"),
         "best": best, "fe_other": max(0.0, measured_fe - rbm.cascade_per_h(best)) if casc else measured_fe,
         "popcorn": num((save.get("resources") or {}).get("popcorn")), "pc_rate": rates.get("popcorn") or 0,
         "k": rbm.payout_per_popcorn(save) if casc else 0.0, "gilded": rbm.gilded_flight_mult(save), "r0": r0,
         "g0": dm.DesertState.from_save(save).gp_per_collect() or 1e-12,
         "pm0": dm.DesertState.from_save(save).popcorn_mult(), "seed_rate": rates.get("sunflowerSeeds") or 0,
         "steps": [], "final_rate": r0, "next_eval": 0.0, "evals": 0}
    gp_path = sum(_sun_cost(UPG[i], sun_level(c, i)) or 0 for i in path0 if UPG[i].get("costCurrency") == "goldenPopcorn")
    baseline = max(0.0, gp_path - S["gp"]) / r0 if r0 > 0 else None
    S0 = _road_copy(S)
    S = _road_run(S, allow_rebirb=casc)
    times = [x["at_h"] for x in S["steps"] if x["id"] == "rebirb"]
    if times:   # second pass: same Rebirb times, but skip Golden Popcorn Value levels a Rebirb would wipe unpaid
        S2 = _road_run({**S0, "rebirb_at": list(times)}, allow_rebirb=False)
        if S2["t"] <= S["t"] * 1.001:
            S = S2
    return {"blocked": False, "steps": S["steps"], "hours": S["t"] if r0 > 0 else None, "baseline": baseline,
            "final_rate": S["final_rate"], "rate_now": r0, "path_now": path0}


RESET_ON_REBIRB_GP = ("p_golden_popcorn_value", "p_auric_silo")   # P tree, paid in Golden Popcorn


def rebirb_info(ctx: dict, rates: dict) -> dict | None:
    """Popcorn Rebirb advice (cached in ctx). Only when Golden Cascade is owned: then the best payout is your income."""
    if "_rebirb" not in ctx:
        save = ctx["save"]
        ctx["_rebirb"] = rbm.advice(save, rates.get("popcorn") or 0) if rbm.has_cascade(save) else None
    return ctx["_rebirb"]


def road_rebirb(ctx: dict) -> dict | None:
    """While Golden Popcorn is manual: when the road to Dave wants the next Rebirb ({'at_h', 'payout'}), or
    {'at_h': None} if it never Rebirbs before Dave. None when there's no road."""
    dp = ctx.get("_dave")
    if not dp or dp.get("blocked") or not dp.get("steps"):
        return None
    x = next((x for x in dp["steps"] if x["id"] == "rebirb"), None)
    return {"at_h": x["at_h"], "payout": x.get("payout"), "gpv_lost": x.get("gpv_lost")} if x else {"at_h": None}


def rebirb_due(ctx: dict, rates: dict) -> bool:
    a = rebirb_info(ctx, rates)
    if not a:
        return False
    rr = road_rebirb(ctx)
    if rr is not None:
        return rr["at_h"] is not None and rr["at_h"] <= 1 / 60
    return a["due"]


def gen_cascade(ctx: dict, rates: dict) -> list[Goal]:
    a = rebirb_info(ctx, rates)
    if not a:
        return []
    rr = road_rebirb(ctx)
    gpv_now = int(ctx["lvl"].get("p_golden_popcorn_value") or 0)
    if rr is not None and rr.get("gpv_lost") is not None:
        gpv_now = int(rr["gpv_lost"])          # the level you'll have when the road's Rebirb happens
    gp_rate = rate_of(ctx, "goldenPopcorn", rates)
    rebuild = _gpv_rebuild_cost(gpv_now)
    cost_txt = (f" It wipes Golden Popcorn Value (lvl {gpv_now} by then): {fmt(rebuild)} Golden Popcorn to rebuy"
                + (f" (~{_h(rebuild / gp_rate * 3600)} of Desert farming at today's rate; less once the new Golden "
                   f"Popcorn Mult levels kick in)" if gp_rate > 0 else "") + "." if gpv_now > 1 else "")
    if rr is not None and rr["at_h"] is not None and rr["at_h"] > 1 / 60:
        # the road wants to Rebirb later: say when, instead of the generic e x best rule
        rc = int(ctx["save"].get("rebirthCount") or 0)
        return [Goal(id=f"rebirb:road:{rc + 1}", category="Feathers",
                     title=f"Next Rebirb in ~{_h(rr['at_h'] * 3600)} of Desert farming (payout then ~{fmt(rr['payout'])} feathers)",
                     detail=(f"Planned by the road to Dave: at that point the extra feathers (Golden Popcorn Mult levels) "
                             f"are worth more than the Golden Popcorn Value levels the Rebirb wipes. Payout now "
                             f"{fmt(a['payout'])} ({a['ratio']:.1f}x your best {fmt(a['best'])}). Keep saving popcorn "
                             f"until then." + cost_txt),
                     progress=min(1, a["payout"] / rr["payout"]) if rr["payout"] else 0, eta_s=rr["at_h"] * 3600,
                     action_now=False, check={"kind": "path_at_least", "path": ["rebirthCount"], "value": rc + 1},
                     extra={"eta_bonus": 20})]
    if rr is not None and rr["at_h"] is None and a["due"]:
        rc = int(ctx["save"].get("rebirthCount") or 0)
        return [Goal(id=f"rebirb:hold:{rc + 1}", category="Feathers",
                     title=f"Hold the Rebirb until Dave (payout {fmt(a['payout'])}, {a['ratio']:.1f}x best)",
                     detail=("The road to Dave is faster without another Rebirb: rebuying Golden Popcorn Value costs more "
                             "Desert time than the feathers save." + cost_txt + " After Dave, Rebirb at about e x best as usual."),
                     eta_s=None, action_now=False, check={"kind": "path_at_least", "path": ["rebirthCount"], "value": rc + 1},
                     extra={"info": True, "priority": 10})]
    save = ctx["save"]
    rc = int(save.get("rebirthCount") or 0)
    gpv = int(ctx["lvl"].get("p_golden_popcorn_value") or 0)
    resets = ("Rebirb sets popcorn to 0 and wipes the P-tree upgrades"
              + (f", including Golden Popcorn Value (lvl {gpv}; its early levels are cheap to rebuy)" if gpv > 1 else "")
              + ". Golden Popcorn, feathers and the Rebirb shop are kept.")
    how = (f"Payout = popcorn ÷ 1000 × your multipliers = {fmt(a['k'])} feathers per popcorn; Golden Cascade pays 0.1%/s of "
           f"your BEST payout ({fmt(a['best'])}) = {fmt(a['cascade_now'])} feathers/h now. "
           + (f"Includes the x{rbm.ROOM_MULT:g} multiplayer room bonus: be in that room when you Rebirb."
              if save.get(rbm.IN_ROOM_KEY) else
              f"Join a public multiplayer room (or one with 2+ players) before you Rebirb: it pays x{rbm.ROOM_MULT:g} "
              f"({fmt(a['payout'] * rbm.ROOM_MULT)} feathers now), and the higher payout also raises your best for good. "
              f"In one already? Turn on Multiplayer at the top of the page."))
    check = {"kind": "path_at_least", "path": ["rebirthCount"], "value": rc + 1}
    if a["due"] or rebirb_due(ctx, rates):
        return [Goal(id=f"rebirb:cascade:{rc + 1}", category="Feathers",
                     title=f"Rebirb now: {fmt(a['payout'])} feathers ({a['ratio']:.1f}x your best) — Golden Cascade "
                           f"{fmt(a['cascade_now'])}/h → {fmt(a['cascade_after'])}/h",
                     detail=f"{how} Your saved popcorn ({fmt(a['popcorn'])}) is past the e x best point "
                            f"({fmt(a['target'])} feathers), where Rebirbing grows your best fastest. Waiting longer pays a "
                            f"bit more per run, but the higher cascade starts later. Don't spend popcorn first: every "
                            f"popcorn is worth {fmt(a['k'])} feathers now and {fmt(a['k'] * 3.6)} feathers/h of cascade. "
                            + resets + cost_txt,
                     eta_s=0, action_now=True, check=check, extra={"bonus": 35, "info": True})]
    eta = a["hours"] * 3600 if a["hours"] is not None else None
    return [Goal(id=f"rebirb:save:{rc + 1}", category="Feathers",
                 title=f"Save popcorn for Golden Cascade: Rebirb at {fmt(a['target'])} feathers payout "
                       f"(now {fmt(a['payout'])}, {a['ratio']:.1f}x best)",
                 detail=f"{how} Rebirbing below your best adds no cascade, and the best grows fastest if you Rebirb at "
                        f"about e (2.7) x best: {fmt(a['need_popcorn'])} popcorn. Every popcorn you spend before then "
                        f"pushes the Rebirb back. " + resets,
                 progress=min(1, a["payout"] / a["target"]), eta_s=eta, action_now=False, check=check,
                 extra={"eta_bonus": 20})]


def silo_owned(save: dict) -> bool:
    return bool((((save.get("nest") or {}).get("cultivation") or {}).get("specialUpgrades") or {}).get("grainSilo"))


def silo_twigs(save: dict) -> float:
    """Twigs that count for Grain Silo (game getGrainSiloMultiplier): held + Cooperation-invested + Interior-invested
    + twig-paid Nature items."""
    n = save.get("nest") or {}
    res = n.get("resources") or {}
    if "twigsPeak" in res:   # Dec 25 build (maps mt): max(held, peak) — spending twigs no longer lowers it
        return max(num(res.get("twigs")), num(res.get("twigsPeak")))
    t = num(res.get("twigs")) + num((n.get("cooperation") or {}).get("investedTwigs"))         + num((n.get("interior") or {}).get("investedTwigs"))
    for key, (_, cur, cost, _) in nm.NATURE.items():
        if cur == "twigs" and (n.get("nature") or {}).get(key):
            t += cost
    return t


def peak_silo(save: dict) -> bool:
    """Since the Dec 25 build Grain Silo uses peak twigs (nest.resources.twigsPeak)."""
    return "twigsPeak" in ((save.get("nest") or {}).get("resources") or {})


def silo_mult(t: float) -> float:
    return 1 + 3.7 * math.log10(max(0.0, t) / 5e4 + 1)


def gen_silo(ctx: dict, rates: dict) -> list[Goal]:
    save = ctx["save"]
    if not silo_owned(save):
        return []
    t, r = silo_twigs(save), rates.get("twigs") or 0
    m, m1 = silo_mult(t), silo_mult(t + r)
    if peak_silo(save):
        return [Goal(id="nest:silo:peak", category="Nest",
                     title=f"Grain Silo x{m:.2f} popcorn & seeds (from your peak twigs)",
                     detail=f"Grain Silo multiplies popcorn AND seed gains by 1 + 3.7 x log10(twigs/50K + 1), using the most "
                            f"twigs you've ever held ({fmt(t)}). Spending twigs doesn't lower it, so twig purchases are free "
                            f"as far as the Silo goes; it only grows when you hold more than that peak.",
                     eta_s=None, action_now=False, check={"kind": "never"}, extra={"info": True, "priority": 12})]
    return [Goal(id="nest:silo:hold", category="Nest",
                 title=f"Hold your twigs: Grain Silo x{m:.2f} popcorn & seeds now"
                       + (f", x{m1:.2f} after 1 h of not spending" if r > 0 else ""),
                 detail=f"Grain Silo multiplies popcorn AND seed gains by 1 + 3.7 x log10(twigs/50K + 1), counting the "
                        f"twigs you hold ({fmt(t)}) plus twigs put into Cooperation, Interior and twig Nature items. "
                        f"Spending twigs on anything else lowers it. A twig-income upgrade of +g% beats holding only once "
                        f"you hold cost / ln(1+g) twigs; Nest goals below that are marked 'hold twigs'.",
                 eta_s=None, action_now=False, check={"kind": "never"}, extra={"info": True, "priority": 12})]


def apply_twig_budget(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Grain Silo: held twigs multiply popcorn & seeds, so a twig purchase must beat holding."""
    save = ctx["save"]
    rate = rates.get("twigs") or 0
    if rate and (peak_silo(save) or not silo_owned(save)) and cpm.Carpentry(save).legacy():
        for g in goals:             # slow Nest shop buys lose to Precision Cutting while Legacy projects are open
            ex = g.extra or {}
            if not g.id.startswith("nest:") or goal_currency(g) != "twigs" or not ex.get("cost") or not ex.get("twig_gain"):
                continue
            h = ex["cost"] / (ex["twig_gain"] * rate)
            if h > cpm.LEGACY_PAYBACK_H:
                g.detail = (f"Skip this for now: it takes ~{_h(h * 3600)} to earn its twigs back. They do more in Precision Cutting, "
                            "for Legacy projects. ") + g.detail
                g.extra = {**ex, "held": "hold twigs", "penalty": 35}
                g.action_now, g.eta_s = False, None
                g.title += " (hold twigs)"
        return goals
    if not silo_owned(save) or peak_silo(save):
        return goals
    t, rate = silo_twigs(save), rates.get("twigs") or 0
    nature = {f"nest:{k}" for k in nm.NATURE}
    for g in goals:
        ex = g.extra or {}
        if goal_currency(g) != "twigs" or not ex.get("cost") or g.id.rsplit(":", 1)[0] in nature or g.id.startswith("nest:silo")                 or ex.get("held") == "locked":
            continue
        c, gain = ex["cost"], ex.get("twig_gain") or 0
        m, m2 = silo_mult(t), silo_mult(max(0.0, t - c))
        need = c / math.log1p(gain) if gain > 0 else math.inf
        loss = f"Grain Silo x{m:.2f} → x{m2:.2f} (popcorn & seeds −{(1 - m2 / m) * 100:.0f}%)" if c <= t else             f"Grain Silo x{m:.2f} → x1.00 once you can afford it (popcorn & seeds −{(1 - 1 / m) * 100:.0f}%)"
        if t >= need:
            g.detail += f" Worth it even with Grain Silo: spending costs {loss}, but +{gain * 100:.1f}% twig income wins at your {fmt(t)} twigs."
            continue
        pg = ex.get("prod_gain") or 0
        if pg and c <= t and (1 + pg) * m2 > m:
            g.detail += (f" Worth it even with Grain Silo: spending costs {loss} until the twigs refill, "
                         f"but +{pg * 100:.0f}% is permanent.")
            continue
        eta = (need - t) / rate * 3600 if rate > 0 and need != math.inf else None
        g.detail = (f"Hold your twigs instead: buying this costs {loss} until you re-earn {fmt(c)} twigs"
                    + (f" (~{_h(c / rate * 3600)})" if rate > 0 else "") + ". "
                    + (f"Its +{gain * 100:.1f}% twig income only beats holding once you hold {fmt(need)} twigs"
                       + (f" (~{_h(eta)} at your twig income)" if eta else "") + ". " if gain > 0 else
                       "It doesn't raise twig income, so only buy it if you need what it unlocks. ") + g.detail)
        g.extra = {**ex, "held": "hold twigs", "penalty": 35}
        g.action_now = False
        g.eta_s = eta
        g.title += " (hold twigs)"
    return goals


def goal_currency(g: "Goal") -> str | None:
    cur = (g.extra or {}).get("currency")
    if cur:
        return cur
    cid = (g.check or {}).get("id")
    if (g.check or {}).get("kind") == "lvl_level" and cid in LVL:
        return LVL[cid].get("costCurrency")
    if (g.check or {}).get("kind") == "sun_level" and cid in UPG:
        return UPG[cid].get("costCurrency")
    return None


def hours_to_rebirb(ctx: dict, rates: dict) -> float | None:
    """Hours until the next planned popcorn Rebirb (road to Dave's plan, else the e x best rule)."""
    rr = road_rebirb(ctx)
    if rr is not None and rr.get("at_h") is not None:
        return max(0.0, rr["at_h"])
    a = rebirb_info(ctx, rates)
    return a.get("hours") if a else None


def _popcorn_value_test(ctx: dict, rates: dict, a: dict, g: "Goal") -> None:
    """Popcorn Value lvl L -> L+1 multiplies popcorn by (L+1)/L, i.e. +R/L popcorn per hour, and a Rebirb wipes it.
    A level only helps the payout if it earns back its cost before the Rebirb: cost <= R * T / L."""
    u, L = LVL["p_value"], max(1, int(ctx["lvl"].get("p_value") or 0))
    R, T = rates.get("popcorn") or 0, hours_to_rebirb(ctx, rates)
    if R <= 0 or T is None:
        return
    earn = R * T / L                          # popcorn one more level earns before the Rebirb
    have = have_amount(ctx, "popcorn")
    n = spent = 0
    while n < 500:
        c = level_cost(u, L + n)
        if c > earn or spent + c > have:
            break
        spent += c
        n += 1
    c0 = level_cost(u, L)
    payback = c0 * L / R                      # hours for the next level to earn back its cost
    t_txt = _h(T * 3600)
    if n >= 1:
        g.title = f"Popcorn Value → lvl {L + n}" + buy_n(n)
        g.detail += (f" Each level adds +{100 / L:.2f}% popcorn; the next one pays back in ~{_h(payback * 3600)}, before "
                     f"your next Rebirb in ~{t_txt}. Stop at lvl {L + n}: beyond that, levels cost more than they earn "
                     f"before the Rebirb wipes them.")
        g.check = {**g.check, "level": L + n}
        return
    g.detail = (f"Hold your popcorn for the Rebirb payout: the next level costs {fmt(c0)} popcorn for +{100 / L:.2f}% popcorn, "
                f"which takes ~{_h(payback * 3600)} to earn back, but your next Rebirb (in ~{t_txt}) wipes it first. "
                f"Buying it would cut the payout by ~{fmt(c0 * a['k'])} feathers. Rebuy Popcorn Value right after the "
                f"Rebirb, when it's cheap again. " + g.detail)
    g.extra = {**(g.extra or {}), "held": "after Rebirb", "penalty": 35}
    g.action_now = False
    g.title += " (after Rebirb)"


# ---------------------------------------------------------------- upgrade value & held-resource multipliers
STREAM_LABEL = {"popcorn": "popcorn & Rebirb feathers", "seeds": "seeds", "gp": "Golden Popcorn", "parrot_sp": "Parrot SP",
                "feathers": "Golden Feathers"}


def levelled_gain(ctx: dict, uid: str, lv_from: int, lv_to: int) -> dict[str, float]:
    """Income multipliers per stream from levelling uid lv_from -> lv_to (only upgrades with a known effect)."""
    save = ctx["save"]
    if lv_to <= lv_from:
        return {}
    if uid == "s_more_popcorn":
        f = lambda e: 1 + .2 * max(0, e - 1)
        return {"popcorn": f(lv_to) / f(lv_from)}
    if uid in ("s_more_seeds", "p_value"):
        return {"seeds" if uid == "s_more_seeds" else "popcorn": lv_to / max(1, lv_from)}
    if uid == "s_more_feathers":            # adds to the Rebirb payout multiplier (= popcorn-equivalent with cascade)
        up = save.get("upgrades") or {}
        a = rbm.payout_per_popcorn({**save, "upgrades": {**up, uid: lv_from}})
        b = rbm.payout_per_popcorn({**save, "upgrades": {**up, uid: lv_to}})
        return {"popcorn": b / a} if a > 0 else {}
    if uid == "p_golden_popcorn_value":
        st0 = dm.DesertState.from_save(save)
        a = dm.DesertState(**{**st0.__dict__, "gp_value_lvl": max(1, lv_from)}).gp_per_collect()
        b = dm.DesertState(**{**st0.__dict__, "gp_value_lvl": max(1, lv_to)}).gp_per_collect()
        return {"gp": b / a} if a > 0 else {}
    if uid == GPM:
        return {"gp": gpm_mult(lv_to) / gpm_mult(lv_from)}
    if uid == "p_auric_silo":                # cap only matters while the field is full: count a quarter of it
        a, b = popcorn_cap(ctx, lv_from), popcorn_cap(ctx, lv_to)
        return {"popcorn": 1 + 0.25 * (b / a - 1)} if a > 0 and b > a else {}
    return {}


# Non-Desert Sunflower upgrades with a flat multiplier (game calculateMultiplier / seed & feather code)
SUN_GAIN = {"d_butter_hose": {"popcorn": 1.5}, "d_kernel_polish": {"popcorn": 2.0}}


def gain_value(ctx: dict, gain: dict[str, float]) -> float:
    """Weighted doublings: popcorn x2 (with cascade) ~1.6, seeds x2 ~0.8, Golden Popcorn x2 ~0.9 (x1.5 while manual)."""
    w = dict(_desert_weights(ctx["save"]))
    if gp_manual(ctx):
        w["gp"] = w.get("gp", .9) * 1.5
    return sum(w.get(k, 0.5) * math.log2(m) for k, m in gain.items() if m > 0)


def gain_txt(gain: dict[str, float]) -> str:
    return ", ".join(f"x{m:.3g} {STREAM_LABEL.get(k, k)}" if m >= 1.01 else f"+{(m - 1) * 100:.2f}% {STREAM_LABEL.get(k, k)}"
                     for k, m in gain.items() if m > 1.00001)


def held_mults(ctx: dict) -> dict[str, list]:
    """currency -> [(name, stream, M(held))]: owned effects where the *amount you hold* multiplies an income."""
    save, out = ctx["save"], {}
    st = dm.DesertState.from_save(save)
    spend_seeds = not free_seeds(ctx)
    # Seed Synergy isn't here: since the Dec 25 patch it reads your highest Seed balance this evolution (game
    # seedBalancePeak / resources.sunflowerSeedsPeak), so spending Seeds doesn't lower it
    if spend_seeds and st.has("d_desert_popcorn_spawn_rate"):
        out.setdefault("sunflowerSeeds", []).append(("Dune Bloom", "gp", lambda h: dm.dune_bloom_mult(max(0, h))))
    if sun_level(ctx, "d_seed_multiplier") >= 1:      # game getSeedFertilizerMultiplier: Vi(feathers, 2e4, .8)
        out.setdefault("goldenFeathers", []).append(("Seed Multiplier", "seeds", lambda h: 1 + .8 * math.log10(1 + max(0, h) / 2e4)))
    if sun_level(ctx, "d_golden_butter") >= 1:
        out.setdefault("goldenFeathers", []).append(("Golden Butter", "popcorn", lambda h: 1 + .5 * math.log10(max(0, h) + 1)))
    if st.has("d_desert_feathered_harvest"):
        out.setdefault("goldenFeathers", []).append(("Feathered Harvest", "gp", lambda h: dm.feathered_harvest_mult(max(0, h))))
    return out


def held_loss(ctx: dict, cur: str, held: float, cost: float) -> tuple[dict[str, float], str]:
    """Multiplier lost per stream by spending cost out of held (as M(held - cost) / M(held), <= 1), plus text."""
    loss, parts = {}, []
    for name, stream, M in held_mults(ctx).get(cur, []):
        a, b = M(held), M(held - cost)
        if a > 0 and b < a * 0.995:
            loss[stream] = loss.get(stream, 1.0) * b / a
            parts.append(f"{name} x{a:.2f} → x{b:.2f}")
    return loss, ", ".join(parts)


def _held_plan(ctx: dict, cur: str, uids: list[str]) -> dict[str, int]:
    """Greedy over levelled upgrades sharing one held currency: buy the level with the best value per cost while its
    value beats the extra held-multiplier loss. Returns levels to buy per uid."""
    held = have_amount(ctx, cur)
    lv = {u: int(ctx["lvl"].get(u) or 0) for u in uids}
    n = {u: 0 for u in uids}
    spent = 0.0
    for _ in range(300):
        best = None
        for u in uids:
            L = lv[u] + n[u]
            if L >= (LVL[u].get("maxLevel") or 10 ** 9):
                continue
            c = level_cost(LVL[u], L)
            if not c or spent + c > held:
                continue
            step = 1
            gv = gain_value(ctx, levelled_gain(ctx, u, L, L + 1))
            if gv <= 0 and L + 2 <= (LVL[u].get("maxLevel") or 10 ** 9):   # x1 unlock step (e.g. Golden Popcorn Mult
                c2 = level_cost(LVL[u], L + 1)                            # lvl 1): judge it with the next level
                if c2 and spent + c + c2 <= held:
                    step, c = 2, c + c2
                    gv = gain_value(ctx, levelled_gain(ctx, u, L, L + 2))
            l0, l1 = held_loss(ctx, cur, held, spent)[0], held_loss(ctx, cur, held, spent + c)[0]
            marg = gain_value(ctx, l0) - gain_value(ctx, l1)        # value lost by this extra spend (>= 0)
            if gv > marg and (best is None or gv / c > best[0]):
                best = (gv / c, u, c, step)
        if not best:
            break
        n[best[1]] += best[3]
        spent += best[2]
    return n


def held_dip(ctx: dict, cur: str, held: float, cost: float, rate_h: float) -> str:
    """Temporary cost of spending `cost` while income refills it: per stream, the average loss over the refill time
    (multiplier with vs without the purchase at each moment). '' if negligible."""
    if rate_h <= 0 or cost <= 0:
        return ""
    T = cost / rate_h
    parts = []
    for name, stream, M in held_mults(ctx).get(cur, []):
        n, lost = 40, 0.0
        for i in range(n):
            t = (i + .5) / n * T
            lost += 1 - M(held - cost + rate_h * t) / M(held + rate_h * t)
        avg, now = lost / n, 1 - M(held - cost) / M(held)
        if now > 0.005:
            parts.append(f"{STREAM_LABEL.get(stream, stream)} −{now * 100:.1f}% right after, ~−{avg * 100:.1f}% on average")
    return (f"{'; '.join(parts)} for the ~{_h(T * 3600)} it takes to re-earn them") if parts else ""


def apply_held_budget(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Seeds / feathers you hold multiply income (Dune Bloom, Golden Butter, ...). A purchase must gain more than
    spending costs, compared like the Grain Silo: value(gain) >= value(lost multiplier). Levelled upgrades sharing a
    currency are planned together (best value per cost first); others with no known gain just say what spending costs."""
    hm = held_mults(ctx)
    if not hm:
        return goals
    skip = ("rebirb:", "plan:", "desert:dave:", "parrot:", "exp:")
    lv_goals: dict[str, list[Goal]] = {}
    for g in goals:
        ck, cur = g.check or {}, goal_currency(g)
        if cur in hm and not g.id.startswith(skip) and ck.get("kind") == "lvl_level" and ck.get("id") in LVL                 and levelled_gain(ctx, ck["id"], 0, 1) is not None:
            lv_goals.setdefault(cur, []).append(g)
    for cur, gl in lv_goals.items():
        held, rate = have_amount(ctx, cur), rates.get(cur) or 0
        word = "seeds" if cur == "sunflowerSeeds" else "feathers"
        plan = _held_plan(ctx, cur, [g.check["id"] for g in gl])
        total = sum(sum(level_cost(LVL[g.check["id"]], int(ctx["lvl"].get(g.check["id"]) or 0) + j)
                        for j in range(plan[g.check["id"]])) for g in gl)
        for g in gl:
            uid = g.check["id"]
            lv = int(ctx["lvl"].get(uid) or 0)
            k = plan[uid]
            c0 = level_cost(LVL[uid], lv)
            gain1 = levelled_gain(ctx, uid, lv, lv + 1)
            nxt = 1
            if gain1 is not None and gain_value(ctx, gain1) <= 0 and lv + 2 <= (LVL[uid].get("maxLevel") or 10 ** 9):
                c1 = level_cost(LVL[uid], lv + 1)       # x1 unlock step: the value is in the level after it
                if c1:
                    nxt, c0, gain1 = 2, c0 + c1, levelled_gain(ctx, uid, lv, lv + 2)
            if k >= 1:
                gall = levelled_gain(ctx, uid, lv, lv + k)
                pre = g.title.split(":")[0] + ": " if g.title.startswith(("Rebirb shop:", "Nest shop:")) else ""
                g.extra = {**(g.extra or {}), "cost": sum(level_cost(LVL[uid], lv + j) for j in range(k))}
                g.title = pre + f"{LVL[uid]['name'].title()} → lvl {lv + k}" + buy_n(k) + (f" ({gain_txt(gall)})" if gain_txt(gall) else "")
                g.check = {**g.check, "level": lv + k}
                _, lt = held_loss(ctx, cur, held, total)
                dip = held_dip(ctx, cur, held, total, rate)
                at_max = lv + k >= (LVL[uid].get("maxLevel") or 10 ** 9)
                if lt:
                    g.detail += (f" Worth it even though spending lowers {lt} (all {word} purchases together)"
                                 + (f": {dip}" if dip else "") + "."
                                 + ("" if at_max else f" Levels past lvl {lv + k} are better held."))
                elif not at_max:
                    g.detail += f" Levels past lvl {lv + k} are better held."
                continue
            if not gain1:
                continue
            # how much you must hold before the next level beats holding
            ok = lambda h: gain_value(ctx, gain1) >= -gain_value(ctx, held_loss(ctx, cur, h, c0)[0])
            if held >= c0 and ok(held):     # affordable and spending costs less than it gains: nothing to hold for
                continue
            lo, hi = held, max(held * 2, c0 * 2)
            while not ok(hi) and hi < held * 1e12 + c0 * 1e6:
                hi *= 2
            for _ in range(60):
                mid = (lo + hi) / 2
                lo, hi = (lo, mid) if ok(mid) else (mid, hi)
            if hi <= c0 * 1.05 and c0 > held:      # holding barely more than the price is enough: just "afford it"
                dip = held_dip(ctx, cur, c0, c0, rate)
                if dip:
                    g.detail += f" Spending it all briefly lowers what your held {word} multiply: {dip}."
                continue
            loss1, ltxt = held_loss(ctx, cur, held, min(c0, held))
            eta = (hi - held) / rate * 3600 if rate > 0 else None
            lost = 1 - min(loss1.values()) if loss1 else 0
            g.detail = (f"Hold your {CURRENCY_NAMES.get(cur, cur)} instead: the next level gives {gain_txt(gain1) or 'little'}, "
                        f"but spending {fmt(c0)} drops {ltxt or 'your held multipliers'} (−{lost * 100:.0f}% while it refills"
                        + (f", ~{_h(c0 / rate * 3600)}" if rate > 0 else "") + "). "
                        f"It beats holding once you hold {fmt(hi)}" + (f" (~{_h(eta)})" if eta else "") + ". " + g.detail)
            g.extra = {**(g.extra or {}), "held": "hold " + word, "penalty": 35}
            g.action_now, g.eta_s = False, eta
            g.title = f"{LVL[uid]['name'].title()} → lvl {lv + nxt} (hold {word})"
    for g in goals:
        cur = goal_currency(g)
        if cur not in hm or g.id.startswith(skip) or (g.extra or {}).get("not_spent") or any(g is x for gl in lv_goals.values() for x in gl):
            continue
        cost = (g.extra or {}).get("cost")
        if not cost:
            continue
        held, rate = have_amount(ctx, cur), rates.get(cur) or 0
        _, ltxt = held_loss(ctx, cur, held, min(cost, held))
        if ltxt:
            g.detail += (f" Spending it lowers {ltxt} until the {CURRENCY_NAMES.get(cur, cur)} refill"
                         + (f" (~{_h(min(cost, held) / rate * 3600)})" if rate > 0 else "") + ".")
    return goals


def apply_value(ctx: dict, goals: list[Goal]) -> list[Goal]:
    """Give every upgrade with a known income effect a value bonus (15 per weighted doubling, max 45) and say the gain."""
    for g in goals:
        ex = g.extra or {}
        if "value" in ex or g.id.startswith(("desert:", "exp:", "rebirb:", "plan:", "parrot:")):
            continue
        ck = g.check or {}
        uid = ck.get("id")
        gain = {}
        if ck.get("kind") == "lvl_level" and uid in LVL:
            gain = levelled_gain(ctx, uid, int(ctx["lvl"].get(uid) or 0), int(ck.get("level") or 0))
        elif ck.get("kind") == "sun_level" and uid in SUN_GAIN:
            gain = SUN_GAIN[uid]
        if not gain:
            continue
        v = gain_value(ctx, gain)
        g.extra = {**ex, "value": v, "value_bonus": min(45.0, 15 * v), "gain": gain}
        t = gain_txt(gain)
        if t and t not in g.title:
            g.detail = f"Gain: {t}. " + g.detail
    return goals


# ---------------------------------------------------------------- Trophy Bonus (heaviest fish ever -> popcorn)
WEIGHT_RANGE = {"coastal": (.1, 2), "reef": (.2, 3), "freshwater": (.15, 2.5), "river": (.2, 4), "ocean": (.5, 50),
                "creature": (.05, 5), "exotic_reef": (.3, 4), "spirit": (.01, 1), "cosmic": (.1, 3), "mechanical": (1, 20),
                "crab": (.1, 5), "abyssal": (.3, 15)}
WEIGHT_RARITY = {"common": 1, "uncommon": 1.5, "rare": 2.5, "epic": 4, "legendary": 8, "mythic": 12}
# game generateFishWeight roll buckets: (probability, A, p, m)
WEIGHT_BUCKETS = [(.7, .1, .5, 1.6), (.2, .35, .7, 1.2), (.07, .6, .85, 1.05), (.025, .8, .95, .9), (.0045, .92, 1, .8),
                  (.0005, 1, 1.2, .7)]


def trophy_mult(w: float) -> float:
    return 1 + 3 * math.log10(1 + max(0.0, w))


def _weight_rs(f: dict, tier: int, master: bool) -> tuple[float, float]:
    lo, hi = WEIGHT_RANGE.get(f.get("type") or "coastal", (.1, 2))
    k = WEIGHT_RARITY.get(f.get("rarity"), 1)
    r, s = lo * k, hi * k
    top = max(x["tier"] for x in fm.ROD.values())
    c = ((tier + 1) / (top + 1)) ** .9
    d = r + (s - r) * c
    r *= .6 + .4 * c
    s = d
    if master:
        r, s = r * 1.25, s * 1.25
    return r, s


def p_heavier(f: dict, tier: int, master: bool, w: float) -> float:
    """P(one catch of f weighs more than w kg) under the game's weight roll (non-shiny)."""
    r, s = _weight_rs(f, tier, master)
    if w >= 1.2 * s:
        return 0.0
    g = s - r
    ft = (w - r) / g if w <= s else w / s
    tot = 0.0
    for pr, A, p, m in WEIGHT_BUCKETS:
        x = (ft - A) / (p - A)
        tot += pr * (1.0 if x <= 0 else 0.0 if x >= 1 else 1 - x ** (1 / m))
    return tot


def gen_trophy(ctx: dict, rates: dict) -> list[Goal]:
    """Trophy Bonus: popcorn x(1 + 3 log10(1 + heaviest fish kg)). Which fish to target for a heavier record."""
    save = ctx["save"]
    if sun_level(ctx, "d_trophy_bonus") < 1:
        return []
    recs = save.get("fishWeightRecords") or []
    w0 = max((float(x.get("weightKg") or 0) for x in recs), default=0.0)
    s: fm.Setup = ctx["setup"]
    best = None
    for fid, f in fm.FISH.items():
        lo, hi = WEIGHT_RANGE.get(f.get("type") or "coastal", (.1, 2))
        if hi * WEIGHT_RARITY.get(f.get("rarity"), 1) * 1.25 * 1.2 <= w0:
            continue
        try:
            bs = fm.best_setup_for(s, fid)
        except Exception:
            continue
        if not bs or not bs[0].get("per_hour"):
            continue
        b = bs[0]
        tier = fm.ROD.get(b.get("rod"), {}).get("tier", 0)
        lm = b.get("lure") == "lure_master"
        ph = p_heavier(f, tier, lm, w0)
        if ph <= 0:
            continue
        # expected trophy gain given a new record (numeric over the tail)
        r_, s_ = _weight_rs(f, tier, lm)
        ws = [w0 + (1.2 * s_ - w0) * i / 40 for i in range(41)]
        ps = [p_heavier(f, tier, lm, x) for x in ws]
        eg = sum((ps[i] - ps[i + 1]) * trophy_mult((ws[i] + ws[i + 1]) / 2) for i in range(40)) / ph
        rate = b["per_hour"] * ph
        val = rate * math.log(eg / trophy_mult(w0))
        if best is None or val > best["val"]:
            best = {"fid": fid, "b": b, "rate": rate, "eg": eg, "max": 1.2 * s_, "val": val, "ph": ph}
    if not best:
        return []
    t0, gain = trophy_mult(w0), best["eg"] / trophy_mult(w0)
    eta = 3600 / best["rate"]
    return [Goal(id=f"fish:trophy:{w0:g}", category="Fishing",
                 title=f"Trophy Bonus: catch a heavier fish than {w0:g} kg — target {fm.name(best['fid'])} "
                       f"(popcorn x{t0:.2f} → ~x{best['eg']:.2f})",
                 detail=f"Trophy Bonus multiplies ALL popcorn by 1 + 3·log10(1 + your heaviest fish in kg); that's x{t0:.2f} now. "
                        f"{fm.name(best['fid'])} can weigh up to ~{best['max']:.0f} kg with {gear_txt(best['b'])}; "
                        f"{best['ph'] * 100:.2f}% of its catches beat your record, so expect a new record in ~{_h(eta)} of "
                        f"fishing it, worth ~{(gain - 1) * 100:.0f}% more popcorn (and Rebirb feathers)."
                        + ("" if best["b"].get("lure") == "lure_master" else " The Master Lure adds x1.25 to fish weight."),
                 eta_s=eta, check={"kind": "never"},
                 extra={"info": True, "value": gain_value(ctx, {"popcorn": gain}),
                        "value_bonus": min(45.0, 15 * gain_value(ctx, {"popcorn": gain}))})]


# ================================================================ Dave (after he's bought)
INSTINCT_TXT = {"gilded": "Gilded (x{m:.2f} Golden Popcorn on every drop, yours too)",
                "scavenger": "Travel (x{m:.2f} Dave speed)",
                "sweep": "Forage (x{m:.2f} pickups per peck, bigger forage size)"}
INSTINCT_NAME = {"gilded": "Gilded", "scavenger": "Travel", "sweep": "Forage"}   # game rebirbGilded/Scavenger/Sweep labels


def gen_dave_care(ctx: dict, rates: dict) -> list[Goal]:
    """Dave's instinct points, Rebirbs and Seed Training."""
    save = ctx["save"]
    d = dvm.Dave.from_save(save)
    if not d.owned:
        return []
    out: list[Goal] = []
    best, gains = dvm.best_instinct(d)
    pick_txt = INSTINCT_TXT[best].format(m=gains[best])
    others = ", ".join(f"{INSTINCT_NAME[k]} x{v:.2f}" for k, v in gains.items() if k != best)
    why = (f"Gilded is certain: it multiplies every Golden Popcorn drop (Dave's and yours). Travel/Forage only speed up "
           f"Dave's own pickups, and only while he (not the spawn rate) is the limit. Points can be refunded and respent "
           f"for free in Dave's menu. Other options now: {others}.")
    gp_val = lambda m: gain_value(ctx, {"gp": m})
    # 1. unspent instinct points
    if d.unspent > 0:
        out.append(Goal(id=f"dave:spend:{d.rebirbs}:{d.unspent}", category="Desert",
                        title=f"Dave: spend {d.unspent} Rebirb point{'s' if d.unspent > 1 else ''} on {pick_txt}",
                        detail=why, eta_s=0, action_now=True, check={"kind": "dave_unspent_at_most", "value": 0},
                        extra={"bonus": 25, "value_bonus": min(45.0, 15 * gp_val(gains[best]) * dvm.CONFIDENCE[best])}))
    # 2. Rebirb / level to 100
    nm_ = d.next_milestone()
    ms_txt = f" Next milestone: {nm_[1]} at {nm_[0]} Rebirbs ({nm_[2]})." if nm_ else ""
    if d.rebirbs < dvm.MAX_REBIRBS:
        lv_now, lv_after = d.level_mult(), d.level_mult(d.level - dvm.REBIRB_LEVEL)
        common = (f"Rebirb keeps the levels above 100 and gives +1 instinct point (best now: {pick_txt}). It also "
                  f"speeds up Desert popcorn spawning (x{d.spawn_mult():.2f} → x{d.spawn_mult(d.rebirbs + 1):.2f}).{ms_txt} "
                  f"Rebirb as soon as Dave hits 100: you only lose his cheapest 100 levels (levels past 100 cost "
                  f"40·(100 + k²) XP each), and the level bonus (+1% Golden Popcorn per level) comes back as he re-levels.")
        if d.can_rebirb():
            out.append(Goal(id=f"dave:rebirb:{d.rebirbs + 1}", category="Desert",
                            title=f"Rebirb Dave now (#{d.rebirbs + 1}) and put the point in {INSTINCT_NAME[best]}",
                            detail=f"Level {d.level} ≥ 100. Level bonus x{lv_now:.2f} → x{lv_after:.2f} for now. " + common
                                   + ("" if d.auto_rebirb else f" Tip: turn on Dave's auto-Rebirb with the {INSTINCT_NAME[best]} "
                                                               f"instinct so this happens on its own."),
                            eta_s=0, action_now=True, check={"kind": "dave_rebirbs_at_least", "value": d.rebirbs + 1},
                            extra={"bonus": 22}))
        else:
            need = d.xp_to_rebirb()
            r = rates.get("davexp") or 0
            eta = need / r * 3600 if r > 0 else None
            out.append(Goal(id=f"dave:level:{d.rebirbs + 1}", category="Desert",
                            title=f"Dave → level 100 for Rebirb #{d.rebirbs + 1} (lvl {d.level} now, +1 instinct point)",
                            detail=f"{fmt(need)} XP to go" + (f" at {fmt(r)} XP/h measured" if r > 0 else
                                                               " (XP rate not measured yet: leave the app running)")
                                   + f". Dave levels by collecting; Dave's Training (Sunflower Seeds) raises his XP gain. " + common
                                   + ("" if d.auto_rebirb else f" Turn on auto-Rebirb ({INSTINCT_NAME[best]}) so it happens "
                                                               f"on its own at 100."),
                            progress=min(1.0, d.level / dvm.REBIRB_LEVEL), eta_s=eta,
                            check={"kind": "dave_rebirbs_at_least", "value": d.rebirbs + 1}, extra={"eta_bonus": 10}))
    # 3. Seed Training: spends seeds for real (Nature's Subsidy doesn't apply). Seed Synergy reads your peak Seeds
    # this evolution, so spending doesn't cost any of it
    seeds, srate = have_amount(ctx, "sunflowerSeeds"), rates.get("sunflowerSeeds") or 0
    L, spent, n = d.training, 0.0, 0
    while n < 50:
        c = dvm.training_cost(L + n)
        if spent + c > seeds:
            break
        sp_gain = d.speed_mult(L + n + 1) / d.speed_mult(L + n)
        xp_gain = d.xp_mult(L + n + 1) / d.xp_mult(L + n)
        val = dvm.CONFIDENCE["scavenger"] * gp_val(sp_gain) + 0.4 * math.log2(xp_gain)
        if val <= 0:
            break
        spent += c
        n += 1
    c0 = dvm.training_cost(L)
    eff = (f"each level: x{d.xp_mult(L + 1) / d.xp_mult(L):.3f} Dave XP & pick rate"
           + (f", x{d.speed_mult(L + 1) / d.speed_mult(L):.3f} speed" if L < 50 else ""))
    note = (" Dave's Training really spends the seeds (Nature's Subsidy doesn't cover it)"
            + ("; Seed Synergy uses your highest Seeds this evolution, so spending doesn't lower it"
               if sun_level(ctx, "d_seed_synergy") >= 1 else "") + ".")
    if n >= 1:
        out.append(Goal(id=f"dave:train:{L + n}", category="Desert",
                        title=f"Dave's Training → lvl {L + n}" + buy_n(n),
                        detail=f"Costs {fmt(spent)} seeds in total (have {fmt(seeds)}); {eff}." + note,
                        eta_s=0, action_now=True, check={"kind": "dave_training_at_least", "value": L + n},
                        extra={"cost": spent, "currency": "daveTraining", "spend": {"sunflowerSeeds": spent}, "bonus": 8}))
    elif c0 > 0:
        eta = (c0 - seeds) / srate * 3600 if srate > 0 and c0 > seeds else None
        out.append(Goal(id=f"dave:train:{L + 1}", category="Desert",
                        title=f"Dave's Training → lvl {L + 1} ({fmt(c0)} seeds)",
                        detail=f"{eff}.{note}",
                        progress=min(1.0, seeds / c0), eta_s=eta,
                        check={"kind": "dave_training_at_least", "value": L + 1}, extra={"currency": "daveTraining"}))
    return out


# ================================================================ Evolutions (the main goal)
ROMAN = ["0", "I", "II", "III", "IV", "V", "VI", "VII"]
# game LL: what the castle monster must be fed for evolution n -> n+1 (index = current evolutionCount)
EVO_FEED = [{"popcorn": 1e7}, {"popcorn": 1e10, "moneta": 1e3}, {"popcorn": 25e10, "seeds": 3e7},
            {"popcorn": 1e15, "twigs": 1e5, "moneta": 1e4}, {"popcorn": 1e18, "twigs": 1e6}]
FEED_FIELD = {"popcorn": ("monsterPopcornFed", "popcorn"), "feathers": ("monsterFeathersFed", "goldenFeathers"),
              "seeds": ("monsterSeedsFed", "sunflowerSeeds"), "fish": ("monsterFishFed", None),
              "twigs": ("monsterTwigsFed", "twigs"), "moneta": ("monsterMonetaFed", "monetariaMoneta")}
EVO_UNLOCKS = {1: "the Bridge and fishing", 2: "the Sunflower Field's evolution upgrades", 3: "the Nest",
               4: "Parrot Rebirb I (with Floor 3)", 5: "the Desert tree's evolution-5 upgrades",
               6: "x2 Golden Popcorn, Nest IV, the Riverside and Carpentry"}


def _evo_mult_txt(n: int) -> str:
    """Popcorn/seeds/feathers multiply by the evolution count from Evolution II on."""
    a, b = (n - 1 if n - 1 >= 2 else 1), (n if n >= 2 else 1)
    return f"popcorn, seeds & feathers x{b / a:.2f} (x{a} → x{b})" if b > a else ""


def _evo6_road(ctx: dict) -> tuple[float | None, list[str]]:
    """Grinding hours to beat each remaining boss up to the Archivist (Floor 9), farming the deepest floor you've
    reached at each stage (calibrated Parrot SP model)."""
    save = ctx["save"]
    p = ctx.get("_parrot")
    if p is None:
        return None, []
    clears, hi = em.boss_clears(save), em.highest_floor(save)
    start = next((f for f in range(1, 10) if clears.get(f, 0) == 0), None)
    if start is None:
        return 0.0, []
    k = p.calibration()
    got, t, lines = 0.0, 0.0, []
    for f in range(start, 10):
        hp, boss, desc = pm.requirement("boss", f)
        q = copy.copy(p)
        q._cache, q.highest = {}, max(hi, f)
        need = q.sp_needed(hp, True)
        if need == math.inf:
            lines.append(f"Floor {f} {desc}: out of reach with the current model")
            return None, lines
        t0 = t
        while got < need and t - t0 < 200:
            rate = q.sp_per_min(got, k) * 60          # SP per hour
            if rate <= 0:
                return None, lines
            step = min(max(0.05, t / 40), (need - got) / rate)
            got += rate * step
            t += step
        if got < need:
            lines.append(f"Floor {f} {em.FLOOR[f][3]}: more than 200 h at today's SP multipliers — it needs the "
                         f"next big SP jumps first (Parrot Rebirb II at Floor {em.REBIRB_FLOOR[2]}: SP x{em.REBIRB_SP_MULT[2]}; "
                         f"sacrifice milestones; Muad'Birb; Forge gear)")
            return None, lines
        lines.append(f"Floor {f} {em.FLOOR[f][3]}: " + ("ready now" if t - t0 < 1 / 60 and t0 == 0 else
                                                     f"+{_h((t - t0) * 3600)} (total {_h(t * 3600)})"))
    return t, lines


def gen_evolution(ctx: dict, rates: dict) -> list[Goal]:
    save = ctx["save"]
    evo = int(save.get("evolutionCount") or 0)
    nxt = evo + 1
    gain = _evo_mult_txt(nxt)
    unl = EVO_UNLOCKS.get(nxt, "")
    what = "; ".join(x for x in (gain, ("unlocks " + unl) if unl else "") if x)
    if evo < len(EVO_FEED):
        if evo == 0 and sun_level(ctx, "d_unlock_evolve") < 1:
            return [Goal(id="evo:1:unlock", category="Main", title="Main goal: Evolution I — buy Unlock Evolve first",
                         detail="The castle monster can only evolve once you own the Sunflower upgrade that unlocks it.",
                         check={"kind": "sun_level", "id": "d_unlock_evolve", "level": 1}, extra={"main": True})]
        req, parts, eta, done_frac = EVO_FEED[evo], [], 0.0, []
        for key, amt in req.items():
            field_, cur = FEED_FIELD[key]
            fed = num(save.get(field_))
            left = max(0.0, amt - fed)
            done_frac.append(min(1.0, fed / amt))
            if left <= 0:
                parts.append(f"{key} done")
                continue
            have = have_amount(ctx, cur) if cur else 0
            r = rate_of(ctx, cur, rates) if cur else 0
            if have >= left:
                parts.append(f"feed {fmt(left)} {key} (have {fmt(have)}) — ready")
            else:
                e = (left - have) / r * 3600 if r > 0 else None
                eta = None if (e is None or eta is None) else max(eta, e)
                parts.append(f"{key} {fmt(fed)}/{fmt(amt)} fed, have {fmt(have)}" + (f", ~{_h(e)} more" if e else ""))
        ready = all((have_amount(ctx, FEED_FIELD[k][1]) if FEED_FIELD[k][1] else 0)
                    >= max(0.0, a - num(save.get(FEED_FIELD[k][0]))) for k, a in req.items())
        return [Goal(id=f"evo:{nxt}", category="Main", title=f"Main goal: Evolution {ROMAN[nxt]} — feed the castle monster",
                     detail="; ".join(parts) + f". Evolution {ROMAN[nxt]}: {what}. Feeding spends the resources "
                            f"(popcorn you feed isn't Rebirb payout, so feed right after a Rebirb's payout is banked).",
                     progress=sum(done_frac) / len(done_frac), eta_s=0 if ready else eta, action_now=ready,
                     check={"kind": "path_at_least", "path": ["evolutionCount"], "value": nxt},
                     extra={"main": True, "eta_bonus": 40, "bonus": 40})]
    if evo == 5:
        e = em.exp_state(save)
        if e.get("hasRescuedCastleMonster"):
            return [Goal(id="evo:6", category="Main", title="Main goal: Evolution VI — evolve at the castle now",
                         detail=f"The castle monster is rescued: its progress is 100%. Evolve it. Evolution VI: {what}.",
                         eta_s=0, action_now=True, check={"kind": "path_at_least", "path": ["evolutionCount"], "value": 6},
                         extra={"main": True, "bonus": 40})]
        hours, lines = _evo6_road(ctx)
        first_h = None
        if lines and "+" in lines[0]:
            try:
                first_h = float(lines[0].split("(total ")[1].split(")")[0].replace(" h", "").replace(" min", "")) *                     (1 if " h)" in lines[0] else 1 / 60)
            except (IndexError, ValueError):
                first_h = None
        hi = em.highest_floor(save)
        nb = next((f for f in range(1, 10) if em.boss_clears(save).get(f, 0) == 0), None)
        step = (f"Next: beat the Floor {nb} boss ({em.FLOOR[nb][3]}), then take its portal." if nb else
                "Every boss is down: rescue the castle monster after the Archivist.")
        return [Goal(id="evo:6", category="Main",
                     title=f"Main goal: Evolution VI — beat the Archivist (Floor 9) to rescue the castle monster"
                           + (f" · next: {em.FLOOR[nb][3]} (Floor {nb}) in ~{_h(first_h * 3600)}"
                              if hours is None and first_h and nb else ""),
                     detail=f"Evolution VI only needs the castle monster rescued, which happens after you defeat the "
                            f"Archivist on Expedition Floor 9 (you're on Floor {hi}). {step} Estimated Parrot grind per boss "
                            f"(SP model calibrated to your measured SP income and how fast it has been growing as the Parrot gets "
                            f"stronger, in active farming hours, farming the deepest floor reached; Parrot "
                            f"Rebirbs, Forge gear and sacrifice milestones on the way make it faster): " + "; ".join(lines)
                            + f". Evolution VI: {what}.",
                     progress=min(1.0, (hi - 1) / 8),
                     eta_s=hours * 3600 if hours is not None else (first_h * 3600 if first_h else None),
                     check={"kind": "flag", "path": ["expedition", "hasRescuedCastleMonster"]},
                     extra={"main": True, "eta_bonus": 40, "next_boss": em.FLOOR[nb][3] if nb else None,
                            "next_boss_h": first_h if first_h else (hours if hours is not None and nb else None)})]
    return []


def _portal_visible(c: dict) -> list[dict]:
    """Game Be (maps Ki): which Portal nodes are on the board. Base three always, Corrupted bond after Auto controls,
    then Resonant Burst / Stable Reflection / Contained Rift; the deep tree with deepTreeUnlocked (a node shows once
    one of its parents is owned); Portal II nodes once Portal II is open and a Wasteland milestone is reached."""
    pt = GD.get("portal") or {}
    nodes = c.get("nodes") or {}
    have = lambda k: nodes.get(k) is True
    vis = []
    for n in pt.get("nodes") or []:
        k = n["id"]
        if k in ("stability", "auto", "explosive"):
            ok = True
        elif k == "link":
            ok = have("auto")
        elif k in ("resonance", "reflection"):
            ok = have("link")
        elif k == "containment":
            ok = have("link") and (have("resonance") or have("reflection") or have("containment"))
        elif n.get("portal") == 2:
            ok = bool(c.get("secondPortalUnlocked") and c.get("wastelandMilestones")) and (
                k == "twin_grain" or have(k) or any(have(r) for r in n["requires"]))
        else:
            ok = bool(c.get("deepTreeUnlocked")) and (have(k) or any(have(r) for r in n["requires"]))
        if ok:
            vis.append(n)
    return vis


def _portal_tree_txt() -> str:
    pt = GD.get("portal") or {}
    ns = pt.get("nodes") or []
    if not ns:
        return ""
    p1 = [n for n in ns if n.get("portal") == 1]
    p2 = [n for n in ns if n.get("portal") == 2]
    rng = lambda xs: f"{fmt(min(n['cost'] for n in xs))}–{fmt(max(n['cost'] for n in xs))}"
    return (f"Portal tree (Corrupted Feathers): {len(p1)} Portal I nodes ({rng(p1)}): "
            + ", ".join(f"{n['name']} ({fmt(n['cost'])})" for n in p1)
            + (f"; {len(p2)} Portal II nodes ({rng(p2)}): " + ", ".join(f"{n['name']} ({fmt(n['cost'])})" for n in p2)
               if p2 else "")
            + ". Surviving 2, 3 and 15 min also opens the Popcorn Mult, Stability Mult and Last Reflection feather upgrades.")


def _mmss(s: float) -> str:
    return f"{int(s) // 60}:{int(s) % 60:02d}"


def _portal_buffs_txt(ctx: dict, b: dict) -> str:
    """The buff kit for a Portal run: owned fish to eat and the Nest hybrid to switch to."""
    kit = []
    for i in b["fish"]:
        f = fm.FISH[fm.base_id(i)]
        effs = [e for e in (f.get("effect"), f.get("secondaryEffect")) if e]
        kit.append(f"{fm.name(i)} ({', '.join(ptm.EFFECTS.get(e['type'], 'popcorn') for e in effs if e['type'] in ptm.EFFECTS or e['type'] == ptm.GLOBAL)}"
                   f"{', active' if i in ctx['setup'].active_fish else ', you own ' + fmt(ctx['setup'].inventory.get(i, 0))})")
    txt = "Fish: " + (", ".join(kit) if kit else "you own no popcorn, move speed or pickup fish") + "."
    if b["hybrid"]:
        he = bm.hybrid_effects(b["hybrid"], fm.FISH)
        if any(k in ptm.EFFECTS or k == ptm.GLOBAL for k in he):
            txt += (f" Nest hybrid: {_pair_names(b['hybrid'])} ({', '.join(f'x{v:g} ' + bm.EFFECT_NAME.get(k, k) for k, v in he.items())})"
                    + (", switch to it in the Nest first." if b["hybrid_changes"] else ", already active."))
    return txt


def parrot_done(save: dict) -> bool:
    """From the first Portal run on, the Parrot kills most enemies in one hit and nothing in the portals uses it, so goals
    that only make it stronger are dropped, unless you're going for Expeditions. Floors, bosses, sacrifices, Parrot Rebirbs and the Mine stay: they open things."""
    return num((save.get("corruption") or {}).get("runs")) >= 1 and fo.goal(save) != "expedition"


PARROT_POWER_IDS = ("forge:", "mythic:", "nest:sp_training:", "breeding:expedition:", "breeding:exp_fuse", "totem:deeper:",
                    "parrot:hold:", "parrot:spend:")


def drop_parrot_power(ctx: dict, goals: list[Goal]) -> list[Goal]:
    return [g for g in goals if not g.id.startswith(PARROT_POWER_IDS)] if parrot_done(ctx["save"]) else goals


def gen_portal(ctx: dict, rates: dict) -> list[Goal]:
    """The Portal (save key "corruption", Evolution VI): timed runs earn Corrupted Feathers for a permanent tree;
    surviving 20 min in Portal I opens Portal II. portal_model.py simulates Portal I runs for the buffs, the survival
    estimate and the order to buy upgrades in, and switches to Portal II runs once that's open."""
    save = ctx["save"]
    c = save.get("corruption") or {}
    if ctx["evo"] < 6:
        return [Goal(id="portal:locked", category="Portal", title="Unlock the Portal (after Evolution VI)",
                     detail="Timed Portal runs earn Corrupted Feathers for a permanent upgrade tree; surviving 20 min "
                            "in Portal I opens Portal II.", progress=0, eta_s=None, action_now=False,
                     check={"kind": "never"}, extra={"penalty": 10, "held": "locked"})]
    ex = save.get("expedition") or {}
    if not ex.get("hasFedRefugeMonster"):
        # game aW/QV: the Passage Refuge monster opens the central portal once fed 1e11 Echo Popcorn (one time).
        need = 1e11
        have = num((save.get("resources") or {}).get("echoPopcorn"))
        field = num((save.get("sunflowerUpgrades") or {}).get("d_archivist_popcorn_echo")) >= 1
        ready = have >= need
        if not field:   # step 1 (the Echo Field) is the main goal; this stays a roadmap entry until it's done
            return [Goal(id="portal:feed-monster", category="Portal",
                         title=f"Then feed the Passage Refuge monster {fmt(need)} Echo Popcorn to open the Portal",
                         detail="Step 2 of the main goal, after the Echo Field (step 1) starts earning Echo Popcorn. "
                                "Feed the monster in the Passage Refuge once and the central portal stays open for good. "
                                + _portal_tree_txt(),
                         progress=0.0, eta_s=None, action_now=False,
                         check={"kind": "flag", "path": ["expedition", "hasFedRefugeMonster"]},
                         extra={"penalty": 6, "held": "locked"})]
        r = rate_of(ctx, "echoPopcorn", rates)
        eta = 0.0 if ready else ((need - have) / r * 3600 if r > 0 else None)
        how = ("ready: talk to the monster in the Passage Refuge and feed it" if ready else
               f"~{_h(eta)} at your {fmt(r)}/h" if eta else "income not measured yet")
        return [Goal(id="portal:feed-monster", category="Main",
                     title=f"Main goal 2/2: feed the Passage Refuge monster {fmt(need)} Echo Popcorn to open the Portal"
                           + ("" if ready else f" ({fmt(have)}/{fmt(need)})"),
                     detail=f"You have {fmt(have)} / {fmt(need)} Echo Popcorn, {how}. Talk to the monster in the Passage "
                            "Refuge and feed it once; it powers the central portal for good. Echo tree upgrades that "
                            "raise Echo Popcorn income shorten this. Then Portal runs earn Corrupted Feathers for a "
                            "permanent tree, and surviving 20 min in Portal I opens Portal II. " + _portal_tree_txt(),
                     progress=min(1.0, have / need), eta_s=eta, action_now=ready,
                     check={"kind": "flag", "path": ["expedition", "hasFedRefugeMonster"]},
                     extra={"main": True, "eta_bonus": 40, **({"bonus": 40} if ready else {})})]
    kit = ptm.best_buffs(save, ctx["setup"])
    now, best = kit["now"], kit["best"]
    buffs = _portal_buffs_txt(ctx, kit)
    if not c.get("introduced") or int(num(c.get("runs"))) < 1:
        return [Goal(id="portal:first-run", category="Portal", title="Do your first Portal run",
                     detail="The Portal is open. Runs earn Corrupted Feathers for permanent Portal "
                            "upgrades (the cheapest costs 5). Survive 20 minutes in Portal I to open Portal II. "
                            + buffs + " " + _portal_tree_txt(),
                     eta_s=0, action_now=True, check={"kind": "path_at_least", "path": ["corruption", "runs"], "value": 1},
                     extra={"bonus": 4})]
    out = []
    # 1. buffs: only popcorn, move speed and pickup range work in there, at half their bonus
    gain = best["per_hour"] / max(1.0, now["per_hour"]) - 1
    second = kit["portal"] == 2
    # the Portal II numbers are for a finished tree; before that they only rank the buffs
    full = second and all((c.get("nodes") or {}).get(n["id"]) is True for n in (GD.get("portal") or {}).get("nodes") or []) and \
        num(c.get("featherPopcornLevel")) >= 7 and num(c.get("featherStabilityLevel")) >= 7 and num(c.get("featherReflectionLevel")) >= 2
    if gain > .05:
        pm_, sp_, pk_ = kit["mults"]
        eat = [fm.name(i) for i in kit["fish"] if i not in ctx["setup"].active_fish]
        do = (["eat " + ", ".join(eat)] if eat else []) + (
            [f"switch to your {_pair_names(kit['hybrid'])} hybrid"] if kit["hybrid_changes"] else [])
        out.append(Goal(id="portal:buffs", category="Portal", title="Before a Portal run: " + " and ".join(do),
                        detail=f"{buffs} Inside: ×{pm_:.1f} popcorn, ×{sp_:.2f} move speed, ×{pk_:.2f} pickup. In Portal {'II' if second else 'I'} "
                               + ("" if full or not second else "with a finished tree ") + f"that's about "
                               f"{fmt(best['feathers'])} Corrupted Feathers per run instead of {fmt(now['feathers'])} with your current buffs. "
                               "Only popcorn, move speed and pickup range buffs from fish and hybrids work in the portals, at half "
                               "their bonus. Golden Popcorn, Echo Popcorn, Parrot, reel and seed buffs, Aquarium bonuses and tree "
                               "upgrades do nothing there. Switch back afterwards for fighting or fishing (eating uses up one fish each time). Shiny fish aren't "
                               "suggested. " + ("This set is picked for Portal II." if second else
                                                "Portal II takes the same three buffs, but this set is picked for Portal I."),
                        eta_s=0, action_now=True, check={"kind": "never"}, extra={"info": True}))
    # 2. survival milestones
    todo = [(sec, what) for sec, flag, what in ptm.MILESTONES if not c.get(flag)]
    rec = num((c.get("portalBestSeconds") or {}).get("1"))
    if todo and not second:
        sec, what = todo[0]
        ok = best["seconds"] >= sec
        lv = best["levels"]
        flag = next(f for s_, f, _ in ptm.MILESTONES if s_ == sec)
        out.append(Goal(id=f"portal:survive:{sec}", category="Portal",
                        title=f"Portal I: survive {_mmss(sec)} to open {what.split(' (')[0]}",
                        detail=f"Your record is {_mmss(rec)}. With the best buffs you own, a run should last about {_mmss(best['seconds'])}"
                               + (", so you can do this now. " if ok else ", so buy more Portal upgrades first. ")
                               + "Next milestones: " + "; ".join(f"{_mmss(a)} {b}" for a, b in todo) + ". "
                               + "During a run: keep Auto on and keep spending the popcorn, because spending it doesn't lower the feathers "
                                 "you earn. Buy Abundant kernels most, and the other three whenever they're cheap. By the end of a run expect about "
                               + ", ".join(f"{nm} lvl {lv[k] + (k == 'value')}" for k, (nm, *_) in ptm.RUN_SHOP.items())
                               + ". Maxing Unstable fissures turns it into Harvest: press it when it's charged, every charge is +1 feather. "
                               + buffs,
                        progress=min(1.0, rec / sec), eta_s=best["seconds"] if ok else None, action_now=ok,
                        check={"kind": "flag", "path": ["corruption", flag]}, extra={"bonus": 3}))
    n2 = int(num(c.get("wastelandMilestones")))
    if second and n2 < len(ptm.MILESTONES2):
        sec, what = ptm.MILESTONES2[n2]
        rec2, est = num((c.get("portalBestSeconds") or {}).get("2")), best["seconds"]
        ok = full and est * .94 >= sec                # two real runs: 6% shorter and 2% longer than simulated
        out.append(Goal(id=f"portal:survive2:{sec}", category="Portal", title=f"Portal II: survive {_mmss(sec)} ({what})",
                        detail=f"Your record is {_mmss(rec2)}. " + (f"With the best buffs you own a run should last about {_mmss(est)} and earn "
                                                                      f"~{fmt(best['feathers'])} Corrupted Feathers (real runs so far: from 6% shorter to 12% longer than simulated). " if full else
                                                                      f"With a finished tree and the best buffs you own a run would last about {_mmss(est)}. ")
                               + ("Stability drains faster every minute after 8:00. Simulated runs with a popcorn set end before 20:00, but a "
                                  "real one (Midas Fish, Watcher Spirit, Skeletal Eel and a Midas Fish hybrid) lasted 20:10. If yours falls short, eat Watcher Spirit, Skeletal Eel and Abyssal Blue Jelly and switch to a Watcher Spirit + Skeletal Eel "
                                  "hybrid (rare or better): simulated at about 20:20, so it's close. With a popcorn hybrid the same fish end "
                                  "at about 18:30. That run earns far fewer feathers; go back to the popcorn set after it. Next: " if n2 == 4 else
                                  "Heat starts at the milestone you're going for and ends the run soon after, whatever buffs you use. Next: ")
                               + "; ".join(f"{_mmss(a)} {b}" for a, b in ptm.MILESTONES2[n2:]) + ". "
                               + "During a run: keep Auto on. Max Golden crop, Dune breeze and Sand steps early: Dune breeze then turns into Solar "
                                 "burst and Sand steps into Live embers. After that split popcorn between Sun kernels, Solar burst and Live embers "
                                 "(levels 50, 100, 150 and 200 each add an effect). " + buffs,
                        progress=min(1.0, rec2 / sec), eta_s=est if ok else None, action_now=ok,
                        check={"kind": "path_at_least", "path": ["corruption", "wastelandMilestones"], "value": n2 + 1}, extra={"bonus": 3}))
    # 3. what to spend Corrupted Feathers on
    fe = num(c.get("feathers"))
    owned = c.get("nodes") or {}
    nodes = sum(1 for v in owned.values() if v)
    buy = [n for n in _portal_visible(c) if owned.get(n["id"]) is not True
           and all(owned.get(r) is True for r in n["requires"])]
    ups = ptm.upgrades(save, buy, kit["mults"])
    if ups:
        left, now_buy = fe, []
        for u in ups:                                 # best first; never skip ahead of one that's worth saving for
            if u["cost"] > left:
                break
            left -= u["cost"]
            now_buy.append(u)
        else:                                         # everything fits: put the rest into more Mult levels, cheapest first
            while True:
                nxt = [u for u in now_buy if u.get("level") and u["level"] < u["max"] and ptm.shop_cost(u["key"], u["level"]) <= left]
                if not nxt:
                    break
                u = min(nxt, key=lambda x: ptm.shop_cost(x["key"], x["level"]))
                c1 = ptm.shop_cost(u["key"], u["level"])
                left -= c1
                u.update(cost=u["cost"] + c1, level=u["level"] + 1, n=u["n"] + 1)
        for u in ups:
            if u.get("level"):
                u["name"] += f" → lvl {u['level']}/{u['max']}" + buy_n(u["n"])
        row = lambda u: (f"{u['name']} ({fmt(u['cost'])}): {u['desc'].rstrip('.').replace('Every ? normal pickups: +? popcorn', 'every 10 normal pickups: +8 popcorn')}"
                         + (f", then ~{fmt(u['run']['feathers'])} feathers and {_mmss(u['run']['seconds'])} per run" if u["run"] and not second else ""))
        top = ups[0]
        runs = math.ceil((top["cost"] - fe) / max(1, best["feathers"]))
        title = (f"Portal: buy {', '.join(u['name'] for u in now_buy[:3])} ({fmt(sum(u['cost'] for u in now_buy[:3]))} Corrupted Feather{'s' if sum(u['cost'] for u in now_buy[:3]) != 1 else ''})"
                 if now_buy else f"Portal: save for {top['name']} ({fmt(fe)}/{fmt(top['cost'])} Corrupted Feathers)")
        out.append(Goal(id=f"portal:spend:{nodes}:{int(fe)}", category="Portal", title=title,
                        detail=f"You have {fmt(fe)} Corrupted Feathers and {nodes} Portal nodes. "
                               + ("" if now_buy or second else f"About {runs} more run{'s' if runs != 1 else ''} with the best buffs. ")
                               + (f"With the best buffs a Portal I run now gives ~{fmt(best['feathers'])} feathers in {_mmss(best['seconds'])}. " if not second else "")
                               + "Best value first: " + "; ".join(row(u) for u in ups[:6])
                               + ". Estimates from a simulated Portal I run. Nodes without numbers aren't simulated.",
                        progress=min(1.0, fe / top["cost"]),
                        eta_s=0 if now_buy else None if second else runs * (best["seconds"] + ptm.RESTART_S), action_now=bool(now_buy),
                        check={"kind": "never"}, extra={"info": True}))
    return out


# Abyssal Workshop at the Fish Market (Dec 25; maps De/Ee/Ie, game YN/ON/GN). Opens with the Echo Field.
HOOK_FISH = "abyssal_fish_silver"
HOOK_STEPS = [  # key, on-screen name, Moneta, fish, effect
    ("workshop", "Abyssal Workshop", 25e4, 80, "opens the fishing workshop: Shiny Hooks for each species and Hook Memory"),
    ("memory", "Hook Memory", 2e6, 0, "pick a target fish; every other catch adds +0.01% to its roll weight, no cap "
                                        "(catching it resets the bonus)"),
    ("lens", "Prismatic Lens", 1e8, 100, "2x Hook Memory gain (+0.02% per catch)"),
]
LENS_POLISH = [25e6, 50e6, 100e6, 200e6, 400e6]   # each +0.002% per catch


def gen_shiny_hooks(ctx: dict, rates: dict) -> list[Goal]:
    save = ctx["save"]
    sun = ctx["sun"]
    has = {"workshop": (sun.get("d_archivist_abyssal_workshop") or 0) >= 1, "memory": (sun.get("d_archivist_hook_memory") or 0) >= 1}
    if not has["workshop"] and (sun.get("d_archivist_popcorn_echo") or 0) < 1:
        return []          # listed in the Echo Field roadmap goal
    ws = ((save.get("fishing") or {}).get("abyssalWorkshop")) or {}
    has["lens"] = bool(ws.get("lensCrafted"))
    polish = int(num(ws.get("lensPolish")))
    mon, fish = have_amount(ctx, "monetariaMoneta"), have_amount(ctx, HOOK_FISH)
    fname = fm.name(HOOK_FISH) if HOOK_FISH in fm.FISH else HOOK_FISH
    out, prev = [], None
    steps = [(k, n, m, f, e) for k, n, m, f, e in HOOK_STEPS]
    pol = [f"Hook Memory gain +{(2e-4 + 2e-5 * polish) * 100:.3g}% → +{(2e-4 + 2e-5 * j) * 100:.3g}% per catch"
           for j in range(polish + 1, len(LENS_POLISH) + 1)]
    pol_costs = affordable_levels(lambda l: LENS_POLISH[l], polish, len(LENS_POLISH), mon) or LENS_POLISH[polish:polish + 1]
    np_ = len(pol_costs)
    if has["lens"] and pol_costs:
        steps.append(("polish", f"Lens Polish → lvl {polish + np_}/{len(LENS_POLISH)}" + buy_n(np_), sum(pol_costs), 0, pol[np_ - 1]))
    for k, name, m, f, eff in steps:
        if has.get(k):
            prev = name
            continue
        lock = None if prev is not None or k == "workshop" else None
        if k != "workshop" and not has.get({"memory": "workshop", "lens": "memory", "polish": "lens"}[k]):
            lock = {"memory": "Abyssal Workshop", "lens": "Hook Memory", "polish": "Prismatic Lens"}[k]
        ok = lock is None and mon >= m and fish >= f
        cost_txt = f"{fmt(m)} Moneta" + (f" + {f} {fname}" if f else "")
        have_txt = f"have {fmt(mon)} Moneta" + (f", {fmt(fish)} {fname}" if f else "")
        eta = None if lock else (0.0 if mon >= m else eta_for(ctx, "monetariaMoneta", m, rates)) if fish >= f else None
        check = ({"kind": "path_at_least", "path": ["sunflowerUpgrades", f"d_archivist_{'abyssal_workshop' if k == 'workshop' else 'hook_memory'}"], "value": 1}
                 if k in ("workshop", "memory") else
                 {"kind": "flag", "path": ["fishing", "abyssalWorkshop", "lensCrafted"]} if k == "lens" else
                 {"kind": "path_at_least", "path": ["fishing", "abyssalWorkshop", "lensPolish"], "value": polish + np_})
        out.append(Goal(id=f"hooks:{k}:{polish + 1 if k == 'polish' else 1}", category="Fishing",
                        title=(f"Unlock {name} (after {lock})" if lock else f"Fish Market workshop: {name}"),
                        detail=f"{eff[0].upper() + eff[1:]}. Costs {cost_txt} ({have_txt})." + f" Shiny, locked and contract-reserved "
                               f"fish are never used.",
                        progress=0 if lock else min(1.0, min(mon / m, fish / f if f else 1)), eta_s=eta, action_now=ok,
                        check=check, extra={"cost": m, "currency": "monetariaMoneta",
                                            **({"level_costs": pol_costs, "lvl_base": "Fish Market workshop: Lens Polish", "lvl_from": polish,
                                                "level_txt": [f"{pol[j]}. Costs {fmt(sum(pol_costs[:j + 1]))} Moneta ({have_txt})."
                                                              for j in range(np_)]} if k == "polish" and np_ > 1 else {}),
                                            **({"penalty": 10, "held": "locked"} if lock else {"bonus": 3})}))
        if lock:
            break
    return out


def _nm(u: dict) -> str:
    """Upgrade name as shown: ALL-CAPS tree names in title case, mixed-case names (Archivist's Branch) as is."""
    return u["name"].title() if u["name"].isupper() else u["name"]


ECHO_FIELD = "d_archivist_popcorn_echo"   # root of the Archivist (Echo) tree; free once Archivist's Branch is owned


PERSISTENT_ECHO = "d_archivist_echo_roaming_birb"
# Echo tree talents that speed up hand-collecting (off the Persistent Echo chain), and the Echo shop levels
ECHO_SPEEDUPS = ("d_archivist_echo_magnet", "d_archivist_echo_birb_flock", "d_archivist_echo_violet_trail",
                 "d_archivist_echo_longer_birbs", "d_archivist_echo_synergy")
ECHO_SHOP = ("p_echo_value", "p_echo_capacity", "pr_echo_popcorn_mult", "pr_echo_popcorn_chance",
             "s_echo_duration", "s_echo_capacity")
ECHO_SEEDER = "d_archivist_echo_seed_generator"   # Echo Flowerbed: the only Echo Seed source


def pct(frac: float) -> str:
    """'+16%', '+0.42%' (small gains keep 2 significant digits instead of rounding to +0%)."""
    v = frac * 100
    return f"+{v:.0f}%" if abs(v) >= 1 else f"+{v:.2g}%"


def _join_and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def _echo_buy_plan(ctx: dict, path: list[str], owned: set, have: dict, rates: dict | None = None) -> list[dict]:
    """Spend the Echo Popcorn / Echo Seeds on hand, cheapest next purchase first, across the Echo shop levels, the
    next talent on the Persistent Echo road and the side speed-ups. Returns one row per upgrade with the level to
    buy up to (so 'Echo Value → lvl 6', not one level at a time). Golden Feather levels stay with the shared
    Feather budget (their own goals)."""
    seeds_planned = sun_level(ctx, ECHO_GARDENER) < 1     # the Echo Seeds main goal orders Echo Seed buys until then
    budget = {c: v for c, v in have.items() if c == "echoPopcorn" or (c == "echoSeeds" and not seeds_planned)}
    lv = {s: int(ctx["lvl"].get(s) or 0) for s in ECHO_SHOP if s in LVL and lvl_available(ctx, s)}
    start = dict(lv)
    talents = [s for s in path + list(ECHO_SPEEDUPS) if s in UPG and s not in owned]
    got: list[str] = []
    rows: dict[str, dict] = {}
    sfp = echo_sf_plan(ctx, rates or {}) if "echoSeeds" in budget else None
    if sfp:                                  # Echo Sunflowers first (more Echo Seed income), then the rest
        if sfp["k"]:
            budget["echoSeeds"] -= sfp["spent"]
            rows["s_echo_sunflower"] = {"cost": sfp["spent"], "cur": "echoSeeds", "n": sfp["k"], "order": 0,
                                        "label": f"{_nm(LVL['s_echo_sunflower'])} → lvl {sfp['lv'] + sfp['k']}" + buy_n(sfp["k"])}
        elif sfp["wait_h"] <= ECHO_SF_WAIT_H:
            budget.pop("echoSeeds")          # save up for the next level
    for _ in range(3000):
        cands = []
        for s, l in lv.items():
            u = LVL[s]
            if u.get("costCurrency") in budget and l < (u.get("maxLevel") or 1):
                cands.append((level_cost(u, l), u["costCurrency"], "lvl", s))
        for s in talents:
            u = UPG[s]
            if s in got or u.get("costCurrency") not in budget:
                continue
            if all(p in owned or p in got for p in sun_parents(u)):
                ex = (TREE.get("extraRequires") or {}).get(s)
                if not ex or ex in owned or ex in got or sun_level(ctx, ex) >= 1:
                    cands.append((_sun_cost(u, 0) or 0, u["costCurrency"], "tal", s))
        cands = [c for c in cands if c[0] <= budget[c[1]]]
        if not cands:
            break
        cost, cur, kind, s = min(cands, key=lambda c: c[0])
        budget[cur] -= cost
        r = rows.setdefault(s, {"cost": 0.0, "cur": cur, "n": 0, "order": len(rows)})
        r["cost"] += cost
        r["n"] += 1
        if kind == "lvl":
            lv[s] += 1
            r["label"] = f"{_nm(LVL[s])} → lvl {lv[s]}" + buy_n(lv[s] - start[s])
        else:
            got.append(s)
            r["label"] = _nm(UPG[s])
    return sorted(rows.values(), key=lambda r: r["order"])


def _echo_manual_goal(ctx: dict, rates: dict) -> list[Goal]:
    """Game z3: Echo Popcorn (purple popcorn) only spawns and is collected while you're in the Echo Field, until
    Persistent Echo ("always collects in the Echo Field") — the retired v1 mushroom nodes no longer count.
    One to-do: hand-collect there, buying the speed-ups and the Persistent Echo chain as they become affordable."""
    if sun_level(ctx, PERSISTENT_ECHO) >= 1 or PERSISTENT_ECHO not in UPG:
        return []
    owned = {k for k, v in ctx["sun"].items() if (v or 0) >= 1}
    path = _path(ctx, PERSISTENT_ECHO, owned, {}) or []
    seedy = [i for i, x in enumerate(path) if UPG[x].get("costCurrency") == "echoSeeds"]
    if seedy and ECHO_SEEDER not in owned and ECHO_SEEDER not in path and ECHO_SEEDER in UPG:
        path.insert(seedy[0], ECHO_SEEDER)       # Echo Seeds come only from the flowerbed
    have = {c: have_amount(ctx, c) for c in ("echoPopcorn", "echoSeeds")}

    def item(name, cost, cur):
        ok = cost is not None and have.get(cur, have_amount(ctx, cur)) >= cost
        return (f"{name} ({fmt(cost)} {CURRENCY_NAMES.get(cur, cur)}{', affordable' if ok else ''})", ok, cost or 0, cur)

    chain = [item(_nm(UPG[s]), _sun_cost(UPG[s], sun_level(ctx, s)), UPG[s].get("costCurrency")) for s in path]
    side = []
    for s in ECHO_SPEEDUPS:
        u = UPG.get(s)
        if u and s not in owned and all(p in owned for p in sun_parents(u)):
            side.append(item(_nm(u), _sun_cost(u, 0), u.get("costCurrency")) + ((u.get("description") or "").rstrip("."),))
    shop = []
    for s in ECHO_SHOP:
        u = LVL.get(s)
        if not u or not lvl_available(ctx, s):
            continue
        lv = int(ctx["lvl"].get(s) or 0)
        if lv < (u.get("maxLevel") or 1):
            shop.append(item(f"{_nm(u)} → lvl {lv + 1}", level_cost(u, lv), u.get("costCurrency"))
                        + ((u.get("description") or "").rstrip("."),))
    buy_now = _echo_buy_plan(ctx, path, owned, have, rates)
    sfp = echo_sf_plan(ctx, rates)
    nxt = chain[0] if chain else None
    r = rate_of(ctx, "echoPopcorn", rates)
    need_pop = sum(c for _, _, c, cur in chain if cur == "echoPopcorn")
    short = max(0.0, need_pop - have["echoPopcorn"])
    eta = (short / r * 3600) if r > 0 and short > 0 else (0.0 if short <= 0 else None)
    seeds_need = sum(c for _, _, c, cur in chain if cur == "echoSeeds")
    gardener = sun_level(ctx, "d_archivist_echo_gardener") >= 1
    main = ctx["evo"] >= 6 and not (ctx["save"].get("expedition") or {}).get("hasFedRefugeMonster")
    lead = (f"buy {_join_and([b['label'] for b in buy_now[:3]])}{' and more' if len(buy_now) > 3 else ''} now, "
            f"then keep collecting" if buy_now else
            f"next {nxt[0].split(', affordable')[0]}" if nxt else "keep collecting")
    title = (("Main goal 1/2: " if main else "Echo Field: ")
             + f"collect purple popcorn by hand in the Echo Field — {lead}")
    detail = (f"Echo Popcorn only spawns and is picked up while you're in the Echo Field (it doesn't build up while "
              f"you're elsewhere or offline) until Persistent Echo, which collects there for you. "
              f"You have {fmt(have['echoPopcorn'])} Echo Popcorn and {fmt(have['echoSeeds'])} Echo Seeds"
              + (f"; you earn ~{fmt(r)}/h while there" if r > 0 else "; the app hasn't measured your rate yet — stay in "
                 "the Echo Field a few minutes with the app open") + ". "
              + ("Buy now (cheapest first, uses what you have): " + "; ".join(
                     f"{b['label']} ({b['n']} buy{'s' if b['n'] > 1 else ''}, {fmt(b['cost'])} "
                     f"{CURRENCY_NAMES.get(b['cur'], b['cur'])})" for b in buy_now) + ". " if buy_now else "")
              + (f"Road to Persistent Echo ({len(chain)} buys, {fmt(need_pop)} Echo Popcorn"
                 + (f" + {fmt(seeds_need)} Echo Seeds" if seeds_need else "")
                 + (f", ~{_h(eta)} of collecting for the popcorn at today's rate" if eta else "") + "): "
                 + " → ".join(x[0] for x in chain) + ". " if chain else "")
              + ("Speed-ups beside the road: " + "; ".join(f"{x[0]} — {x[4]}" for x in side) + ". " if side else "")
              + ("Echo shop: " + "; ".join(f"{x[0]} — {x[4]}" for x in shop) + ". " if shop else "")
              + (f"Echo Seeds go to Echo Sunflowers first (up to lvl {sfp['tgt']}): they raise Echo Seed income"
                 + (f"; saving {fmt(sfp['c0'] - sfp['have'])} more for lvl {sfp['lv'] + 1}" if not sfp["k"] else "")
                 + ". " if sfp else "")
              + ("" if gardener else "Echo Seeds also need you standing in the flowerbed above the tree (Echo "
                 "Flowerbed) until Echo Gardener automates it. ")
              + ("Step 2 is feeding 100B Echo Popcorn to the Passage Refuge monster to open the Portal." if main else ""))
    prog = (1 - short / need_pop) if need_pop else 1.0
    return [Goal(id=f"echo:manual:{nxt[0].split(' (')[0] if nxt else 'collect'}", category="Main" if main else "Echo Field",
                 title=title, detail=detail, progress=max(0.0, min(1.0, prog)), eta_s=eta, action_now=True,
                 check={"kind": "sun_level", "id": PERSISTENT_ECHO, "level": 1},
                 extra={"bonus": 30 if main else 12, "cost": 0, "free": True, **({"main": True} if main else {})})]


SF_PAYBACK_H = 1.0          # extra Echo Sunflower levels go before Echo Gardener while each pays back within this
FLOWERBED_SEEDS = 1e12      # game Lo (maps f): Sunflower Seeds spent per flowerbed tick (1 tick/s), not covered by Subsidy
ECHO_GARDENER = "d_archivist_echo_gardener"
ECHO_FERTILE = "d_archivist_echo_fertile_bed"


def gen_echo_seeds(ctx: dict, rates: dict) -> list[Goal]:
    """Echo Seeds (game rIe / oIe): the Echo Flowerbed (above the Sunflower tree, Archivist view) pays 1 Echo Seed per
    tick (2 with Fertile Flowerbed) for 1T Sunflower Seeds while you stand in it, or anywhere once Echo Gardener is
    owned AND its auto toggle is on; Echo Sunflowers (Seeds-menu levels) give 1 Echo Seed each every 5 s on any map,
    for free (+25% with Bee Visit). Main goal until Echo Gardener is bought; whether its auto toggle should run is
    apply_gardener_toggle's call (it drains every Sunflower Seed you earn)."""
    save = ctx["save"]
    if sun_level(ctx, ECHO_FIELD) < 1 or ECHO_GARDENER not in UPG:
        return []
    gardener = sun_level(ctx, ECHO_GARDENER) >= 1
    if gardener:
        return []
    seeder = sun_level(ctx, ECHO_SEEDER) >= 1
    main = ctx["evo"] >= 6
    have = have_amount(ctx, "echoSeeds")
    seeds = have_amount(ctx, "sunflowerSeeds")
    seed_r = rate_of(ctx, "sunflowerSeeds", rates)          # Sunflower Seeds/h
    per_tick = 2 if sun_level(ctx, ECHO_FERTILE) >= 1 else 1
    sf = int(ctx["lvl"].get("s_echo_sunflower") or 0)
    bee = 1.25 if sun_level(ctx, "d_archivist_echo_bee_visit") >= 1 else 1.0
    sf_rate = sf / 5 * bee * 3600                            # Echo Seeds/h from Echo Sunflowers, anywhere
    # the flowerbed is capped by Sunflower Seed income: 1T per tick
    bed_rate = per_tick * min(3600.0, seed_r / FLOWERBED_SEEDS) if seed_r else 0.0   # Echo Seeds/h while standing in it
    bank_s = seeds / FLOWERBED_SEEDS                         # ticks your Sunflower Seeds pay for right now
    pre = "Main goal: " if main else "Echo Field: "
    if not seeder:
        u = UPG[ECHO_SEEDER]
        cost = _sun_cost(u, 0) or 0
        pop = have_amount(ctx, "echoPopcorn")
        return [Goal(id="echo:seeds:flowerbed", category="Main" if main else "Echo Field",
                     title=pre + f"Echo Seeds — buy Echo Flowerbed ({fmt(cost)} Echo Popcorn)" + ("" if pop >= cost else f", have {fmt(pop)}"),
                     detail="Echo Seeds pay for half the Archivist tree (Golden Echo, Full Bloom, Persistent Echo, Echo "
                            "Gardener). The Echo Flowerbed above the Sunflower tree is the first source.",
                     progress=min(1.0, pop / cost) if cost else 1, eta_s=eta_for(ctx, "echoPopcorn", cost, rates),
                     action_now=pop >= cost, check={"kind": "sun_level", "id": ECHO_SEEDER, "level": 1},
                     extra={"cost": cost, "currency": "echoPopcorn", "bonus": 20, **({"main": True} if main else {})})]
    # Every flowerbed tick costs 1T Sunflower Seeds, so buy in value order (not cheapest first) and save up for each:
    # 1. Echo Sunflowers lvl 1 (free Echo Seeds on any map), 2. Fertile Flowerbed (2 Echo Seeds per 1T Seeds),
    # 3. more Echo Sunflower levels while each pays back within SF_PAYBACK_H, 4. Twin Roots -> Echo Gardener.
    owned = {k for k, v in ctx["sun"].items() if (v or 0) >= 1}
    road = [x for x in (_path(ctx, ECHO_GARDENER, owned, {}) or []) if UPG[x].get("costCurrency") == "echoSeeds"]
    u_sf = LVL.get("s_echo_sunflower")
    sf_ok = bool(u_sf) and lvl_available(ctx, "s_echo_sunflower")
    sf_max = (u_sf.get("maxLevel") or 20) if u_sf else 0
    per_sf_h = 3600 / 5 * bee                                # Echo Seeds/h one Echo Sunflower adds
    order: list[tuple] = []                                  # (label, cost, kind, id)
    lv_p = sf
    if sf_ok and lv_p < 1:
        order.append(("Echo Sunflowers → lvl 1", level_cost(u_sf, 0), "sf", 1))
        lv_p = 1
    if ECHO_FERTILE in UPG and ECHO_FERTILE not in owned:
        order.append((_nm(UPG[ECHO_FERTILE]), _sun_cost(UPG[ECHO_FERTILE], 0) or 0, "tal", ECHO_FERTILE))
    while sf_ok and lv_p < sf_max and level_cost(u_sf, lv_p) / per_sf_h <= SF_PAYBACK_H:
        order.append((f"Echo Sunflowers → lvl {lv_p + 1}", level_cost(u_sf, lv_p), "sf", lv_p + 1))
        lv_p += 1
    for x in road:
        order.append((_nm(UPG[x]), _sun_cost(UPG[x], 0) or 0, "tal", x))
    budget, buys, nxt = have, [], None
    for it in order:
        if it[1] <= budget:
            budget -= it[1]
            buys.append(it)
        else:
            nxt = it
            break
    lv = max([sf] + [it[3] for it in buys if it[2] == "sf"])
    got = [it[3] for it in buys if it[2] == "tal"]
    labels = []                                   # in buy order; Echo Sunflower levels collapse to the last one
    for it in buys:
        if it[2] == "sf":
            if not any(x.startswith("Echo Sunflowers") for x in labels):
                labels.append(f"Echo Sunflowers → lvl {lv}" + buy_n(lv - sf))
        else:
            labels.append(it[0])
    buy = labels
    ticks = int(seeds // FLOWERBED_SEEDS)
    gain = ticks * per_tick                       # Fertile Flowerbed: same 1T per tick, 2 Echo Seeds
    where = ("stand in the Echo Flowerbed" + (f"; your Seeds pay for {ticks} s = {fmt(gain)} Echo Seed{'' if gain == 1 else 's'}"
                                              + (" with Fertile Flowerbed" if per_tick > 1 else "") if ticks < 600 else "")
             if ticks else
             ("Echo Sunflowers are making them; " if sf else "") + "the flowerbed needs 1T Sunflower Seeds per tick, "
             "wait for Seed income")
    need = sum(it[1] for it in order[len(got) + (lv - sf):])   # everything still to buy on the list
    rate_h = sf_rate + bed_rate
    eta = None if need <= 0 or rate_h <= 0 else max(0.0, need - budget) / rate_h * 3600
    save_txt = (f"save {fmt(nxt[1] - budget)} more Echo Seeds for {nxt[0]}" if nxt else "")
    step = ("buy " + _join_and(buy) + " now" + (f", then {save_txt}" if save_txt else "") if buy else
            (save_txt[0].upper() + save_txt[1:] + f" ({where})" if save_txt else where))
    order_txt = ("Buy order (each flowerbed tick costs 1T Sunflower Seeds, so free production and Seed efficiency "
                 "come first): " + " → ".join(f"{it[0]} ({fmt(it[1])})" for it in order) + ". ") if order else ""
    seed_txt = (f"The flowerbed spends 1T Sunflower Seeds per tick for {per_tick} Echo Seed{'s' if per_tick > 1 else ''}: "
                f"you have {fmt(seeds)} Seeds ({int(bank_s)} tick{'' if int(bank_s) == 1 else 's'}, "
                f"{fmt(int(bank_s) * per_tick)} Echo Seeds)"
                + (f" and earn ~{fmt(seed_r)}/h, i.e. ~{fmt(bed_rate)} Echo Seeds/h if you stood there nonstop"
                   if seed_r else ", and your Seed income isn't measured yet")
                + ". So Sunflower Seed income, not standing time, limits the flowerbed. ")
    detail = ("Echo Seeds pay for half the Archivist tree (Golden Echo, Full Bloom, Persistent Echo) and Echo Gardener, which "
              "runs the flowerbed for you. " + seed_txt
              + (f"Echo Sunflowers (lvl {sf}) add ~{fmt(sf_rate)} Echo Seeds/h on any map for free. " if sf else
                 "Echo Sunflowers (Seeds menu) give 1 Echo Seed each every 5 s on any map and cost no Sunflower Seeds "
                 "to run, so they come first. ")
              + ("" if sun_level(ctx, ECHO_FERTILE) >= 1 else
                 f"Fertile Flowerbed ({fmt(_sun_cost(UPG[ECHO_FERTILE], 0) or 0)} Echo Seeds) doubles Echo Seeds per 1T "
                 "Sunflower Seeds. ")
              + order_txt
              + f"You have {fmt(have)} Echo Seeds." + (f" ~{_h(eta)} to Echo Gardener at today's rates." if eta else ""))
    return [Goal(id="echo:seeds:" + ("buy" if buy else "bed") + f":{len(got)}:{lv}", category="Main" if main else "Echo Field",
                 title=pre + f"Echo Seeds (automate them with Echo Gardener) — {step}",
                 detail=detail, progress=min(1.0, have / max(1.0, need + have)) if need else 1.0, eta_s=eta,
                 action_now=bool(buy) or seeds >= FLOWERBED_SEEDS,
                 check={"kind": "sun_level", "id": ECHO_GARDENER, "level": 1},
                 extra={"bonus": 28, "cost": 0, "free": True, "seed_plan_now": got + (["s_echo_sunflower"] if lv > sf else []), "seed_plan_sf": (sf, lv),
                        **({"main": True} if main else {})})]


SEED_HOLD_WAIT_H = 2.0      # a Seed talent this close (hours of income) is worth reaching before spending Seeds


def apply_seed_spend_order(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """With Nature's Subsidy, Seed talents / Cooperation levels only need you to HOLD the price, but a few buys
    really spend Seeds (Training Grounds). Spending first would push the hold-only buys back, so: hold-only buys
    you can afford go first (the spender is ranked right after them), and a spender waits while a hold-only buy is
    under SEED_HOLD_WAIT_H of income away. Open-ended levels (max 999, e.g. More Popcorn) don't hold it up."""
    if not free_seeds(ctx):
        return goals
    have = have_amount(ctx, "sunflowerSeeds")
    rate = rate_of(ctx, "sunflowerSeeds", rates)

    def finite(g):
        ck = g.check or {}
        if ck.get("kind") == "lvl_level":
            return ((LVL.get(ck.get("id")) or {}).get("maxLevel") or 999) < 999
        return True

    holders = [g for g in goals if goal_currency(g) == "sunflowerSeeds" and (g.extra or {}).get("not_spent") is not False
               and float((g.extra or {}).get("cost") or 0) > 0 and (g.extra or {}).get("held") != "locked"
               and not (g.extra or {}).get("info") and finite(g)]
    spenders = [g for g in goals if goal_currency(g) == "sunflowerSeeds" and (g.extra or {}).get("not_spent") is False
                and g.action_now]
    if not holders or not spenders:
        return goals
    ready = [g for g in holders if g.action_now]
    soon = sorted((((float(g.extra["cost"]) - have) / rate, g) for g in holders
                  if not g.action_now and rate > 0 and float(g.extra["cost"]) > have
                  and (float(g.extra["cost"]) - have) / rate <= SEED_HOLD_WAIT_H),
                  key=lambda t: t[0])
    short = lambda g: re.sub(r"^(Buy |Seeds menu: |Cooperation: )", "", BUY_N_RE.sub("", g.title)).split(" (")[0]
    for sp in spenders:
        cost = float(sp.extra.get("cost") or 0)
        if soon:
            h, g0 = soon[0]
            sp.action_now, sp.eta_s = False, h * 3600
            sp.extra = {**sp.extra, "held": "after Seed talent", "penalty": max(sp.extra.get("penalty", 0), 15)}
            sp.title += f" (after {short(g0)})"
            sp.detail = (f"Wait: save for {short(g0)} first ({fmt(float(g0.extra['cost']))} Seeds to hold, ~{_h(h * 3600)} away). "
                         f"This spends {fmt(cost)} Seeds and would push it back ~{_h(cost / rate * 3600)}; with Nature's "
                         f"Subsidy {short(g0)} only needs you to hold the Seeds. " + sp.detail)
        elif ready:
            names = [short(g) for g in ready]
            sp.extra = {**sp.extra, "after_ids": [g.id for g in ready]}
            sp.title += f" (after {_join_and(names)})"
            sp.detail = (f"Buy {_join_and(names)} first: with Nature's Subsidy they only need you to hold the Seeds, "
                         f"while this spends {fmt(cost)}. " + sp.detail)
    return goals


GARDENER_MIN_SHARE = 0.25   # turn Echo Gardener on only if it adds >= 25% to your Echo Seed income ...
GARDENER_MAX_LOSS = 0.05    # ... and drains < 5% off what held Seeds multiply (Dune Bloom)


def apply_gardener_toggle(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Echo Gardener's auto toggle runs the flowerbed anywhere: 1T Sunflower Seeds per tick (1/s) while you have them,
    i.e. it eats all your Seed income. So it's only worth running when nothing is saving up Seeds (with Nature's
    Subsidy you must HOLD the price), Echo Seed buys remain, and the drain doesn't cost much held-Seed bonus.
    Suggests flipping the toggle only when your setting is the wrong one."""
    save = ctx["save"]
    if sun_level(ctx, ECHO_GARDENER) < 1:
        return goals
    auto = bool(save.get("echoGardenerAuto"))
    seeds = have_amount(ctx, "sunflowerSeeds")
    seed_r = rate_of(ctx, "sunflowerSeeds", rates)                    # Seeds/h (measured net; ~0 while it drains)
    per_tick = 2 if sun_level(ctx, ECHO_FERTILE) >= 1 else 1
    sf = int(ctx["lvl"].get("s_echo_sunflower") or 0)
    bee = 1.25 if sun_level(ctx, "d_archivist_echo_bee_visit") >= 1 else 1.0
    sf_rate = sf / 5 * bee * 3600
    bed_rate = per_tick * min(3600.0, seed_r / FLOWERBED_SEEDS) if seed_r and not auto else None
    # what is saving up Sunflower Seeds (unaffordable seed goals), nearest first
    saving = sorted((g for g in goals if goal_currency(g) == "sunflowerSeeds" and not g.action_now
                     and (g.extra or {}).get("cost") and float(g.extra["cost"]) > seeds
                     and (g.extra or {}).get("held") != "locked" and not (g.extra or {}).get("info")),
                    key=lambda g: float(g.extra["cost"]))
    echo_left = any(goal_currency(g) == "echoSeeds" for g in goals)
    # held-Seed bonuses at ~1T (what the drain leaves) vs now
    loss, parts = 1.0, []          # (not Seed Synergy: it reads your peak Seeds this evolution, which draining keeps)
    st = dm.DesertState.from_save(save)
    if st.has("d_desert_popcorn_spawn_rate"):
        a, b = dm.dune_bloom_mult(seeds), dm.dune_bloom_mult(min(seeds, FLOWERBED_SEEDS))
        loss *= b / a if a else 1
        parts.append(f"Dune Bloom x{a:.2f} → x{b:.2f} Golden Popcorn")
    loss_txt = ", ".join(parts)
    reasons = []
    if saving:
        g0 = saving[0]
        reasons.append(f"you're saving Seeds for {g0.title.removeprefix('Buy ')} ({fmt(float(g0.extra['cost']))}, have {fmt(seeds)})"
                       + (f" and {len(saving) - 1} more Seed goal{'s' if len(saving) > 2 else ''}" if len(saving) > 1 else ""))
    if 1 - loss >= GARDENER_MAX_LOSS and (bed_rate is None or bed_rate < GARDENER_MIN_SHARE * max(sf_rate, 1)):
        reasons.append(f"draining your Seeds to ~1T would cut {loss_txt}")
    if not echo_left:
        reasons.append("there's nothing left to buy with Echo Seeds")
    want = not reasons
    if want == auto:
        return goals
    gain = (f" It would add ~{fmt(bed_rate)} Echo Seeds/h" + (f" on top of your Echo Sunflowers' ~{fmt(sf_rate)}/h" if sf_rate else "")
            + "." if bed_rate else "")
    if want:
        title, detail = ("Echo Field: turn on Echo Gardener's auto toggle (nothing needs your Sunflower Seeds now)",
                         "It runs the Echo Flowerbed anywhere, 1T Sunflower Seeds per tick, so it uses all your Seed "
                         f"income for {per_tick} Echo Seed{'s' if per_tick > 1 else ''} per 1T." + gain
                         + " Turn it off again when you need to save Seeds for something (Nature's Subsidy needs you "
                           "to hold the price).")
    else:
        title = "Echo Field: turn Echo Gardener's auto toggle OFF — " + reasons[0]
        detail = ("Echo Gardener spends 1T Sunflower Seeds every second while you have them, which is all your Seed "
                  f"income, so your Seeds can't build up while it runs. Off because {_join_and(reasons)}." + gain
                  + (f" Your Echo Sunflowers still make ~{fmt(sf_rate)} Echo Seeds/h for free." if sf_rate else ""))
    goals.append(Goal(id=f"echo:gardener:{'on' if want else 'off'}", category="Echo Field", title=title, detail=detail,
                      progress=0.9, eta_s=0.0, action_now=True,
                      check={"kind": "flag_is", "path": ["echoGardenerAuto"], "value": want},
                      extra={"bonus": 25 if not want else 12, "cost": 0, "free": True}))
    return goals


def apply_seed_order(goals: list[Goal]) -> list[Goal]:
    """While the Echo Seeds main goal runs, other Echo Seed buys wait for its order (free production and Seed
    efficiency first): only what that plan buys now stays a buy-now goal."""
    plan = next((g for g in goals if g.id.startswith("echo:seeds:")), None)
    if not plan:
        return goals
    now = set((plan.extra or {}).get("seed_plan_now") or [])
    sf0, sf1 = (plan.extra or {}).get("seed_plan_sf") or (0, 0)
    for g in goals:
        ex = g.extra or {}
        if g is plan or goal_currency(g) != "echoSeeds" or ex.get("main") or ex.get("free"):
            continue
        g.extra = {**ex, "seed_planned": True}        # the plan sets the order: the shared budget leaves these alone
        cid = (g.check or {}).get("id")
        if cid == "s_echo_sunflower" and sf1 > sf0:   # buy up to the plan's level, not what the balance alone covers
            k = sf1 - sf0
            g.title = f"Echo Sunflowers → lvl {sf1}" + buy_n(k)
            g.check = {**g.check, "level": sf1}
            g.extra = {**g.extra, "levels_affordable": k}
            g.action_now = True
            continue
        if cid in now or not g.action_now:
            continue
        g.action_now = False
        g.extra = {**(g.extra or {}), "held": "Echo Seeds order", "penalty": 15}
        lv_ck = (g.check or {}).get("level")      # a held goal no longer says how many levels to buy
        g.title = BUY_N_RE.sub("", g.title)
        if lv_ck:
            g.title = re.sub(r"→ lvl \d+", f"→ lvl {lv_ck}", g.title, count=1)
        g.title += " (after the Echo Seeds plan)"
        g.detail = ("Wait: the Echo Seeds main goal spends Echo Seeds in a set order (Echo Sunflowers, Fertile Flowerbed, "
                    "then Echo Gardener), because every flowerbed tick costs 1T Sunflower Seeds. " + g.detail)
    return goals


ECHO_SF_WAIT_H = 2.0        # other Echo Seed buys wait for a worthwhile Echo Sunflower level this close


def echo_sf_plan(ctx: dict, rates: dict) -> dict | None:
    """After Echo Gardener (the Echo Seeds plan is gone), Echo Sunflower levels are still the only buy that raises
    Echo Seed income directly: each adds 1 Echo Seed per 5 s (x1.25 with Bee Visit) on any map. A level of cost C
    adding r/h is bought first when it finishes the rest of your Echo Seed spending S sooner:
    C/R + S/(R+r) < S/R  <=>  C < S*r/(R+r)  (R = today's Echo Seeds/h). None = no level is worth it first.
    k = levels affordable now (toward tgt); wait_h = time to the next level when none is."""
    if sun_level(ctx, ECHO_GARDENER) < 1 or "s_echo_sunflower" not in LVL or not lvl_available(ctx, "s_echo_sunflower"):
        return None
    u = LVL["s_echo_sunflower"]
    lv, mx = int(ctx["lvl"].get("s_echo_sunflower") or 0), int(u.get("maxLevel") or 20)
    if lv >= mx:
        return None
    bee = 1.25 if sun_level(ctx, "d_archivist_echo_bee_visit") >= 1 else 1.0
    r = 3600 / 5 * bee                                       # Echo Seeds/h per level
    R = max(rate_of(ctx, "echoSeeds", rates), lv * r, 1.0)
    S = 0.0                                                  # everything else still to buy with Echo Seeds
    for x in UPG.values():
        if x.get("costCurrency") == "echoSeeds" and sun_level(ctx, x["id"]) < (x.get("maxLevel") or 1):
            S += sum(_sun_cost(x, k) or 0 for k in range(sun_level(ctx, x["id"]), x.get("maxLevel") or 1))
    for x in LVL.values():
        if x.get("costCurrency") == "echoSeeds" and x["id"] != "s_echo_sunflower":
            S += sum(level_cost(x, k) for k in range(int(ctx["lvl"].get(x["id"]) or 0), int(x.get("maxLevel") or 1)))
    tgt, Rp = lv, R
    while tgt < mx and level_cost(u, tgt) < S * r / (Rp + r):
        tgt, Rp = tgt + 1, Rp + r
    if tgt <= lv:
        return None
    have = have_amount(ctx, "echoSeeds")
    k, spent = 0, 0.0
    while lv + k < tgt and spent + level_cost(u, lv + k) <= have:
        spent += level_cost(u, lv + k)
        k += 1
    c0 = level_cost(u, lv)
    return {"lv": lv, "tgt": tgt, "k": k, "spent": spent, "r": r, "R": R, "S": S, "c0": c0, "have": have,
            "wait_h": 0.0 if k else (c0 - have) / R}


def apply_echo_sf_first(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Rank the Echo Sunflowers levels from echo_sf_plan first; other Echo Seed buys go after (or wait for it)."""
    pl = echo_sf_plan(ctx, rates)
    sfg = next((g for g in goals if (g.check or {}).get("id") == "s_echo_sunflower"), None)
    if not pl or not sfg:
        return goals
    lv, tgt, k, r, R, S, c0, have, wait_h = (pl[x] for x in ("lv", "tgt", "k", "r", "R", "S", "c0", "have", "wait_h"))
    why = (f"Each level adds ~{fmt(r)} Echo Seeds/h on any map (you make ~{fmt(R)}/h), so lvl {lv + 1} ({fmt(c0)}) pays "
           f"back in ~{_h(c0 / r * 3600)}. Up to lvl {tgt}, each level makes the rest of your Echo Seed buys "
           f"({fmt(S)} Echo Seeds) arrive sooner than buying them first; past that, costs (x2.5 per level) outrun the gain.")
    to = lv + k if k else lv + 1
    sfg.title = (f"Echo Sunflowers → lvl {to}" + buy_n(max(1, k))
                 + f" (more Echo Seeds first{f'; worth it up to lvl {tgt}' if tgt > to else ''})")
    sfg.check = {**sfg.check, "level": to}
    sfg.detail = why + " " + sfg.detail
    sfg.extra = {**(sfg.extra or {}), "seed_planned": True, "levels_affordable": k, "bonus": max((sfg.extra or {}).get("bonus", 0), 30)}
    sfg.extra.pop("penalty", None)
    sfg.action_now = k > 0
    if not k:
        sfg.eta_s = wait_h * 3600
    for g in goals:
        if g is sfg or goal_currency(g) != "echoSeeds" or not g.action_now or (g.extra or {}).get("free"):
            continue
        g.extra = {**(g.extra or {}), "seed_planned": True}
        left = have - pl["spent"]
        cid = (g.check or {}).get("id")
        cost = (level_cost(LVL[cid], int(ctx["lvl"].get(cid) or 0)) if cid in LVL else
                (_sun_cost(UPG[cid], sun_level(ctx, cid)) or 0) if cid in UPG else float(g.extra.get("cost") or 0))
        if k and cost > left:
            g.action_now = False
            g.extra.update({"held": "Echo Sunflowers first", "penalty": max(g.extra.get("penalty", 0), 15)})
            g.title = BUY_N_RE.sub("", g.title) + " (after Echo Sunflowers)"
            g.detail = (f"Wait: Echo Sunflowers → lvl {lv + k} comes first (it raises Echo Seed income) and leaves "
                        f"{fmt(left)} Echo Seeds. " + g.detail)
        elif k:
            g.extra["after_ids"] = [sfg.id]
            g.title += " (after Echo Sunflowers)"
            g.detail = f"Buy Echo Sunflowers → lvl {lv + k} first: it raises Echo Seed income. " + g.detail
        elif wait_h <= ECHO_SF_WAIT_H:
            g.action_now = False
            g.extra.update({"held": "Echo Sunflowers first", "penalty": max(g.extra.get("penalty", 0), 15)})
            g.title = BUY_N_RE.sub("", g.title) + " (after Echo Sunflowers)"
            g.detail = (f"Wait: save for Echo Sunflowers lvl {lv + 1} first ({fmt(c0 - have)} more, ~{_h(wait_h * 3600)}); "
                        f"spending now would push back the income boost. " + g.detail)
    return goals


def gen_echo(ctx: dict, rates: dict) -> list[Goal]:
    """Echo Field (Dec 25 patch): Archivist's Branch consumes the Archivist's Book and opens the Echo tree.
    Until then one roadmap goal lists the whole prerequisite chain; once open, gen_sunflower lists the Echo buys."""
    uid = "d_unlock_archivist_tree"
    u = UPG.get(uid)
    if not u:
        return []
    if sun_level(ctx, uid) >= 1:
        if ECHO_FIELD not in UPG:
            return []
        if sun_level(ctx, ECHO_FIELD) >= 1:
            return _echo_manual_goal(ctx, rates)
        main = ctx["evo"] >= 6 and not (ctx["save"].get("expedition") or {}).get("hasFedRefugeMonster")
        nodes = sum(1 for e in GD.get("echoTree") or [])
        ef = UPG[ECHO_FIELD]
        return [Goal(id=f"sun:{ECHO_FIELD}:1", category="Main" if main else "Echo Field",
                     title=("Main goal 1/2: Echo Popcorn for the Portal — " if main else "")
                           + f"Buy {_nm(ef)} (free) in the Archivist tree",
                     detail=(f"It costs nothing and opens the Archivist tree: Echo Popcorn and Echo Seeds, {nodes - 1} more "
                             f"Archivist talents and the Echo shop levels (Echo Value, Resonant Field, …). "
                             + ("Step 2 is feeding 100B Echo Popcorn to the Passage Refuge monster to open the Portal. "
                                if main else "")
                             + (ef.get("description") or "")),
                     progress=1.0, eta_s=0.0, action_now=True,
                     check={"kind": "sun_level", "id": ECHO_FIELD, "level": 1},
                     extra={"bonus": 40, "cost": 0, "free": True, **({"main": True} if main else {})})]
    owned = {k for k, v in ctx["sun"].items() if (v or 0) >= 1}
    path = _path(ctx, uid, owned, {}) or []
    steps, need = [], {}
    for sid in path:
        su = UPG[sid]
        c = _sun_cost(su, sun_level(ctx, sid)) or 0
        cur = su.get("costCurrency")
        steps.append(f"{_nm(su)} ({fmt(c)} {CURRENCY_NAMES.get(cur, cur)})")
        need[cur] = need.get(cur, 0) + c
    book = have_amount(ctx, "archivist_book")
    gates = []
    if not em.archivist_defeated(ctx["save"]) and book < 1:
        gates.append("defeat the Archivist on Floor 9 for the Archivist's Book")
    if ctx["evo"] < (u.get("evolutionRequired") or 0):
        gates.append(f"reach Evolution {u['evolutionRequired']}")
    short = {c: max(0, n - have_amount(ctx, c)) for c, n in need.items() if c != "archivist_book"}
    etas = [eta_for(ctx, c, n + have_amount(ctx, c), rates) for c, n in short.items() if n > 0]
    eta = None if gates or any(e is None for e in etas) else max(etas, default=0.0)
    first = path[0] if path else uid
    ready = not gates and first == uid and book >= 1
    nodes = sum(1 for e in GD.get("echoTree") or [])
    main = ctx["evo"] >= 6 and not (ctx["save"].get("expedition") or {}).get("hasFedRefugeMonster")
    title = ("Buy Archivist's Branch — opens the Echo Field" if ready else
             f"unlock Archivist's Branch ({len(path)} buys, next {_nm(UPG[first])})")
    title = (f"Main goal 1/2: Echo Popcorn for the Portal — {title[0].lower() + title[1:]}" if main
             else title if ready else "Echo Field: " + title)
    detail = (("Step 1 of 2 toward the Portal: the Echo Field earns Echo Popcorn, and step 2 is feeding 100B of it to "
               "the Passage Refuge monster. " if main else "")
              + f"Opens the Echo Field: Echo Popcorn, Echo Seeds and a {nodes}-upgrade permanent Echo tree (Dec 25 patch), "
              f"and the Abyssal Workshop at the Fish Market (Hook Memory, Shiny Hooks). "
              f"Costs the Archivist's Book (have {fmt(book)}). "
              + (f"First: {'; '.join(gates)}. " if gates else "")
              + ("Buy in order: " + " → ".join(steps) + "." if steps else ""))
    tot = sum(need.get(c, 0) for c in short) or 1
    prog = 1 - sum(short.values()) / tot if short else (1.0 if book >= 1 else 0.0)
    ex = {"bonus": 6} if not gates else {"penalty": 4}
    if main:
        ex = {**ex, "main": True, "eta_bonus": 40}
    return [Goal(id=f"echo:unlock:{first}", category="Main" if main else "Echo Field", title=title, detail=detail,
                 progress=max(0.0, min(1.0, prog)), eta_s=eta, action_now=ready,
                 check={"kind": "sun_level", "id": first, "level": 1}, extra=ex)]


def gen_market(ctx: dict, rates: dict) -> list[Goal]:
    """Fish Market contracts: which to accept, when to claim (stat buffs: right before the next boss fight), the fish
    they need (never the copies reserved for crafting), reputation, shiny baits."""
    save, s = ctx["save"], ctx["setup"]
    if not mkm.unlocked(save):
        return []
    m = mkm.market(save)
    rep = float(m.get("contractReputationXp") or 0)
    lvl = mkm.rep_level(rep)
    slots = mkm.slot_limit(lvl)
    accepted = m.get("acceptedContracts") or []
    active = mkm.active_buff_count(save)
    nb = next((f for f in range(1, 10) if em.boss_clears(save).get(f, 0) == 0), None)
    boss = (nb, em.FLOOR[nb][3], pm.requirement("boss", nb)[0]) if nb else None
    p = ctx.get("_parrot")
    refresh_s = max(0.0, float(m.get("nextRefreshAt") or 0) / 1000 - time.time())
    cooldown_s = max(0.0, float(m.get("contractAcceptCooldownUntil") or 0) / 1000 - time.time())
    goals: list[Goal] = []
    all_c = mkm.contracts(save, s, p, boss)
    late = parrot_done(save)
    if late:                                          # a Parrot buff is only worth its reputation now, if the fish are there
        for c in all_c:
            if c["buff"].startswith("expedition_"):
                c["val"] = {**c["val"], "hours": 0.0, "kind": "rep", "hold": False, "short": "only worth the reputation",
                            "note": "your Parrot doesn't need this buff any more, so it's only worth the reputation"}
        all_c = [c for c in all_c if not c["buff"].startswith("expedition_") or c["ready"] and lvl < len(mkm.REP_LEVELS)
                 and not c["ready_eats_reserved"]]
    goal = fo.goal(save)
    last = roles(ctx).keep_shinies()
    for c in all_c:
        c["fit"] = fo.CONTRACT_FIT.get(goal, {}).get(c["val"]["kind"], 1)
        c["worth"] = c["val"]["hours"] * c["fit"]
        c["last"] = [r["name"] for r in c["reqs"] if r["shiny"] and r["fishId"] in last]
    for c in all_c:
        bn = mkm.BUFF_NAME.get(c["buff"], c["buff"])
        reward = f"+{c['value'] * 100:.0f}% {bn} for {c['dur_h']:.1f} h, +{c['rep']} reputation"
        fish = ", ".join(f"{r['count']} {r['name']}" for r in c["reqs"])
        have = "; ".join(f"{r['name']} {r['owned']}/{r['count']}" + (f" ({r['reserved']} reserved for crafting)" if r["reserved"] else "")
                         + (_shiny_hunt_txt(ctx, r) if r.get("shiny_plan") else
                            (f" — {r['where']}" if r["where"].startswith("nowhere") else f" — catch at {r['where']}") if r["short_spare"] and r["where"] else "") for r in c["reqs"])
        val = c["val"]
        if goal and c["fit"] != 1 and val["hours"] >= .05:
            fits = f"fits your {fo.NAME[goal]} goal" if c["fit"] > 1 else f"doesn't help your {fo.NAME[goal]} goal much"
            val = {**val, "note": f"{val['note']} ({fits})"}
        hrs = c["worth"]
        bonus = min(45.0, 12 * math.log2(1 + hrs))
        minor = hrs < 0.5
        cid = c["id"]
        check = {"kind": "market_gone", "id": cid}
        warn = (" Careful: claiming takes the fish from your inventory even if they're reserved for a rod/hook/upgrade — "
                "you'd eat reserved copies.") if c["ready_eats_reserved"] else ""
        if c["last"]:
            warn += f" Careful: it takes your last {_join_and(c['last'])}, which you need for Portal record attempts."
            c["ready_eats_reserved"] = True                   # never a "do it now"
        base = dict(category="Fishing", check=check, progress=_mkt_progress(c))
        if c["status"] == "accepted":
            if c["ready"]:
                if val["kind"] == "fight" and val.get("hold"):
                    goals.append(Goal(id=f"market:hold:{cid}", title=f"Fish Market: hold contract ({reward}) — claim closer to {boss[1]}",
                                      detail=f"You have the fish ({have}). The buff starts when you claim and lasts {c['dur_h']:.1f} h, "
                                             f"so wait: {val['note']}. This turns into 'claim now' once the fight is within the buff's duration.",
                                      extra={"held": "claim later", "bonus": bonus / 2}, **base))
                elif active >= slots:
                    run = mkm.active_buffs(save, p, boss, s=s)
                    for b in run:
                        b["worth"] = b["hours"] * fo.CONTRACT_FIT.get(goal, {}).get(b["kind"], 1)
                    sn = val.get("short") or val["note"]
                    first = run[0] if run else None
                    weakest = min(run, key=lambda b: b["worth"]) if run else None
                    running = "; ".join(f"+{b['value'] * 100:.0f}% {b['name']} ({_h(b['left_h'] * 3600)} left)" for b in run)
                    free_at = time.strftime("%H:%M", time.localtime(time.time() + first["left_h"] * 3600)) if first else "?"
                    if weakest and hrs > 1.2 * weakest["worth"] + 0.25:
                        goals.append(Goal(id=f"market:claim:{cid}", title=f"Fish Market: claim contract now, replacing "
                                          f"+{weakest['value'] * 100:.0f}% {weakest['name']} ({reward})",
                                          detail=f"All {slots} contract-buff slots are busy ({running}). The game lets you replace one "
                                                 f"when you claim. Replace the {weakest['name']} buff: its remaining {_h(weakest['left_h'] * 3600)} "
                                                 f"is worth ~{_h(weakest['hours'] * 3600)} vs ~{_h(val['hours'] * 3600)} for this one. "
                                                 f"{sn[:1].upper() + sn[1:]}.{warn}",
                                          eta_s=0, action_now=not c["ready_eats_reserved"],
                                          extra={"bonus": bonus, "eta_bonus": bonus / 2}, **base))
                    else:
                        goals.append(Goal(id=f"market:claim:{cid}", title=f"Fish Market: claim contract when a buff slot frees "
                                          f"(~{free_at}, in {_h(first['left_h'] * 3600) if first else '?'}) ({reward})",
                                          detail=f"All {slots} contract-buff slots are busy ({running}). The first frees when "
                                                 f"+{first['value'] * 100:.0f}% {first['name']} runs out at ~{free_at}. "
                                                 f"Replacing a running buff isn't worth it: the weakest has ~{_h(weakest['hours'] * 3600)} "
                                                 f"of value left vs ~{_h(val['hours'] * 3600)} for this one ({sn})."
                                          if first else f"All {slots} contract-buff slots are busy. {val['note']}.",
                                          eta_s=first["left_h"] * 3600 if first else None,
                                          extra={"held": f"slot frees ~{free_at}", "bonus": bonus / 2}, **base))
                else:
                    no_hold = (" Turning it in now also gives the reputation (toward more contract slots) and frees the "
                               "contract slot.") if val["kind"] == "fight" else ""
                    if active + 1 >= slots:
                        # this claim takes the last buff slot: is another accepted contract more deserving of it?
                        rivals = [o for o in all_c if o["status"] == "accepted" and o["id"] != cid
                                  and o["worth"] > hrs and (o["ready"] or o["catch_h"] < 2)]
                        if rivals:
                            r0 = max(rivals, key=lambda o: o["worth"])
                            rb = mkm.BUFF_NAME.get(r0["buff"], r0["buff"])
                            no_hold += (f" Careful: this takes your last contract-buff slot ({active}/{slots} used). Your "
                                        f"+{r0['value'] * 100:.0f}% {rb} contract is worth more (~{_h(r0['val']['hours'] * 3600)} vs "
                                        f"~{_h(val['hours'] * 3600)}) and is " + ("ready" if r0["ready"] else
                                        f"~{_h(r0['catch_h'] * 3600)} of fishing away") + ", so claim that one first.")
                            bonus = bonus / 3
                        else:
                            no_hold += f" This uses your last contract-buff slot ({active + 1}/{slots})."
                    goals.append(Goal(id=f"market:claim:{cid}", title=f"Fish Market: claim contract now ({reward})",
                                      detail=f"Deliver {fish} ({have}). {val['note'][:1].upper() + val['note'][1:]}.{no_hold}{warn}",
                                      eta_s=0, action_now=not c["ready_eats_reserved"],
                                      extra={"bonus": bonus + 5, "eta_bonus": bonus}, **base))
            else:
                eta = c["catch_h"] * 3600 if c["catch_h"] != math.inf else None
                poor = hrs < .5 and val["kind"] == "fish"      # e.g. more speed when you already reel at the fastest
                if poor:
                    warn += " The buff isn't worth fishing for; finish it only if the fish come along anyway, for the reputation."
                goals.append(Goal(id=f"market:fish:{cid}", title=f"Fish Market: collect {fish} for your contract ({reward})",
                                  detail=f"{have}. {val['note'][:1].upper() + val['note'][1:]}." + warn,
                                  eta_s=eta, extra={"bonus": bonus, "eta_bonus": bonus / 2, **({"penalty": 30} if poor else {}),
                                                    **({"gear": gr} if (gr := _market_gear(s, c)) else {})}, **base))
            continue
        # an offer
        if len(accepted) >= slots or cooldown_s > 0:
            why = f"accept cooldown {_h(cooldown_s)}" if cooldown_s > 0 else f"all {slots} contract slots used"
            if not minor:
                goals.append(Goal(id=f"market:offer:{cid}", title=f"Fish Market offer worth taking: {fish} → {reward}",
                                  detail=f"{val['note'][:1].upper() + val['note'][1:]}. Can't accept now ({why}); offers refresh in {_h(refresh_s)}.",
                                  extra={"held": why, "bonus": bonus / 2}, **base))
            continue
        if minor and not c["ready"]:
            continue          # small buff and you'd have to go fishing for it: skip
        now_ok = c["ready"] and not (val["kind"] == "fight" and val.get("hold"))
        act = "accept and claim now" if now_ok else "accept now"
        when = ("" if now_ok else
                (" Then collect the fish (seagulls target fish for accepted contracts)" if not c["ready"] else " You have the fish; hold it")
                + (f". {val['note'][:1].upper() + val['note'][1:]}" if val["kind"] == "fight" else f". {val['note']}") + ".")
        goals.append(Goal(id=f"market:offer:{cid}", title=f"Fish Market: {act} — {fish} → {reward}",
                          detail=f"Offer expires in {_h(refresh_s)} (daily refresh). {have}." + when
                                 + (f" {val['note'][:1].upper() + val['note'][1:]}." if now_ok else "")
                                 + " Reputation raises the contract slots (3 at level 3, 4 at level 5) and contract rewards." + warn,
                          eta_s=0 if (now_ok or not minor) else None, action_now=not c["ready_eats_reserved"],
                          extra={"bonus": bonus + (5 if c["ready"] else 0), "eta_bonus": bonus, "penalty": 15 if minor else 0},
                          **base))
    rr = mkm.reroll(save, s)
    worth_it = any(c["status"] != "accepted" and (c["worth"] >= .5 or c["ready"]) for c in all_c)
    if rr and not worth_it and len(accepted) < slots and cooldown_s <= 0:
        cost, moneta = rr["cost"], have_amount(ctx, "monetariaMoneta")
        if cost <= mkm.REROLL_MAX_SHARE * moneta:
            n = int(m.get("rerollIndex") or 0)
            left = (f"{rr['left']} free reroll{'s' if rr['left'] != 1 else ''} left today." if not cost else
                    f"Your free rerolls are used up. This is paid reroll {rr['n']} of {len(mkm.PAID_REROLLS)} today and costs "
                    f"{fmt(cost)} Moneta (you have {fmt(moneta)}).")
            goals.append(Goal(id=f"market:reroll:{m.get('dailyCycle')}:{n + 1}", category="Fishing",
                              title="Fish Market: reroll the contract offers" + (f" for {fmt(cost)} Moneta (optional)" if cost else " (free)"),
                              detail=f"No offer is worth a contract slot right now, and you have {slots - len(accepted)} free. {left} "
                                     f"Accepted contracts stay. New offers come anyway in {_h(refresh_s)}.",
                              progress=1.0, eta_s=0.0, action_now=True,
                              check={"kind": "path_at_least", "path": ["aquarium", "market", "rerollIndex"], "value": n + 1},
                              extra={"spend": {"monetariaMoneta": cost}, "currency": "monetariaMoneta", "cost": cost, "penalty": 25}
                              if cost else {"spend": {}}))
    nxt = mkm.REP_LEVELS[lvl] if lvl < len(mkm.REP_LEVELS) else None
    if nxt is not None:
        goals.append(Goal(id=f"market:rep:{lvl + 1}", category="Fishing",
                          title=f"Fish Market reputation level {lvl + 1} ({fmt(rep)}/{fmt(nxt)} rep)",
                          detail=f"Level {lvl}: {slots} contract slots. Level 3 → 3 slots, level 5 → 4; each level makes "
                                 "contracts rarer and their buffs +4.5% stronger / +3.5% longer. Claim contracts to earn rep.",
                          progress=rep / nxt, check={"kind": "path_at_least", "path": ["aquarium", "market", "contractReputationXp"],
                                                     "value": nxt}, extra={"penalty": 20}))
    sb = mkm.shiny_bait_pick(s)
    if sb:
        b = sb["bait"]
        cost = next((c_["count"] for c_ in b.get("cost") or [] if c_.get("id") == "monetariaMoneta"), None)
        goals.append(Goal(id=f"market:shinybait:{b['id']}", category="Fishing",
                          title=f"Shiny hunting: {fm._iname(b['id'])} (x{b['effect']['value']} shiny chance, {sb['type']} fish)",
                          detail=f"Unlocked by the Fish Market{f', {fmt(cost)} Moneta each' if cost else ''}. {len(sb['missing'])} "
                                 f"{sb['type']} species in your Aquarium still lack their shiny (each shiny adds Aquarium points and "
                                 f"a x3 fish buff). Worth it when you fish {sb['type']} spots anyway.",
                          check={"kind": "flag", "path": ["_never_"]}, extra={"penalty": 25}))
    return goals


def _market_gear(s: fm.Setup, c: dict) -> list[dict]:
    """Setups for the contract fish you still need: the shiny-hunt setup for shiny ones, else the best catch setup."""
    out = []
    for r in c["reqs"]:
        if not r["short_spare"]:
            continue
        if r.get("shiny_plan"):
            u = r["shiny_plan"]["best"]
            gear = " + ".join(x for x in (f"{fm.ROD[u['rod']]['name']} rod" if u["rod"] in fm.ROD else None,
                                          fm._iname(u["bait"]) if u["bait"] else "no bait",
                                          fm._iname(u["hook"]) if u["hook"] else "no hook",
                                          fm._iname(u["lure"]) if u["lure"] else "no lure") if x)
            out.append({"fish": r["name"], "gear": gear, "where": fm.LOC_NAME.get(u.get("loc") or fm.BRIDGE, "the Bridge")})
            continue
        bs = fm.best_setup_for(s, r["fishId"]) if r["fishId"] in fm.FISH else []
        if bs:
            out.append(gear_item(None, bs[0], r["name"]))
    return out


def _shiny_hunt_txt(ctx: dict, r: dict) -> str:
    """Birb setup for a shiny requirement: shiny bait (if it pays) vs the plain type bait, time and bait to buy."""
    plan = r["shiny_plan"]
    b, plain, sb = plan["best"], plan["plain"], plan["shiny_bait"]
    mon = have_amount(ctx, "monetariaMoneta")
    use = b
    if b["shiny_bait"] and b["bait_cost"] > mon and plain:
        use = plain                                   # can't afford the shiny bait for the whole hunt
    gear = " + ".join(x for x in (fm.ROD[use["rod"]]["name"] if use["rod"] in fm.ROD else None,
                                  fm._iname(use["bait"]) if use["bait"] else None,
                                  fm._iname(use["hook"]) if use["hook"] else None,
                                  fm._iname(use["lure"]) if use["lure"] else None) if x)
    at = fm.floor_label(use["floor"]) if use.get("floor") else fm.LOC_NAME.get(use.get("loc") or fm.BRIDGE, "the Bridge")
    txt = (f" — fish at {at} with {gear}: ~{_h(use['hours'] * 3600)} (~{fmt(use['catches'])} catches at "
           f"{use['chance_now'] * 100:.2g}% shiny per catch, pity included)")
    if use["shiny_bait"]:
        txt += (f"; buy ~{fmt(math.ceil(use['catches']))} {fm._iname(use['bait'])} (1 per catch, ~{fmt(use['bait_cost'])} Moneta, "
                f"have {fmt(mon)})" + (f", vs ~{_h(plain['hours'] * 3600)} with {fm._iname(plain['bait']) if plain['bait'] else 'no bait'}"
                                       if plain else ""))
    elif sb and b["shiny_bait"]:
        txt += (f"; {fm._iname(sb['id'])} would take ~{_h(b['hours'] * 3600)} but needs ~{fmt(b['bait_cost'])} Moneta "
                f"(have {fmt(mon)})")
    return txt


def _mkt_progress(c: dict) -> float:
    tot = sum(r["count"] for r in c["reqs"]) or 1
    return sum(min(r["owned"], r["count"]) for r in c["reqs"]) / tot


def apply_rebirb_budget(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Popcorn is the Rebirb payout. When a Rebirb is due, hold popcorn buys and the Golden Popcorn upgrades it would
    wipe; otherwise say what spending popcorn costs in payout."""
    a = rebirb_info(ctx, rates)
    if not a:
        return goals
    due = rebirb_due(ctx, rates)
    for g in goals:
        if g.id.startswith(("rebirb:", "plan:", "desert:dave:")):
            continue
        cur, cid = goal_currency(g), (g.check or {}).get("id")
        cost = (g.extra or {}).get("cost")
        if cost == 0 and (g.extra or {}).get("free"):
            continue    # free buy: nothing to hold back
        if cost is None and (g.check or {}).get("kind") == "lvl_level" and cid in LVL:
            cost = level_cost(LVL[cid], int(ctx["lvl"].get(cid) or 0))
        if due and (cur == "popcorn" or cid in RESET_ON_REBIRB_GP):
            why = ("spends popcorn that's worth more as Rebirb payout" if cur == "popcorn"
                   else "gets wiped by the Rebirb; rebuy it right after")
            g.detail = f"Wait until after your Rebirb: this {why}. " + g.detail
            g.extra = {**(g.extra or {}), "held": "after Rebirb", "penalty": 35}
            g.action_now = False
            g.title += " (after Rebirb)"
        elif cid == "p_value" and (g.check or {}).get("kind") == "lvl_level":
            _popcorn_value_test(ctx, rates, a, g)
        elif cur == "popcorn" and cost:
            g.detail += (f" Costs {fmt(cost * a['k'])} feathers of Rebirb payout"
                         + (f" (pushes the Rebirb back ~{_h(cost / rates['popcorn'] * 3600)})" if rates.get("popcorn") else "") + ".")
    return goals


def gen_gp_mult(ctx: dict, rates: dict) -> list[Goal]:
    """Rebirb shop GOLDEN POPCORN MULT (after Gilded Catalyst): x2 Golden Popcorn per level from level 2, paid in feathers."""
    u = LVL.get(GPM)
    if not u or sun_level(ctx, GPM_UNLOCK) < 1:
        return []
    L, mx = int(ctx["lvl"].get(GPM) or 0), u.get("maxLevel") or 7
    if L >= mx:
        return []
    to = max(L + 1, 2)                                   # level 1 alone does nothing: go straight to 2
    cost = sum(level_cost(u, l) for l in range(L, to))
    have = have_amount(ctx, "goldenFeathers")
    while to < mx and cost + level_cost(u, to) <= have:   # buy every level you can afford at once
        cost += level_cost(u, to)
        to += 1
    n = to - L
    nxt_cost = level_cost(u, to) if to < mx else None
    detail = (f"Golden Popcorn x{gpm_mult(L)} → x{gpm_mult(to)}"
              + (" (level 1 is only an unlock step at x1, so level 1 is bought with level 2)" if L == 0 else "")
              + f" — {f'{n} levels cost' if n > 1 else 'costs'} {fmt(cost)} Golden Feathers (have {fmt(have)}). Every level doubles Desert income (all later "
                f"Golden Popcorn times halve).")
    if nxt_cost:
        detail += f" Next: lvl {to + 1} (x{gpm_mult(to + 1)}) for {fmt(nxt_cost)} feathers."
    detail += (" The feathers come from Golden Cascade on their own. Rebirbing gets them faster, but each popcorn Rebirb "
               "wipes Golden Popcorn Value, which costs Golden Popcorn to rebuy, so feathers aren't free for the road to "
               "Dave. The road weighs that and schedules Rebirbs only when they pay off. Feathers also buy the other "
               "Rebirb-shop upgrades.")
    return [Goal(id=f"desert:gpm:{to}", category="Desert",
                 title=f"Rebirb shop: Golden Popcorn Mult → lvl {to}/{mx}" + buy_n(n)
                       + f" (x{gpm_mult(L)} → x{gpm_mult(to)} Golden Popcorn)",
                 detail=detail, progress=min(1, have / cost) if cost else 1,
                 eta_s=eta_for(ctx, "goldenFeathers", cost, rates), action_now=have >= cost,
                 check={"kind": "lvl_level", "id": GPM, "level": to},
                 extra={"cost": cost, "currency": "goldenFeathers", "bonus": 28, "eta_bonus": 40})]


def gen_dave(ctx: dict, rates: dict) -> list[Goal]:
    """Top-priority roadmap: automate the Desert (Dave) as fast as possible."""
    dp = ctx["_dave"] = dave_plan(ctx, rates)
    if not dp:
        return []
    if dp.get("blocked"):
        u = UPG.get(DAVE, {})
        return [Goal(id="desert:dave:blocked", category="Desert", title="Automate the Desert: Dave isn't reachable yet",
                     detail=f"Dave (the only companion that collects Desert popcorn) needs Evolution {u.get('evolutionRequired')} "
                            f"and Parrot Rebirb {u.get('parrotRebirbRequired')}, plus its prerequisite chain.",
                     check={"kind": "never"}, extra={"info": True, "priority": 15})]
    steps = dp["steps"]
    if not steps:
        return []
    nxt = steps[0]
    have = have_amount(ctx, nxt["currency"])
    hrs = dp["hours"]
    lines = []
    for i, x in enumerate(steps[:10]):
        when = "" if x["at_h"] in (0, math.inf) else f" @ {_h(x['at_h'] * 3600)}"
        cost_txt = f"{fmt(x['cost'])} {CURRENCY_NAMES.get(x['currency'], x['currency'])}" if x["cost"] else x["why"]
        lines.append(f"{i + 1}. {x['name']} ({cost_txt}"
                     f"{', booster: ' + x['why'] if x.get('booster') else ''}){when}")
    more = f" … {len(steps) - 10} more steps." if len(steps) > 10 else ""
    if hrs is None:
        tot = "Farm the Desert a few minutes with the app open so it can time this."
    elif hrs == math.inf:
        tot = "A step needs a currency you aren't earning yet."
    else:
        tot = (f"Total ≈ {_h(hrs * 3600)} of Desert farming"
               + (f" (vs {_h(dp['baseline'] * 3600)} buying only the Dave path)" if dp.get("baseline") and dp["baseline"] > hrs * 1.05 else "")
               + ".")
    offline = "" if int(ctx["sun"].get("d_desert_core_mockup") or 0) >= 1 else \
        " Note: offline Desert collection also needs Desert Core."
    detail = (f"Dave is the only thing that collects Desert popcorn for you (the game only runs the Desert spawner in the "
              f"background once you own him). Until then every Golden Popcorn is manual. {tot} "
              f"Order: " + "; ".join(lines) + "." + more + offline)
    if nxt["id"] == "rebirb":
        rc = int(ctx["save"].get("rebirthCount") or 0)
        title = (f"Automate the Desert (Dave): Rebirb first (Golden Popcorn Value resets anyway)"
                 + (f" — Dave in ~{_h(hrs * 3600)} of Desert farming" if hrs not in (None, math.inf) else ""))
        return [Goal(id=f"desert:dave:rebirb:{rc + 1}", category="Desert", title=title, detail=detail, eta_s=0,
                     action_now=True, check={"kind": "path_at_least", "path": ["rebirthCount"], "value": rc + 1},
                     extra={"bonus": 30, "info": True, "dave_total_h": hrs})]
    is_lvl = nxt["id"] in LVL
    lv = int(ctx["lvl"].get(nxt["id"]) or (1 if nxt["id"] == "p_golden_popcorn_value" else 0)) if is_lvl else sun_level(ctx, nxt["id"])
    check = ({"kind": "lvl_level", "id": nxt["id"], "level": lv + 1} if is_lvl
             else {"kind": "sun_level", "id": nxt["id"], "level": lv + 1})
    eta = eta_for(ctx, nxt["currency"], nxt["cost"], rates)
    if nxt["currency"] in held_mults(ctx):
        h0 = have_amount(ctx, nxt["currency"])
        dip = held_dip(ctx, nxt["currency"], max(h0, nxt["cost"]), nxt["cost"], rates.get(nxt["currency"]) or 0)
        if dip:
            detail = f"Cost of spending them (held {CURRENCY_NAMES.get(nxt['currency'], nxt['currency'])} multiply income): {dip}. " + detail
    pmul = nxt.get("popcorn_mult") or 1
    extra_b = 15 if pmul > 1.0005 else 0     # also multiplies all popcorn (= Rebirb payout / cascade) forever
    return [Goal(id=f"desert:dave:{nxt['id']}:{lv + 1}", category="Desert",
                 title=f"Automate the Desert (Dave): buy {_lvl_name(nxt['name'])} next"
                       + (f" (x{pmul:g} all popcorn & feathers)" if extra_b else "")
                       + (f" — Dave in ~{_h(hrs * 3600)} of Desert farming" if hrs not in (None, math.inf) else ""),
                 detail=detail, progress=min(1, have / nxt["cost"]) if nxt["cost"] else 1, eta_s=eta,
                 action_now=have >= nxt["cost"], check=check,
                 extra={"cost": nxt["cost"], "currency": nxt["currency"], "bonus": 30 + extra_b, "eta_bonus": 45 + extra_b,
                        "priority": 30 + extra_b,
                        "dave_total_h": hrs})]


def gen_desert(ctx: dict, rates: dict) -> list[Goal]:
    plan = desert_plan(ctx, rates)
    if not plan["frontier"]:
        return []
    out: list[Goal] = []
    st = plan["state"]
    for rank, (uid, fr) in enumerate(plan["frontier"]):
        p = fr["best"]
        u = UPG[uid]
        lv = sun_level(ctx, uid)
        cost = _sun_cost(u, lv)
        cur = u["costCurrency"]
        have = have_amount(ctx, cur)
        own_eff, own_note = dm.effects(st, uid)
        mxd = u.get("maxLevel") or 1
        nd, totd = sun_levels_affordable(ctx, u, lv, have) if mxd > 1 and cur not in fm.FISH else (0, 0.0)
        lvl_txt = sun_lvl_txt(lv, nd, mxd)
        detail = f"{dm.effect_txt(own_eff, own_note) or u['description']} — costs {fmt(cost)} {fm.name(cur) if cur in fm.FISH else CURRENCY_NAMES.get(cur, cur)} (have {fmt(have)})."
        if p["target"] != uid:
            tgt = UPG[p["target"]]
            teff = next(e for s, e, n in p["effs"] if s == p["target"])
            tnote = next(n for s, e, n in p["effs"] if s == p["target"])
            detail += (f" Main reason: it leads to {tgt['name'].title()} ({dm.effect_txt(teff, tnote)}) in {len(p['steps'])} steps, "
                       f"total {_need_txt(p['need'])}" + (f", ~{_h(p['hours'] * 3600)} of " + ("Desert farming" if "goldenPopcorn" in p["need"] and gp_manual(ctx) else "income")
                          if 0 < p["hours"] < math.inf else "") + ".")
        later = []
        for q in plan["paths"]:
            if q["steps"][0] == uid and q["target"] not in (uid, p["target"]) and len(later) < 3:
                e, n = next((e, n) for s_, e, n in q["effs"] if s_ == q["target"])
                later.append(f"{UPG[q['target']]['name'].title()} ({dm.effect_txt(e, n)})")
        if later:
            detail += " Also opens: " + "; ".join(later) + "."
        long_shot = need_hm = False
        if cur in fm.FISH and have < cost:
            src, fh = fish_source(ctx, cur, int(cost - have))
            long_shot = fh is None or fh > LONG_SHOT_H
            b_, _ = _fish_setup(ctx, cur)
            need_hm = bool(b_) and hm_time(ctx, cur, b_, int(cost - have))["worth"] and not fm.hm_state(ctx["save"])["owned"]
            detail += " Get it: " + src + "." + (" Not worth farming before Hook Memory: unlock it first." if need_hm else
                                                 " A long shot: buy it if one turns up." if long_shot else "")
        if rank == 0 and not long_shot:
            detail += " Best Desert buy for the time it takes to afford."
        eta = eta_for(ctx, cur, cost, rates)
        if cur in fm.FISH and have < cost:
            eta = None
        if (cur == "goldenPopcorn" or "goldenPopcorn" in p["need"]) and gp_manual(ctx):
            if eta and cur == "goldenPopcorn" and p["target"] == uid:
                detail += f" ~{_h(eta)} of active Desert farming."
            elif not rates.get("goldenPopcorn_active") and rank == 0:
                detail += gp_time_note(ctx, rates)
            if uid == "d_desert_collared_dove" or p["target"] == "d_desert_collared_dove":
                detail += " Dave collects Desert popcorn for you, so Golden Popcorn keeps coming in while you fish or fight."
        out.append(Goal(id=f"desert:{uid}:{lv + 1}", category="Desert", title=f"Desert: buy {u['name'].title()}{lvl_txt}" + (" (after Hook Memory)" if need_hm else ""),
                        detail=detail, progress=min(1, have / cost) if cost else 1, eta_s=eta, action_now=have >= cost,
                        check={"kind": "sun_level", "id": uid, "level": lv + max(1, nd)},
                        extra={"cost": totd if nd > 1 else cost, "currency": cur, "bonus": max(0, 10 - 3 * rank),
                               "eta_bonus": max(0, 20 - 6 * rank), **({"penalty": 10} if long_shot else {}),
                               **({"level": lv, "levels_affordable": nd} if mxd > 1 else {})}))
    # golden popcorn: where to spend
    sinks = gp_sinks(ctx, rates, plan)
    gp = have_amount(ctx, "goldenPopcorn")
    pay = [x for x in sinks if x["payback_h"] is not None]
    if pay:
        lines = "; ".join(f"{x['name']} ({fmt(x['cost'])}, {x['effect']}, pays back in {_h(x['payback_h'] * 3600)})" for x in pay[:5])
        other = "; ".join(f"{x['name']} ({fmt(x['cost'])}: {x['effect']})" for x in sinks if x["payback_h"] is None)[:500]
        best = pay[0]
        out.append(Goal(id=f"desert:gp_best:{best['id']}", category="Desert",
                        title=f"Golden Popcorn: best payback is {best['name']} ({_h(best['payback_h'] * 3600)})",
                        detail=f"At {fmt(rate_of(ctx, 'goldenPopcorn', rates))} Golden Popcorn/h ({st.chance() * 100:.1f}% golden chance, "
                               f"{fmt(st.per_drop())} per golden drop): {lines}." + (f" No Golden Popcorn payback: {other}." if other else "")
                               + gp_time_note(ctx, rates),
                        progress=min(1, gp / best["cost"]), eta_s=eta_for(ctx, "goldenPopcorn", best["cost"], rates),
                        action_now=False, check={"kind": "never"}, extra={"info": True}))
    return out


# ================================================================ parrot readiness
CALIB_PATH = HERE / "data/parrot_calib.json"


def _boss_calib(save: dict, p: "pm.Parrot") -> dict:
    """Remember the boss health the model says the Parrot could beat whenever a boss clear count goes up
    (observed proof that this much strength is enough)."""
    try:
        cal = json.loads(CALIB_PATH.read_text()) if CALIB_PATH.exists() else {}
    except (OSError, ValueError):
        cal = {}
    clears = em.boss_clears(save)
    seen, beaten = cal.get("clears", {}), cal.get("beatenH", {})
    changed = "beatenH" not in cal
    prod = p.best(0, boss=True)[0]
    for f, c in clears.items():
        if c > int(seen.get(str(f), c)):
            beaten[str(f)] = min(prod, beaten.get(str(f), prod)) if p.rebirbs == cal.get("rebirbs", p.rebirbs) else prod
            changed = True
        if str(f) not in seen or int(seen[str(f)]) != c:
            seen[str(f)] = c
            changed = True
    if cal.get("rebirbs") is not None and cal["rebirbs"] != p.rebirbs:
        changed = True
    if changed:
        cal = {"clears": seen, "beatenH": beaten, "rebirbs": p.rebirbs}
        try:
            CALIB_PATH.write_text(json.dumps(cal))
        except OSError:
            pass
    return cal


def readiness(ctx: dict, kind: str, floor: int) -> dict:
    """How far the Parrot is from handling an activity: hours of grinding, SP needed, where to farm."""
    p = ctx.get("_parrot")
    if p is None:
        p = ctx["_parrot"] = pm.Parrot(ctx["save"])
        ctx["_calib"] = _boss_calib(ctx["save"], p)
    need, boss, desc = pm.requirement(kind, floor)
    if kind == "boss":
        obs = (ctx.get("_calib") or {}).get("beatenH", {}).get(str(floor))
        if obs:
            need = min(need, obs)
    hours = p.hours_to(need, boss)
    f, b, _ = p.best_farm()
    return {"hours": hours, "sp": p.sp_needed(need, boss), "desc": desc, "need": need, "boss": boss, "farm": f"floor {f}, depth band {b + 1}/5",
            "ready": hours == 0, "spm": p.sp_per_min()}


# ================================================================ parrot forge
SLOT_TXT = {"beak": ("Feather Punch", "Damage"), "armor": ("Feather Armor", "Max HP"), "aura": ("Parrot Aura", "Regen")}  # game misc.featherPunch/...


def _forge_target(ctx: dict, p: "pm.Parrot") -> tuple[float, bool, str]:
    """What extra Parrot strength is for: the first boss the model says you can't beat yet, else the farm."""
    for f in range(1, min(9, max(1, p.highest) + 1) + 1):
        need, boss, desc = pm.requirement("boss", f)
        obs = (ctx.get("_calib") or {}).get("beatenH", {}).get(str(f))
        need = min(need, obs) if obs else need
        if p.best(0, True)[0] < need:
            return need, True, desc
    return pm.requirement("normal", min(9, p.highest + 1))


def _temper_goal(ctx, p, mm, slot, sname, stat, tn, effect_txt, rates) -> Goal:
    """Mine Temper on a Legendary V gear piece (game "refine"): Gold Ore (+ Mythic Spirit Aura from Eternal Temper 30),
    each Area giant opens the next block of levels."""
    n, gold, myth = tn["level"], tn["gold"], tn["mythic"]
    lbl = mnm.temper_label(n)
    lock = ("open the Mine" if not mm.opened else None if tn["ok_area"] else f"beat the Area {tn['area']} giant ore")
    m_have = mythic_aura_held(ctx["save"]) if myth else 0
    afford = mm.gold >= gold and m_have >= myth
    ok = lock is None and afford
    step = pm.temper_mult(n) / pm.temper_mult(n - 1)
    ratio, txt = effect_txt(p.variant(temper={slot: n}))
    cost_txt = f"{fmt(gold)} Gold Ore" + (f" + {fmt(myth)} Mythic Spirit Aura" if myth else "")
    have_txt = f"have {fmt(mm.gold)} Gold Ore" + (f", {fmt(m_have)} Mythic Spirit Aura" if myth else "")
    gate = (f"Temper I–III open after the Area 5/6/7 giants; Eternal Temper comes in blocks of 10 per later giant "
            f"(this one needs Area {tn['area']}).")
    title = (f"Parrot Forge: {lbl} {sname} ({stat} +{(step - 1) * 100:.3g}%)"
             + (f" (after you {lock})" if lock else ""))
    detail = (f"{txt}. Costs {cost_txt} ({have_txt}); Temper multiplies the Legendary V gear stat. "
              + gate)
    ex = {"cost": gold, "currency": "gold_ore", "spend": {"gold_ore": gold, MYTHIC_AURA: myth}, "bonus": 6 + min(10, 60 * math.log(max(ratio, 1)))} if ok else         {"penalty": 8, "held": "locked" if lock else ("Mythic Aura" if mm.gold >= gold else "Gold Ore")}
    rate = rates.get("goldOre") or rates.get("gold_ore") or 0
    eta = 0.0 if ok else ((gold - mm.gold) / rate * 3600 if lock is None and rate > 0 and m_have >= myth else None)
    return Goal(id=f"forge:{slot}:temper:{n}", category="Expedition", title=title, detail=detail,
                progress=0 if lock else min(1.0, mm.gold / gold), eta_s=eta, action_now=ok,
                check={"kind": "temper_at_least", "slot": slot, "level": n}, extra=ex)


def gen_forge(ctx: dict, rates: dict) -> list[Goal]:
    """Parrot Forge: gear level-ups / evolutions, artifact infusion and fusion, ranked by strength per aura."""
    save = ctx["save"]
    if not pm.forge_unlocked(save, GD):
        return []
    readiness(ctx, "boss", 1)                       # builds ctx["_parrot"] + boss calibration
    p: pm.Parrot = ctx["_parrot"]
    held = pm.aura_held(save)
    now_h = p.best(0)[0]
    target, t_boss, t_desc = _forge_target(ctx, p)
    t_hours = p.hours_to(target, t_boss)
    rate = rates.get("aura") or 0                   # common-equivalent aura per hour
    cands = []                                      # (efficiency, Goal)

    def effect_txt(q: "pm.Parrot") -> tuple[float, str]:
        new_h = q.best(0)[0]
        txt = f"toughest beatable enemy {fmt(now_h)} → {fmt(new_h)} HP ({pct(new_h / now_h - 1)})"
        if t_hours and t_hours != math.inf:
            h2 = q.hours_to(target, t_boss)
            txt += f"; grind for {t_desc}: {_h(t_hours * 3600)} → {_h(h2 * 3600)}"
        elif t_hours == math.inf:
            txt += f" ({t_desc} is still out of reach either way)"
        return new_h / now_h if now_h > 0 else 1, txt

    def add(gid, title, detail, ratio, cost, rarity, check, extra_note=""):
        have = held.get(rarity, 0)
        need_eq = cost * pm.AURA_RATIO ** pm.RARITY.index(rarity)
        conv = pm.convertible(held, rarity)
        if have < cost and have + conv >= cost:
            extra_note += (f" You have {fmt(have)} {pm.aura_name(rarity)}; convert lower aura at the forge "
                           f"({pm.AURA_RATIO}:1) to make up the {fmt(cost - have)}.")
        eta = 0.0 if have >= cost else ((need_eq - pm.common_equiv(held, rarity)) / rate * 3600 if rate > 0 else None)
        eff = math.log(max(ratio, 1.0000001)) / max(need_eq, 1)
        g = Goal(id=gid, category="Expedition", title=title,
                 detail=detail + f" Costs {fmt(cost)} {pm.aura_name(rarity)} (have {fmt(have)})." + extra_note,
                 progress=min(1, have / cost) if cost else 1, eta_s=eta, action_now=have >= cost, check=check,
                 extra={"cost": cost, "currency": pm.aura_name(rarity)})
        cands.append((eff, g))

    # 1. gear: Beak (damage), Armor (HP), Aura (regen)
    for slot, (sname, stat) in SLOT_TXT.items():
        r, lv = p.equip[slot]
        ri = pm.RARITY.index(r)
        if lv < 5 and r != "legendary":
            nxt = (r, lv + 1)
            q = p.variant(equip={slot: nxt})
            ratio, txt = effect_txt(q)
            add(f"forge:{slot}:{r}:{lv + 1}", f"Parrot Forge: level {sname} to {r} {lv + 1} "
                f"({stat} x{pm.equip_mult(slot, r, lv):g} → x{pm.equip_mult(slot, *nxt):g})",
                f"Gear multiplies the stat directly. {txt}.", ratio, pm.LEVEL_COST[lv - 1], r,
                {"kind": "equip_at_least", "slot": slot, "rarity": r, "level": lv + 1})
        elif ri + 1 < len(pm.RARITY) and pm.RARITY[ri + 1] != "legendary":
            nr = pm.RARITY[ri + 1]
            q = p.variant(equip={slot: (nr, 2)})
            ratio, txt = effect_txt(q)
            add(f"forge:{slot}:{nr}:1", f"Parrot Forge: evolve {sname} to {nr} (then {nr} 2: {stat} "
                f"x{pm.equip_mult(slot, r, 5):g} → x{pm.equip_mult(slot, nr, 2):g})",
                f"Evolving keeps the same multiplier ({r} 5 = {nr} 1) but opens 4 more levels; the next level costs "
                f"{pm.LEVEL_COST[0]} {pm.aura_name(nr)}. After both: {txt}.", ratio, 1, nr,
                {"kind": "equip_at_least", "slot": slot, "rarity": nr, "level": 1})
        else:
            mm = mnm.Mine(save)
            ln = mm.legendary_next(slot)
            if ln:
                roman = ["I", "II", "III", "IV", "V"][ln["level"] - 1]
                lock = ("open the Mine" if not mm.opened else
                        None if ln["ok_area"] else f"beat the Area {ln['area']} giant ore in the Mine")
                ok = lock is None and mm.gold >= ln["gold"]
                verb = "evolve" if ln["level"] == 1 else "level"
                out_g = Goal(id=f"forge:{slot}:legendary:{ln['level']}", category="Expedition",
                             title=f"Parrot Forge: {verb} {sname} to Legendary {roman}" + (f" (after you {lock})" if lock else ""),
                             detail=(f"Costs {ln['gold']} Gold Ore (have {fmt(mm.gold)}); Gold Ore comes from golden veins and "
                                     f"the first win over each giant ore in the Mine. Legendary I–II open after the Area 1 "
                                     f"giant, III–IV after Area 3, V after Area 5."),
                             progress=0 if lock else min(1.0, mm.gold / ln["gold"]), eta_s=0.0 if ok else None,
                             action_now=ok, check={"kind": "equip_at_least", "slot": slot, "rarity": "legendary", "level": ln["level"]},
                             extra={"bonus": 10, "cost": ln["gold"], "currency": "gold_ore"} if ok else
                             {"penalty": 8, "held": "locked" if lock else "Gold Ore"})
                cands.append((0, out_g))
            tn = mm.temper_next(slot)
            if tn:
                cands.append((0, _temper_goal(ctx, p, mm, slot, sname, stat, tn, effect_txt, rates)))

    # 2. infusion of equipped artifacts (+12% of the artifact's stats per level)
    arts = pm.load_artifacts()
    by_name = pm.artifact_by_name(arts)
    par = save.get("parrot") or {}
    inv = {a.get("instanceId"): a for a in par.get("artifactInventory") or []}
    inf_c: list = []                                  # (value per level, iid, lv, artifact, costs, ratio1)
    for iid in dict.fromkeys(i for i in par.get("equippedArtifacts") or [] if i):
        it, a = inv.get(iid), by_name.get((inv.get(iid) or {}).get("name"))
        if not it or not a:
            continue
        if pm.RARITY.index(a["rarity"]) < pm.RARITY.index("epic"):
            continue                                  # user rule: infusing below epic isn't worth the aura
        lv, costs = int(it.get("infusionLevel") or 0), pm.INFUSE_COST.get(a["rarity"], [])
        if lv >= len(costs):
            continue
        mod = copy.deepcopy(par)
        for x in mod["artifactInventory"]:
            if x.get("instanceId") == iid:
                x["infusionLevel"] = lv + 1
        ratio, _ = effect_txt(p.variant(parrot=mod, artifacts=arts))
        if ratio < 1.01:
            continue                                  # <1% stronger, or stats the model doesn't use (move speed, chests…)
        inf_c.append((math.log(ratio), iid, lv, a, costs, ratio))

    def _infuse_goal(group: list, levels: dict) -> None:
        """One goal for every infusion level in `levels` (iid -> target level) of one aura rarity."""
        mod = copy.deepcopy(par)
        for x in mod["artifactInventory"]:
            if x.get("instanceId") in levels:
                x["infusionLevel"] = levels[x["instanceId"]]
        ratio, txt = effect_txt(p.variant(parrot=mod, artifacts=arts))
        rar = group[0][3]["rarity"]
        steps = [(c, levels[c[1]]) for c in group if levels.get(c[1], c[2]) > c[2]]
        cost = sum(sum(c[4][c[2]:to]) for c, to in steps)
        names = [c[3]["name"] for c in inf_c]           # two equipped copies of one artifact: say which
        dup = {n for n in names if names.count(n) > 1}
        part = [f"{c[3]['name']}{' (copy at +' + str(c[2]) + ')' if c[3]['name'] in dup else ''} "
                + (f"to +{to}" if to == c[2] + 1 else f"+{c[2]} → +{to}") for c, to in steps]
        n_lv = sum(to - c[2] for c, to in steps)
        title = "Parrot Forge: infuse " + _join_and(part) + (f" ({n_lv} levels)" if n_lv > 1 else "")
        checks = [{"kind": "infusion_at_least", "id": c[1], "level": to} for c, to in steps]
        add(f"forge:infuse:{rar}:" + "-".join(f"{c[1][-6:]}{to}" for c, to in steps), title,
            f"Infusion adds +12% of the artifact's stats per level ({rar}, max +{len(group[0][4])}); "
            f"these are the levels your {pm.aura_name(rar)} covers now, spread by strength per aura. {txt}.",
            ratio, cost, rar, checks[0] if len(checks) == 1 else {"kind": "all", "checks": checks})

    planned = False
    for rar in dict.fromkeys(c[3]["rarity"] for c in sorted(inf_c, key=lambda c: -c[0] / c[4][c[2]])):
        group = [c for c in inf_c if c[3]["rarity"] == rar]
        budget, levels = held.get(rar, 0), {}
        while True:                                   # greedy: next level with the best value per aura that fits
            best_c = None
            for c in group:
                L = levels.get(c[1], c[2])
                if L < len(c[4]) and c[4][L] <= budget and (best_c is None or c[0] / c[4][L] > best_c[0]):
                    best_c = (c[0] / c[4][L], c, L)
            if not best_c:
                break
            _, c, L = best_c
            budget -= c[4][L]
            levels[c[1]] = L + 1
        if levels:
            _infuse_goal(group, levels)
            planned = True
    if inf_c and not planned:                         # nothing affordable: save up for the single best next level
        c = max(inf_c, key=lambda c: c[0] / c[4][c[2]])
        _infuse_goal([c], {c[1]: c[2] + 1})

    # 3. fusion: 3 unequipped artifacts of one rarity -> 1 random artifact of the next rarity
    equipped = set(par.get("equippedArtifacts") or [])
    spare: dict = {}
    for it in par.get("artifactInventory") or []:
        a = by_name.get(it.get("name"))
        if a and it.get("instanceId") not in equipped:
            spare[a["rarity"]] = spare.get(a["rarity"], 0) + int(it.get("count") or 1)
    # Never fuse commons: the aura is worth more in gear levels (up to 1,000 each) or converted 50:1 to uncommon aura.
    # Higher fusions are random and unmodelled, so they're only a low-priority idea for aura left over after gear.
    gear_left = any(p.equip[s_][1] < 5 or pm.RARITY.index(p.equip[s_][0]) < pm.RARITY.index("epic") for s_ in SLOT_TXT)
    for r, n in spare.items():
        if r == "common" or n < 3 or r not in pm.FUSE_COST:
            continue
        nr = pm.RARITY[pm.RARITY.index(r) + 1]
        cands.append((0, Goal(id=f"forge:fuse:{r}:{n}", category="Expedition",
                              title=f"Parrot Forge (optional): fuse 3 spare {r} artifacts into a random {nr} one",
                              detail=f"You have {n} unequipped {r} artifacts. Fusion costs {pm.FUSE_COST[r]} "
                                     f"{pm.aura_name(r)} and the result is random"
                                     + ("; gear levels and evolutions are a surer use of that aura, so only fuse with "
                                        "aura you don't need for gear." if gear_left else "."),
                              progress=min(1, held.get(r, 0) / pm.FUSE_COST[r]), eta_s=None,
                              action_now=False, check={"kind": "never"}, extra={"info": True, "penalty": 20})))

    # rank: best strength per aura first; each slot's goal only shows its own next step
    best = max((e for e, _ in cands), default=0) or 1
    out = []
    mm = mnm.Mine(save)
    gate = not mm.opened and mm.rebirbs >= 1
    # aura still needed to bring epic gear to Epic V (the Mine entrance); other epic-aura spends wait for it
    epic_need = sum(sum(pm.LEVEL_COST[lv - 1:4]) for s_ in SLOT_TXT for r_, lv in [p.equip[s_]] if r_ == "epic" and lv < 5) if gate else 0
    epic_have = held.get("epic", 0) + pm.convertible(held, "epic")
    for e, g in sorted(cands, key=lambda x: -x[0]):
        gslot = g.id.split(":")[1] if g.id.count(":") >= 3 else None
        is_gate = gslot in mnm.SLOT_NAME and "legendary" not in g.id and not mm.gear_ok(*mm.gear[gslot])
        if (epic_need and not is_gate and g.extra.get("currency") == pm.aura_name("epic")
                and epic_have - (g.extra.get("cost") or 0) < epic_need):
            g.action_now, g.eta_s = False, None
            g.extra.update({"held": "after Epic V", "penalty": 15})
            g.detail = (f"Wait: your Epic Spirit Aura goes to Epic V first ({fmt(epic_need)} still needed for the Mine "
                        f"entrance, have {fmt(epic_have)} incl. convertible). " + g.detail)
        g.extra["bonus"] = g.extra.get("bonus", 0) + 6 + 12 * e / best
        if e == best and e > 0:
            g.detail = "Best value per aura of your forge options. " + g.detail
        slot = g.id.split(":")[1] if g.id.count(":") >= 3 else None
        if gate and slot in mnm.SLOT_NAME and not mm.gear_ok(*mm.gear[slot]) and "legendary" not in g.id:
            g.detail = ("Needed to open the Mine (Feather Punch, Feather Armor and Parrot Aura all at Epic V"
                        + ("" if mm.rebirbs >= 2 else ", plus Parrot Rebirb II") + ")"
                        + (f"; the remaining Epic V levels need {fmt(epic_need)} Epic Spirit Aura in total, you have "
                           f"{fmt(epic_have)} incl. convertible" if epic_need > (g.extra.get("cost") or 0) else "")
                        + ". " + g.detail)
            g.extra["bonus"] += 10
        out.append(g)
    return out


# ================================================================ quests
def _quest_eta(save: dict, q: dict, left: float) -> tuple[float | None, str]:
    """Seconds of Expedition play to finish `left` more of quest q, and a how-to hint."""
    farm = em.farm_rates(save)
    timers = {t["floor"]: t for t in em.boss_timers(save)}
    clears = em.boss_clears(save)
    now = time.time()
    boss_floor = q["floor"] if q["family"] == "boss_clear" else qm.BOSS_ENEMY.get(q.get("enemy") or "")
    if boss_floor:
        name = em.FLOOR.get(boss_floor, (0, 0, "", f"floor {boss_floor} boss"))[3]
        if clears.get(boss_floor, 0) <= 0:
            return None, f"beat {pm.boss_ref(name)} (floor {boss_floor} boss) — not beaten yet"
        ready = max(0.0, float((timers.get(boss_floor) or {}).get("bossReadyAt") or 0) / 1000 - now)
        resp = em.respawn_seconds(save, 480)
        eta = ready + (left - 1) * resp + 60 * left
        return eta, (f"kill {pm.boss_ref(name)} {int(left)}x (respawns every {_h(resp)}" +
                     (f"; next in {_h(ready)}" if ready > 0 else "; up now") + ")")
    floor = q["floor"] or qm.ENEMY_FLOOR.get(q.get("enemy") or "")
    kpm = float((farm.get(floor) or {}).get("killsPerMinute") or 0)
    share = 1.0
    if q["family"] == "enemy_hunt":
        st = (save.get("expedition") or {}).get("questStats") or {}
        fk = float((st.get("killsByFloor") or {}).get(str(floor)) or 0)
        ek = float((st.get("killsByEnemyType") or {}).get(q["enemy"]) or 0)
        share = ek / fk if fk > 0 and ek > 0 else 0
    where = f"farm floor {floor}" + (f" ({q['enemy'].replace('-', ' ')}s)" if q["family"] == "enemy_hunt" else "")
    if kpm > 0 and share > 0:
        return left / (kpm * share) * 60, f"{where}: ~{kpm * share:.0f}/min for you"
    return None, where


def _quest_req(q: dict) -> tuple[str, int]:
    if q["family"] == "boss_clear":
        return "boss", q["floor"]
    if q.get("enemy") in qm.BOSS_ENEMY:
        return "boss", qm.BOSS_ENEMY[q["enemy"]]
    return "normal", q["floor"] or qm.ENEMY_FLOOR.get(q.get("enemy") or "", 1)


def gen_quests(ctx: dict, rates: dict) -> list[Goal]:
    save = ctx["save"]
    if not qm.unlocked(save):
        return []
    out: list[Goal] = []
    hi = em.highest_floor(save)
    left_s = qm.refresh_in_s(save)
    bon = qm.daily_bonuses(save)
    bon_txt = ", ".join(f"+{v * 100:g}% {qm.STAT_NAME.get(k, k)}" for k, v in bon.items() if v)
    open_d = [d for d in qm.dailies(save) if not d["done"]]
    open_m = qm.mains(save, hi)
    for d in open_d:
        left = d["target"] - d["progress"]
        eta, how = _quest_eta(save, d, left)
        kind, fl = _quest_req(d)
        rd = readiness(ctx, kind, fl)
        weak = ""
        if not rd["ready"]:
            gh = rd["hours"]
            weak = (f" Parrot too weak for {rd['desc']}: needs ~{fmt(rd['sp'])} more SP"
                    + (f" (~{_h(gh * 3600)} of grinding at {rd['farm']})" if gh != math.inf else " (out of reach for now)") + ".")
            eta = None if gh == math.inf or eta is None else eta + gh * 3600
        fits = eta is not None and eta <= left_s
        urgency = max(0.0, 12 - left_s / 3600) * 1.5   # ramps up over the last 12 h
        rep = f"+{d['value'] * 100:g}% {qm.STAT_NAME.get(d['stat'], d['stat'])}"
        same = [m["name"] for m in open_m if m["family"] == d["family"] and m["floor"] == d["floor"] and m["enemy"] == d["enemy"]]
        if d["family"] == "enemy_hunt" and d["enemy"] in qm.BOSS_ENEMY:
            same += [m["name"] for m in open_m if m["family"] == "boss_clear" and m["floor"] == qm.BOSS_ENEMY[d["enemy"]]]
        also = f" Also counts toward main quest {', '.join(dict.fromkeys(same))}." if same else ""
        detail = (f"{int(d['progress'])}/{d['target']} — {how}. Reward: {rep} PERMANENTLY (stacks every time you do it; "
                  f"done {d['completions']}x so far). Expires in {_h(left_s)} at the daily reset — unfinished dailies are lost."
                  + weak + also + ("" if fits or eta is None else f" Warning: at your pace it needs ~{_h(eta)}, more than the time left — likely skip today.")
                  + (f" Daily quest bonuses so far: {bon_txt}." if bon_txt else ""))
        out.append(Goal(id=f"quest:daily:{d['id']}:{d['cycle']}", category="Daily",
                        title=f"Daily quest: {d['name']} ({int(d['progress'])}/{d['target']}, {_h(left_s)} left)",
                        detail=detail, progress=d["progress"] / d["target"], eta_s=eta if eta is not None else None,
                        action_now=rd["ready"] and fits,
                        check={"kind": "quest_done", "id": d["id"], "cycle": d["cycle"]},
                        extra={"bonus": 17 + urgency, "priority": 50 + urgency, "eta_bonus": 25}))
    if not open_d and qm.merchant(save).get("dailyQuestIds"):
        out.append(Goal(id=f"quest:daily_done:{qm.merchant(save).get('dailyCycle')}", category="Daily",
                        title=f"All daily quests done — new ones in {_h(left_s)}",
                        detail="Come back to the Quest Merchant after the daily reset (UTC midnight)."
                               + (f" Daily quest bonuses so far: {bon_txt}." if bon_txt else ""),
                        eta_s=left_s, check={"kind": "never"}, extra={"info": True}))
    # main quests: every open one, ranked by how much the permanent reward is worth and how soon it's done
    for q in open_m:
        left = q["target"] - q["progress"]
        eta, how = _quest_eta(save, q, left)
        rd = readiness(ctx, *_quest_req(q))
        if not rd["ready"]:
            how += (f"; Parrot needs ~{fmt(rd['sp'])} more SP first" + (f" (~{_h(rd['hours'] * 3600)} of grinding)" if rd["hours"] != math.inf else " (out of reach for now)"))
            eta = None if rd["hours"] == math.inf or eta is None else eta + rd["hours"] * 3600
        boss_fl = q["floor"] if q["family"] == "boss_clear" else qm.BOSS_ENEMY.get(q.get("enemy") or "")
        if eta is None and boss_fl and rd["hours"] != math.inf:      # boss not beaten yet: grind, then the kills
            eta = rd["hours"] * 3600 + left * (em.respawn_seconds(save, em.BOSS_RESPAWN_S) + 60)
        boss_up = False
        if boss_fl and rd["ready"] and em.boss_clears(save).get(boss_fl, 0) > 0:
            t = next((x for x in em.boss_timers(save) if x["floor"] == boss_fl), {})
            boss_up = float(t.get("bossReadyAt") or 0) / 1000 <= time.time()
        rel = qm.relative_gain(save, q)
        stat = qm.STAT_NAME.get(q["stat"], q["stat"])
        worth = (f"raises your {stat} by {rel * 100:.0f}%" + ("" if q["multiplicative"] else
                 f" (+{q['value'] * 100:g} points on top of your current quest bonuses)"))
        boss_name = em.FLOOR.get(boss_fl, (0, 0, "", "boss"))[3] if boss_fl else ""
        out.append(Goal(id=f"quest:main:{q['id']}", category="Quests",
                        title=(f"Kill {pm.boss_ref(boss_name)} now — main quest {q['name']} ({int(q['progress'])}/{q['target']}) → {qm.reward_txt(q)}"
                               if boss_up else f"Main quest: {q['name']} ({int(q['progress'])}/{q['target']}) → {qm.reward_txt(q)}"),
                        action_now=boss_up,
                        detail=f"{how[0].upper() + how[1:]}. Permanent: {worth}. Completes automatically.",
                        progress=q["progress"] / q["target"], eta_s=eta,
                        check={"kind": "quest_done", "id": q["id"]},
                        extra={"priority": 35, "bonus": 4 + 16 * min(1.0, rel), "quest_rel": rel}))
    # main quests on floors you haven't reached: one roadmap goal per floor
    for fl, qs in sorted(qm.future_mains(save, hi).items()):
        lines = "; ".join(f"{q['name']}: {qm.objective_txt(q)} → {qm.reward_txt(q)}" for q in qs)
        out.append(Goal(id=f"quest:main:floor{fl}:locked", category="Quests",
                        title=f"Main quests on Floor {fl} (after you reach it): " + ", ".join(q["name"] for q in qs),
                        detail=f"They appear at the Quest Merchant once your highest floor is {fl}. {lines}.",
                        progress=0, eta_s=None, action_now=False, check={"kind": "floor_at_least", "value": fl},
                        extra={"penalty": 8, "held": "locked"}))
    return out


def _auto_skill_txt(save: dict, alloc) -> str:
    """Dec 25 patch: the Skills tab's Auto button keeps putting new SP into one skill (hp / lifeRegen / damage)."""
    auto = (save.get("parrot") or {}).get("autoUpgradeSkill")
    names = {"hp": "HP", "lifeRegen": "Regen", "damage": "Damage"}
    keys = ("hp", "damage", "lifeRegen")
    best = [k for i, k in enumerate(keys) if alloc[i] > 0]
    if len(best) == 1:
        if auto == best[0]:
            return f" Auto-upgrade is set to {names[auto]}, the right skill."
        return (f" Set the Skills tab's Auto to {names[best[0]]}"
                + (f" (it's on {names.get(auto, auto)} now)." if auto else "."))
    if auto:
        return f" Auto-upgrade is on for {names.get(auto, auto)}; the best split uses several skills, so spend by hand."
    return ""


def gen_plan(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Expedition grind vs fishing: which gets you to your next milestone sooner."""
    save = ctx["save"]
    if not (save.get("parrot") or {}).get("unlocked"):
        return []
    out: list[Goal] = []
    p = ctx.get("_parrot") or pm.Parrot(save)
    ctx["_parrot"] = p
    # 1. unspent SP (unless it's being held for a close, valuable sacrifice milestone)
    nx = sac_next(ctx, rates)
    hold = 0.0
    if nx and nx["value"] >= 1 and nx["hours"] is not None and nx["hours"] <= 3:
        hold = min(p.unspent, nx["need"])
    spendable = p.unspent - hold
    if hold >= 1 and nx["hours"] > 0:
        out.append(Goal(id=f"parrot:hold:{nx['m']['label']}", category="Expedition",
                        title=f"Hold {fmt(hold)} SP for sacrifice milestone {nx['m']['label']} ({nx['gains']})",
                        detail=f"Don't spend these on skills: milestone {nx['m']['label']} is ~{_h(nx['hours'] * 3600)} away "
                               f"at your measured income and multiplies {nx['gains']} for good — worth far more than "
                               f"a few % more Parrot stats." + (f" Spend only the {fmt(spendable)} above that." if spendable >= 1 else ""),
                        eta_s=0, action_now=True, check={"kind": "never"}, extra={"bonus": 25, "info": True}))
    if spendable >= 1:
        q = copy.copy(p)
        q._cache, q.unspent = {}, spendable
        m0 = pm.max_beatable(*q.raw(q.hp_sk, q.dmg_sk, q.regen_sk))
        m1, a = q.best(0)
        parts = [f"+{fmt(a[i] * spendable)} {n}" for i, n in enumerate(("HP", "Damage", "Regen")) if a[i] > 0]
        out.append(Goal(id=f"parrot:spend:{int(spendable)}", category="Expedition",
                        title=f"Spend {fmt(spendable)} {'spare ' if hold else 'unspent '}Parrot SP ({', '.join(parts)})"
                              + (f" — after sacrificing {fmt(hold)} for milestone {nx['m']['label']}" if hold and nx["hours"] == 0 else ""),
                        detail=f"Your Parrot only gets stronger from spent SP (level gives no stats). This split maximizes the "
                               f"toughest enemy you can beat ({fmt(m0)} → {fmt(m1)} HP), counting your gear multipliers "
                               f"(Beak x{p.eq_mult('beak'):g} dmg, Armor x{p.eq_mult('armor'):g} HP, Aura x{p.eq_mult('aura'):g} "
                               f"regen) and that regen is halved in combat." + _auto_skill_txt(save, a),
                        eta_s=0, action_now=True, check={"kind": "never"}, extra={"bonus": 20 if not hold else 5, "info": True}))
    # 2. expedition milestones
    clears = em.boss_clears(save)
    ms = []
    for f in range(1, min(9, max(1, p.highest)) + 1):
        rd = readiness(ctx, "boss", f)
        if rd["hours"] > 0:
            ms.append((rd["hours"], f"beat {pm.boss_ref(f)}" + ("" if clears.get(f) else " (first time!)"), rd))
    rd3 = readiness(ctx, "normal", min(9, p.highest))
    if rd3["hours"] > 0:
        ms.append((rd3["hours"], f"farm floor {min(9, p.highest)} safely", rd3))
    ms.sort(key=lambda x: x[0])
    dailies = [g for g in goals if g.category == "Daily" and g.id.startswith("quest:daily:")]
    left_s = qm.refresh_in_s(save) if qm.unlocked(save) else 0
    daily_grind = []
    for g in dailies:
        m = None
        if "Parrot too weak" in g.detail and g.eta_s is not None and g.eta_s <= left_s:
            m = g.eta_s
        elif g.action_now:
            m = g.eta_s or 0
        if m is not None:
            daily_grind.append((m, g))
    # 3. fishing milestones (from the fishing/aquarium goals)
    goals = [g for g in goals if (g.extra or {}).get("penalty", 0) < 30]      # e.g. contracts not worth fishing for
    fish = sorted([g for g in goals if g.category in ("Fishing", "Aquarium") and g.eta_s and g.eta_s > 0 and "rod" in g.title.lower() + g.id],
                  key=lambda g: g.eta_s)
    fish_any = sorted([g for g in goals if g.category in ("Fishing", "Aquarium") and g.eta_s and g.eta_s > 0], key=lambda g: g.eta_s)
    f_next = fish[0] if fish else (fish_any[0] if fish_any else None)
    e_next = next((m for m in ms if m[0] != math.inf), None)
    # 4. Desert: Golden Popcorn buys only progress while you're in the Desert (until Dave)
    d_next = None
    if gp_manual(ctx):
        dg = sorted([g for g in goals if g.category == "Desert" and (g.extra or {}).get("currency") == "goldenPopcorn"
                     and not g.action_now and g.eta_s], key=lambda g: -(g.extra or {}).get("bonus", 0))  # best-ranked buy
        dave = next((g for g in goals if g.id.startswith("desert:dave:") and g.eta_s is not None), None)
        d_next = dave or (dg[0] if dg else None)
    spm = p.sp_per_min()
    bf, bb, _ = p.best_farm()
    lines = [] if parrot_done(save) else [f"Parrot: ~{fmt(spm)} SP/min farming floor {bf}, depth band {bb + 1}/5 (the deepest it can survive)."]
    if e_next:
        lines.append("Expedition next: " + "; ".join(f"{t} in ~{_h(h * 3600)}" for h, t, _ in ms[:3] if h != math.inf) + ".")
    f_gear = gear_line((f_next.extra or {}).get("gear")) if f_next and (f_next.extra or {}).get("gear") else ""
    if f_next:
        lines.append(f"Fishing next: {f_next.title} in ~{_h(f_next.eta_s)}." + (f" {f_gear}" if f_gear else ""))
    if d_next:
        lines.append(f"Desert next: {d_next.title.replace('Desert: ', '').split(' — ')[0]} in ~{_h(d_next.eta_s)} of Golden "
                     "Popcorn farming (manual: it only drops while you're in the Desert).")
    d_dave = bool(d_next and d_next.id.startswith("desert:dave:"))
    d_first = d_next and (d_dave or all(d_next.eta_s < x for x in ([e_next[0] * 3600] if e_next else []) + ([f_next.eta_s] if f_next else [])))
    if daily_grind:
        tot = max(m for m, _ in daily_grind)
        title = f"Play: Expedition — today's dailies are reachable in ~{_h(tot)} (reset in {_h(left_s)})"
        why = "Dailies give permanent stacking bonuses and are lost at the reset, so grind for them first."
        if f_next and f_next.eta_s < 1200:
            why += f" Quick win first if you like: {f_next.title} is only ~{_h(f_next.eta_s)} of fishing away."
    elif d_first and d_dave:
        tot = (d_next.extra or {}).get("dave_total_h")
        nm_ = ("Rebirb first, then follow the road" if ":rebirb:" in d_next.id
               else d_next.title.split("buy ", 1)[-1].split(" next")[0])
        title = (f"Play: Desert — automate it: {nm_} " + ("now" if d_next.action_now else f"in ~{_h(d_next.eta_s)}")
                 + (f" (Dave in ~{_h(tot * 3600)} of farming)" if tot not in (None, math.inf) else ""))
        why = ("Priority: get Dave. No companion collects Desert popcorn yet, so every Golden Popcorn is manual; Dave makes it "
               "come in while you fish or fight, and Golden Popcorn pays for most of the Desert tree. Follow the "
               "\"Automate the Desert\" goal's order (boosters first where they shorten the trip).")
        if f_next and f_next.eta_s < 1200:
            why += f" Quick win first if you like: {f_next.title} is only ~{_h(f_next.eta_s)} of fishing away."
    elif d_first:
        title = f"Play: Desert — {d_next.title.replace('Desert: ', '')} in ~{_h(d_next.eta_s)}"
        why = ("No companion collects Desert popcorn yet, so Golden Popcorn only comes in while you're there by hand, "
               "and it's your closest milestone. Fishing and Expedition progress pause meanwhile.")
    elif e_next and (not f_next or e_next[0] * 3600 <= f_next.eta_s):
        title = f"Play: Expedition — {e_next[1]} in ~{_h(e_next[0] * 3600)}"
        why = ("Your Parrot's SP income grows as it gets stronger (deeper enemies give more SP), so grinding right after a "
               "rebirb compounds quickly; it's the closer milestone.")
    elif f_next:
        title = f"Play: Fishing — {f_next.title} in ~{_h(f_next.eta_s)}"
        lines = [x for x in lines if not x.startswith("Fishing next:")]   # the gear leads instead
        why = (f"{f_gear} " if f_gear else "") + ("Your next fishing milestone is closer than the next Expedition one"
               + (f" ({e_next[1]} needs ~{_h(e_next[0] * 3600)} of grinding)" if e_next else "") + ". Come back to the Expedition for dailies.")
    else:
        title, why = "Play: Expedition", "Nothing on the fishing side has a time estimate yet."
    go = fo.goal(save)
    if go and not daily_grind:                       # you said what you're pushing: lead with its next step
        own = [g for g in goals if (g.id.startswith("focus:") or g.category in fo.CATS[go]) and not (g.extra or {}).get("held")
               and g.id != "aq:donate"]
        for g in own:
            g.score = score(g) - (g.extra or {}).get("penalty", 0) + (g.extra or {}).get("value_bonus", 0)
        waits = [g for g in own if not g.action_now and g.eta_s]
        ready = [g for g in own if g.action_now]
        nx_ = max(waits, key=lambda g: g.score, default=None) if go in ("fishing", "popcorn") else None
        nx_ = nx_ or max(ready + waits, key=lambda g: (g.id.startswith("focus:"), g.score), default=None)
        if nx_:
            title = f"Play: {fo.NAME[go]} — {nx_.title}" + (f" in ~{_h(nx_.eta_s)}" if not nx_.action_now and nx_.eta_s else "")
            why = f"You're going for {fo.NAME[go]}, so its steps come first."
            if (nx_.extra or {}).get("gear"):
                why = gear_line(nx_.extra["gear"]) + " " + why
        else:
            title, why = f"Play: {fo.NAME[go]}", f"You're going for {fo.NAME[go]}, and every step the app tracks for it is done or locked."
        lines = [x for x in lines if not x.startswith(f"{fo.NAME[go]} next:")]
    out.append(Goal(id="plan:activity", category="Plan", title=title, detail=why + " " + " ".join(lines),
                    eta_s=0, action_now=True, check={"kind": "never"}, extra={"info": True}))
    return out


def _nest_get(save: dict, path: list):
    v = save.get("nest") or {}
    for p in path:
        v = (v or {}).get(p) if isinstance(v, dict) else None
    return v


def is_done(check: dict, ctx: dict) -> bool:
    k, s, save = check.get("kind"), ctx["setup"], ctx["save"]
    if k == "totem_floor_at_least":
        f = totem_state(save)["floor"]
        return f is not None and f >= check["value"]
    if k == "totem_floor_at_most":                   # moved to a safe floor (or collected)
        f = totem_state(save)["floor"]
        return f is None or f <= check["value"]
    if k == "all":                                   # grouped goal: done when every part is done
        return all(is_done(c, ctx) for c in check["checks"])
    if k == "sun_level":
        return sun_level(ctx, check["id"]) >= check["level"]
    if k == "lvl_level":
        return int(ctx["lvl"].get(check["id"]) or 0) >= check["level"]
    if k == "rod_owned":
        return check["id"] in s.owned_rods
    if k == "item_unlocked":
        return check["id"] in s.unlocked_hooks + s.unlocked_lures
    if k == "market_gone":
        mk = mkm.market(save)
        return all(c.get("id") != check["id"] for c in (mk.get("contractOffers") or []) + (mk.get("acceptedContracts") or []))
    if k == "in_aquarium":
        return all(i in s.in_aquarium for i in check["ids"]) and all(i in s.shiny_released for i in check.get("shiny", []))
    if k == "bait_on":
        return bool(s.bait_id)
    if k == "shiny_hook":
        return check["id"] in sh._hooks(save)
    if k == "shiny_caught":
        return check["id"] in s.shiny_released or s.shiny_inventory.get(check["id"], 0) > 0
    if k == "have_or_housed":
        return all(i in s.in_aquarium or s.inventory.get(i, 0) > 0 for i in check["ids"])
    if k == "fish_at_least":
        return all(s.inventory.get(i, 0) >= n for i, n in check["counts"].items())
    if k == "bag_at_least":                          # shiny and normal copies counted apart
        return all((s.shiny_inventory.get(fm.base_id(i), 0) if i.endswith("__shiny") else s.inventory.get(i, 0)) >= n
                   for i, n in check["counts"].items())
    if k == "aq_points":
        return fm.aquarium_points(s) >= check["value"]
    if k == "reel_mult_at_least":
        return fm.reel_mult(s) >= check["value"]
    if k in ("dave_unspent_at_most", "dave_rebirbs_at_least", "dave_training_at_least"):
        d = dvm.Dave.from_save(save)
        return {"dave_unspent_at_most": d.unspent <= check["value"], "dave_rebirbs_at_least": d.rebirbs >= check["value"],
                "dave_training_at_least": d.training >= check["value"]}[k]
    if k == "sac_at_least":
        sac = (save.get("__expeditionPersistent") or {}).get("sacrifice") or {}
        return num(sac.get("skillPointsSacrificed")) >= check["value"]
    if k == "sac_max_at_least":
        sac = (save.get("__expeditionPersistent") or {}).get("sacrifice") or {}
        return check["value"] <= 6 and bool(sac.get("commonMilestoneExpansionUnlocked")) or em.parrot_rebirbs(save) >= 1
    if k == "equip_at_least":
        r, lv = ((save.get("parrot") or {}).get("equipmentUpgrades") or {}).get(check["slot"], {}).get("rarity", "common"), \
            int(((save.get("parrot") or {}).get("equipmentUpgrades") or {}).get(check["slot"], {}).get("level") or 1)
        ri, ci = pm.RARITY.index(r) if r in pm.RARITY else 0, pm.RARITY.index(check["rarity"])
        return ri > ci or (ri == ci and lv >= check["level"])
    if k == "temper_at_least":
        return pm.temper_levels(save).get(check["slot"], 0) >= check["level"]
    if k == "infusion_at_least":
        it = next((a for a in (save.get("parrot") or {}).get("artifactInventory") or [] if a.get("instanceId") == check["id"]), None)
        return it is None or int(it.get("infusionLevel") or 0) >= check["level"]
    if k == "relic_owned":
        return any(a.get("name") == check["name"] for a in (save.get("parrot") or {}).get("artifactInventory") or [])
    if k == "boss_cleared":
        return em.boss_clears(save).get(check["floor"], 0) > 0 or (check["floor"] == 9 and em.archivist_defeated(save))
    if k == "floor_at_least":
        return em.highest_floor(save) >= check["value"]
    if k == "path_at_least":
        v = save
        for p in check["path"]:
            v = (v or {}).get(p) if isinstance(v, dict) else None
        return num(v) >= check["value"]
    if k == "nest_at_least":
        return num(_nest_get(save, check["path"])) >= check["value"]
    if k == "nest_flag":
        return bool(_nest_get(save, check["path"]))
    if k == "nest_boxes":
        nest = nm.Nest.from_save(save)
        return getattr(nest, check["what"]) >= check["value"]
    if k == "quest_done":
        m = qm.merchant(save)
        if check["id"].startswith("main_"):
            return check["id"] in (m.get("mainCompletedQuestIds") or [])
        return m.get("dailyCycle") == check.get("cycle") and check["id"] in (m.get("dailyCompletedQuestIds") or [])
    if k == "breeding_busy":
        st = bm.state(save)
        return bool(st.get("incubation"))
    if k == "breeding_claimed":
        inc = bm.state(save).get("incubation")
        return not inc or inc.get("startedAt") != check["startedAt"]
    if k == "path_eq":
        v = save
        for p in check["path"]:
            v = (v or {}).get(p) if isinstance(v, dict) else None
        return v == check["value"]
    if k == "flag_is":
        v = save
        for p in check["path"]:
            v = (v or {}).get(p) if isinstance(v, dict) else None
        return (v is True) == check["value"]
    if k == "flag":
        v = save
        for p in check["path"]:
            v = (v or {}).get(p)
        return bool(v)
    return False


def score(g: Goal) -> float:
    """Higher = suggest sooner. Free/affordable actions first, then by ETA (log scale)."""
    base = {"Fishing": 1.0, "Aquarium": 0.95, "Expedition": 0.9}.get(g.category, 0.85)
    if g.action_now:
        return 100 * base + (10 if g.eta_s == 0 and not g.extra.get("cost") else 0) + g.extra.get("bonus", 0)
    if g.eta_s is None:
        return 10 * base + 10 * g.progress + g.extra.get("priority", 0)
    hours = max(g.eta_s / 3600, 1 / 60)
    return base * (80 - 12 * math.log10(hours * 60)) + 5 * g.progress + g.extra.get("eta_bonus", 0)


GP_SHORT_FARM_S = 600   # a manual Golden Popcorn gap this small is an action ("farm a bit, then buy"), not a wait


def apply_gp_short_farm(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Golden Popcorn only arrives while you collect in the Desert, so 'ETA 1 min' never happens by itself.
    A Golden Popcorn buy that is minutes of Desert farming away becomes an explicit step."""
    if not gp_manual(ctx):
        return goals
    r = rate_of(ctx, "goldenPopcorn", rates)
    have = have_amount(ctx, "goldenPopcorn")
    for g in goals:
        ex = g.extra or {}
        if (g.action_now or goal_currency(g) != "goldenPopcorn" or ex.get("held") or not ex.get("cost")
                or g.eta_s is None or g.eta_s > GP_SHORT_FARM_S or g.category in ("Plan", "AFK")):
            continue
        gap = ex["cost"] - have
        if gap <= 0 or r <= 0:
            continue
        mins = max(1, round(gap / r * 60))
        name = g.title.split(": buy ", 1)[-1] if ": buy " in g.title else g.title
        g.title = f"Desert: farm ~{mins} min of Golden Popcorn, then buy {name}"
        g.detail = (f"You need {fmt(gap)} more Golden Popcorn ({fmt(have)}/{fmt(ex['cost'])}). It only drops while you collect "
                    f"in the Desert: at your ~{fmt(r)}/h that's ~{mins} min there. " + g.detail)
        g.action_now = True
        g.extra = {**ex, "bonus": ex.get("bonus", 0) + 5}
    return goals


def _budget_have(ctx: dict, cur: str) -> float | None:
    """Spendable amount of a goal currency, incl. Spirit Aura (held of that rarity + what lower aura converts to)."""
    for r in pm.RARITY:
        if cur == pm.aura_name(r):
            held = pm.aura_held(ctx["save"])
            return held.get(r, 0) + pm.convertible(held, r)
    if cur == "gold_ore":
        return num((ctx["save"].get("mine") or {}).get("goldOre"))
    if cur == MYTHIC_AURA:
        return mythic_aura_held(ctx["save"])
    if cur == "parrot_sp":
        return num((ctx["save"].get("parrot") or {}).get("skillPoints"))
    return have_amount(ctx, cur)


def _check_at(ck: dict, level: int) -> dict:
    """The same done-check for another level (nest / path checks keep it in 'value')."""
    return {**ck, "value" if "value" in ck else "level": level}


def _relevel_txt(detail: str, costs: list, k: int, txt: list[str] | None = None) -> str:
    """Rewrite 'N levels cost X' after the shared budget trimmed a multi-level plan to k levels. txt: the goal's own
    cost / effect text for 1, 2, … levels."""
    if txt:
        return detail.replace(txt[-1], txt[k - 1], 1)
    a = f"{len(costs)} levels cost {fmt(sum(costs))}"
    b = f"{k} levels cost {fmt(sum(costs[:k]))}" if k > 1 else f"costs {fmt(costs[0])}"
    return detail.replace(a, b, 1).replace(a[0].upper() + a[1:], b[0].upper() + b[1:], 1)


def _multi_sun(ck: dict) -> bool:
    """A multi-level talent goal (sun_level check on an upgrade with maxLevel > 1)."""
    return ck.get("kind") == "sun_level" and ck.get("id") in UPG and (UPG[ck["id"]].get("maxLevel") or 1) > 1


ABYSSAL = ("d_mine_abyssal_forge", "d_mine_abyssal_treasure")   # the two levelled Treasure Room nodes


LEVELS_RE = re.compile(r"( → lvl (\d+)(?:/\d+)?)(?: \(\+\d+ levels?\))?")


def _level_now(ctx: dict, ck: dict) -> int | None:
    """Current level of what a goal's check counts, None when it isn't a level."""
    k, path = ck.get("kind"), ck.get("path") or []
    if k == "lvl_level":
        return int(ctx["lvl"].get(ck["id"]) or 0)
    if k == "sun_level":
        return sun_level(ctx, ck["id"])
    if k == "nest_at_least":
        return max(int(num(_nest_get(ctx["save"], path))), 1 if path[-1] == "workbenchLevel" else 0)
    if k == "dave_training_at_least":
        return dvm.Dave.from_save(ctx["save"]).training
    return None


def mark_levels(ctx: dict, goals: list[Goal]) -> list[Goal]:
    """'→ lvl 301 (+3 levels)' on every upgrade with levels, once the budgets have set the levels, so each step (also
    inside a merged one) says how many levels it buys."""
    for g in goals:
        found = list(LEVELS_RE.finditer(g.title))
        lv = _level_now(ctx, g.check or {}) if len(found) == 1 else None
        if lv is None:
            continue
        m = found[0]
        n = int(m.group(2)) - lv
        if n > 0:
            g.title = g.title[:m.start()] + m.group(1) + buy_n(n) + g.title[m.end():]
    return goals


def group_abyssal(ctx: dict, goals: list[Goal]) -> list[Goal]:
    """One Treasure Room goal for Abyssal Forge (Brute Ore) + Abyssal Treasure (Gold Ore), after the shared budget
    has set each one's levels. Done when both reach their target level. When only one is affordable they stay apart, so
    no "buy now" step names the other one."""
    parts = [next((g for g in goals if g.id.startswith(f"mine:tree:{uid}:") and not (g.extra or {}).get("held") == "locked"),
                  None) for uid in ABYSSAL]
    parts = [g for g in parts if g]
    now = [g for g in parts if g.action_now]
    if len(parts) < 2 or len(now) == 1:
        return goals
    name = lambda g: g.title.removeprefix("Mine tree: ")
    title = "Treasure Room: " + " and ".join(name(g) + ("" if g.action_now else " (later)") for g in parts)
    detail = "Both are bought in the Treasure Room. " + " ".join(
        f"{name(g).split(' → ')[0]}: {g.detail.replace(' Bought in the Treasure Room.', '').strip()}" for g in parts)
    lead = now[0] if now else parts[0]
    ex = {k: v for k, v in (lead.extra or {}).items() if k not in ("level_costs", "lvl_base", "lvl_from")}
    ex["value_bonus"] = max((g.extra or {}).get("value_bonus", 0) for g in parts)
    ex["bonus"] = max((g.extra or {}).get("bonus", 0) for g in parts)
    ex["spend"] = _sum_spend(goal_spend(ctx, g) for g in now)
    merged = Goal(id="mine:abyssal:" + ":".join(g.id.rsplit(":", 1)[1] + "-" + str((g.check or {}).get("level")) for g in parts),
                  category=lead.category, title=title, detail=detail,
                  progress=max(g.progress or 0 for g in parts),
                  eta_s=min((g.eta_s for g in parts if g.eta_s is not None), default=None),
                  action_now=bool(now), check={"kind": "all", "checks": [g.check for g in (now or parts)]}, extra=ex)
    out = [g for g in goals if g not in parts]
    out.insert(goals.index(lead), merged) if lead in goals else out.append(merged)
    return out


POPCORN_TAB_CUR = ("popcorn", "goldenPopcorn", "echoPopcorn")


PER_UPGRADE_KEYS = {"effectDescSrc", "level", "levels_affordable", "level_costs", "level_txt", "lvl_base", "lvl_from", "cost",
                    "currency", "gain_h", "twig_gain", "prod_gain", "costs", "gain", "value", "level_spend", "payback_h"}


def _merge_buys(ctx: dict, goals: list[Goal], parts: list[Goal], gid: str, title: str, where: str,
                name=lambda g: g.title) -> list[Goal]:
    """Replace `parts` (buy-now goals whose levels the shared budget already set) by one step, done when all are."""
    if len(parts) < 2:
        return goals
    lead = max(parts, key=lambda g: (g.extra or {}).get("bonus", 0) + (g.extra or {}).get("value_bonus", 0))
    items = [name(g) for g in parts]
    by_cur: dict[str, int] = {}
    for g in parts:
        c = CURRENCY_NAMES.get(goal_currency(g), goal_currency(g))
        by_cur[c] = by_cur.get(c, 0) + 1
    strip = lambda d: re.sub(r"\s*[\d.,]+\w* [A-Z][\w ]*? covers (this|\d+ levels) together with [^.]*\.", "", d).strip()
    detail = (f"All in {where}, and they fit your balances together ("
              + ", ".join(f"{n} {c}" for c, n in by_cur.items()) + " buys). "
              + " ".join(f"{t.split(' → ')[0]}: {strip(g.detail)}" for g, t in zip(parts, items)))
    # keep the ranking fields, drop one upgrade's own level / effect / cost fields (the page would preview them)
    ex = {k: v for k, v in (lead.extra or {}).items() if k not in PER_UPGRADE_KEYS}
    ex["value_bonus"] = max((g.extra or {}).get("value_bonus", 0) for g in parts)
    ex["bonus"] = max((g.extra or {}).get("bonus", 0) for g in parts)
    ex["spend"] = _sum_spend(goal_spend(ctx, g) for g in parts)
    checks = []
    for g in parts:
        ck = g.check or {}
        checks += ck["checks"] if ck.get("kind") == "all" else [ck]
    merged = Goal(id=gid + ":" + ":".join(f"{c.get('id') or (c.get('path') or [c.get('kind')])[-1]}-{c.get('level', c.get('value'))}" for c in checks),
                  category=lead.category, title=title + _join_and(items), detail=detail, progress=1.0, eta_s=0.0,
                  action_now=True, check={"kind": "all", "checks": checks}, extra=ex)
    out = [g for g in goals if g not in parts]
    out.insert(min(goals.index(g) for g in parts), merged)
    return out


def _free_buy(g: Goal) -> bool:
    ex = g.extra or {}
    return g.action_now and not ex.get("held") and not ex.get("main")


def group_popcorn_tab(ctx: dict, goals: list[Goal]) -> list[Goal]:
    """One step per popcorn type (normal, golden, echo) for the buy-now upgrades in the game's POPCORN tab (P tree: Popcorn
    Value, Auric Silo, Golden Popcorn Value, Echo Value, Resonant Field …), by the popcorn they cost, after the shared
    budget has set each one's levels. Held ones stay separate."""
    parts = [g for g in goals if _free_buy(g) and (g.check or {}).get("kind") == "lvl_level"
             and (LVL.get((g.check or {}).get("id")) or {}).get("tree") == "P" and goal_currency(g) in POPCORN_TAB_CUR]
    for cur in POPCORN_TAB_CUR:
        goals = _merge_buys(ctx, goals, [g for g in parts if goal_currency(g) == cur], f"ptab:{cur}",
                            f"{CURRENCY_NAMES[cur]}: buy ", "the POPCORN tab")
    return goals


def group_mine(ctx: dict, goals: list[Goal]) -> list[Goal]:
    """One step for every buy-now Mine upgrade: MINE tab levels (Ore Value, Mining Power …), Mine tree nodes and the
    Treasure Room (Abyssal Forge / Abyssal Treasure). Locked and held ones stay separate."""
    is_mine = lambda g: (((g.check or {}).get("kind") == "lvl_level" and (LVL.get((g.check or {}).get("id")) or {}).get("tree") == "M")
                         or g.id.startswith(("mine:tree:", "mine:abyssal:")))
    parts = [g for g in goals if _free_buy(g) and is_mine(g)]
    nm_ = lambda g: g.title.removeprefix("Mine tree: ")
    out = _merge_buys(ctx, goals, parts, "minebuy", "Mine: buy ", "the Mine (MINE tab, Mine tree, Treasure Room)", nm_)
    if sum(goal_currency(g) == "bruteOre" for g in parts) > 1:
        for g in out:
            if g.id.startswith("minebuy:"):
                g.detail = "Buy just the levels listed: MAX on one upgrade can use up the Brute Ore for the others. " + g.detail
    return out


def group_sawmill(ctx: dict, goals: list[Goal]) -> list[Goal]:
    """One step for every buy-now Sawmill upgrade in the Nest workshop (Forest Management, Timber Recovery, tools,
    Workbench, Precision Cutting …). Riverside buildings and locked/held ones stay separate."""
    parts = [g for g in goals if _free_buy(g) and g.id.startswith("carp:") and g.title.startswith("Sawmill: ")]
    nm_ = lambda g: g.title.removeprefix("Sawmill: ")
    return _merge_buys(ctx, goals, parts, "sawbuy", "Sawmill: buy ", "the Sawmill (Nest workshop)", nm_)


# goals that describe other goals' purchases or aren't purchases, so their costs would count twice
BUDGET_SKIP = ("plan:", "rebirb:", "desert:dave:", "afk:", "main:", "quest:")


def _sum_spend(spends) -> dict:
    out: dict[str, float] = {}
    for s in spends:
        for c, v in (s or {}).items():
            out[c] = out.get(c, 0) + v
    return out


def _level_spends(ctx: dict, g: Goal) -> list[dict] | None:
    """What each level a goal buys costs, as {currency: amount} per level; None when it isn't a plain level goal."""
    ex, ck = g.extra or {}, g.check or {}
    cur, to = goal_currency(g), ck.get("level", ck.get("value"))
    if ex.get("level_spend") or ex.get("level_costs"):
        per = ex.get("level_spend") or [{cur: c} for c in ex["level_costs"]]
        return per[: int(to) - ex["lvl_from"]]
    if ck.get("kind") == "lvl_level" and ck.get("id") in LVL:
        lv = int(ctx["lvl"].get(ck["id"]) or 0)
        return [{cur: level_cost(LVL[ck["id"]], j)} for j in range(lv, int(to))]
    if _multi_sun(ck):
        cs = [_sun_cost(UPG[ck["id"]], j) for j in range(sun_level(ctx, ck["id"]), int(to))]
        return None if None in cs else [{cur: c} for c in cs]
    return None


def goal_spend(ctx: dict, g: Goal) -> dict | None:
    """Everything a buy-now goal takes from your balances, in every currency: {currency: amount}. {} = spends nothing,
    None = unknown (tools/audit_goals.py reports purchases like that). A purchase whose cost can't be read from its check
    must say it in extra: "spend", or "currency" + "cost"."""
    ex = g.extra or {}
    if ex.get("not_spent") or ex.get("info") or (goal_currency(g) == "sunflowerSeeds" and free_seeds(ctx) and "spend" not in ex):
        return {}
    per = _level_spends(ctx, g)
    if per:
        sp = _sum_spend(per)
    elif "spend" in ex:
        sp = ex["spend"]
    elif goal_currency(g) and ex.get("cost"):
        sp = {goal_currency(g): float(ex["cost"])}
    else:
        return None
    return {c: v for c, v in sp.items() if v}


def apply_final_budget(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """The last word on "buy now": whatever planner a goal came from, all of them together must fit your balances in every
    currency they cost. Goes down the list in ranking order (endless Nest twig levels that take long to pay back go after
    the one-time buys); a goal that no longer fits is cut to fewer levels, or waits as "Next after …"."""
    buys = [(g, goal_spend(ctx, g)) for g in goals if g.action_now and not g.id.startswith(BUDGET_SKIP)]
    buys = [(g, sp) for g, sp in buys if sp]

    def rank(x):
        ex = x[0].extra or {}
        return (not ex.get("budget_first"), (ex.get("payback_h") or 0) > cpm.WOOD_HOURS,
                -(score(x[0]) - ex.get("penalty", 0) + ex.get("value_bonus", 0)))
    have: dict[str, float] = {}
    used: dict[str, float] = {}
    users: dict[str, list[str]] = {}
    unit = lambda c: CURRENCY_NAMES.get(c) or CARP_UNITS.get(c, c)
    short = lambda x: x.split(" → ")[0].split(" (")[0].split(" — ")[0].split(": ")[-1].removeprefix("buy ")
    for g, sp in sorted(buys, key=rank):
        for c in sp:
            have.setdefault(c, _budget_have(ctx, c))
        fits = lambda s: all(used.get(c, 0) + v <= have[c] * (1 + 1e-9) for c, v in s.items())
        name = short(g.title)
        if not fits(sp):
            ex, ck, per = g.extra or {}, g.check or {}, _level_spends(ctx, g)
            k = next((j for j in range(len(per) - 1, 0, -1) if fits(_sum_spend(per[:j]))), 0) if per else 0
            miss = [c for c, v in sp.items() if used.get(c, 0) + v > have[c]]
            others = ", ".join(dict.fromkeys(n for c in miss for n in users.get(c, [])))
            m = LEVELS_RE.search(g.title)
            if per and m and len(per) > 1:              # fewer levels (one when none fits, as the next thing to save for)
                j, to = max(1, k), int(ck.get("level", ck.get("value")))
                cur = goal_currency(g)
                g.title = g.title[:m.start()] + re.sub(r"lvl \d+", f"lvl {to - len(per) + j}", m.group(1), count=1) + g.title[m.end():]
                g.check = _check_at(ck, to - len(per) + j)
                g.detail = _relevel_txt(g.detail, [x.get(cur, 0) for x in per], j, (ex.get("level_txt") or [])[:len(per)] or None)
                g.extra = ex = {**ex, "cost": _sum_spend(per[:j]).get(cur, 0)}
                sp = _sum_spend(per[:j])
            if k:
                g.detail = g.detail.rstrip() + f" That's what fits next to {others}."
            else:
                miss = [c for c, v in sp.items() if used.get(c, 0) + v > have[c]]
                etas = [eta_for(ctx, c, used.get(c, 0) + sp[c], rates) for c in miss]
                g.action_now = False
                g.eta_s = max(etas) if None not in etas else None
                g.extra = {**ex, **({} if g.eta_s is not None else {"held": "after other buys"})}
                g.detail = (f"Next after {others}: " + "; ".join(
                    f"your {fmt(have[c])} {unit(c)} runs out on those first (this costs {fmt(sp[c])}, so you need "
                    f"{fmt(used.get(c, 0) + sp[c] - have[c])} more after them)" for c in miss) + ". " + g.detail)
                continue
        for c, v in sp.items():
            used[c] = used.get(c, 0) + v
            users.setdefault(c, []).append(name)
    return goals


def apply_shared_budget(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Each goal checks affordability against your whole balance, so two buys in one currency could both say "buy now"
    (or "+2 levels") when together they don't fit. Plan every buy-now goal of a currency together: repeatedly take the
    cheapest next level/item until the money runs out, like buying them in the shop one by one (Mine goals with a
    known Brute Ore/h gain go by best payback instead). Currencies with their
    own planner (twigs, held-multiplier seeds/feathers, free seeds) are left alone."""
    own = {"twigs"} | set(held_mults(ctx))
    if free_seeds(ctx):
        own.add("sunflowerSeeds")
    skip = BUDGET_SKIP
    groups: dict[str, list] = {}
    for g in goals:
        ex, ck = g.extra or {}, g.check or {}
        cur = goal_currency(g)
        if not g.action_now or not cur or cur in own or ex.get("not_spent") or ex.get("info") or ex.get("seed_planned")                 or g.id.startswith(skip):
            continue
        if ck.get("kind") == "lvl_level" and ck.get("id") in LVL:
            uid = ck["id"]
            lv = int(ctx["lvl"].get(uid) or 0)
            want = max(1, int(ck.get("level") or lv + 1) - lv, int(ex.get("levels_affordable") or 0))
            costs = [level_cost(LVL[uid], lv + j) for j in range(want)]
        elif ex.get("level_costs"):
            costs = list(ex["level_costs"])
        elif _multi_sun(ck):
            uid = ck["id"]
            lv = sun_level(ctx, uid)
            want = max(1, int(ck.get("level") or lv + 1) - lv)
            costs = [c for c in (_sun_cost(UPG[uid], lv + j) for j in range(want)) if c is not None] or [float(ex.get("cost") or 0)]
        elif ex.get("cost"):
            costs = [float(ex["cost"])]
        else:
            continue
        groups.setdefault(cur, []).append({"g": g, "costs": costs, "k": 0})
    for cur, items in groups.items():
        if len(items) < 2:
            continue
        have = _budget_have(ctx, cur)
        if have is None:
            continue
        spent = 0.0
        while True:
            nxt = [it for it in items if it["k"] < len(it["costs"])]
            if not nxt:
                break
            def key(x):                                 # known Brute Ore/h gain -> best payback first, else cheapest
                c, gh = x["costs"][x["k"]], (x["g"].extra or {}).get("gain_h")
                if (x["g"].extra or {}).get("budget_first"):    # e.g. Reinforced Rows/Beds planks before other wood buys
                    return (-1, c)
                return (0, c / gh) if gh and gh > 0 else (1, c)
            it = min(nxt, key=key)
            c = it["costs"][it["k"]]
            if spent + c > have:
                if key(it)[0] <= 0:                     # best-value buy doesn't fit: try cheaper ones, never skip ahead of it twice
                    items_left = [x for x in nxt if x is not it and spent + x["costs"][x["k"]] <= have]
                    if items_left:
                        it = min(items_left, key=key)
                        c = it["costs"][it["k"]]
                        spent += c
                        it["k"] += 1
                        continue
                break
            spent += c
            it["k"] += 1
        name = CURRENCY_NAMES.get(cur, cur)
        short = lambda t: t.split(" → ")[0].split(" (")[0].split(": ")[-1]
        names = lambda me: ", ".join(short(o["g"].title) for o in items if o is not me and o["k"])
        for it in items:
            g, k, ck = it["g"], it["k"], it["g"].check or {}
            others = names(it)
            if ck.get("kind") == "lvl_level" and ck.get("id") in LVL:
                uid = ck["id"]
                lv = int(ctx["lvl"].get(uid) or 0)
                if k == len(it["costs"]):
                    continue                                # everything it asked for still fits
                if k >= 1:
                    g.title = f"{LVL[uid]['name'].title()} → lvl {lv + k}" + buy_n(k)
                    g.check = {**ck, "level": lv + k}
                    g.extra = {**(g.extra or {}), "levels_affordable": k}
                    g.detail = g.detail.rstrip() + f" {fmt(have)} {name} covers this together with {others}."
                    continue
            elif (g.extra or {}).get("level_costs"):
                ex, lv = g.extra, g.extra["lvl_from"]
                if k == len(it["costs"]):
                    continue
                if k >= 1:
                    g.title = ex["lvl_base"] + f" → lvl {lv + k}" + buy_n(k)
                    g.check = _check_at(ck, lv + k)
                    g.extra = {**ex, "cost": sum(it["costs"][:k])}
                    g.detail = _relevel_txt(g.detail, it["costs"], k, ex.get("level_txt")).rstrip() + f" {fmt(have)} {name} covers {k} levels together with {others}."
                    continue
            elif _multi_sun(ck):
                uid = ck["id"]
                lv, mx = sun_level(ctx, uid), UPG[uid].get("maxLevel") or 1
                if k == len(it["costs"]):
                    continue
                if k >= 1:
                    pre = g.title.split(" → lvl ")[0]
                    g.title = pre + sun_lvl_txt(lv, k, mx)
                    g.check = {**ck, "level": lv + k}
                    g.extra = {**(g.extra or {}), "levels_affordable": k, "cost": sum(it["costs"][:k])}
                    g.detail = _relevel_txt(g.detail, it["costs"], k).rstrip() + f" {fmt(have)} {name} covers {k} levels together with {others}."
                    continue
            elif k:
                continue
            # nothing left for this one after the cheaper buys
            c0 = it["costs"][0]
            g.action_now = False
            g.eta_s = eta_for(ctx, cur, spent + c0, rates) if cur in CURRENCY_NAMES else None
            if ck.get("kind") == "lvl_level" and ck.get("id") in LVL:
                lv = int(ctx["lvl"].get(ck["id"]) or 0)
                g.title = f"{LVL[ck['id']]['name'].title()} → lvl {lv + 1}"
                g.check = {**ck, "level": lv + 1}
                g.extra = {**(g.extra or {}), "levels_affordable": 0}
            elif (g.extra or {}).get("level_costs"):
                lv = g.extra["lvl_from"]
                g.title = g.extra["lvl_base"] + f" → lvl {lv + 1}"
                g.check = _check_at(ck, lv + 1)
                g.detail = _relevel_txt(g.detail, it["costs"], 1, g.extra.get("level_txt"))
                g.extra = {**g.extra, "cost": c0}
            elif _multi_sun(ck):
                lv, mx = sun_level(ctx, ck["id"]), UPG[ck["id"]].get("maxLevel") or 1
                g.title = g.title.split(" → lvl ")[0] + sun_lvl_txt(lv, 0, mx)
                g.check = {**ck, "level": lv + 1}
                g.extra = {**(g.extra or {}), "levels_affordable": 0, "cost": c0}
            g.extra = {**(g.extra or {}), **({} if g.eta_s is not None else {"held": "after other buys"})}
            g.detail = (f"Next after {others}: your {fmt(have)} {name} runs out on those "
                        + ("better-value" if (g.extra or {}).get("gain_h") else "cheaper") + " buys first "
                        f"(this costs {fmt(c0)}, so you need {fmt(spent + c0 - have)} more after them). " + g.detail)
    return goals


def apply_gp_budget(ctx: dict, goals: list[Goal]) -> list[Goal]:
    """While Golden Popcorn is manual, it's earmarked for the road to Dave. Other Golden Popcorn buys wait (and say how
    much they'd delay Dave); road steps say where they sit; the road's next step isn't listed twice."""
    dp = ctx.get("_dave")
    if not dp or dp.get("blocked") or not dp.get("steps"):
        return goals
    road = {}
    for i, x in enumerate(dp["steps"]):
        road.setdefault(x["id"], i + 1)
    nxt, fr = dp["steps"][0]["id"], dp.get("rate_now") or 0    # spending now shifts the whole road by cost / today's rate
    out = []
    for g in goals:
        ex, cid = g.extra or {}, (g.check or {}).get("id")
        if g.id.startswith("desert:gp_best:") and g.id.split(":")[-1] not in road:
            g.detail = "Not on the fastest road to Dave: buy it after Dave. " + g.detail
            g.extra = {**ex, "penalty": 35, "held": "after Dave"}
            out.append(g)
            continue
        if g.id.startswith(("desert:dave:", "plan:", "desert:gp_best:", "desert:gpm:")):
            out.append(g)
            continue
        if cid == nxt and cid != "p_golden_popcorn_value":
            continue                                    # same buy as the "Automate the Desert" goal
        if cid in road:
            g.detail = f"Step {road[cid]} on the road to Dave (see Automate the Desert). " + g.detail
        elif goal_currency(g) == "goldenPopcorn":
            cost = ex.get("cost")
            if cost is None and (g.check or {}).get("kind") == "lvl_level" and cid in LVL:
                cost = level_cost(LVL[cid], int(ctx["lvl"].get(cid) or 0))
            delay = (f" (delays Dave by ~{_h((cost or 0) / fr * 3600)} of farming)" if fr > 0 and cost else "")
            g.detail = ("Wait until after Dave: this spends Golden Popcorn the road to Dave needs" + delay + ". " + g.detail)
            ex["penalty"] = 35
            ex["held"] = "after Dave"
            g.extra = ex
            g.action_now = False                        # affordable, but not a "do now": keep it out of that section
            g.title += " (after Dave)"
        out.append(g)
    return out


def gen_coverage(ctx: dict, rates: dict, goals: list[Goal]) -> list[Goal]:
    """Safety net: every unlocked, unmaxed upgrade gets at least a plain goal, so a newly unlocked talent is never
    missing just because no specialised planner covers it (yet)."""
    seen = {(g.check or {}).get("id") for g in goals} | {g.id.split(":")[1] for g in goals if g.id.count(":") >= 1}
    out = []
    for u in GD["upgrades"]:
        uid = u["id"]
        lv, mx = sun_level(ctx, uid), u.get("maxLevel") or 1
        if uid in seen or lv >= mx or not u.get("costCurrency") or not sunflower_unlocked(ctx, u):
            continue
        if is_desert(uid) and not _gate_ok(ctx, u):
            continue
        cost = _sun_cost(u, lv)
        if cost is None:
            continue
        cur = u["costCurrency"]
        if cost == 0:
            out.append(Goal(id=f"sun:{uid}:{lv + 1}", category=CATEGORY.get(cur, "Upgrades"), title=f"Buy {_nm(u)} (free)",
                            detail=u.get("description") or "", progress=1.0, eta_s=0.0, action_now=True,
                            check={"kind": "sun_level", "id": uid, "level": lv + 1}, extra={"bonus": 20, "cost": 0, "free": True}))
            continue
        have = have_amount(ctx, cur)
        n, tot = sun_levels_affordable(ctx, u, lv, have) if mx > 1 else (0, 0.0)
        out.append(Goal(id=f"sun:{uid}:{lv + 1}", category=CATEGORY.get(cur, "Upgrades"),
                        title=f"Buy {u['name'].title()}" + sun_lvl_txt(lv, n, mx),
                        detail=f"{u['description']} — "
                               + (f"{n} levels cost {fmt(tot)}" if n > 1 else f"costs {fmt(cost)}")
                               + f" {CURRENCY_NAMES.get(cur, cur)} (have {fmt(have)}). "
                               f"Listed so nothing unlocked is missed; no value estimate for it yet.",
                        progress=min(1.0, have / cost), eta_s=eta_for(ctx, cur, cost, rates), action_now=have >= cost,
                        check={"kind": "sun_level", "id": uid, "level": lv + max(1, n)},
                        extra={"cost": tot if n > 1 else cost, "currency": cur, "penalty": 10,
                               **({"level": lv, "levels_affordable": n} if mx > 1 else {})}))
    for uid in LVL:
        if uid in seen or not lvl_available(ctx, uid):
            continue
        u, lv = LVL[uid], int(ctx["lvl"].get(uid) or 0)
        if (u.get("maxLevel") and lv >= u["maxLevel"]) or not u.get("costCurrency"):
            continue
        cost, cur = level_cost(u, lv), u["costCurrency"]
        if not cost or cost == math.inf:
            continue
        have = have_amount(ctx, cur)
        out.append(Goal(id=f"lvl:{uid}:{lv + 1}", category=CATEGORY.get(cur, "Upgrades"),
                        title=f"{u['name'].title()} → lvl {lv + 1}",
                        detail=f"{u.get('description', '')} — costs {fmt(cost)} {CURRENCY_NAMES.get(cur, cur)} (have {fmt(have)}).",
                        progress=min(1.0, have / cost), eta_s=eta_for(ctx, cur, cost, rates), action_now=have >= cost,
                        check={"kind": "lvl_level", "id": uid, "level": lv + 1}, extra={"cost": cost, "currency": cur, "penalty": 10}))
    seen |= {(g.check or {}).get("id") for g in out}
    return out + _locked_roadmap(ctx, seen)


def _cost_txt(u: dict, lv: int) -> str:
    c = _sun_cost(u, lv)
    cur = u.get("costCurrency")
    if c is None:
        return "cost unknown"
    if c == 0:
        return "free"
    name = fm.name(cur) if cur in fm.FISH else CURRENCY_NAMES.get(cur, cur)
    mx = u.get("maxLevel") or 1
    return f"{fmt(c)} {name}" + (f", {mx} levels" if mx > 1 else "")


def _locked_roadmap(ctx: dict, seen: set) -> list[Goal]:
    """Locked talents no planner mentions still show up (roadmap): the Archivist tree as one grouped goal (once
    Archivist's Branch is owned; before that gen_echo's roadmap covers it), every other locked talent as
    'Unlock X (after Y)'."""
    echo_ids = {e["id"] for e in GD.get("echoTree") or [] if e.get("id")}
    out, echo_locked = [], []
    for u in GD["upgrades"]:
        uid = u["id"]
        lv, mx = sun_level(ctx, uid), u.get("maxLevel") or 1
        if lv >= mx or uid in seen or uid == "d_unlock_archivist_tree" or sunflower_unlocked(ctx, u):
            continue
        why = sunflower_lock_reason(ctx, u) or "locked"
        if uid in echo_ids:
            echo_locked.append((u, lv, why))
            continue
        if is_desert(uid) and not _gate_ok(ctx, u):
            continue    # the Desert tree itself isn't open: gen_desert's roadmap covers it
        after = why.removeprefix("needs ")
        out.append(Goal(id=f"lock:{uid}", category=CATEGORY.get(u.get("costCurrency"), "Upgrades"),
                        title=f"Unlock {_nm(u)} (after {after})",
                        detail=f"{u.get('description') or ''} Costs {_cost_txt(u, lv)}. Locked: {why}.",
                        progress=0, eta_s=None, action_now=False, check={"kind": "sun_level", "id": uid, "level": lv + 1},
                        extra={"penalty": 10, "held": "locked"}))
    if sun_level(ctx, "d_unlock_archivist_tree") < 1:
        return out
    shop = [LVL[k] for k in LVL if LVL[k].get("unlockedBy") in echo_ids and not lvl_available(ctx, k)]
    if not echo_locked and not shop:
        return out
    owned = {k for k, v in ctx["sun"].items() if (v or 0) >= 1}
    nxt = [(u, lv) for u, lv, why in echo_locked
           if all(p in owned or sunflower_unlocked(ctx, UPG[p]) for p in sun_parents(u) if p in UPG)]
    by_cur: dict[str, int] = {}
    for u, _, _ in echo_locked:
        c = CURRENCY_NAMES.get(u.get("costCurrency"), u.get("costCurrency"))
        by_cur[c] = by_cur.get(c, 0) + 1
    lines = "; ".join(f"{_nm(u)} ({_cost_txt(u, lv)}): {u.get('description') or ''}".rstrip(": ") for u, lv in nxt[:12])
    nxt_ids = {u["id"] for u, _ in nxt}
    later = "; ".join(f"{_nm(u)} ({_cost_txt(u, lv)}, {why})" for u, lv, why in echo_locked if u["id"] not in nxt_ids)
    shop_txt = "; ".join(f"{x['name'].title() if x['name'].isupper() else x['name']} (after {_nm(UPG[x['unlockedBy']])})"
                         for x in shop)
    return out + [Goal(id=f"echo:tree:{len(echo_locked)}", category="Echo Field",
                       title=f"Archivist tree: {len(echo_locked)} talents still locked"
                             + (f", {len(nxt)} open after your next buy" if nxt else ""),
                       detail=(f"Opened one parent at a time. Next to open: {lines}. " if lines else "")
                              + (f"Later: {later}. " if later else "")
                              + "Paid in " + ", ".join(f"{c} ({n})" for c, n in sorted(by_cur.items(), key=lambda t: -t[1])) + ". "
                              + (f"Echo shop levels that open with the tree: {shop_txt}." if shop_txt else ""),
                       progress=0, eta_s=None, action_now=False, check={"kind": "never"},
                       extra={"penalty": 10, "held": "locked"})]


def generate(save: dict, rates: dict, afk_hours: float | None = None, in_room: bool = False, goal: str = "") -> list[Goal]:
    if in_room:
        save = {**save, rbm.IN_ROOM_KEY: True}
    if goal:
        save = {**save, fo.GOAL_KEY: goal}
    ctx = ctx_from_save(save)
    ctx["_rates"] = rates
    try:
        p = ctx["_parrot"] = pm.Parrot(save)
        p.measured_spm = sp_rate_h(rates) / 60 or None
        if rates.get("sp_trend_alpha") is not None:
            p.trend = (rates["sp_trend_a"], rates["sp_trend_alpha"], sp_total(save), rates["sp_trend_tmax"])
        ctx["_calib"] = _boss_calib(save, p)
    except Exception:
        ctx.pop("_parrot", None)
    goals = gen_fishing(ctx, rates) + gen_manual_floor_fish(ctx) + gen_expedition(ctx, rates) + gen_sunflower(ctx, rates) + gen_levelled(ctx, rates) \
        + gen_nest(ctx, rates) + gen_carpentry(ctx, rates) + gen_mine(ctx, rates) + gen_breeding(ctx, rates) + gen_dave(ctx, rates) + gen_cascade(ctx, rates) + gen_silo(ctx, rates) + gen_gp_mult(ctx, rates) + gen_desert(ctx, rates) + gen_forge(ctx, rates) + gen_quests(ctx, rates) + gen_sparrow(ctx, rates) + gen_seagull(ctx, rates) + gen_trophy(ctx, rates) + gen_dave_care(ctx, rates) + gen_market(ctx, rates) + gen_evolution(ctx, rates) + gen_echo(ctx, rates) + gen_portal(ctx, rates) + gen_shiny_hooks(ctx, rates) + gen_totem(ctx, rates) + gen_echo_seeds(ctx, rates) + gen_focus(ctx, rates)
    goals += gen_coverage(ctx, rates, goals)
    goals = apply_gp_budget(ctx, goals)
    goals = apply_gp_short_farm(ctx, rates, goals)
    goals = apply_rebirb_budget(ctx, rates, goals)
    goals = apply_twig_budget(ctx, rates, goals)
    goals = apply_held_budget(ctx, rates, goals)
    goals = apply_mine_value(ctx, rates, goals)
    goals = apply_seed_order(goals)
    goals = apply_echo_sf_first(ctx, rates, goals)
    goals = apply_shared_budget(ctx, rates, goals)
    goals = apply_final_budget(ctx, rates, goals)
    goals = mark_levels(ctx, goals)
    goals = group_abyssal(ctx, goals)
    goals = apply_value(ctx, goals)
    goals = group_popcorn_tab(ctx, goals)                  # after apply_value, so each part keeps its "Gain:" text
    goals = group_mine(ctx, goals)
    goals = group_sawmill(ctx, goals)
    goals = apply_gardener_toggle(ctx, rates, goals)
    goals = apply_seed_spend_order(ctx, rates, goals)
    goals = apply_hook_memory(ctx, rates, goals)
    if free_seeds(ctx):
        for g in goals:
            ex = g.extra or {}
            if goal_currency(g) == "sunflowerSeeds" and not g.id.startswith(("sparrow:", "plan:"))                     and ex.get("not_spent") is not False and not ex.get("no_subsidy_note"):
                g.detail += " Nature's Subsidy: you only need the seeds; buying doesn't spend them."
    goals = drop_parrot_power(ctx, goals)
    goals = apply_focus(ctx, drop_parrot_power(ctx, goals + gen_plan(ctx, rates, goals)))
    for g in goals:
        g.score = score(g) - (g.extra or {}).get("penalty", 0) + (g.extra or {}).get("value_bonus", 0)
    by_id = {g.id: g for g in goals}
    for g in goals:                                   # "after X": rank right below the goals it must follow
        after = [by_id[i].score for i in (g.extra or {}).get("after_ids") or [] if i in by_id]
        if after and g.score >= min(after):
            g.score = min(after) - 0.5
    goals = sorted(goals, key=lambda g: -g.score)
    if afk_hours:
        try:
            goals += gen_afk(ctx, rates, goals, afk_hours)
        except Exception as e:   # the AFK list must never break the main list
            goals.append(Goal(id="afk:error", category="AFK", title="AFK plan unavailable", detail=repr(e)))
    return goals


# ============================================================== AFK / sleep
AFK_SAFETY = 0.6     # farm enemies with <= 60% of the health your Parrot can beat, so it survives unattended


def _afk_farm(ctx: dict, floor: int | None = None) -> dict | None:
    """Safest-deepest Expedition farm spot for an unattended night and its SP/min (the Parrot doesn't move deeper
    on its own, so no growth trend here: SP/min at that spot). floor: best spot on that floor only."""
    p = ctx.get("_parrot")
    if p is None:
        return None
    hmax = p.best(0)[0]
    best = None
    for f in ([floor] if floor else range(1, max(1, p.highest) + 1)):
        for b in range(5):
            h = pm.band_health(f, b)
            if h <= AFK_SAFETY * hmax and (best is None or h > best[2]):
                best = (f, b, h)
    if not best:
        return None
    f, b, h = best
    k = p.calibration()
    spm = p.kills_per_min(f) * p.kill_speed(0, h) * pm.sp_per_kill_raw(h) * k
    return {"floor": f, "band": b, "health": h, "spm": spm, "hmax": hmax}


TOTEM_REBIRBS = 3            # game zMe.isUnlocked: Parrot Rebirb III
TOTEM_COOLDOWN_S = 3600      # game e4: Parrot falling while guarding breaks the totem for 1 h (even if collected)
MAP_FLOOR = {f[1]: f[0] for f in em.FLOORS} | {m: 10 for m, _, _ in em.NIGHT_BOSSES}   # Floor 10 has 3 areas (32-34)
F10_LAST_MAP = em.NIGHT_BOSSES[-1][0]                   # 34: the Black Knight area


def totem_state(save: dict) -> dict:
    """Parrot Totem (expedition.parrotTotemPosition): placed on a floor, Parrot keeps fighting there while Birb is on
    another map, and offline it pays SP at the rate it earned while guarding (game consumeOfflineSkillPoints)."""
    ex = save.get("expedition") or {}
    pos = ex.get("parrotTotemPosition") or None
    cd = max(0.0, num(ex.get("parrotTotemCooldownUntil")) / 1000 - time.time())
    return {"unlocked": em.parrot_rebirbs(save) >= TOTEM_REBIRBS, "placed": bool(pos),
            "floor": MAP_FLOOR.get((pos or {}).get("mapId")), "map": (pos or {}).get("mapId"), "cooldown_s": cd}


# Floor 10's last area (Black Knight): where to put the totem so the Parrot farms 5 minions + the boss. Enemy spots are
# random each time the floor is entered, so re-enter (reroll) until the layout fits the circle.
TOTEM_F10_SPOT = (" On Floor 10's last area (Black Knight), set the totem up on the south end of the bridge, then re-enter "
                  "the area (reroll) until 5 minions spawn on the south end and the boss sits on the north side of the "
                  "totem circle. The Parrot then farms all six without leaving the circle.")


def _totem_spot(*floors) -> str:
    return TOTEM_F10_SPOT if 10 in floors else ""


def gen_totem(ctx: dict, rates: dict) -> list[Goal]:
    save = ctx["save"]
    t = totem_state(save)
    chk = {"kind": "flag", "path": ["expedition", "parrotTotemPosition"]}
    if not t["unlocked"]:
        return [Goal(id="totem:locked", category="Expedition", title="Unlock the Parrot Totem (after Parrot Rebirb III)",
                     detail="Parrot Rebirb III unlocks the Parrot Totem: Parrot keeps fighting on a floor while Birb is "
                            "on another map, and earns SP offline at the rate it farmed there.",
                     progress=em.parrot_rebirbs(save) / TOTEM_REBIRBS, eta_s=None, action_now=False,
                     check=chk, extra={"penalty": 10, "held": "locked"})]
    farm = _afk_farm(ctx)
    where = (f"Floor {farm['floor']}, depth zone {farm['band'] + 1}/5" if farm else "a floor you can farm")
    safe = (f" That's the deepest spot whose enemies (~{fmt(farm['health'])} HP) are ≤{int(AFK_SAFETY * 100)}% of what "
            f"your Parrot beats, ~{fmt(farm['spm'])} SP/min." if farm else "")
    if t["cooldown_s"] > 0:
        m = math.ceil(t["cooldown_s"] / 60)
        return [Goal(id="totem:recovering", category="Expedition", title=f"Parrot Totem recovering · {m} min remaining",
                     detail=f"Parrot fell while guarding, so the totem is out for 1 h (even if collected). Then "
                            + ("it guards again where it stands" if t["placed"] else f"set it up again on {where}") + "."
                            + (" Pick a safer spot: Parrot falling breaks it." + safe if farm else "")
                            + _totem_spot(t["floor"], farm and farm["floor"]),
                     progress=1 - t["cooldown_s"] / TOTEM_COOLDOWN_S, eta_s=t["cooldown_s"], action_now=False,
                     check={"kind": "never"}, extra={"held": "recovering", "penalty": 4})]
    if not t["placed"]:
        return [Goal(id="totem:set", category="Expedition", title=f"Set up the Parrot Totem on {where}",
                     detail="You have the Parrot Totem but it isn't set up. Enter the floor, use the Totem button and pick "
                            "clear ground: Parrot then keeps fighting there while Birb fishes, collects Echo Popcorn or "
                            "does anything else, and earns SP while you're offline too." + safe
                            + _totem_spot(farm and farm["floor"])
                            + " Collect it before entering another floor. If Parrot falls, it recovers for 1 h.",
                     progress=0.0, eta_s=0.0, action_now=True, check=chk, extra={"bonus": 35, "cost": 0, "free": True})]
    if farm and t["floor"] and t["floor"] > farm["floor"]:
        return [Goal(id=f"totem:safer:{t['floor']}", category="Expedition",
                     title=f"Move the Parrot Totem to {where} (Floor {t['floor']} is risky unattended)",
                     detail=f"Your totem guards Floor {t['floor']}, deeper than your Parrot can safely farm alone. If Parrot "
                            f"falls, the totem breaks for 1 h and earns nothing." + safe
                            + " Collect it (the Totem button), then set it up on the safer floor." + _totem_spot(farm["floor"]),
                     progress=0.0, eta_s=0.0, action_now=True,
                     check={"kind": "totem_floor_at_most", "value": farm["floor"]}, extra={"bonus": 12})]
    here = _afk_farm(ctx, t["floor"]) if farm and t["floor"] and t["floor"] < farm["floor"] else None
    if farm and t["floor"] and t["floor"] < farm["floor"] and (not here or farm["spm"] >= 1.25 * here["spm"]):
        x = f"~{farm['spm'] / here['spm']:.1f}x" if here and here["spm"] > 0 else "more"
        return [Goal(id=f"totem:deeper:{t['floor']}:{farm['floor']}", category="Expedition",
                     title=f"Move the Parrot Totem deeper: Floor {t['floor']} → {where} ({x} SP)",
                     detail=f"Your totem guards Floor {t['floor']}"
                            + (f" (~{fmt(here['spm'])} SP/min there)" if here else "") + f", but {where} is still safe "
                            f"for an unattended Parrot." + safe + " Collect it with the Totem button, enter the deeper "
                            "floor and set it up again (that also turns Auto-attack on)." + _totem_spot(farm["floor"]),
                     progress=0.0, eta_s=0.0, action_now=True,
                     check={"kind": "totem_floor_at_least", "value": farm["floor"]}, extra={"bonus": 10})]
    if t["map"] == F10_LAST_MAP:                      # placed in the Black Knight area: remind how to lay it out
        return [Goal(id="totem:f10_spot", category="Expedition",
                     title="Floor 10 totem: south end of the bridge, reroll for 5 minions south + the boss north",
                     detail=TOTEM_F10_SPOT.strip(), progress=0.0, eta_s=0.0, action_now=False,
                     check={"kind": "never"}, extra={"info": True, "priority": 5})]
    return []


def gen_afk(ctx: dict, rates: dict, goals: list[Goal], hours: float) -> list[Goal]:
    """'Before you sleep' checklist for ~hours with the game left running: pick the night's activity (Expedition SP
    farm vs bridge auto-fishing), then the automation toggles, buys and buffs that keep paying while you're away."""
    save, s = ctx["save"], ctx["setup"]
    H = max(1.0, float(hours))
    out: list[Goal] = []
    byid = {x.id: x for x in goals}
    order = [0]

    def add(gid, title, detail, check=None, now=True, **extra):
        order[0] += 1
        out.append(Goal(id=f"afk:{gid}", category="AFK", title=title, detail=detail, eta_s=0 if now else None,
                        action_now=now, check=check or {"kind": "flag", "path": ["_never_"]},
                        extra={"afk_order": order[0], **extra}))

    add("window", "Leave the game running (minimized is fine) and keep the PC awake",
        "A hidden or minimized game keeps playing: seagulls, Parrot fights, Auto-Fishing and popcorn all go on. Closing it stops "
        "them, and you'd only get offline credit such as twigs, wood, Field Notes SP and Nest cultivation. Turn off sleep in "
        "your PC's power settings; the screen can switch off.",
        now=False, info=True)

    tt = totem_state(save)
    if tt["unlocked"] and not tt["placed"] and tt["cooldown_s"] <= 0:
        tg = next((x for x in goals if x.id == "totem:set"), None)
        if tg:
            add("totem", tg.title, tg.detail + " Overnight that means SP from the Parrot on top of whatever Birb does.",
                check=tg.check)
    # --- choose the night's activity
    farm = _afk_farm(ctx)
    p = ctx.get("_parrot")
    nb = next((f for f in range(1, 10) if em.boss_clears(save).get(f, 0) == 0), None)
    evo_val, sp_night, need = 0.0, 0.0, None
    if farm and p is not None and nb:
        sp_night = farm["spm"] * 60 * H
        need = p.sp_needed(pm.requirement("boss", nb)[0], True)
        evo_val = 1.0 if need <= sp_night else (sp_night / need if need and need != math.inf else 0.0)
    rod_g = next((x for x in goals if x.id.startswith("fish:rod:")), None)
    rod_h = rod_g.eta_s / 3600 if rod_g and rod_g.eta_s else None
    fish_val = min(1.0, H / rod_h) if rod_h else 0.0
    evo_first = evo_val * 1.5 >= fish_val and farm is not None
    exp = save.get("expedition") or {}
    if evo_first:
        bname = em.FLOOR[nb][3] if nb else "the next boss"
        add("expedition", f"Tonight: farm Expedition Floor {farm['floor']}, depth zone {farm['band'] + 1}/5 with Auto-attack on",
            f"Deepest spot whose enemies (~{fmt(farm['health'])} HP) are ≤{int(AFK_SAFETY * 100)}% of what your Parrot "
            f"beats ({fmt(farm['hmax'])}), so it survives unattended. ~{fmt(farm['spm'])} SP/min → "
            f"~{fmt(farm['spm'] * 60 * H)} SP over {H:.0f} h" + ("." if not nb else f"; that's enough for {bname} — fight it when you wake." if need is not None and need <= sp_night
                            else f" ({evo_val * 100:.0f}% of what {bname} needs).")
            + (f" Alternative: bridge auto-fishing would cover ~{fish_val * 100:.0f}% of the next rod." if rod_h else ""),
            check={"kind": "flag", "path": ["expedition", "isAutoAttack"]} if not exp.get("isAutoAttack") else None,
            now=True)
        sp_g = next((x for x in goals if x.id.startswith("parrot:spend:")), None)
        if sp_g:
            add("spend-sp", "Before you go: " + sp_g.title, sp_g.detail + " (more SP in skills = safer and faster all night).",
                check=sp_g.check)
    else:
        b, tgt = None, None
        fph = fm.cycle_seconds(s)["fish_per_hour"]
        if rod_g:
            nr = fm.next_rod(s.owned_rods, s.evolution)
            opts = []
            for c in (nr["cost"] if nr else []):
                left = c["count"] - s.inventory.get(c["fishId"], 0)
                bs = fm.best_setup_for(s, c["fishId"]) if left > 0 else []
                if bs:
                    casts = fm.casts_for(left, bs[0]["p"])
                    opts.append({"fish": c["fishId"], "left": left, "b": bs[0], "casts": casts})
            # the night goes to the longest grind; quick ones are easier to finish while you're awake
            if opts:
                tgt = max(opts, key=lambda o: o["casts"])
                b = tgt["b"]
        night = fph * H
        add("fishing", "Tonight: auto-fish on the bridge" + (f" for {fm.name(tgt['fish'])} ({tgt['left']} more, "
                                                            f"{rod_g.title.replace('Craft the ', '')})" if tgt else ""),
            (f"Gear: {gear_txt(b)}. " if b else "") + f"~{fmt(fph)} fish/h → ~{fmt(night)} catches over {H:.0f} h"
            + (f"; the {tgt['left']} {fm.name(tgt['fish'])} take ~{fmt(tgt['casts'])} catches (90% odds)"
               + (" — likely done before you wake." if tgt["casts"] <= night else f" ({night / tgt['casts'] * 100:.0f}% of that tonight).")
               if tgt else "") + " Turn Auto-Fishing on while standing at the bridge."
            + (f" The Expedition alternative would earn ~{fmt(sp_night)} SP ({evo_val * 100:.0f}% of the next boss)." if farm else ""),
            check={"kind": "flag", "path": ["isAutoFishing"]}, now=not save.get("isAutoFishing"))
        if b and b.get("bait"):
            held = {x["baitId"]: int(x.get("count") or 0) for x in (save.get("fishing") or {}).get("baitInventory") or []}
            # only enough for the target: auto-fishing keeps burning bait after you have the fish
            need_b = int(min(night, tgt["casts"]) * 1.0) if tgt else int(night)
            if held.get(b["bait"], 0) < need_b:
                it = fm.ITEM.get(b["bait"]) or {}
                each = next((c["count"] for c in it.get("cost") or [] if c.get("id") == "monetariaMoneta"), 0)
                short = need_b - held.get(b["bait"], 0)
                money = have_amount(ctx, "monetariaMoneta")
                afford = int(min(short, money // each)) if each else short
                p_b = b["p"]
                p_nb = next((x["p"] for x in fm.catch_table(s, b["rod"], None, b["hook"], b["lure"])
                             if x["fish"]["id"] == tgt["fish"]), 0.0) if tgt else 0.0
                with_b = held.get(b["bait"], 0) + afford
                exp_catch = p_b * min(with_b, night) + p_nb * max(0.0, night - with_b)
                add("bait", f"Buy ~{fmt(afford)} {fm._iname(b['bait'])} (have {fmt(held.get(b['bait'], 0))}; ~{fmt(need_b)} covers the "
                            f"target{' with 90% odds' if tgt and tgt['casts'] <= night else ' for the night'})",
                    f"Bait is used on every catch, and auto-fishing keeps using it after you've got the fish, so don't buy more "
                    f"than this. " + (f"{fmt(short)} would cost {fmt(short * each)} Moneta (you have {fmt(money)})"
                                      + ("." if afford >= short else "; you can afford " + fmt(afford) + ".") if each else "")
                    + (f" Expected tonight: ~{exp_catch:.1f} of the {tgt['left']} {fm.name(tgt['fish'])}"
                       f" ({p_b * 100:.3f}%/catch with bait, {p_nb * 100:.3f}% without)." if tgt else ""))
        eat = next((x for x in goals if x.id.startswith("fish:eat-reel:")), None)
        if eat:
            add("eat-reel", eat.title, eat.detail, check=eat.check)

    # --- automation toggles / companions
    if not save.get("isAutoCollecting"):
        add("autocollect", "Turn popcorn Auto-collect ON", "So popcorn keeps being picked up while you're away.",
            check={"kind": "flag", "path": ["isAutoCollecting"]})
    for x in goals:
        if x.id.startswith(("sparrow:auto-", "gull:auto-rebirb", "dave:rebirb", "dave:spend")) and x.action_now:
            add(x.id.replace(":", "-"), x.title, x.detail, check=x.check)
    sg = sgm.plan(save, goals)
    chg = [g_ for g_ in sg.get("gulls") or [] if g_["change"]]
    if chg:
        add("gulls", "Set your seagulls (see the Seagulls panel): " + "; ".join(
            f"gull {g_['index']} → {g_['rec']['route']}" + (f", {', '.join(k for k in g_['change'] if k != 'route')}" if
                                                          [k for k in g_['change'] if k != 'route'] else "") for g_ in chg),
            "They fish all night, so the right route and gear matter most now.")
    gb = [g_ for g_ in sg.get("gulls") or [] if g_.get("bait_left") is not None]
    if gb:
        tg = gb[0]["targets"][0] if gb[0]["targets"] else None
        add("gull-bait-burn", "Seagull bait tonight: " + ", ".join(sorted({g_["rec"]["bait"] for g_ in gb}))
            + f" ({fmt(gb[0]['bait_left'])} held, shared with you)",
            (f"{len(gb)} gull(s) use it for {tg['name']} (~1 in {fmt(tg['one_in'])} catches). " if tg else "")
            + "They keep using bait on every catch after the target is caught, so the rest of the night burns it. "
              "If that bait is expensive or you need it yourself, set those gulls to no bait (or an Expedition route) before sleeping.",
            now=False, info=True)
    low = [g_ for g_ in sg.get("gulls") or [] if g_.get("bait_left") is not None and g_["bait_left"] < 200]
    if low:
        add("gull-bait", "Seagull bait is low: " + ", ".join(f"{g_['rec']['bait']} ({g_['bait_left']} left)" for g_ in low),
            "Gulls stop using bait when it runs out. Buy more (Moneta) or switch them to no-bait routes.")
    # --- Fish Market: claim buffs that pay off tonight (they last hours)
    useful = ("expedition_skill_point_mult", "expedition_attack_speed_mult", "expedition_move_speed_mult",
              "expedition_life_regen_mult", "expedition_damage_mult", "expedition_hp_mult") if evo_first and not parrot_done(save) \
        else () if evo_first else ("reel_speed_mult", "fishing_luck_mult")
    for x in goals:
        if x.id.startswith("market:offer:") and x.action_now and any(u in x.id for u in useful):
            add("mkt-" + x.id.split(":")[-1][-20:], "Claim before sleeping: " + x.title, x.detail, check=x.check)
        elif x.id.startswith("market:claim:") and x.action_now:
            if any(u in x.id for u in useful):   # contract ids carry the buff type
                add("mkt-" + x.id.split(":")[-1][-20:], "Claim before sleeping: " + x.title, x.detail, check=x.check)
            elif any(u in x.id for u in ("shiny_chance_mult", "reel_speed_mult", "fishing_luck_mult", "xp_mult")):
                continue      # its timer starts at the claim: worth keeping for when you fish yourself
            else:
                add("mkt-" + x.id.split(":")[-1][-20:], "Turn in before sleeping (for the reputation): " + x.title,
                    x.detail + " Its buff won't help tonight's plan, but the reputation counts and it frees a contract slot.",
                    check=x.check)
    # --- buy what's affordable now (lasting effects keep paying all night); Rebirb if due
    for x in goals:
        if x.id.startswith("rebirb:") and x.action_now:
            add("rebirb", "Before you sleep: " + x.title, x.detail, check=x.check)
    buys = [x for x in goals if x.action_now and x.category not in ("Plan", "Daily", "Main", "AFK")
            and not (x.extra or {}).get("held") and not x.id.startswith(("rebirb:", "market:", "afk:", "parrot:spend", "parrot:hold",
                                                                          "sparrow:auto-", "gull:auto", "dave:"))
            and not x.title.lower().startswith("hold")]
    if buys:
        add("buys", f"Do what's ready now ({len(buys)}): " + "; ".join(x.title for x in buys[:5]) + ("…" if len(buys) > 5 else ""),
            "Permanent upgrades bought now keep working all night. Listed in the ⚡ Do now section.", now=True,
            ids=[x.id for x in buys])
    # --- what will be ready when you wake
    skip = ("fish:", "aq:catch", "aq:shiny", "aq:hook", "exp:boss", "market:fish:")      # these need you (or Birb) to do something else tonight + (() if evo_first else ("exp:", "evo:", "parrot:", "forge:", "quest:main"))
    wake = [x for x in goals if not x.action_now and x.eta_s and x.eta_s <= H * 3600 and x.category not in ("AFK", "Plan", "Main")
            and not x.id.startswith(skip)]
    if wake:
        add("wake", f"Ready when you wake (~{H:.0f} h): " + "; ".join(x.title for x in wake[:6]) + ("…" if len(wake) > 6 else ""),
            "Income keeps coming in while you sleep; these become affordable on the way.", now=False, info=True)
    for i, x in enumerate(out):
        x.score = 1000 - i
    return out


# ========================================================== tracking state
class GoalTracker:
    def __init__(self, path: Path = HERE / "data/app_state.json"):
        self.path = path
        self.state = {"shown": {}, "completed": [], "pinned": [], "dismissed": []}
        if path.exists():
            try:
                self.state.update(json.loads(path.read_text(encoding="utf-8")))
            except ValueError:
                pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.state, indent=1), encoding="utf-8")

    def update(self, goals: list[Goal], save: dict) -> list[dict]:
        ctx = ctx_from_save(save)
        current = {g.id for g in goals}
        newly = []
        for gid, info in list(self.state["shown"].items()):
            if gid in current:
                continue
            if is_done(info["check"], ctx):
                now = time.time()
                chk = info["check"]
                title, group = BUY_N_RE.sub("", info["title"]), gid
                if chk.get("kind") in ("lvl_level", "sun_level", "nest_at_least", "nest_boxes"):
                    # level-by-level purchases of one upgrade collapse into a single entry
                    group = gid.rsplit(":", 1)[0]
                    if chk["kind"] == "lvl_level":
                        u = LVL.get(chk["id"], {})
                        title = f"{u.get('name', chk['id']).title()} raised to lvl {int(ctx['lvl'].get(chk['id']) or 0)}"
                    elif chk["kind"] == "nest_at_least" and chk["path"][0] == "upgrades":
                        nm_ = {"n_twig_value": "Twig Value", "n_peck_rate": "Peck Rate", "n_peck_power": "Peck Power"}
                        title = f"Nest shop: {nm_.get(chk['path'][1], chk['path'][1])} raised to lvl {int(num(_nest_get(save, chk['path'])))}"
                    elif chk["kind"] == "nest_boxes":
                        title = f"Nest shop: {getattr(nm.Nest.from_save(save), chk['what'])} plots with " + {
                            "quad": "Quad Planting", "specialized": "Double Planting", "expansion": "Grove Expansion"}.get(chk["what"], "Tree Planting")
                prev = next((c for c in self.state["completed"][:10]
                             if c.get("group") == group and now - c["completed_at"] < 900), None)
                if prev:
                    prev.update(title=title, completed_at=now, id=gid)
                    rec = prev
                else:
                    rec = {"id": gid, "group": group, "title": title, "category": info["category"], "completed_at": now}
                    self.state["completed"].insert(0, rec)
                newly.append(rec)
            del self.state["shown"][gid]
            if gid in self.state["pinned"]:
                self.state["pinned"].remove(gid)
        for g in goals:
            self.state["shown"].setdefault(g.id, {"title": g.title, "category": g.category, "check": g.check, "first_seen": time.time()})
        self.state["completed"] = self.state["completed"][:100]
        self.save()
        return newly

    def toggle(self, key: str, gid: str) -> None:
        lst = self.state[key]
        lst.remove(gid) if gid in lst else lst.append(gid)
        self.save()


def goals_json(goals: list[Goal]) -> list[dict]:
    return [asdict(g) for g in goals]


if __name__ == "__main__":
    save = json.loads((HERE / "save.json").read_text(encoding="utf-8"))
    for g in generate(save, IncomeTracker().rates())[:30]:
        eta = "now" if g.action_now else ("?" if g.eta_s is None else f"{g.eta_s/3600:.1f}h")
        print(f"{g.score:6.1f} [{g.category:10}] {eta:>6}  {g.title}\n{'':26}{g.detail[:150]}")
