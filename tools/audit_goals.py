"""Audit generated goals for text/logic inconsistencies (run: python -X utf8 tools/audit_goals.py [save.json])."""
import json, re, sys, copy
sys.path.insert(0, ".")
import birb_goals as g

def audit(save, tag=""):
    ctx = g.ctx_from_save(save)
    goals = g.generate(save, {})
    out = []
    def bad(x, msg): out.append(f"[{tag}] {x.id} | {x.title[:110]}\n      -> {msg}")
    seen = {}
    for x in goals:
        t, d, ck, ex = x.title, x.detail or "", x.check or {}, x.extra or {}
        txt = t + " " + d
        for pat, why in [(r"\s{2,}\S", "double space (blank insert)"), (r"\(\s*\)", "empty parens"), (r"−0%|-0%|~0%|\+0%", "zero percent"),
                         (r"\bx1(\.00)? → x1(\.00)?\b", "x1 -> x1"), (r"\bNone\b|\bnan\b|\binf\b", "None/nan/inf"),
                         (r"\{|\}", "unformatted brace"), (r"\b[Tt]he The\b|\b(a|an|the) (a|an|the)\b", "doubled article"), (r" ,|\.\.(?!\.)", "punctuation glitch"), (r"(?<!f)lowers\s+[(.,]", "lowers <nothing>")]:
            if re.search(pat, txt):
                bad(x, f"{why}: …{re.search(pat, txt).group(0)!r} in {'title' if re.search(pat, t) else 'detail'}")
        # level vs max
        uid, lvl = ck.get("id"), ck.get("level")
        u = g.LVL.get(uid) or next((u for u in g.GD["upgrades"] if u["id"] == uid), None) if uid else None
        if u and lvl and (u.get("maxLevel") or 10**9) < lvl:
            bad(x, f"check level {lvl} > max {u.get('maxLevel')}")
        mt = re.findall(r"→ lvl (\d+)", t)
        if lvl and len(mt) == 1 and not ex.get("main") and ck.get("kind") in ("lvl_level", "sun_level") and int(mt[0]) != int(lvl):
            bad(x, f"title says lvl {mt[0]} but check is lvl {lvl}")
        m = re.search(r"lvl (\d+)/(\d+)", t)
        if m and int(m.group(1)) > int(m.group(2)):
            bad(x, "title lvl over max")
        # already done but still listed
        try:
            if ck and g.is_done(ck, ctx) and not x.id.startswith(("plan:", "quest:")):
                bad(x, f"check already satisfied: {ck}")
        except Exception as e:
            bad(x, f"is_done error {e}")
        # buy-now vs affordability
        cur, cost = ex.get("currency"), ex.get("cost")
        if cur and cost and not ex.get("not_spent"):
            have = g.have_amount(ctx, cur)
            if x.action_now and have < cost * 0.999 and not ex.get("free") and cur in g.CURRENCY_NAMES:
                bad(x, f"marked NOW but have {g.fmt(have)} < cost {g.fmt(cost)} {cur}")
            if "buy" in t and "levels now" in t and not x.action_now:
                bad(x, f"title says 'buy N levels now' but not NOW (held: {ex.get('held')})")
        if not x.action_now and re.search(r"\bnow\b", t, re.I) and not re.search(r"\bthen\b|after|later|Save", t):
            bad(x, "says 'now' but not action_now")
        # verdict says hold although affordable and no loss
        if ex.get("held", "").startswith("hold") and re.search(r"−0%|beats holding once you hold", d):
            m2 = re.search(r"once you hold ([\d.]+\w*)", d)
            bad(x, f"hold verdict: {m2.group(0) if m2 else ''}")
        key = (ck.get("kind"), uid)
        if uid and key in seen and ck.get("kind") not in ("all",):
            bad(x, f"same check target as {seen[key]}")
        seen.setdefault(key, x.id)
    return out

if __name__ == "__main__":
    s = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "save.json", encoding="utf-8"))
    res = audit(s, "live")
    for k in ("goldenFeathers", "sunflowerSeeds", "popcorn", "echoPopcorn", "goldenPopcorn"):
        for f in (0.01, 0.3):
            sv = copy.deepcopy(s); r = sv.setdefault("resources", {})
            r[k] = float(r.get(k) or 0) * f
            res += audit(sv, f"{k}x{f}")
    sv = copy.deepcopy(s)                     # right after a popcorn Rebirb: P-tree levels back to 0
    for k in ("p_value", "p_golden_popcorn_value", "p_auric_silo"):
        sv.setdefault("upgrades", {})[k] = 0
    sv["resources"]["popcorn"] = 1e6
    res += audit(sv, "after-rebirb")
    # unlock-step levels (x1 first level) that could trip single-level value checks
    ctx = g.ctx_from_save(s)
    for uid in g.LVL:
        try:
            a, b = g.levelled_gain(ctx, uid, 0, 1), g.levelled_gain(ctx, uid, 0, 2)
        except Exception:
            continue
        if a is not None and g.gain_value(ctx, a) <= 0 and b and g.gain_value(ctx, b) > 0:
            res.append(f"[unlock-step] {uid}: lvl1 {a} lvl2 {b}")
    seen = set()
    for r in res:
        if r not in seen:
            seen.add(r); print(r)
    print(len(seen), "findings")
