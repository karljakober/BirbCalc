"""Diff two game_data.json files (from tools/extract_game_data.js), matching list items by their id.
Usage: python -I -X utf8 tools/data_diff.py OLD.json NEW.json"""
import json
import sys

a, b = (json.load(open(p, encoding="utf-8")) for p in sys.argv[1:3])
out = []


def key(x):
    return x.get("id") if isinstance(x, dict) else None


def short(v):
    return json.dumps(v, ensure_ascii=False)[:240]


def diff(p, x, y):
    if p.startswith("._meta"):
        return
    if type(x) is not type(y):
        out.append(f"{p}: {short(x)} -> {short(y)}")
    elif isinstance(x, dict):
        for k in sorted(set(x) | set(y), key=str):
            if k not in x:
                out.append(f"{p}.{k}: added {short(y[k])}")
            elif k not in y:
                out.append(f"{p}.{k}: removed (was {short(x[k])})")
            else:
                diff(f"{p}.{k}", x[k], y[k])
    elif isinstance(x, list):
        if x and y and all(key(i) for i in x + y):
            X, Y = {key(i): i for i in x}, {key(i): i for i in y}
            for k in X:
                if k not in Y:
                    out.append(f"{p}[{k}]: removed (was {short(X[k])})")
                else:
                    diff(f"{p}[{k}]", X[k], Y[k])
            for k in Y:
                if k not in X:
                    out.append(f"{p}[{k}]: added {short(Y[k])}")
        elif len(x) == len(y):
            for i, (u, v) in enumerate(zip(x, y)):
                diff(f"{p}[{i}]", u, v)
        elif x != y:
            out.append(f"{p}: {short(x)} -> {short(y)}")
    elif x != y:
        out.append(f"{p}: {short(x)} -> {short(y)}")


diff("", a, b)
print(f"{len(out)} differences")
print("\n".join(out))
