"""Write birbcalc_report.txt: where Birb keeps its save on this computer and whether BirbCalc can read it.

  python3 save_report.py        (Windows: python save_report.py)

Run it while Birb is open and has saved at least once. It only reads the game's files. Your account id and user name are
left out of the report; the save itself isn't in it, only a few totals to compare with the game.
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import traceback
from pathlib import Path

import birb_save as bs

OUT = Path(__file__).resolve().parent / "birbcalc_report.txt"
MAX_FILES = 150
SKIP_DIRS = {"proc", "sys", "node_modules", ".git", "Trash"}
lines: list[str] = []


def clean(text: str) -> str:
    text = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<id>", text, flags=re.I)
    for home in {str(Path.home()), str(Path.home().resolve()), Path.home().as_posix()}:
        text = text.replace(home, "~")
    user = Path.home().name
    return re.sub(rf"(?<=[\\/]){re.escape(user)}(?=[\\/]|$)", "<user>", text) if user else text


def say(text: str = "") -> None:
    lines.append(clean(text))


def section(title: str, fn) -> None:
    say(f"\n## {title}")
    try:
        fn()
    except Exception:
        say(traceback.format_exc())


def system() -> None:
    say(f"{platform.platform()} | Python {platform.python_version()} | SQLite {sqlite3.sqlite_version}")
    try:
        say(re.search(r'PRETTY_NAME="?([^"\n]+)', Path("/etc/os-release").read_text()).group(1))
    except (OSError, AttributeError):
        pass
    for k in ("XDG_DATA_HOME", "BIRB_SAVE_DIR", "XDG_CURRENT_DESKTOP"):
        say(f"{k}={os.environ.get(k, '(not set)')}")


def running_game() -> None:
    """Linux: the running game's program and the data files it has open, which show the real save folder."""
    if not Path("/proc").is_dir():
        return say("only checked on Linux")
    found = 0
    for p in Path("/proc").iterdir():
        if not p.name.isdigit() or p.name == str(os.getpid()):
            continue
        try:
            name = (p / "comm").read_text().strip()
            files = {os.readlink(f) for f in (p / "fd").iterdir()}
        except OSError:
            continue
        files = sorted(f for f in files if re.search(r"birb|localstorage|indexeddb", f, re.I) and "BirbCalc" not in f)
        if not files and not re.fullmatch(r"birb(\.exe)?", name, re.I):
            continue
        found += 1
        try:
            exe = os.readlink(p / "exe")
        except OSError:
            exe = "?"
        say(f"{name}: {exe}")
        for f in files[:40]:
            say(f"    open: {f}")
    if not found:
        say("Birb doesn't seem to be running")


def searched() -> None:
    for d in dict.fromkeys(bs._search_dirs()):
        say(f"[{'FOUND' if d.is_dir() else '  -  '}] {d}")


def other_folders() -> list[Path]:
    """Data folders with the game's name anywhere in the home folder (stops after 30 s)."""
    known, out, stop = {d.resolve() for d in bs._search_dirs()}, [], time.time() + 30
    for root, dirs, _ in os.walk(Path.home()):
        if time.time() > stop:
            say("stopped searching after 30 s")
            break
        for d in dirs:
            p = Path(root) / d
            if re.fullmatch(r"com\.birb\.game|birb", d, re.I) and p.resolve() not in known:
                out.append(p)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(root, d))]
    return out


def list_files(base: Path) -> None:
    files = sorted(f for f in base.rglob("*") if f.is_file())
    say(f"{base}: {len(files)} files")
    keep = [f for f in files if re.search(r"local.?storage|indexeddb|leveldb|sqlite", str(f), re.I)] or files
    for f in keep[:MAX_FILES]:
        try:
            st = f.stat()
        except OSError:
            continue
        say(f"  {st.st_size:>10}  {(time.time() - st.st_mtime) / 60:8.1f} min ago  {f.relative_to(base)}")
        with open(f, "rb") if os.name != "nt" else tempfile.TemporaryFile() as h:
            if h.read(15) == b"SQLite format 3":
                try:
                    tables(f)
                except Exception as e:
                    say(f"      can't read: {type(e).__name__}: {e}")


def tables(db: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="birbcalc_") as tmp:
        for f in (db, db.with_name(db.name + "-wal")):
            if f.exists():
                shutil.copyfile(f, Path(tmp) / f.name)
        con = sqlite3.connect(Path(tmp) / db.name)
        try:
            for name, sql in con.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall():
                count = con.execute('SELECT COUNT(*) FROM "' + name + '"').fetchone()[0]
                say(f"      table {name}: {count} rows | {sql}")
                if name == "ItemTable":
                    for k, typ, n, head in con.execute(
                            "SELECT key, typeof(value), length(value), substr(value, 1, 8) FROM ItemTable WHERE key LIKE 'birb%'"):
                        say(f"        {k}: {typ}, {n} long, starts {head!r}")
        finally:
            con.close()


def read_save() -> None:
    for base in bs.data_dirs():
        kind = "Windows layout" if (base / "EBWebView").is_dir() else "WebKit layout"
        try:
            recs = bs._chromium_records(base) if kind[0:3] == "Win" else bs._webkit_records(base)
            say(f"{base} ({kind}): {len(recs)} saves")
        except Exception:
            say(f"{base} ({kind}): FAILED\n{traceback.format_exc()}")
    rec = bs.load_records()[0]
    s, res = rec["save"], rec["save"].get("resources") or {}
    say(f"READ OK: {rec['key']} from {rec['file']}")
    say(f"saved {(time.time() - rec['revision'] / 1000) / 60:.1f} min ago, revision {rec['revision']:.0f}")
    totals = {"popcorn": res.get("popcorn"), "sunflowerSeeds": res.get("sunflowerSeeds"),
              "goldenFeathers": res.get("goldenFeathers"), "monetariaMoneta": res.get("monetariaMoneta"),
              "totalFishCaught": s.get("totalFishCaught"), "saveVersion": s.get("saveVersion") or s.get("version")}
    say(", ".join(f"{k}={bs._fmt(v)}" for k, v in totals.items()))


def main() -> None:
    print("Checking, this can take half a minute...")
    say("BirbCalc save report")
    section("System", system)
    section("Running game", running_game)
    section("Folders BirbCalc looks in", searched)
    extra: list[Path] = []
    section("Other folders with the game's name", lambda: extra.extend(other_folders()) or [say(str(p)) for p in extra] or say("none"))
    section("Files", lambda: [list_files(d) for d in dict.fromkeys(
        [d.resolve() for d in bs._search_dirs() if d.is_dir()] + [p for p in extra if p.name.lower() == bs.APP_DIR])])
    section("Reading the save", read_save)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok = any(x.startswith("READ OK") for x in lines)
    print(("The save was read." if ok else "The save could NOT be read.") + f" Report: {OUT}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
