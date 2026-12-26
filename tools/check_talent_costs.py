import sys, json, re
game = open(sys.argv[1], encoding='utf-8').read()
gd = json.load(open(sys.argv[2], encoding='utf-8'))
def num(s):
    try: return float(s)
    except: return s
out = []
for u in gd['upgrades']:
    uid = u['id']
    idxs = [m.start() for m in re.finditer(r'\{id:"%s"' % re.escape(uid), game)]
    found = None
    for i in idxs:
        seg = game[i:i+1500]
        # cut at the next upgrade literal
        nxt = re.search(r'\},\{id:', seg[5:])
        seg = seg[:nxt.start()+5] if nxt else seg
        if 'costCurrency' not in seg: continue
        f = {}
        for k in ('cost', 'baseCost', 'costMultiplier', 'costCurrency', 'maxLevel'):
            m = re.search(r'[,{]%s:("?)([^,}"]+)\1' % k, seg)
            if m: f[k] = num(m.group(2))
        found = f; break
    if found is None:
        out.append((uid, 'NOT_LITERAL', {k: u.get(k) for k in ('cost','baseCost','costMultiplier','costCurrency','maxLevel')}))
        continue
    diffs = {}
    for k, v in found.items():
        mine = u.get(k)
        if isinstance(v, float) and isinstance(mine, (int, float)):
            if abs(v - mine) > 1e-9 * max(1, abs(v)): diffs[k] = (mine, v)
        elif v != mine and not (k == 'maxLevel' and mine is None and v == 1.0):
            diffs[k] = (mine, v)
    if diffs: out.append((uid, 'DIFF', diffs))
for o in out: print(o)
print('checked', len(gd['upgrades']))
