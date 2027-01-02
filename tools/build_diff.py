"""Diff two extracted Birb builds' JS, ignoring minified-name churn.
Usage: python -I -X utf8 tools/build_diff.py OLD_ASSETS_DIR NEW_ASSETS_DIR OUT_DIR
Writes OUT_DIR/strings.txt (string literals added/removed) and OUT_DIR/code.txt (changed statements, old vs new)."""
import difflib, re, sys
from collections import Counter
from pathlib import Path

old_dir, new_dir, out = map(Path, sys.argv[1:4])
out.mkdir(parents=True, exist_ok=True)
TOK = re.compile(r'''"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|0[xXbBoO][\da-fA-F_]+n?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?n?|[A-Za-z_$][\w$]*|\s+|.''', re.S)
REGEX = re.compile(r'''/(?![*/])(?:[^/\\\n\[]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[a-z]*''')
REGEX_AFTER = set("( , = : [ ! & | ? { } ; + - * % < > ~ ^".split()) | {"return", "typeof", "case", "do", "else", "in", "of", "void", "yield", "await", ""}


def template_end(src: str, i: int) -> int:
    """src[i] is a backtick; index just past the matching closing backtick (handles ${...} with nested templates)."""
    i += 1
    while i < len(src):
        c = src[i]
        if c == "\\":
            i += 2; continue
        if c == "`":
            return i + 1
        if c == "$" and src.startswith("${", i):
            i, depth = i + 2, 1
            while i < len(src) and depth:
                c = src[i]
                if c == "`":
                    i = template_end(src, i); continue
                if c in "\"'":
                    m = TOK.match(src, i); i = m.end() if m and len(m[0]) > 1 else i + 1; continue
                depth += (c == "{") - (c == "}")
                i += 1
            continue
        i += 1
    return i


def tokenize(src: str) -> list:
    """JS tokens (whole template literals and regex literals kept as one token)."""
    toks, i, prev = [], 0, ""
    while i < len(src):
        c = src[i]
        if c == "`":
            j = template_end(src, i)
        elif c == "/" and prev in REGEX_AFTER and (m := REGEX.match(src, i)):
            j = m.end()
        else:
            j = TOK.match(src, i).end()
        t = src[i:j]; toks.append(t); i = j
        if not t.isspace():
            prev = t
    return toks
KW = set("var let const function return if else for while do switch case default break continue new delete typeof instanceof in "
         "this null true false void try catch finally throw class extends super async await yield static import export from".split())


SHORT = re.compile(r"(?<![\w$])(?:[A-Za-z_$][\w$]{0,2}|_[\w$]*)(?![\w$])")   # 1-3 char or _private names


def chunks(src: str):
    """Statements as (normalized text, original text)."""
    res, cur, norm, prev, prev2 = [], [], [], "", ""
    toks = tokenize(src)
    for i, t in enumerate(toks):
        if t.isspace():
            continue
        n = t
        if t[:1] in "`'\"" and "${" in t:   # minified names inside ${...} (nested templates split into odd tokens)
            n = SHORT.sub("_", t)             # (text changes still show up in strings.txt)
        elif re.match(r"[A-Za-z_$]", t) and t not in KW and (len(t) <= 3 or t[0] == "_"):
            # short names are minified; so are _private/__birb properties in some builds (mangled to .i, .u in others)
            nxt = next((u for u in toks[i + 1:i + 3] if not u.isspace()), "")
            if nxt != ":" or prev not in ("{", ",") or len(t) == 1 or t[0] == "_":   # keys kept unless mangled
                n = "_"
        cur.append(t); norm.append(n); prev2, prev = prev, t
        if t in (";", "{", "}") and len(cur) > 0:
            nt = " ".join(norm)
            if res and re.search(r"(?:^|[;}] )(?:import|export) \{$", res[-1][0]):
                nt = "<import/export list>"          # which minified name maps to which is pure churn
            res.append((nt, " ".join(cur))); cur, norm = [], []
    if cur:
        res.append((" ".join(norm), " ".join(cur)))
    return res


def pick(d: Path, prefix: str) -> Path:
    # Vite names are prefix-<8-char hash>.js; "zh-*" must not match "zh-cn-*"
    return next(p for p in sorted(d.glob(prefix + "-*.js")) if re.fullmatch(re.escape(prefix) + r"-[\w-]{8}\.js", p.name))


def strings(src: str) -> Counter:
    # distinct texts: how often one repeats across chunks doesn't matter
    return Counter(set(tpl_text(t)[1:-1] for t in tokenize(src) if t[:1] in "\"'`" and len(t) > 4))


def tpl_text(t: str) -> str:
    """Template literal with each ${...} expression replaced by ${} (expressions hold minified names)."""
    if t[:1] != "`" or "${" not in t:
        return t
    out, i = [], 0
    while i < len(t):
        if t.startswith("${", i):
            j, depth = i + 2, 1
            while j < len(t) and depth:
                if t[j] == "`":
                    j = template_end(t, j); continue
                depth += (t[j] == "{") - (t[j] == "}"); j += 1
            out.append("${}"); i = j
        elif t[i] == "\\":
            out.append(t[i:i + 2]); i += 2
        else:
            out.append(t[i]); i += 1
    return "".join(out)


LOCALES = ("ko", "zh", "zh-cn", "de", "es", "fr", "pt", "ru")


def core(d: Path) -> str:
    """All non-locale JS of a build as one text: code and strings move between chunks (main/game/maps/vendor) across
    builds, so comparing file by file reports moves as changes. Import paths with build hashes are blanked."""
    files = sorted(p for p in d.glob("*.js") if not any(re.fullmatch(re.escape(l) + r"-[\w-]{8}\.js", p.name) for l in LOCALES))
    src = "\n".join(p.read_text("utf-8", "replace") for p in sorted(files, key=lambda p: p.name.rsplit("-", 1)[0]))
    return re.sub(r"\./[\w-]+-[\w-]{8}\.js", "./<chunk>.js", src)


s_lines, c_lines = [], []
for prefix in ("core",) + LOCALES:
    try:
        a, b = (core(old_dir), core(new_dir)) if prefix == "core" else \
            (pick(old_dir, prefix).read_text("utf-8", "replace"), pick(new_dir, prefix).read_text("utf-8", "replace"))
    except StopIteration:
        continue
    if prefix != "core":
        a, b = (re.sub(r"\./[\w-]+-[\w-]{8}\.js", "./<chunk>.js", x) for x in (a, b))
    if a == b:
        continue
    sa, sb = strings(a), strings(b)
    if prefix == "core":
        s_lines.append(f"===== {prefix}: +{len(sb - sa)} / -{len(sa - sb)} strings")
        s_lines += ["- " + x for x in sorted((sa - sb).keys())] + ["+ " + x for x in sorted((sb - sa).keys())]
        ca, cb = chunks(a), chunks(b)
        sm = difflib.SequenceMatcher(None, [x[0] for x in ca], [x[0] for x in cb], autojunk=False)
        n = 0
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                continue
            n += 1
            ctx = " ".join(x[1] for x in ca[max(0, i1 - 3):i1])
            c_lines.append(f"===== {prefix} #{n} {op}  context: …{ctx[-300:]}")
            c_lines += ["  - " + x[1][:1500] for x in ca[i1:i2]] + ["  + " + x[1][:1500] for x in cb[j1:j2]]
    else:
        s_lines.append(f"===== locale {prefix}: +{len(sb - sa)} / -{len(sa - sb)} strings")
        s_lines += ["- " + x[:300] for x in sorted((sa - sb).keys())[:40]] + ["+ " + x[:300] for x in sorted((sb - sa).keys())[:40]]
(out / "strings.txt").write_text("\n".join(s_lines), "utf-8")
(out / "code.txt").write_text("\n".join(c_lines), "utf-8")
print(len(s_lines), "string lines,", sum(l.startswith("=====") for l in c_lines), "code hunks")
