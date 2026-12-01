"""Build a 35-track .d64 with deliberate cross-links, for testing on a real disk (2026-12-01).

usage: make_crosslink_image.py OUT.d64

c1541 writes six SEQ files of readable text onto a fresh image (so the BAM is real), then
the chains and the BAM are patched:
  ALPHA, BETA    BETA's second block links to ALPHA's last block: they share one sector
                 (like NOTES and USERDATA, 2026-11-26). BETA's own last block stays
                 allocated but unused.
  DELTA, GAMMA   GAMMA's first block links to DELTA's second: they share DELTA's last three.
  FREEBIE        its second block is marked free in the BAM (how a cross-link starts: the
                 next file written can take it).
  CLEAN          untouched, but listed twice: SAME is a second entry for the same chain
                 (one file listed twice, a common trick; not a cross-link).
  18/10          "loader" data in an unused directory-track sector (data outside the files),
                 besides the two blocks the relinking leaves allocated but unused.
Each file's text names the file and the line, so reading it back (cbmread NAME,s) shows
which file's data it ends with. The directory's block counts are left as c1541 wrote them.
"""
import glob
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import diskmasher as d  # noqa: E402

FILES = [("alpha", 3), ("beta", 3), ("delta", 4), ("gamma", 2), ("freebie", 2), ("clean", 1)]


def text(name, blocks):
    """Uppercase ASCII (= PETSCII on a C64) lines, enough for `blocks` blocks."""
    out, n = b"", 1
    while len(out) < 254 * blocks - 40:
        out += f"{name.upper()} LINE {n:03}\r".encode()
        n += 1
    return out


def chain(img, t, s):
    out = []
    while t:
        out.append((t, s))
        o = d._blk(t, s) * 256
        t, s = img[o], img[o + 1]
    return out


def main(out):
    c1541 = (glob.glob("/Applications/VICE*/bin/c1541") or [None])[0]
    if not c1541:
        sys.exit("VICE's c1541 not found")
    with tempfile.TemporaryDirectory() as tmp:
        img_path = os.path.join(tmp, "x.d64")
        cmd = [c1541, "-format", "crosslink,xl", "d64", img_path, "-attach", img_path]
        for name, blocks in FILES:
            p = os.path.join(tmp, name)
            with open(p, "wb") as f:
                f.write(text(name, blocks))
            cmd += ["-write", p, f"{name},s"]
        subprocess.run(cmd, check=True, capture_output=True)
        img = bytearray(open(img_path, "rb").read())
    entries = {e[5:21].rstrip(b"\xa0").decode().lower(): (e[3], e[4]) for _, e in d._listed_entries(img)}
    ch = {n: chain(img, *entries[n]) for n, _ in FILES}

    def link(frm, to):
        o = d._blk(*frm) * 256
        img[o], img[o + 1] = to

    link(ch["beta"][1], ch["alpha"][-1])          # BETA's 2nd block -> ALPHA's last
    link(ch["gamma"][0], ch["delta"][1])          # GAMMA's 1st block -> DELTA's 2nd
    t, s = ch["freebie"][1]                       # FREEBIE's 2nd block marked free
    o = d._blk(18, 0) * 256 + 4 * t
    img[o + 1 + s // 8] |= 1 << (s % 8)
    img[o] += 1
    slots = [o for o, _ in d._listed_entries(img)]
    clean = next(o for o, e in d._listed_entries(img) if e[5:10] == b"CLEAN")
    free = slots[-1] + 32                          # the slot after the last file (same sector)
    img[free + 2:free + 32] = img[clean + 2:clean + 32]
    img[free + 5:free + 21] = b"SAME".ljust(16, b"\xa0")
    o = d._blk(18, 10) * 256
    img[o:o + 256] = (b"LOADER CODE " * 22)[:256]
    with open(out, "wb") as f:
        f.write(img)
    info = d.analyze_image(bytes(img))
    print("\n".join(d.describe_image(info)))


if __name__ == "__main__":
    main(sys.argv[1])
