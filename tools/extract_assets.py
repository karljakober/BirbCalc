"""Extract Tauri-embedded (brotli) frontend assets from birb.exe.
Usage: python tools/extract_assets.py <birb.exe> <outdir>
Reads the exe only; writes compressed .br files + decompresses via the brotli CLI."""
import re, struct, sys, subprocess
from pathlib import Path
exe, out = Path(sys.argv[1]), Path(sys.argv[2])
d = exe.read_bytes()
pe = struct.unpack_from('<I', d, 0x3C)[0]
nsec = struct.unpack_from('<H', d, pe + 6)[0]
optsz = struct.unpack_from('<H', d, pe + 20)[0]
base = struct.unpack_from('<Q', d, pe + 24 + 24)[0]
secs = []
for i in range(nsec):
    o = pe + 24 + optsz + i * 40
    va, vsz, raw, rawsz = struct.unpack_from('<IIII', d, o + 8)[1], struct.unpack_from('<I', d, o + 8)[0], struct.unpack_from('<I', d, o + 20)[0], struct.unpack_from('<I', d, o + 16)[0]
    secs.append((va, vsz, raw, rawsz))
def off2va(off):
    for va, vsz, raw, rawsz in secs:
        if raw <= off < raw + rawsz: return base + va + off - raw
def va2off(v):
    v -= base
    for va, vsz, raw, rawsz in secs:
        if va <= v < va + rawsz: return raw + v - va
names = set(re.findall(rb'/[A-Za-z0-9_/.\-]+\.(?:js|json|css|html|wasm|txt|svg)', d))
found = 0
for n in sorted(names):
    for m in re.finditer(re.escape(n), d):
        va = off2va(m.start())
        if va is None: continue
        pat = struct.pack('<QQ', va, len(n))
        for e in re.finditer(re.escape(pat), d):
            dptr, dlen = struct.unpack_from('<QQ', d, e.end())
            doff = va2off(dptr)
            if doff is None or not (0 < dlen < 50_000_000): continue
            dest = out / n.decode().lstrip('/')
            dest.parent.mkdir(parents=True, exist_ok=True)
            br = dest.with_name(dest.name + '.br')
            br.write_bytes(d[doff:doff + dlen])
            r = subprocess.run(['brotli', '-d', '-f', '-o', str(dest), str(br)], capture_output=True)
            if r.returncode == 0:
                br.unlink(); found += 1
                print(f'{dest.stat().st_size:>10}  {n.decode()}')
            else:
                print('not brotli?', n.decode(), r.stderr[:80])
            break
print('extracted', found)
