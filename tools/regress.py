"""Refactor safety net: dump every model output for the save + variants with a frozen clock.
  python -X utf8 tools/regress.py OUT.json [save.json]   then compare two dumps with --diff A B."""
import copy, json, sys, time
sys.path.insert(0, ".")
if sys.argv[1] == "--diff":
    a, b = (json.load(open(p, encoding="utf-8")) for p in sys.argv[2:4])
    n = 0
    for k in a:
        if a[k] != b.get(k):
            n += 1
            ga = {x["id"]: x for x in a[k]["goals"]}; gb = {x["id"]: x for x in b[k]["goals"]}
            print(f"[{k}] ids only old: {sorted(set(ga) - set(gb))[:5]} only new: {sorted(set(gb) - set(ga))[:5]}")
            for i in ga:
                if i in gb and ga[i] != gb[i]:
                    for f in ga[i]:
                        if ga[i][f] != gb[i].get(f):
                            print(f"   {i}.{f}: {str(ga[i][f])[:150]!r}\n   {' ' * len(i)}  → {str(gb[i].get(f))[:150]!r}")
            for f in ("sg", "aq"):
                if a[k][f] != b[k][f]:
                    print(f"   {f} differs")
            if [x["id"] for x in a[k]["goals"]] != [x["id"] for x in b[k]["goals"]]:
                print("   order differs")
    print("IDENTICAL" if not n else f"{n} variant(s) differ")
    sys.exit(0)
T0 = 1.8e9
time.time = lambda: T0
import birb_goals as g, seagull_model as sgm, fishing_model as fm
s = json.load(open(sys.argv[2] if len(sys.argv) > 2 else "save.json", encoding="utf-8"))
variants = {"live": s}
for k in ("goldenFeathers", "sunflowerSeeds", "popcorn", "echoPopcorn", "goldenPopcorn", "twigs", "echoSeeds"):
    for f in (0.01, 30):
        v = copy.deepcopy(s); r = v.setdefault("resources", {}); r[k] = float(r.get(k) or 0) * f
        variants[f"{k}x{f}"] = v
v = copy.deepcopy(s)
for k in ("p_value", "p_golden_popcorn_value", "p_auric_silo"):
    v.setdefault("upgrades", {})[k] = 0
v["resources"]["popcorn"] = 1e6
variants["after-rebirb"] = v
out = {}
for name, sv in variants.items():
    goals = g.generate(sv, {"popcorn": 1e20, "sunflowerSeeds": 1e13, "goldenFeathers": 1e18})
    st = fm.Setup.from_save(sv)
    out[name] = {"goals": g.goals_json(goals), "sg": sgm.plan(sv, goals), "aq": fm.aquarium_plan(st)}
json.dump(out, open(sys.argv[1], "w", encoding="utf-8"), default=str, sort_keys=True)
print(len(out), "variants")
