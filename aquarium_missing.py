"""Species you haven't donated to the Aquarium yet, grouped by where they bite, with the gear to wear there.
Once every species is donated (or better kept back, shiny_hunt.hold), the same list for the shinies you haven't donated (shiny_hunt).

- Bridge / Nest River: fishing_model.aquarium_plan's groups (one per bait), because baits decide what bites there.
- Expedition floors and the Mine Pond: one setup per place, the one that collects everything missing there soonest.
  The Mine Pond is Expedition "floor" 10001 in the game's fish data (catch weights and rod rules work the same way).
Times are your own fishing for 90% odds of each fish, with Hook Memory set to it when you own it and it's worth it.
"""
from __future__ import annotations

import birb_goals as bg
import fishing_model as fm
import shiny_hunt as sh

MINE_FLOOR = 10001
FASTER, SAVES_H = 1.25, 1       # mention a fish's own best setup when it's this much faster than the shared one and saves hours


def _place(fl: int) -> str:
    return "Mine Pond" if fl == MINE_FLOOR else fm.floor_label(fl)


def _gate(ctx: dict, fl: int) -> str | None:
    if fl == MINE_FLOOR:
        return None if ctx["save"].get("floorOneMineEntranceOpened") is True else "open the Mine entrance on Expedition Floor 1"
    return bg.floor_gate(ctx, fl)


def _shared_setup(s: fm.Setup, setups: dict[str, list[dict]]) -> dict:
    """The owned rod / hook / lure that catches all these fish soonest (near-ties keep what you have equipped), as
    {fish id: its row}. setups = {fish id: expedition_setup_for(...)}; fish no owned rod can catch are left out."""
    rows: dict[tuple, dict] = {}
    for fid, bs in setups.items():
        for b in bs:
            rows.setdefault((b["rod"], b["hook"], b["lure"]), {})[fid] = b
    if not rows:
        return {}
    most = max(len(r) for r in rows.values())
    tier = fm.ROD[s.rod_id]["tier"] if s.rod_id in fm.ROD else None
    cands = []
    for k, r in rows.items():
        if len(r) == most:
            sticky = 1 + fm.STICKY * ((fm.ROD[k[0]]["tier"] == tier) + (k[1] == s.hook_id) + (k[2] == s.lure_id))
            cands.append((1 / min(b["per_hour"] for b in r.values()) / sticky, len(cands), sticky, r))
    best = best_t = None
    for bound, _, sticky, r in sorted(cands, key=lambda c: c[:2]):     # it takes at least as long as the slowest fish
        if best is not None and bound * .99 > best_t:
            break
        t = fm.expected_time_to_collect_all([b["per_hour"] for b in r.values()]) / sticky
        if best is None or t < best_t:
            best, best_t = r, t
    return best


def _gear(s: fm.Setup, b: dict, baited: bool) -> list[dict]:
    """Slots to wear, and whether each differs from what's equipped."""
    worn = fm.ROD.get(s.rod_id)
    out = [{"slot": "Rod", "name": fm.ROD[b["rod"]]["name"], "change": not worn or worn["tier"] != fm.ROD[b["rod"]]["tier"]}]
    if baited:
        out.append({"slot": "Bait", "name": fm._iname(b["bait"]) if b.get("bait") else "none", "change": b.get("bait") != s.bait_id})
    out += [{"slot": k, "name": fm._iname(b[f]) if b.get(f) else "none", "change": b.get(f) != cur}
            for k, f, cur in (("Hook", "hook", s.hook_id), ("Lure", "lure", s.lure_id))]
    return out


def _row(ctx: dict, f: dict, b: dict | None, own: dict | None = None) -> dict:
    s = ctx["setup"]
    row = {"id": f["id"], "name": f["name"], "rarity": f["rarity"]}
    held = fm.reserved_count(s, f["id"])
    if held:
        row["note"] = (f"The game keeps {held} of these for unlocks you don't have yet, so you need {held + 1} "
                       f"before you can donate one (you have {s.inventory.get(f['id'], 0)}).")
    if not b:
        row["blocked"] = _why(s, f)
        return row
    t = bg.hm_time(ctx, f["id"], b, max(1, held + 1 - s.inventory.get(f["id"], 0)))
    row.update(oneIn=1 / b["p"], hours=t["h"], time=bg.hours_txt(t["h"]), longShot=t["h"] > bg.LONG_SHOT_H, tip=bg.hm_txt(t))
    if own and own["per_hour"] >= FASTER * b["per_hour"]:
        t1 = bg.hm_time(ctx, f["id"], own, max(1, held + 1 - s.inventory.get(f["id"], 0)))["h"]
        if t["h"] - t1 >= SAVES_H:
            row["alone"] = (" + ".join(x["name"] for x in _gear(s, own, bool(own.get("bait"))) if x["name"] != "none")
                            + f" (~{bg.hours_txt(t1)})")
    return row


def _why(s: fm.Setup, f: dict) -> str:
    if f.get("type") == "expedition":
        return f"needs a tier-{fm.RARITY_MIN_TIER.get(f['rarity'], 8)} rod (you have tier {fm.max_rod_tier(s)})"
    return fm.catch_block(s, f["id"]) or "not catchable with your gear"


def _spot(g: dict) -> tuple[str, str]:
    """(place, how to fish there) of a shiny hunt."""
    fl = g["floor"]
    if not fl:
        return fm.LOC_NAME[g["loc"]].replace("the ", ""), fm.LOC_HOW[g["loc"]].capitalize()
    return _place(fl), ("Fish the pond in the Mine" if fl == MINE_FLOOR else "Fish the water on that floor during a run"
                        + ("; a Seagull on this route can find these too" if fl in fm.SEAGULL_FLOORS else "; Seagulls can't fish here"))


def _hold(ctx: dict) -> list[dict]:
    """Fish to keep undonated until their shiny (shiny_hunt.hold), for the page's "Keep these" box."""
    return [{"name": fm.name(i), "step": bg.hook_step(ctx, fm.FISH[i], h), "time": bg.hours_txt(h["mean"]), "bait": bg.bait_txt(h),
             "late": bg.hours_txt(h["donated"])}
            for i, h in sorted(sh.hold(ctx["setup"], ctx["save"]).items(), key=lambda x: x[1]["mean"])]


def _shinies(ctx: dict) -> dict:
    """missing() for shinies: the hunts of shiny_hunt.groups, by place."""
    s: fm.Setup = ctx["setup"]
    keep = bg.roles(ctx).keep_shinies()
    held = {f["id"]: s.shiny_inventory.get(f["id"], 0) for f in fm.GD["fish"]}
    places: dict[str, dict] = {}
    for g in sh.groups(s, ctx["save"], keep):
        if not g["rod"]:
            for x in g["fish"]:
                fl = x["fish"].get("expeditionFloor") or 0
                loc = next((l for l in fm.LOC_NAME if fm.fish_at(x["fish"], l)), fm.BRIDGE)
                name, how = _spot({"floor": fl, "loc": loc})
                p = places.setdefault(name, {"name": name, "how": how, "gate": _gate(ctx, fl) if fl else None, "setups": []})
                if not p["setups"] or p["setups"][-1]["gear"]:
                    p["setups"].append({"gear": [], "fish": []})
                p["setups"][-1]["fish"].append({"id": x["fish"]["id"], "name": x["fish"]["name"], "rarity": x["fish"]["rarity"],
                                                "blocked": _why(s, x["fish"])})
            continue
        name, how = _spot(g)
        p = places.setdefault(name, {"name": name, "how": how, "gate": _gate(ctx, g["floor"]) if g["floor"] else None, "setups": []})
        rows = []
        for x in g["fish"]:
            f, o = x["fish"], x["alone"]
            row = {"id": f["id"], "name": f["name"], "rarity": f["rarity"], "oneIn": x["one_in"], "hours": x["hours"],
                   "time": bg.hours_txt(x["hours"]) if x["hours"] < 8760 else "over a year", "longShot": x["hours"] > bg.LONG_SHOT_H, "other": x["other"], "tip": ""}
            if o:
                row["alone"] = (" + ".join(y["name"] for y in _gear(s, o, True) if y["name"] != "none")
                                + ("" if x["other"] else f" (~{bg.hours_txt(o['hours'])})"))
            if x["rare"]:
                h = x["rare"]
                row.update(rare=True, oneIn=1 / h["b"]["p"], alone=None, tip=(
                    f"Shiny Hook: {bg.hook_step(ctx, f, h)}.\nEach catch of it then has a {h['chance'] * 100:.3g}% chance "
                    f"to be shiny, up to {h['cap'] * 100:g}%. Wear "
                    + " + ".join(y["name"] for y in _gear(s, h["b"], True) if y["name"] != "none") + ". " + bg.bait_txt(h)))
            if held[f["id"]]:
                row["note"] = (f"You have {held[f['id']]}, kept for your Portal record set. Donate a second one."
                               if f["id"] in keep else "You have one, but it's locked in your bag. Unlock it to donate it.")
            rows.append(row)
        cost = f", ~{bg.fmt(g['bait_per_hour'])} Moneta of bait per hour" if g["bait_per_hour"] else ""
        p["setups"].append({"gear": _gear(s, g, True), "fish": rows, "nextH": g["next_h"],
                            "next": f"A new shiny every ~{bg.hours_txt(g['next_h'])} at first{cost}"})
    inf = float("inf")
    for p in places.values():
        p["count"] = sum(len(g["fish"]) for g in p["setups"])
    done = sum(f["id"] in s.shiny_released for f in fm.GD["fish"])
    return {"shiny": True, "hold": _hold(ctx), "total": len(fm.GD["fish"]), "donated": done,
            "donate": ["shiny " + x["fish"]["name"] for x in fm.shiny_donatable(s) if x["fish"]["id"] not in keep],
            "places": sorted(places.values(), key=lambda p: (bool(p["gate"]), p["setups"][0].get("nextH", inf)))}


def missing(save: dict) -> dict:
    """{total, donated, donate: [names you can donate now], places: [{name, how, gate, setups: [{gear, fish}]}]},
    with shiny: true once it lists shinies, and hold: [{name, step, time, bait, late}] (see _hold)"""
    ctx = bg.ctx_from_save(save)
    s: fm.Setup = ctx["setup"]
    if sh.ready(s, save):
        return _shinies(ctx)
    plan = fm.aquarium_plan(s, include_locked_lures=False)
    ready = {f["id"] for f in plan["donatable"]} | {x["fish"]["id"] for x in plan["shiny"]}
    left = [f for f in fm.GD["fish"] if f["id"] not in s.in_aquarium]
    todo = [f for f in left if f["id"] not in ready]
    places: dict[str, dict] = {}

    def place(name, how, gate=None):
        return places.setdefault(name, {"name": name, "how": how, "gate": gate, "setups": []})
    # Bridge and Nest River: one setup per bait
    done = set()
    for g in plan["groups"]:
        fish = [x for x in g["targets"] if x["fish"]["id"] in {f["id"] for f in todo}]
        if not fish:
            continue
        b0 = {k: g[k] for k in ("rod", "bait", "hook", "lure", "loc")}
        if len(fish) == 1:
            b0 = fm.best_setup_for(s, fish[0]["fish"]["id"])[0]
        rows = []
        for x in fish:
            b = b0 if "p" in b0 else {**b0, "p": x["p"], "per_hour": x["p"] * g["fish_per_hour"]}
            own = fm.best_setup_for(s, x["fish"]["id"])
            rows.append(_row(ctx, x["fish"], b, own[0] if own and "p" not in b0 else None))
            done.add(x["fish"]["id"])
        loc = b0.get("loc") or fm.BRIDGE
        place(fm.LOC_NAME[loc].replace("the ", ""), fm.LOC_HOW[loc].capitalize())["setups"].append(
            {"gear": _gear(s, b0, True), "fish": rows})
    # Expedition floors and the Mine Pond: one setup per place
    floors: dict[int, list[dict]] = {}
    for f in todo:
        if (f.get("expeditionFloor") or 0) > 0:
            floors.setdefault(int(f["expeditionFloor"]), []).append(f)
    for fl, fish in floors.items():
        setups = {f["id"]: fm.expedition_setup_for(s, f["id"]) for f in fish}
        by = _shared_setup(s, setups)
        rows = [_row(ctx, f, by.get(f["id"]), (setups[f["id"]] or [None])[0]) for f in fish]
        how = ("Fish the pond in the Mine. No bait needed" if fl == MINE_FLOOR else
               "Fish the water on that floor during a run. No bait needed"
               + ("; a Seagull on this route can find these too" if fl in fm.SEAGULL_FLOORS else "; Seagulls can't fish here"))
        place(_place(fl), how, _gate(ctx, fl))["setups"].append(
            {"gear": _gear(s, next(iter(by.values())), False) if by else [], "fish": rows})
        done |= {f["id"] for f in fish}
    # left over: fish you have but the game holds back (the plan above skips those), and ones no owned rod can catch
    for f in todo:
        if f["id"] not in done:
            own = fm.best_setup_for(s, f["id"])
            if own:
                loc = own[0].get("loc") or fm.BRIDGE
                place(fm.LOC_NAME[loc].replace("the ", ""), fm.LOC_HOW[loc].capitalize())["setups"].insert(
                    0, {"gear": _gear(s, own[0], True), "fish": [_row(ctx, f, own[0])]})
                continue
            loc = next((l for l in fm.LOC_NAME if fm.fish_at(f, l)), fm.BRIDGE)
            p = place(fm.LOC_NAME[loc].replace("the ", ""), fm.LOC_HOW[loc].capitalize())
            if not p["setups"] or p["setups"][-1]["gear"]:
                p["setups"].append({"gear": [], "fish": []})
            p["setups"][-1]["fish"].append(_row(ctx, f, None))
    inf = float("inf")
    for p in places.values():
        for g in p["setups"]:
            g["fish"].sort(key=lambda r: (r.get("hours", inf), r["name"]))
        p["setups"].sort(key=lambda g: (not g["gear"], g["fish"][0].get("hours", inf)))
        p["count"] = sum(len(g["fish"]) for g in p["setups"])
        p["quickest"] = p["setups"][0]["fish"][0].get("hours")
    return {"total": len(fm.GD["fish"]), "donated": len(fm.GD["fish"]) - len(left),
            "donate": [f["name"] for f in left if f["id"] in ready and f["id"] not in sh.hold(s, save)], "hold": _hold(ctx),
            "places": sorted(places.values(), key=lambda p: (bool(p["gate"]), p["quickest"] if p["quickest"] is not None else inf))}
