import sys, json, re
files = {p: open(p, encoding='utf-8').read() for p in sys.argv[2:]}
gd = json.load(open(sys.argv[1], encoding='utf-8'))
maps = next(v for k, v in files.items() if 'maps-' in k)
allsrc = '\n'.join(files.values())
key2id = {}
for m in re.finditer(r'(\w+):"(d_archivist_[a-z0-9_]+)"', maps):
    key2id.setdefault(m.group(1), m.group(2))
calls = []
for src in files.values():
    for m in re.finditer(r'[\w$]+\([\w$]+\.(\w+),([\d.e+]+)(?:,(?:[\w$]+\.(\w+)|"(d_[a-z0-9_]+)"|null|void 0))?(?:,"(\w+)")?\)', src):
        k = m.group(1)
        if k in key2id and key2id[k].startswith('d_archivist'):
            calls.append((key2id[k], float(m.group(2)), m.group(5) or 'echoPopcorn'))
seen = {}
for i, c, cur in calls:
    seen.setdefault(i, (c, cur))
up = {u['id']: u for u in gd['upgrades']}
bad = 0
for i, (c, cur) in seen.items():
    u = up.get(i)
    if not u: print('MISSING in data', i, c, cur); bad += 1; continue
    if abs((u.get('cost') or 0) - c) > 1e-9 * max(1, c) or u.get('costCurrency') != cur:
        print('DIFF', i, (u.get('cost'), u.get('costCurrency')), '->', (c, cur)); bad += 1
echo_ids = [u['id'] for u in gd.get('echoTree') or []]
print('game calls', len(seen), 'echoTree', len(echo_ids), 'not found in calls:', [x for x in echo_ids if x not in seen])
print('bad', bad)
