"""Print text around the first N hits of a literal string in a (large, minified) file.
Usage: python -I tools/ctx.py FILE NEEDLE CHARS_BEFORE CHARS_AFTER [N]"""
import sys
path, needle = sys.argv[1], sys.argv[2]
before, after = int(sys.argv[3]), int(sys.argv[4])
maxn = int(sys.argv[5]) if len(sys.argv) > 5 else 1
s = open(path, encoding="utf-8", errors="replace").read()
i, n = 0, 0
while n < maxn:
    i = s.find(needle, i)
    if i < 0:
        break
    print(s[max(0, i - before):i + after]); print("-----")
    i += len(needle); n += 1
