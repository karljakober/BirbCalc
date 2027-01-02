"""Download old Steam builds of Birb with DepotDownloader, extract them, and diff each build against the one before it.

No credentials are stored here or in the repo. DepotDownloader runs with its own folder as the working directory
(outside the repo), so its remembered-login file stays there. The username is passed on the command line or in the
BIRB_STEAM_USER environment variable and is never written to disk. Log in once yourself (DepotDownloader asks for the
password / Steam Guard, or use --qr) and --remember lets later runs reuse that login.

Known builds are listed in tools/steam_builds.json (build id, manifest id, date, source); no secrets in it.

  python -I -X utf8 tools/steam_builds.py scan-log                  add builds from Steam's content_log.txt
  python -I -X utf8 tools/steam_builds.py add < pasted.txt          add manifests pasted from steamdb.info/depot/4364931/manifests/
  python -I -X utf8 tools/steam_builds.py add MANIFEST [DATE]       add one manifest (DATE = YYYY-MM-DD)
  python -I -X utf8 tools/steam_builds.py list                      known builds and which ones are extracted
  python -I -X utf8 tools/steam_builds.py fetch --user NAME [--remember] [--qr] [--only MANIFEST]
                                                                     download + extract every build not extracted yet
  python -I -X utf8 tools/steam_builds.py diff [--from DATE]        diff consecutive builds into patch_work/<old>_to_<new>/
  python -I -X utf8 tools/steam_builds.py news                      developer posts from the Steam news API -> patch_work/news.json
  python -I -X utf8 tools/steam_builds.py check TEXT [TEXT ...]     count each text in every extracted build (verify a change)

Downloads go to ../birb_depots/<manifest>/ (untrusted files, outside the repo); only birb.exe is downloaded.
Each build is extracted to game_assets_<date>_build/ (gitignored), or game_assets_<date>_<build id>_build/ when two
builds share a date.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

APP, DEPOT = 4364930, 4364931
ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT.parent
DB = ROOT / "tools" / "steam_builds.json"
DD = Path(os.environ.get("DEPOTDOWNLOADER") or WORK / "ext_tools" / "DepotDownloader" / "DepotDownloader.exe")
DEPOTS = WORK / "birb_depots"
PATCH = ROOT / "patch_work"
STEAM = Path(os.environ.get("STEAM_DIR") or "C:/Program Files (x86)/Steam")
PY = [sys.executable, "-I", "-X", "utf8"]


def load() -> list[dict]:
    return json.loads(DB.read_text("utf-8")) if DB.exists() else []


def save(builds: list[dict]) -> None:
    builds.sort(key=lambda b: (b.get("date") or "9999", b.get("time") or "", b.get("buildid") or 0))
    DB.write_text(json.dumps(builds, indent=1) + "\n", "utf-8")


def upsert(builds: list[dict], manifest: str, **kw) -> bool:
    b = next((x for x in builds if x["manifest"] == manifest), None)
    if b is None:
        builds.append({"manifest": manifest, **{k: v for k, v in kw.items() if v}})
        return True
    for k, v in kw.items():
        if v and not b.get(k):
            b[k] = v
    return False


def folder(b: dict, builds: list[dict]) -> Path:
    """game_assets_<release date>_build, or ..._<date>_<HHMM UTC>_build when several builds came out that day."""
    same = [x for x in builds if x.get("date") == b.get("date")]
    tag = b["date"] if len(same) <= 1 else f"{b['date']}_{(b.get('time') or '').replace(':', '')[:4] or b['manifest']}"
    return ROOT / f"game_assets_{tag}_build"


def migrate(builds: list[dict]) -> None:
    """Rename extracted folders when a build's date becomes known or changes (e.g. install date -> release date)."""
    # a folder named after an install date belongs to the build installed that day (only that build knows it), so
    # match install dates first and release dates only after
    for key in ("installed", "date"):
        for b in builds:
            if not b.get("date") or not b.get(key):
                continue
            dest = folder(b, builds)
            src = ROOT / f"game_assets_{b[key]}_build"
            if dest.exists() or not src.is_dir() or src == dest or any(folder(x, builds) == src for x in builds):
                continue
            if key == "date" and any(x.get("installed") == b[key] for x in builds if x is not b):
                continue
            src.rename(dest)
            print(f"renamed {src.name} -> {dest.name}")


def cmd_scan_log(_a) -> None:
    builds, n = load(), 0
    for log in sorted((STEAM / "logs").glob("content_log*.txt")):
        for m in re.finditer(rf"\[(\d{{4}}-\d\d-\d\d) [\d:]+\] AppID {APP} finished update, .*?\(BuildID (\d+)\) : {DEPOT} \((\d+)\)",
                             log.read_text("utf-8", "replace")):
            n += upsert(builds, m[3], buildid=int(m[2]), date=m[1], installed=m[1], source="content_log")
    save(builds)
    print(f"{n} new build(s) from the Steam log; {len(builds)} known")


def cmd_add(a) -> None:
    builds, n = load(), 0
    if a.manifest:
        n += upsert(builds, a.manifest, date=a.date, source="manual")
    else:                       # pasted SteamDB table: a manifest id (15-20 digits) and a date on the same line
        for line in sys.stdin.read().splitlines():
            m = re.search(r"\b(\d{15,20})\b", line)
            if not m:
                continue
            d = re.search(r"(\d{4}-\d\d-\d\d)", line)
            if not d:
                d2 = re.search(r"(\d{1,2}) (January|February|March|April|May|June|July|August|September|October|November|December) (\d{4})", line)
                d = d2 and dt.datetime.strptime(" ".join(d2.groups()), "%d %B %Y").strftime("%Y-%m-%d")
            else:
                d = d[1]
            tm = re.search(r"\b(\d\d:\d\d:\d\d)\b", line)
            b = re.search(r"\b(?:build(?:id)?\s*#?\s*)(\d{6,9})\b", line, re.I)
            n += upsert(builds, m[1], buildid=int(b[1]) if b else None, source="steamdb")
            x = next(x for x in builds if x["manifest"] == m[1])
            if d:
                x["date"] = d                     # SteamDB's first-seen date is the release date
            if tm:
                x["time"] = tm[1]
            if x.get("installed") and "steamdb" not in x.get("source", ""):
                x["source"] = x["source"] + " + steamdb"
    save(builds)
    migrate(builds)
    print(f"{n} new; {len(builds)} known")


def cmd_list(_a) -> None:
    builds = load()
    for b in builds:
        f = folder(b, builds) if b.get("date") else None
        print(f"{b.get('date') or '????-??-??'}  build {b.get('buildid') or '?':>9}  manifest {b['manifest']:>20}  "
              f"{'extracted' if f and (f / 'assets').is_dir() else 'not extracted'}  ({b.get('source', '')})")


def _manifest_date(out: str) -> str | None:
    m = re.search(r"Manifest \d+ \(([^)]+)\)", out)
    if not m:
        return None
    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(m[1].strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def cmd_fetch(a) -> None:
    user = a.user or os.environ.get("BIRB_STEAM_USER")
    if not user and not a.qr:
        sys.exit("pass --user NAME (or set BIRB_STEAM_USER), or --qr")
    if not DD.exists():
        sys.exit(f"DepotDownloader not found at {DD} (set DEPOTDOWNLOADER)")
    builds = load()
    todo = [b for b in builds if (not a.only or b["manifest"] == a.only)
            and not (b.get("date") and (folder(b, builds) / "assets").is_dir())]
    if not todo:
        print("every known build is extracted")
    DEPOTS.mkdir(exist_ok=True)
    flist = DEPOTS / "filelist.txt"
    flist.write_text("birb.exe\n", "utf-8")
    for b in todo:
        out_dir = DEPOTS / b["manifest"]
        exe = out_dir / "birb.exe"
        if not exe.exists():
            args = [str(DD), "-app", str(APP), "-depot", str(DEPOT), "-manifest", b["manifest"], "-dir", str(out_dir),
                    "-filelist", str(flist)]
            args += ["-qr"] if a.qr else ["-username", user] + (["-remember-password"] if a.remember else [])
            print(f"downloading manifest {b['manifest']} ...", flush=True)
            # interactive: DepotDownloader may ask for the password / Steam Guard code in this terminal
            p = subprocess.run(args, cwd=DD.parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", errors="replace") if a.capture else None
            if p is None:
                p = subprocess.run(args, cwd=DD.parent)
                out = ""
            else:
                out = p.stdout
                print(out[-2000:])
            if p.returncode != 0 or not exe.exists():
                print(f"  failed (exit {p.returncode}); skipping")
                continue
            b["date"] = b.get("date") or _manifest_date(out)
        if not b.get("date"):
            b["date"] = dt.datetime.fromtimestamp(exe.stat().st_mtime).strftime("%Y-%m-%d")
            b["date_guess"] = "file time"
        dest = folder(b, builds)
        print(f"extracting to {dest.name} ...", flush=True)
        r = subprocess.run(PY + [str(ROOT / "tools" / "extract_assets.py"), str(exe), str(dest)], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        ok = r.returncode == 0 and (dest / "assets").is_dir() and any((dest / "assets").glob("main-*.js"))
        if not ok:
            print(f"  extracting failed (exit {r.returncode}): {(r.stderr or r.stdout)[-800:]}")
            if dest.exists():
                shutil.rmtree(dest)            # a partial folder would count as extracted; the next run retries
            continue
        print(f"  {r.stdout.strip().splitlines()[-1]}")
        save(builds)
    save(builds)


def cmd_diff(a) -> None:
    builds = [b for b in load() if b.get("date")]
    have = [b for b in builds if (folder(b, builds) / "assets").is_dir()]
    PATCH.mkdir(exist_ok=True)
    for old, new in zip(have, have[1:]):
        if a.from_ and new["date"] < a.from_:
            continue
        fo, fn = folder(old, builds), folder(new, builds)
        out = PATCH / f"{fo.name.removeprefix('game_assets_').removesuffix('_build')}_to_{fn.name.removeprefix('game_assets_').removesuffix('_build')}"
        out.mkdir(exist_ok=True)
        print(f"== {out.name}", flush=True)
        for f, j in ((fo, "old.json"), (fn, "new.json")):
            subprocess.run(["node", str(ROOT / "tools" / "extract_game_data.js"), str(f / "assets"), str(out / j)],
                           check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        steps = [("data.txt", ["data_diff.py", out / "old.json", out / "new.json"]),   # (output, [script, inputs...])
                 (None, ["build_diff.py", fo / "assets", fn / "assets", out]),
                 ("numbers.txt", ["number_changes.py", out / "code.txt"]),
                 ("pairs.txt", ["text_pairs.py", out / "strings.txt"])]
        for target, (script, *args) in steps:
            if target and not all(Path(x).exists() for x in args):
                print(f"   skipped {script}: missing input")
                continue
            r = subprocess.run(PY + [str(ROOT / "tools" / script)] + [str(x) for x in args], capture_output=True, text=True,
                               encoding="utf-8")
            if r.returncode:
                print(f"   {script} failed: {r.stderr[-500:]}")
            if target:
                (out / target).write_text(r.stdout, "utf-8")
        summarize(out, old, new)


ENGLISH = re.compile(r"^[+-] [A-Z][A-Za-z0-9 ,.%x+()!?:'’/{}$–-]{25,}$")
FOREIGN = re.compile(r"\b(der|die|das|und|le|la|les|des|el|los|las|um|uma|para|com|pour|avec|mit|ein|eine|del|du|au|em|do|da|que|qui|est|ist|sur|por|de)\b")
NOISE = re.compile(r"admin|leaderboard admin|websocket|broadcast|snapshot|requires a window|asset|sprite|atlas|canvas|"
                   r"storage provider|translation|payload|HTTP", re.I)


def summarize(out: Path, old: dict, new: dict) -> None:
    """summary.md: the candidate list to check and write the game patch note from."""
    rd = lambda n: (out / n).read_text("utf-8") if (out / n).exists() else ""
    # skip source-code fields and names the extractor couldn't resolve in one build ("<yl.fish_x.name>", "<Vl>")
    data = [l for l in rd("data.txt").splitlines()[1:] if l.strip() and "effectSrc" not in l and "effectDescSrc" not in l
            and not re.search(r'"<[\w$]+(?:\.[^"]*)?>"', l)]
    nums = rd("numbers.txt")
    pairs = rd("pairs.txt").splitlines()
    sect, gone, fresh = None, [], []
    for l in pairs:
        if l.startswith("###"):
            sect = "gone" if "removed" in l else "new" if "new text" in l else None
            continue
        if sect and ENGLISH.match(l) and not FOREIGN.search(l) and not NOISE.search(l):
            (gone if sect == "gone" else fresh).append(l)
    hunks = rd("code.txt").count("\n=====") + rd("code.txt").startswith("=====")
    md = [f"# Diff {old['date']} {old.get('time', '')} (build {old.get('buildid', '?')}) → {new['date']} {new.get('time', '')} (build {new.get('buildid', '?')})", "",
          f"- data table differences: {len(data)} (data.txt)", f"- changed code statements: {hunks} (code.txt)",
          f"- number-only code changes: {nums.strip().splitlines()[-1] if nums.strip() else 0} (numbers.txt)",
          f"- English text: {len(fresh)} new, {len(gone)} removed (pairs.txt, strings.txt)", "",
          "Verify each candidate with `tools/steam_builds.py check \"text\"` before writing it up: text that only moved or was",
          "reworded can show up as new.", "", "## Data tables", *[f"- {l[:300]}" for l in data[:400]], "",
          "## New English text", *fresh[:600], "", "## Removed English text", *gone[:400]]
    (out / "summary.md").write_text("\n".join(md) + "\n", "utf-8")
    print(f"   {len(data)} data, {hunks} code, {len(fresh)}+/{len(gone)}- text -> {out / 'summary.md'}")


def cmd_news(_a) -> None:
    url = f"https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid={APP}&count=100&maxlength=0&format=json"
    req = urllib.request.Request(url, headers={"User-Agent": "BirbCalc-patch-tool"})
    items = json.load(urllib.request.urlopen(req, timeout=30))["appnews"]["newsitems"]
    PATCH.mkdir(exist_ok=True)
    keep = [{"date": dt.datetime.fromtimestamp(i["date"], dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
             "title": i["title"], "url": i["url"], "feed": i.get("feedlabel"), "contents": i["contents"]} for i in items]
    (PATCH / "news.json").write_text(json.dumps(keep, indent=1, ensure_ascii=False), "utf-8")
    for i in keep:
        print(i["date"], "|", i["title"], "|", i["feed"])


def cmd_check(a) -> None:
    builds = [b for b in load() if b.get("date")]
    dirs = [(b, folder(b, builds)) for b in builds if (folder(b, builds) / "assets").is_dir()]
    # keyed by folder ("2026-11-09_0111") so same-day builds stay separate
    texts = {d.name.removeprefix("game_assets_").removesuffix("_build"):
             "\n".join(p.read_text("utf-8", "replace") for p in (d / "assets").glob("*.js")) for b, d in dirs}
    for t in a.text:
        print(f"{t[:60]}\n   " + "  ".join(f"{d[5:]}:{s.count(t)}" for d, s in texts.items()))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan-log")
    p = sub.add_parser("add")
    p.add_argument("manifest", nargs="?")
    p.add_argument("date", nargs="?")
    sub.add_parser("list")
    p = sub.add_parser("fetch")
    p.add_argument("--user")
    p.add_argument("--remember", action="store_true", help="remember the login (kept in DepotDownloader's own folder)")
    p.add_argument("--qr", action="store_true", help="log in with a QR code from the Steam app")
    p.add_argument("--only")
    p.add_argument("--capture", action="store_true", help="capture output (only once logged in; hides login prompts)")
    p = sub.add_parser("diff")
    p.add_argument("--from", dest="from_")
    sub.add_parser("news")
    p = sub.add_parser("check")
    p.add_argument("text", nargs="+")
    a = ap.parse_args()
    {"scan-log": cmd_scan_log, "add": cmd_add, "list": cmd_list, "fetch": cmd_fetch, "diff": cmd_diff, "news": cmd_news,
     "check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    main()
