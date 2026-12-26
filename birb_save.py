"""Read Birb's live save data from its WebView2 IndexedDB storage.

How the game stores saves (game version 0.12.0, saveVersion 14):
  %LOCALAPPDATA%/com.birb.game/EBWebView/Default/IndexedDB/
      http_tauri.localhost_0.indexeddb.blob/<db>/<nn>/<hex blob id>
  Each blob file = Chromium IDB wrapper (ff 11 02) + Snappy-compressed
  V8-serialized object {key, payload, updatedAt, revision}.
  payload = base64( save_json XOR "BiRb_P0pC0rn_2024!" ).
  The blob file is replaced (new id) on every save, every few seconds while playing.

Usage:
  python birb_save.py                 # dump the current save to save.json
  python birb_save.py --watch         # keep save.json updated while you play
  python birb_save.py --print         # print the JSON to stdout instead

From other code:
  from birb_save import load_save
  save = load_save()          # dict of the newest save
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import struct
import sys
import time
from pathlib import Path

XOR_KEY = b"BiRb_P0pC0rn_2024!"
BLOB_ROOT = (
    Path(os.environ.get("LOCALAPPDATA", ""))
    / "com.birb.game/EBWebView/Default/IndexedDB/http_tauri.localhost_0.indexeddb.blob"
)


# ---------------------------------------------------------------- snappy
def _varint(b: bytes, i: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        c = b[i]
        i += 1
        result |= (c & 0x7F) << shift
        shift += 7
        if c < 0x80:
            return result, i


def snappy_decompress(b: bytes) -> bytes:
    n, i = _varint(b, 0)
    out = bytearray()
    blen = len(b)
    while i < blen:
        tag = b[i]
        i += 1
        kind = tag & 3
        if kind == 0:  # literal
            ln = tag >> 2
            if ln >= 60:
                nb = ln - 59
                ln = int.from_bytes(b[i : i + nb], "little")
                i += nb
            ln += 1
            out += b[i : i + ln]
            i += ln
            continue
        if kind == 1:
            ln = ((tag >> 2) & 7) + 4
            off = ((tag >> 5) << 8) | b[i]
            i += 1
        elif kind == 2:
            ln = (tag >> 2) + 1
            off = int.from_bytes(b[i : i + 2], "little")
            i += 2
        else:
            ln = (tag >> 2) + 1
            off = int.from_bytes(b[i : i + 4], "little")
            i += 4
        start = len(out) - off
        if off >= ln:
            out += out[start : start + ln]
        else:  # overlapping copy
            for k in range(ln):
                out.append(out[start + k])
    if len(out) != n:
        raise ValueError(f"snappy length mismatch {len(out)} != {n}")
    return bytes(out)


# ------------------------------------------------- minimal V8 deserializer
class _V8:
    def __init__(self, b: bytes):
        self.b, self.i = b, 0

    def _byte(self) -> int:
        c = self.b[self.i]
        self.i += 1
        return c

    def _var(self) -> int:
        v, self.i = _varint(self.b, self.i)
        return v

    def value(self):
        while True:
            t = self._byte()
            if t == 0x00:  # padding
                continue
            if t == 0xFF:  # version tag (blink or v8)
                self._var()
                continue
            if t == 0xFE:  # blink trailer offset: u64 + u32
                self.i += 12
                continue
            break
        c = chr(t)
        if c == '"':
            n = self._var()
            s = self.b[self.i : self.i + n].decode("latin-1")
            self.i += n
            return s
        if c == "c":
            n = self._var()
            s = self.b[self.i : self.i + n].decode("utf-16-le")
            self.i += n
            return s
        if c == "N":
            v = struct.unpack_from("<d", self.b, self.i)[0]
            self.i += 8
            return v
        if c == "I":
            z = self._var()
            return (z >> 1) ^ -(z & 1)
        if c == "U":
            return self._var()
        if c == "T":
            return True
        if c == "F":
            return False
        if c == "0":
            return None
        if c == "_":
            return None
        if c == "o":
            obj = {}
            while True:
                save = self.i
                while self.b[self.i] == 0:
                    self.i += 1
                if self.b[self.i] == ord("{"):
                    self.i += 1
                    self._var()  # property count
                    return obj
                self.i = save
                k = self.value()
                obj[k] = self.value()
        raise ValueError(f"unsupported V8 tag {t:#x} at {self.i - 1}")


# ------------------------------------------------------------- save logic
def decode_blob(data: bytes) -> dict:
    """Blob file bytes -> {'key', 'updatedAt', 'revision', 'save'}."""
    if data[:3] == b"\xff\x11\x02":  # Chromium compressed IDB value
        data = snappy_decompress(data[3:])
    rec = _V8(data).value()
    raw = base64.b64decode(rec["payload"])
    plain = bytes(c ^ XOR_KEY[i % len(XOR_KEY)] for i, c in enumerate(raw))
    rec["save"] = json.loads(plain.decode("utf-8"))
    del rec["payload"]
    return rec


def _blob_files() -> list[Path]:
    if not BLOB_ROOT.exists():
        raise FileNotFoundError(f"Birb save folder not found: {BLOB_ROOT}")
    files = [p for p in BLOB_ROOT.rglob("*") if p.is_file()]
    return sorted(files, key=lambda p: int(p.name, 16) if _ishex(p.name) else -1, reverse=True)


def _ishex(s: str) -> bool:
    try:
        int(s, 16)
        return True
    except ValueError:
        return False


def load_records(retries: int = 5) -> list[dict]:
    """All save records currently on disk (one per save slot/key), newest first."""
    last_err: Exception | None = None
    for _ in range(retries):
        records, seen = [], set()
        try:
            for f in _blob_files():
                try:
                    data = f.read_bytes()
                    rec = decode_blob(data)
                except (FileNotFoundError, PermissionError):
                    continue  # game replaced the file mid-read
                except Exception as e:  # partially written file etc.
                    last_err = e
                    continue
                if rec.get("key") in seen:
                    continue
                seen.add(rec.get("key"))
                rec["file"] = str(f)
                records.append(rec)
        except FileNotFoundError:
            raise
        if records:
            records.sort(key=lambda r: r.get("updatedAt") or 0, reverse=True)
            return records
        time.sleep(0.3)
    raise RuntimeError(f"No readable save found (last error: {last_err})")


def load_save(slot_key_contains: str | None = None) -> dict:
    """The newest save as a dict. Optionally filter by key substring, e.g. 'slot_1'."""
    recs = load_records()
    if slot_key_contains:
        recs = [r for r in recs if slot_key_contains in r.get("key", "")]
        if not recs:
            raise RuntimeError(f"No save key containing {slot_key_contains!r}")
    return recs[0]["save"]


# -------------------------------------------------------------------- CLI
def _fmt(v) -> str:
    """Numbers may be stored as floats or as decimal strings (big numbers)."""
    try:
        return f"{float(v):.4g}"
    except (TypeError, ValueError):
        return str(v)


def _write(rec: dict, out: Path) -> None:
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec["save"], indent=2), encoding="utf-8")
    os.replace(tmp, out)  # atomic, so readers never see half a file


def main() -> None:
    ap = argparse.ArgumentParser(description="Read Birb save data")
    ap.add_argument("-o", "--out", default="save.json", help="output JSON file")
    ap.add_argument("--watch", action="store_true", help="keep updating while the game runs")
    ap.add_argument("--interval", type=float, default=2.0, help="poll seconds for --watch")
    ap.add_argument("--print", action="store_true", help="print JSON to stdout")
    ap.add_argument("--slot", help="only use save keys containing this text (e.g. slot_1)")
    a = ap.parse_args()
    out = Path(a.out)

    def pick():
        recs = load_records()
        if a.slot:
            recs = [r for r in recs if a.slot in r.get("key", "")]
        return recs[0] if recs else None

    if not a.watch:
        rec = pick()
        if rec is None:
            sys.exit("no matching save")
        if a.print:
            print(json.dumps(rec["save"], indent=2))
        else:
            _write(rec, out)
            print(f"{rec['key']}  revision={rec.get('revision')}  -> {out}")
        return

    last = None
    print(f"Watching {BLOB_ROOT}\nWriting {out.resolve()}  (Ctrl+C to stop)")
    while True:
        try:
            rec = pick()
            if rec and (rec["key"], rec.get("revision")) != last:
                last = (rec["key"], rec.get("revision"))
                _write(rec, out)
                s = rec["save"]
                r = s.get("resources", {})
                print(
                    time.strftime("%H:%M:%S"),
                    f"rev={rec.get('revision'):.0f}",
                    f"popcorn={_fmt(r.get('popcorn'))}",
                    f"seeds={_fmt(r.get('sunflowerSeeds'))}",
                    f"fishCaught={_fmt(s.get('totalFishCaught'))}",
                    flush=True,
                )
        except KeyboardInterrupt:
            break
        except Exception as e:
            print("read error:", e, file=sys.stderr)
        try:
            time.sleep(a.interval)
        except KeyboardInterrupt:
            break


if __name__ == "__main__":
    main()
