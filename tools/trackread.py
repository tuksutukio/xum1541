"""Read a disk one track at a time without retries, so a bad spot costs one track, not the whole read (2026-11-30).

usage: trackread.py OUTDIR [FIRST LAST]   (drive 8 unless DRIVE is set in diskmasher; read-only)
Each track: reset, `d64copy -s T -e T -r 0 -E always`, a 30 s no-progress watchdog. Prints one line per track
with the sectors whose error code isn't 1 (OK). After a stall it checks the drive with detect and stops if the
drive no longer answers (a power cycle is then needed). OUTDIR/rescue.d64 gathers every track that was read,
with a 683-byte error table (codes as d64copy gave them; 0 for tracks that weren't read).
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import diskmasher as d  # noqa: E402

SPT = d.SECTORS_PER_TRACK[:35]
N = sum(SPT)
START = [sum(SPT[:t]) for t in range(35)]

out_dir = sys.argv[1]
first, last = (int(sys.argv[2]), int(sys.argv[3])) if len(sys.argv) > 3 else (1, 35)
data = bytearray(N * 256)
errs = bytearray(N)


def save():
    with open(os.path.join(out_dir, "rescue.d64"), "wb") as f:
        f.write(bytes(data) + bytes(errs))


bad_total, stalls = 0, []
t0 = time.monotonic()
for t in range(first, last + 1):
    path = os.path.join(out_dir, f"t{t:02}.d64")
    d.reset_and_settle()
    out = []
    started = time.monotonic()
    rc = d.stream_cmd(["d64copy", "-s", str(t), "-e", str(t), "-r", "0", "-E", "always", d.DRIVE, path],
                      out.append, stall_after=30)
    secs = time.monotonic() - started
    raw = open(path, "rb").read() if os.path.exists(path) else b""
    i0, n = START[t - 1], SPT[t - 1]
    if len(raw) in (174848, 175531):
        data[i0 * 256:(i0 + n) * 256] = raw[i0 * 256:(i0 + n) * 256]
        codes = list(raw[N * 256 + i0:N * 256 + i0 + n]) if len(raw) == 175531 else [1] * n
        errs[i0:i0 + n] = bytes(codes)
    else:
        codes = None
    if rc == d.STALLED:
        stalls.append(t)
    bad = [f"{s}:{c}" for s, c in enumerate(codes or []) if c != 1]
    bad_total += len(bad)
    note = "STALLED " if rc == d.STALLED else ""
    what = "no image" if codes is None else (f"{len(bad)} bad: {' '.join(bad)}" if bad else "all OK")
    print(f"{time.strftime('%H:%M:%S')}  track {t:2} ({n}): {note}{what}  [{secs:.0f} s]", flush=True)
    save()
    if rc == d.STALLED:
        d.reset_and_settle()
        r = d._run_bounded(["cbmctrl", "detect"], 10)
        if not r or r[0] != 0 or d.DRIVE + ":" not in r[1]:
            print(f"{time.strftime('%H:%M:%S')}  drive {d.DRIVE} no longer answers detect: stopping "
                  "(power-cycle the drive)", flush=True)
            break
d.reset_and_settle()
print(f"{time.strftime('%H:%M:%S')}  done in {time.monotonic() - t0:.0f} s: {bad_total} bad sectors, "
      f"stalls on tracks {stalls or 'none'}; rescue image {os.path.join(out_dir, 'rescue.d64')}", flush=True)
