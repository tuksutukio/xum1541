"""Prototype disk health check (2026-11-30): pattern write + double read-back with d64copy, no retries.

usage: health.py OUTDIR NAME,ID  (drive 8, 35 tracks). Every pass writes one pattern to all 683 sectors, reads
the disk back twice with `d64copy -r 0 -E always` and compares every byte; ends with a cbmforng to NAME,ID.
A baseline read comes first (read-only). Results: OUTDIR/summary.txt and OUTDIR/results.json.
"""
import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import diskmasher as d  # noqa: E402

TRACKS = 35
SPT = d.SECTORS_PER_TRACK[:TRACKS]
N = sum(SPT)                      # 683
SECTORS = [(t + 1, s) for t in range(TRACKS) for s in range(SPT[t])]
PATTERNS = ["00", "FF", "55", "AA", "random"]

out_dir, name_id = sys.argv[1], sys.argv[2]
summary = open(os.path.join(out_dir, "summary.txt"), "a", buffering=1)
results = []


def say(text):
    line = f"{time.strftime('%H:%M:%S')}  {text}"
    print(line, flush=True)
    summary.write(line + "\n")


def run(cmd):
    out = []
    started = time.monotonic()
    d.reset_and_settle()
    rc = d.stream_cmd(cmd, out.append)
    d.reset_and_settle()
    return rc, "".join(out), time.monotonic() - started


def pattern_image(p, path):
    if p == "random":
        data = random.Random(1541).randbytes(N * 256)
    else:
        data = bytes([int(p, 16)]) * (N * 256)
    with open(path, "wb") as f:
        f.write(data)
    return data


def read(path):
    rc, text, secs = run(["d64copy", "-r", "0", "-E", "always", d.DRIVE, path])
    copied, _ = d.blocks_copied(text, TRACKS)
    raw = open(path, "rb").read() if os.path.exists(path) else b""
    data, errs = raw[:N * 256], raw[N * 256:N * 256 + N]
    if len(errs) != N:
        errs = b""
    return {"rc": rc, "secs": round(secs), "copied": copied, "data": data, "errs": errs,
            "tail": text.strip().splitlines()[-3:]}


def bad_sectors(r, expect=None):
    """{index: reason} for sectors with an error code other than 1, or data unlike expect."""
    bad = {}
    for i in range(N):
        if r["errs"] and r["errs"][i] not in (0, 1):
            bad[i] = f"err{r['errs'][i]}"
        elif expect is not None and r["data"][i * 256:(i + 1) * 256] != expect[i * 256:(i + 1) * 256]:
            bad[i] = "data"
    if not r["errs"] or len(r["data"]) != N * 256:
        bad[-1] = "incomplete read"
    return bad


def describe(bad):
    if not bad:
        return "all 683 OK"
    per_track = {}
    for i, why in sorted(bad.items()):
        if i < 0:
            continue
        t, s = SECTORS[i]
        per_track.setdefault(t, []).append(f"{s}:{why}")
    parts = [f"t{t} " + ",".join(v) for t, v in per_track.items()]
    return f"{len([i for i in bad if i >= 0])} bad: " + "; ".join(parts) + (" (INCOMPLETE)" if -1 in bad else "")


say(f"start: drive {d.DRIVE}, {TRACKS} tracks, patterns {', '.join(PATTERNS)}")
r = read(os.path.join(out_dir, "baseline.d64"))
b = bad_sectors(r)
say(f"baseline read {r['secs']} s, copied {r['copied']}: {describe(b)}")
results.append({"step": "baseline", "secs": r["secs"], "bad": {str(k): v for k, v in b.items()}})

for p in PATTERNS:
    img = os.path.join(out_dir, f"pat-{p}.d64")
    data = pattern_image(p, img)
    rc, text, secs = run(["d64copy", img, d.DRIVE])
    copied, _ = d.blocks_copied(text, TRACKS)
    w_ok = rc == 0 and "[Fatal]" not in text and copied == N
    say(f"pattern {p}: write {round(secs)} s, rc {rc}, copied {copied}" + ("" if w_ok else
        f"  WRITE PROBLEM: {' | '.join(text.strip().splitlines()[-3:])}"))
    entry = {"step": p, "write_secs": round(secs), "write_rc": rc, "write_copied": copied, "reads": []}
    for k in (1, 2):
        r = read(os.path.join(out_dir, f"pat-{p}-read{k}.d64"))
        b = bad_sectors(r, data)
        say(f"pattern {p}: read {k} {r['secs']} s, copied {r['copied']}: {describe(b)}")
        entry["reads"].append({"secs": r["secs"], "copied": r["copied"], "bad": {str(k2): v for k2, v in b.items()}})
    results.append(entry)
    json.dump(results, open(os.path.join(out_dir, "results.json"), "w"), indent=1)

d.reset_and_settle()
out = []
started = time.monotonic()
rc = d.stream_cmd(["cbmforng", "-r", "2", d.DRIVE, name_id], out.append)
say(f"final format {name_id}: rc {rc}, {round(time.monotonic() - started)} s: "
    f"{' | '.join(''.join(out).strip().splitlines()[-2:])}")
d.reset_and_settle()
res = d._run_bounded(["cbmctrl", "dir", d.DRIVE], 30)
listing = res[1] if res else "dir hung"
say(f"done; listing: {listing!r}"[:300])
json.dump(results, open(os.path.join(out_dir, "results.json"), "w"), indent=1)
