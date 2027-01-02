"""From build_diff's code.txt, list replaced statements that differ only in number literals (quiet balance changes).
Usage: python -I -X utf8 tools/number_changes.py CODE.txt"""
import re
import sys

NUM = re.compile(r"(?<![\w$])\d[\d.]*(?:e[+-]?\d+)?")
ID = re.compile(r"(?<![.\w$])[A-Za-z_$][\w$]{0,2}(?![\w$])")       # minified names, renamed between builds


def shape(s: str) -> str:
    return NUM.sub("#", ID.sub("_", s))


hunks, cur = [], None
for ln in open(sys.argv[1], encoding="utf-8").read().split("\n"):
    if ln.startswith("====="):
        cur = {"head": ln, "old": [], "new": []}
        hunks.append(cur)
    elif cur and ln.startswith("  - "):
        cur["old"].append(ln[4:])
    elif cur and ln.startswith("  + "):
        cur["new"].append(ln[4:])
n = 0
for h in hunks:
    for a, b in zip(h["old"], h["new"]):
        if a != b and shape(a) == shape(b) and NUM.findall(a) != NUM.findall(b):
            n += 1
            ctx = h["head"].split("context:", 1)[-1][-200:]
            print(f"### {n}  …{ctx}\n- {a[:600]}\n+ {b[:600]}\n")
print(f"{n} statements with only number changes")
