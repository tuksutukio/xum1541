"""Disk images (.d64) on the Mac, no drive access: analysis (directory, file chains,
cross-links, hidden data), the texts describing it, and Rebuild's image work."""
import os
import subprocess
import tempfile

from dm import common


# --- Disk image analysis (pure functions on image bytes; no drive access) ---

SECTORS_PER_TRACK = [21] * 17 + [19] * 7 + [18] * 6 + [17] * 10   # tracks 1–40 (1541 zones)
FILE_TYPES = {0: "DEL", 1: "SEQ", 2: "PRG", 3: "USR", 4: "REL"}


def _read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def _blk(track, sector):
    """Block index of track/sector in a d64 image."""
    return sum(SECTORS_PER_TRACK[:track - 1]) + sector


def _format_safe(raw):
    """PETSCII bytes as text cbmforng can take: it uppercases its argument, so only
    $20–$5A pass through unchanged (no comma). None if anything else is in there."""
    if not raw or any(b < 0x20 or b > 0x5A or b == 0x2C for b in raw):
        return None
    return raw.decode("ascii")


def format_header_problem(name, disk_id):
    """Why `name`,`disk_id` can't go to cbmforng/cbmformat as typed, or None if fine.
    The ID is any two characters (drive-1571-users-guide-1985 p.18), the name up to 16.
    The tools uppercase their argument, so letters are fine in either case; other
    characters must be plain ASCII $20–$5A. No comma (it separates name and ID) and no
    quote (it would break the directory header)."""
    for label, text in (("name", name), ("ID", disk_id)):
        bad = sorted({c for c in text if not (" " <= c.upper() <= "Z") or c in ',"'})
        if bad:
            return f"The {label} can't contain " + " ".join(repr(c) for c in bad) + "."
    if len(name) > 16:
        return f"The name is {len(name)} characters; at most 16 fit."
    if len(disk_id) != 2:
        return f"The ID must be exactly two characters (now {len(disk_id)})."
    return None


def image_format_header(data):
    """The name and ID to pre-format with before writing a .d64/.d71 image: the image's
    own, from 18/0. The write replaces the name anyway, but the ID also goes into every
    sector header at format time and the write can't change that, so formatting with the
    image's ID keeps headers and BAM matching, as on the original disk. Falls back to
    "DISK"/"01" for bytes cbmforng can't reproduce."""
    off = _blk(18, 0) * 256
    if len(data) < off + 256:
        return "DISK", "01"
    bam = data[off:off + 256]
    return (_format_safe(bam[0x90:0xA0].rstrip(b"\xa0")) or "DISK",
            _format_safe(bam[0xA2:0xA4]) or "01")


def analyze_image(data):
    """Inspect a single-sided .d64 (35 or 40 tracks, with or without error bytes).

    Returns a dict: tracks, disk_name, double_sided, ext_bam, files (name, type, blocks,
    max_track, problem), bad_sectors {track: count}, data_beyond_35 (tracks 36–40 hold
    non-blank sectors that no file uses), problems (reasons Sort/FB-ify must not
    rewrite this disk), cross_links (sectors claimed by more than one file, or by a file
    and the directory: [{"sector": (t, s), "owners": [names; "(directory)"]}]) and
    free_but_used (sectors in use that the BAM marks free, so the next file written can
    take them and cross-link: [((t, s), owner)]), same_file (groups of names whose entries
    start at the same sector: one file listed more than once, a common trick, not a
    cross-link) and hidden (non-blank sectors no file uses that the BAM marks used, or on
    track 18 outside the directory: where games and demos keep loader data, or leftovers
    of a failed write; Rebuild would lose them: [(t, s)]). Raises ValueError for sizes it
    doesn't handle (.d71, .d81)."""
    sizes = {174848: (35, False), 175531: (35, True), 196608: (40, False), 197376: (40, True)}
    if len(data) not in sizes:
        raise ValueError(f"unsupported image size {len(data)}")
    tracks, has_err = sizes[len(data)]
    nblocks = sum(SECTORS_PER_TRACK[:tracks])
    errors  = data[nblocks * 256:] if has_err else b""

    def sector(t, s):
        o = _blk(t, s) * 256
        return data[o:o + 256]

    def valid(t, s):
        return 1 <= t <= tracks and 0 <= s < SECTORS_PER_TRACK[t - 1]

    bam = sector(18, 0)
    res = {
        "tracks": tracks,
        "disk_name": bam[0x90:0xA0].rstrip(b"\xa0").decode("latin-1"),
        "double_sided": bam[3] == 0x80,   # drive-1571-users-guide-1985 p.116
        "ext_bam": None, "files": [], "bad_sectors": {}, "data_beyond_35": [],
        "problems": [], "cross_links": [], "free_but_used": [], "same_file": [], "hidden": [],
    }
    starts = {}                       # first sector -> names whose entries start there
    owners = {}                       # (t, s) -> [who uses it], in directory order
    # Extended-BAM hint only (layouts not in c64doc; seen: cbmforng -x writes $C0–$D3).
    if any(bam[0xC0:0xD4]):
        res["ext_bam"] = "SpeedDOS-style ($C0)"
    elif any(bam[0xAC:0xC0]):
        res["ext_bam"] = "DolphinDOS-style ($AC)"

    if has_err:
        for t in range(1, tracks + 1):
            bad = sum(1 for s in range(SECTORS_PER_TRACK[t - 1])
                      if errors[_blk(t, s)] not in (0, 1))
            if bad:
                res["bad_sectors"][t] = bad

    def is_bad(t, s):
        return has_err and errors[_blk(t, s)] not in (0, 1)

    used = set()
    # Directory chain from 18/1.
    t, s, seen_dir = 18, 1, set()
    dir_sectors = []
    while t != 0:
        if not valid(t, s) or (t, s) in seen_dir:
            res["problems"].append("directory chain is broken")
            break
        seen_dir.add((t, s))
        dir_sectors.append((t, s))
        blk = sector(t, s)
        t, s = blk[0], blk[1]
    used |= seen_dir | {(18, 0)}
    for ts in [(18, 0)] + dir_sectors:
        owners.setdefault(ts, []).append("(directory)")

    for dt, ds in dir_sectors:
        blk = sector(dt, ds)
        for i in range(8):
            e = blk[32 * i: 32 * i + 32]
            ftype = e[2]
            if ftype == 0:
                continue                      # empty or scratched slot
            name  = e[5:21].rstrip(b"\xa0").decode("latin-1")
            kind  = FILE_TYPES.get(ftype & 0x07, "?")
            f = {"name": name, "type": kind, "blocks": e[30] | (e[31] << 8),
                 "max_track": 0, "problem": None}
            if not ftype & 0x80:
                f["problem"] = "not closed properly (splat file)"
            elif kind in ("REL", "DEL", "?") or e[0x18]:
                f["problem"] = ("unsupported file type " +
                                ("(GEOS)" if e[0x18] else f"({kind})"))
            if kind == "DEL":
                res["files"].append(f)        # separators: no chain worth following
                continue
            # Follow the data chain.
            ct, cs, chain = e[3], e[4], []
            # Another entry for the same chain with the same type and size: one file listed
            # twice (a trick). A different type or size is damage, a cross-link (2026-11-26:
            # NOTES, SEQ, and USERDATA, USR, both at 2/0 after a failed write).
            twin = starts.get((ct, cs))
            if twin and twin["kind"] == kind and twin["blocks"] == f["blocks"]:
                twin["names"].append(name)
                f["max_track"] = twin["file"]["max_track"]
                res["files"].append(f)
                continue
            if not twin:
                starts[(ct, cs)] = {"kind": kind, "blocks": f["blocks"], "names": [name], "file": f}
            while ct != 0:
                if not valid(ct, cs):
                    f["problem"] = f["problem"] or f"chain points to track {ct} sector {cs}"
                    break
                if (ct, cs) in chain or len(chain) > nblocks:
                    f["problem"] = f["problem"] or "chain loops"
                    break
                chain.append((ct, cs))
                if is_bad(ct, cs):
                    f["problem"] = f["problem"] or f"read error in track {ct} sector {cs}"
                blk2 = sector(ct, cs)
                ct, cs = blk2[0], blk2[1]
            used |= set(chain)
            for ts in chain:
                owners.setdefault(ts, []).append(name)
            f["max_track"] = max((c[0] for c in chain), default=0)
            if f["max_track"] > 35:
                f["problem"] = f["problem"] or f"uses track {f['max_track']} (beyond 35)"
            res["files"].append(f)

    def blank(t, s):
        b = sector(t, s)
        return not any(b) or (b[0] == 0x4B and not any(x != 1 for x in b[1:]))

    for t in range(36, tracks + 1):
        if any(not blank(t, s) and (t, s) not in used and not is_bad(t, s)
               for s in range(SECTORS_PER_TRACK[t - 1])):
            res["data_beyond_35"].append(t)

    # Cross-links: seen 2026-11-26, NOTES and USERDATA sharing 2/0 after a failed write had
    # left a block the BAM didn't count (opencbm-tools.md, Copy/Rename and 71).
    for ts, who in sorted(owners.items()):
        if len(who) > 1:
            res["cross_links"].append({"sector": ts, "owners": who})
    res["same_file"] = [g["names"] for g in starts.values() if len(g["names"]) > 1]

    def bam_free(t, s):               # BAM entry of track t at 4*t: count, then a bitmap, 1 = free
        if t > 35:
            return False
        e = bam[4 * t:4 * t + 4]
        return bool(e[1 + s // 8] >> (s % 8) & 1)

    for ts, who in sorted(owners.items()):
        if bam_free(*ts):
            res["free_but_used"].append((ts, who[0]))

    for t in range(1, min(tracks, 35) + 1):
        for s in range(SECTORS_PER_TRACK[t - 1]):
            if (t, s) in owners or is_bad(t, s) or blank(t, s):
                continue
            if t == 18 or not bam_free(t, s):
                res["hidden"].append((t, s))

    if res["double_sided"]:
        res["problems"].append("the disk is double-sided (1571); only one side was read")
    for f in res["files"]:
        if f["problem"]:
            res["problems"].append(f'"{f["name"]}": {f["problem"]}')
    return res


def describe_image(info):
    """Human-readable lines for an analyze_image() result: a summary line, one short
    "• " line per finding, then (after an empty line) one paragraph on what the disk
    findings mean. The long per-finding wording (describe_cross_links, describe_hidden)
    is for Rebuild's questions (Antti, 2026-12-01: the report needs to read as a list)."""
    n = len(info["files"])
    lines = [f'{info["tracks"]}-track image, {n} file{"s" if n != 1 else ""}.']
    items = []
    if info["ext_bam"]:
        items.append(f'Extended BAM: {info["ext_bam"]}.')
    if info["bad_sectors"]:
        items.append("Read errors: " + ", ".join(
            f"track {t}: {k} sector{'s' if k > 1 else ''}" for t, k in info["bad_sectors"].items()) + ".")
    if info["data_beyond_35"]:
        items.append("Data outside any file on track(s) " + ", ".join(map(str, info["data_beyond_35"])) +
                     " (loader data or leftovers; kept in the image).")
    items += info["problems"]
    for names in info.get("same_file", []):
        items.append("Listed twice: " + " and ".join(f'"{x}"' for x in names) + " are one file.")
    pairs = {}
    for c in info.get("cross_links", []):
        who = tuple(dict.fromkeys(c["owners"]))
        if len(who) > 1:
            pairs.setdefault(who, []).append(c["sector"])
    for who, secs in pairs.items():
        names = [w if w.startswith("(") else f'"{w}"' for w in who]
        items.append(f"Cross-linked: {', '.join(names[:-1])} and {names[-1]} share {len(secs)} "
                     f"sector{'s' if len(secs) != 1 else ''} ({_sectors_text(secs)}).")
    fbu = info.get("free_but_used", [])
    if fbu:
        items.append("In use but marked free in the BAM: " + ", ".join(
            f"{t}/{s_}" + ("" if o.startswith("(") else f' ("{o}")') for (t, s_), o in fbu[:6]) +
            ("…" if len(fbu) > 6 else "") + ".")
    hid = info.get("hidden", [])
    if hid:
        items.append(f"Data outside the files: {len(hid)} sector{'s' if len(hid) != 1 else ''} "
                     f"({_sectors_text(hid)}).")
    lines += [f"• {x}" for x in items]
    notes = []
    if info.get("same_file"):
        notes.append("A file listed twice is a common trick, not damage.")
    if pairs:
        notes.append("Cross-linked files affect each other: changing one changes the other, and "
                     "scratching one frees sectors the other still uses.")
    if fbu:
        notes.append("A sector in use but marked free can be taken by the next file written, which "
                     "makes a new cross-link.")
    if hid:
        notes.append("Data outside the files can be a game's or demo's loader data, or left over "
                     "from a failed write.")
    if pairs or fbu or hid or info.get("same_file"):
        notes.append("Rebuild separates cross-linked files, writes a fresh BAM and keeps a file listed "
                     "twice as one" + (", but it loses data outside the files: copy such a disk with "
                                       "Read to image and Write image." if hid else "."))
    if notes:
        lines += ["", " ".join(notes)]
    return lines


def _sectors_text(secs, most=6):
    return ", ".join(f"{t}/{s}" for t, s in secs[:most]) + ("…" if len(secs) > most else "")


def describe_hidden(info):
    """Lines about data Rebuild would lose: sectors no file uses that hold data."""
    hid = info.get("hidden", [])
    if not hid:
        return []
    return [f"Data outside the files: {len(hid)} sector{'s hold' if len(hid) != 1 else ' holds'} data that no "
            f"file in the directory uses ({_sectors_text(hid)}). Games and demos often keep their "
            f"loader's data like this; it can also be left over from a failed write. Read to image "
            f"and Write image copy it; Rebuild would lose it."]


def describe_cross_links(info):
    """Lines about cross-linked files, files listed twice, and sectors in use that the BAM
    marks free."""
    lines, pairs = [], {}
    for names in info.get("same_file", []):
        lines.append("Listed more than once: " + " and ".join(f'"{n}"' for n in names) +
                     " are one file (their entries start at the same sector), a common trick, "
                     "not damage. Rebuild keeps them as one file.")
    for c in info.get("cross_links", []):
        who = tuple(dict.fromkeys(c["owners"]))      # a file twice on one sector: a loop, reported elsewhere
        if len(who) > 1:
            pairs.setdefault(who, []).append(c["sector"])
    for who, secs in pairs.items():
        names = [w if w.startswith("(") else f'"{w}"' for w in who]
        joined = ", ".join(names[:-1]) + " and " + names[-1]
        where = ", ".join(f"{t}/{s}" for t, s in secs[:6]) + ("…" if len(secs) > 6 else "")
        lines.append(f"Cross-linked: {joined} share {len(secs)} sector{'s' if len(secs) != 1 else ''} "
                     f"({where}). Changing one changes the other, and scratching one frees "
                     f"sectors the other still uses. Rebuild gives each its own copy.")
    fbu = info.get("free_but_used", [])
    if fbu:
        where = ", ".join(f"{t}/{s}" for (t, s), _ in fbu[:6]) + ("…" if len(fbu) > 6 else "")
        who = ", ".join(dict.fromkeys(f'"{o}"' if not o.startswith("(") else o for _, o in fbu))
        lines.append(f"In use but marked free in the BAM: {len(fbu)} sector{'s' if len(fbu) != 1 else ''} "
                     f"({where}, used by {who}). The next file written can take "
                     f"{'them' if len(fbu) != 1 else 'it'} and cross-link. Rebuild writes a fresh BAM; "
                     f"the drive's Validate (V) fixes the BAM too.")
    return lines


def image_file_data(img, t, s):
    """The bytes of the file whose chain starts at t/s in a .d64 image (254 per sector,
    the last sector up to its link's byte count). Raises ValueError on a broken chain."""
    out, seen = bytearray(), set()
    while True:
        if not (1 <= t <= 40 and 0 <= s < SECTORS_PER_TRACK[t - 1]) or (t, s) in seen:
            raise ValueError(f"broken chain at {t}/{s}")
        seen.add((t, s))
        o = _blk(t, s) * 256
        blk = img[o:o + 256]
        if blk[0] == 0:
            return bytes(out + blk[2:blk[1] + 1])
        out += blk[2:]
        t, s = blk[0], blk[1]


def _listed_entries(img):
    """[(offset, 32-byte entry)] of a .d64's listed directory entries, in directory order."""
    out, t, s, seen = [], 18, 1, set()
    while t and (t, s) not in seen and len(seen) < 18:
        seen.add((t, s))
        o = _blk(t, s) * 256
        for k in range(8):
            if img[o + 32 * k + 2]:
                out.append((o + 32 * k, bytes(img[o + 32 * k:o + 32 * k + 32])))
        t, s = img[o], img[o + 1]
    return out


def rebuild_image(src, out_path):
    """Build a fresh 35-track .d64 at out_path holding the same files as the image `src`
    (bytes), in the same directory order, written one after the other by VICE's c1541,
    so each file is in one piece. Names, type bytes (locked flags too) and the disk name
    and ID are copied byte for byte afterwards, so graphics characters survive c1541's
    ASCII-to-PETSCII name conversion. Every file's data is compared with the original
    before returning. A file listed twice (entries starting at the same sector, with the
    same type and size: analyze_image's same_file) stays one file with two entries; c1541
    writes a 1-block placeholder for the second, which is then pointed at the first's
    chain and freed in the BAM. Returns None or the reason it can't be done (nothing is
    written to out_path then)."""
    if common._C1541 is None:
        return "VICE's c1541 wasn't found"
    try:
        info = analyze_image(src)
    except ValueError as e:
        return str(e)
    if info["tracks"] != 35:
        return "this is a 40-track disk; Rebuild only handles 35-track disks so far"
    if info["problems"]:
        return "it can't be copied cleanly:\n• " + "\n• ".join(info["problems"])
    entries = _listed_entries(src)
    if not entries:
        return "the disk has no files"
    with tempfile.TemporaryDirectory() as tmp:
        build = os.path.join(tmp, "rebuild.d64")
        cmd = [common._C1541, "-format", "rebuild,00", "d64", build, "-attach", build]
        data, twin_of, first = [], {}, {}
        for i, (_, e) in enumerate(entries):
            key = (e[3], e[4], e[2] & 0x07, e[30] | e[31] << 8)
            if key in first:                 # one file listed twice: a placeholder for now
                twin_of[i] = first[key]
                data.append(data[first[key]])
                f = os.path.join(tmp, f"{i:03d}.bin")
                with open(f, "wb") as fh:
                    fh.write(b"\x00")
                cmd += ["-write", f, f"f{i:03d}"]
                continue
            first[key] = i
            try:
                data.append(image_file_data(src, e[3], e[4]))
            except ValueError as err:
                return f'"{e[5:21].rstrip(bytes([0xA0])).decode("latin-1")}": {err}'
            f = os.path.join(tmp, f"{i:03d}.bin")
            with open(f, "wb") as fh:
                fh.write(data[-1])
            cmd += ["-write", f, f"f{i:03d}"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, **common._C1541_ENV},
                               timeout=120)
        except (OSError, subprocess.TimeoutExpired) as err:
            return f"c1541 failed: {err}"
        if r.returncode != 0 or not os.path.exists(build):
            return f"c1541 failed: {(r.stderr or r.stdout).strip()[-200:]}"
        new = bytearray(_read_bytes(build))
        if len(new) != 174848:
            return f"c1541 made an image of {len(new)} bytes"
        bam = _blk(18, 0) * 256
        new[bam + 0x90:bam + 0xAB] = src[bam + 0x90:bam + 0xAB]      # name, ID, DOS type
        built = _listed_entries(new)
        if len(built) != len(entries):
            return f"c1541 wrote {len(built)} of {len(entries)} files"
        for (o, _), (_, e) in zip(built, entries):
            new[o + 2] = e[2]                                       # type byte, flags
            new[o + 5:o + 21] = e[5:21]                             # the name, raw
        for i, j in twin_of.items():
            o, oj = built[i][0], built[j][0]
            pt, ps = new[o + 3], new[o + 4]                         # the placeholder's block
            new[o + 3:o + 5] = new[oj + 3:oj + 5]                   # same chain as the first
            new[o + 30:o + 32] = new[oj + 30:oj + 32]               # same block count
            b = bam + 4 * pt
            new[b + 1 + ps // 8] |= 1 << (ps % 8)                   # placeholder block free
            new[b] += 1
            new[_blk(pt, ps) * 256:_blk(pt, ps) * 256 + 256] = bytes(256)   # and blank
        for (_, b), (_, e), d in zip(_listed_entries(new), entries, data):
            if b[2] != e[2] or b[5:21] != e[5:21] or image_file_data(new, b[3], b[4]) != d:
                return "the rebuilt image doesn't match the original (checked before writing)"
        with open(out_path, "wb") as fh:
            fh.write(new)
    return None
