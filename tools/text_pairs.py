"""Pair removed and added English strings from build_diff's strings.txt, to spot numbers that changed in reworded text.
Usage: python -I -X utf8 tools/text_pairs.py STRINGS.txt > pairs.txt
Prints: 'NUM' pairs (same text, different numbers) first, then removed strings with no close match, then new ones."""
import difflib
import re
import sys

lines = open(sys.argv[1], encoding="utf-8").read().split("\n")
sec, old, new = "", [], []
for ln in lines:
    if ln.startswith("====="):
        sec = ln
        continue
    if not sec.startswith("===== core"):
        continue
    s = ln[2:]
    if len(s) < 12 or not s.isascii() or not re.search(r"[a-z]{3} ", s) or re.search(r"<[a-z/]|https?:|\b(function|return|const)\b", s):
        continue
    (old if ln.startswith("- ") else new).append(s)

words = lambda s: re.sub(r"[\d.,%x×+\-]+", "#", s.lower())
by_shape: dict[str, list[str]] = {}
for s in new:
    by_shape.setdefault(words(s), []).append(s)
num, gone, used = [], [], set()
for s in old:
    shape = words(s)
    cands = by_shape.get(shape) or difflib.get_close_matches(s, new, n=1, cutoff=0.82)
    if cands:
        t = cands[0]
        used.add(t)
        if re.findall(r"\d[\d.,]*", s) != re.findall(r"\d[\d.,]*", t):
            num.append((s, t))
    else:
        gone.append(s)
print(f"### {len(num)} changed numbers")
for s, t in num:
    print(f"- {s}\n+ {t}")
print(f"\n### {len(gone)} removed text with no close match")
print("\n".join("- " + s for s in gone))
fresh = [s for s in new if s not in used]
print(f"\n### {len(fresh)} new text with no close match")
print("\n".join("+ " + s for s in fresh))
