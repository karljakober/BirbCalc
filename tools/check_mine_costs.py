import sys, json, re
main = open(sys.argv[1], encoding='utf-8').read()
gd = json.load(open(sys.argv[2], encoding='utf-8'))
mine = {n['id']: n for n in gd.get('mineTree') or []}
i = main.find(',ct=[')
seg = main[i:i+8000]
bad = 0; seen = 0
for m in re.finditer(r'\{id:"(d_mine_[a-z_]+)"([^{}]*)\}', seg):
    uid, body = m.group(1), m.group(2)
    f = {}
    for k in ('cost', 'growth', 'currency', 'area', 'bossFloorRequired'):
        mm = re.search(r'[,{]?%s:("?)([^,}"]+)\1' % k, body)
        if mm:
            v = mm.group(2)
            try: v = float(v)
            except ValueError: pass
            f[k] = v
    seen += 1
    n = mine.get(uid)
    if not n: print('MISSING', uid, f); bad += 1; continue
    for k, v in f.items():
        mv = n.get(k)
        if isinstance(v, float) and isinstance(mv, (int, float)):
            if abs(v - mv) > 1e-9 * max(1, abs(v)): print('DIFF', uid, k, mv, '->', v); bad += 1
        elif v != mv and not (k == 'currency' and mv is None):
            print('DIFF', uid, k, mv, '->', v); bad += 1
print('literal nodes', seen, 'data nodes', len(mine), 'bad', bad)
