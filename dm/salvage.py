"""Read → Salvage image: data blocks read raw by our drive code (drive/salv.s) and
decoded here, GCR included."""
import os
import re
import tempfile
import time

from dm import cbm
from dm import common
from dm import d64
from dm import health


# --- Salvage (Read → Salvage image…): our drive code reads data blocks raw ---

# drive/salv.s assembled (cl65 -t none --start-addr 0x500): finds a sector's header by its
# sector and track bits only (checksum and ID ignored), then reads the data block's 326 GCR
# bytes undecoded to $0600 and $01BA. Change salv.s and these bytes together.
SALV_CODE = bytes.fromhex(
    "a9ff8df30520630550feb8ad011c99b001c8c005d0f2adb001c952d01aadb201"
    "290fcdf005d010adb301cdf105d008adb401cdf205f00acef305d0c9a9024c69"
    "f920630550feb8ad011c990006c8d0f4a0ba50feb8ad011c990001c8d0f4a901"
    "4c69f9a200a0002c001c100bcad0f888d0f5a9034c69f9ad011cb8a00060")
_SALV_WANT, _SALV_RAW, _SALV_HDR = 0x05F0, 0x0600, 0x01B0

# GCR: each nibble is written as 5 bits (c64-inside-commodore-dos Ch. 7, p.112 on).
_GCR = [0x0A, 0x0B, 0x12, 0x13, 0x0E, 0x0F, 0x16, 0x17, 0x09, 0x19, 0x1A, 0x1B, 0x0D, 0x1D, 0x1E, 0x15]
_GCR_DEC = {c: n for n, c in enumerate(_GCR)}

# Results kept with bytes: OK, and a data checksum error (kept as decoded, marked).
_SALVAGE_KEEP = (0x01, 0x05)
# Up to this many reads of a sector that doesn't read cleanly; fewer when the last three
# failed reads are identical (same result, same bytes): a fixed defect, which more reads won't
# change (Antti, 2026-12-02: "only stop after 3 byte-identical failed reads; I'm optimistic,
# but I trust facts").
SALVAGE_TRIES = 9
SALVAGE_SAME = 3


def gcr_encode(data):
    """Bytes → GCR bytes (4 bytes become 5)."""
    bits = "".join(format(_GCR[x >> 4], "05b") + format(_GCR[x & 15], "05b") for x in data)
    bits += "0" * (-len(bits) % 8)
    return bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))


def gcr_decode(raw, count):
    """GCR bytes → (`count` bytes, index of the first byte with an invalid 5-bit code or
    None). An invalid code decodes as 0."""
    bits = "".join(format(x, "08b") for x in raw)
    out, first_bad = bytearray(), None
    for i in range(count):
        hi = _GCR_DEC.get(int(bits[i * 10:i * 10 + 5] or "0", 2))
        lo = _GCR_DEC.get(int(bits[i * 10 + 5:i * 10 + 10] or "0", 2))
        if (hi is None or lo is None) and first_bad is None:
            first_bad = i
        out.append(((hi or 0) << 4) | (lo or 0))
    return bytes(out), first_bad


def salvage_want(track, sector):
    """The three bytes salv.s compares a header's GCR bytes 2–4 with: the bits that hold the
    sector and track numbers (header: $08, checksum, sector, track; the checksum's bits are
    masked off)."""
    g = gcr_encode(bytes([0x08, 0x00, sector, track]))
    return bytes([g[2] & 0x0F, g[3], g[4]])


def decode_data_block(raw):
    """326 raw GCR bytes of a data block → (code, 256 data bytes, stored checksum, first bad
    byte index or None). code: $01 OK, $05 damaged (checksum wrong, or an invalid GCR code:
    a garbled block can match its 1-byte checksum by chance, as 35/0 did on 2026-12-02 on its
    fifth try), $04 not a data block ($07)."""
    dec, bad = gcr_decode(raw, 258)
    block_id, data, chk = dec[0], dec[1:257], dec[257]
    if block_id != 0x07:
        return 0x04, data, chk, bad
    x = 0
    for b in data:
        x ^= b
    ok = x == chk and bad is None
    return (0x01 if ok else 0x05), data, chk, (None if bad is None else max(bad - 1, 0))


def _vote(blocks):
    """Per byte, the value most captures agree on (first capture wins a tie)."""
    out = bytearray()
    for i in range(256):
        vals = [b[i] for b in blocks]
        out.append(max(vals, key=lambda v: (vals.count(v), -vals.index(v))))
    return bytes(out)


def salvage_disk(on_track=None, proc_store=None, cancel_event=None, tracks=range(1, 41), confirm_rom=None,
                 on_sector=None):
    """Last-resort read (Read → Salvage image…, 2026-12-02): every sector's data block read
    raw by our drive code (drive/salv.s, SALV_CODE) and decoded here. The drive finds a
    header by its sector and track only, so a header with a bad checksum or another disk ID
    doesn't hide its data block, and nothing goes through the DOS, so a dead track 18
    doesn't stop it either (d64copy reads track 18 before every track read). A sector that
    doesn't read is tried again, up to SALVAGE_TRIES times, or until the same failure came
    SALVAGE_SAME times in a row; of several checksum-failed captures the bytes most of them
    agree on are kept, marked as checksum errors.

    No sync in salv.s's 0.7 s wait means none on the whole track: its remaining sectors are
    marked so without a try. `tracks`: for tests on hardware (the app reads all 40).

    on_track(track, codes) after each track; on_sector(track, sector, code) after each sector
    (a skipped rest of a no-sync track comes at once). Returns {"tracks": {t: [codes]}, "cancelled",
    "lost": track or None, "error": text or None, "raw": {(t, s): [raw GCR captures of
    sectors that didn't read cleanly]}, "image": .d64 with an error table, 40 tracks when
    anything read on 36–40}. Reads only; ends with the head on track 18 and an `I`."""
    res = {"tracks": {}, "cancelled": False, "lost": None, "error": None, "raw": {}, "moved": None}
    total = sum(d64.SECTORS_PER_TRACK[:40])
    data, errs = bytearray(total * 256), bytearray(total)
    cancelled = lambda: cancel_event is not None and cancel_event.is_set()
    common.log_event(f"--- salvage read on drive {cbm.DRIVE}, tracks 1–40, drive code (salv.s)")
    cbm.reset_and_settle()
    det = cbm._run_bounded(["cbmctrl", "detect"], 10)
    model = dict(cbm.parse_detect(det[1])).get(cbm.DRIVE, "") if det and det[0] == 0 else ""
    if not re.search(r'\b15(40|41|70|71)\b', model):
        res["error"] = (f"drive {cbm.DRIVE} does not answer" if not model else
                        f"salvage is only implemented for 1541/1570/1571 drives, not {model}")
    elif model.startswith(("1570", "1571")):
        cbm._run_bounded(["cbmctrl", "command", cbm.DRIVE, "U0>M0"], 10)     # 1541 mode: our code
        cbm.drive_status()                                                # exits through $F969
    with tempfile.TemporaryDirectory() as tmp:
        if not res["error"]:
            res["error"] = cbm.drive_rom_problem(tmp, proc_store, cancel_event, confirm_rom)
        if not res["error"] and (
                not cbm._drive_mem_write(cbm._BUF2, SALV_CODE, tmp, proc_store, cancel_event)
                or cbm._drive_mem_read(cbm._BUF2, len(SALV_CODE), tmp, proc_store, cancel_event) != SALV_CODE):
            res["error"] = "could not load the salvage routine into the drive"
        # A bump first: the controller then knows where the head is, whatever is on the disk.
        if not res["error"] and cbm._drive_mem_write(cbm._HDR2, bytes([1, 0]), tmp, proc_store, cancel_event):
            cbm._drive_job(0xC0, tmp, proc_store, cancel_event)
        # The disk-change flag (WPSW, $1C; CLAUDE.md "Disk change detection"): the reset above
        # set it, and nothing here goes through the DOS, so it would stay set. Cleared now, a
        # set flag after a track means the disk was taken out or moved since (2026-12-08).
        # Safe: the closing recover_head() sends `I`, so the DOS learns the disk ID again.
        # 1541/1570 only, where we've measured it.
        watch = not res["error"] and re.search(r'\b15(40|41|70)\b', model) and \
            cbm._drive_mem_write(cbm.WPSW, b"\x00", tmp, proc_store, cancel_event)
        for t in ([] if res["error"] else tracks):
            if cancelled():
                res["cancelled"] = True
                break
            n, first = d64.SECTORS_PER_TRACK[t - 1], d64._blk(t, 0)
            codes, jobs, silent = [0] * n, [], False
            for sec in range(n):
                caps, got, fails = [], None, []
                for attempt in range(SALVAGE_TRIES):
                    if cancelled():
                        break
                    t0 = time.monotonic()
                    ok = (cbm._drive_mem_write(_SALV_WANT, salvage_want(t, sec), tmp, proc_store, cancel_event)
                          and cbm._drive_mem_write(cbm._HDR2, bytes([t, sec]), tmp, proc_store, cancel_event))
                    r = cbm._drive_job(0xE0, tmp, proc_store, cancel_event) if ok else None
                    if r is None:
                        silent = not cancelled()
                        break
                    code = r
                    if r == 0x01:
                        raw = (cbm._drive_mem_read(_SALV_RAW, 256, tmp, proc_store, cancel_event) or b"") + \
                              (cbm._drive_mem_read(0x01BA, 70, tmp, proc_store, cancel_event) or b"")
                        if len(raw) != 326:
                            silent = not cancelled()
                            break
                        code, block, chk, bad = decode_data_block(raw)
                        if code != 0x01:
                            caps.append((code, block, raw))
                        else:
                            got = block
                    jobs.append(f"{sec}:{code:02X} {time.monotonic() - t0:.2f}s")
                    if got is not None or code == 0x03:     # read, or no sync on the track at all
                        break
                    fails.append((code, caps[-1][1] if caps and code == caps[-1][0] and r == 0x01 else None))
                    if len(fails) >= SALVAGE_SAME and len(set(fails[-SALVAGE_SAME:])) == 1:
                        break                               # the same failure three times
                if silent:
                    break
                if code == 0x03 and got is None and not caps:
                    codes[sec:] = [0x03] * (n - sec)        # nothing on this track: skip the rest
                    jobs.append(f"{sec + 1}–{n - 1}: skipped (no sync on the track)")
                    if on_sector:
                        for x in range(sec, n):
                            on_sector(t, x, 0x03)
                    break
                if got is not None:
                    codes[sec] = 0x01
                    data[(first + sec) * 256:(first + sec + 1) * 256] = got
                elif any(c == 0x05 for c, _, _ in caps):
                    sums = [b for c, b, _ in caps if c == 0x05]
                    codes[sec] = 0x05
                    data[(first + sec) * 256:(first + sec + 1) * 256] = _vote(sums) if len(sums) > 2 else sums[-1]
                else:
                    codes[sec] = caps[-1][0] if caps else code
                if caps:
                    res["raw"][(t, sec)] = [raw.hex() for _, _, raw in caps]
                if on_sector:
                    on_sector(t, sec, codes[sec])           # the live map (Antti, 2026-12-09)
            if cancelled():
                res["cancelled"] = True
                break
            res["tracks"][t] = codes
            errs[first:first + n] = bytes(codes)
            # One line per track for analysis (Antti, 2026-12-02): each attempt's result and
            # how long the job took (not counting the buffer download).
            common.log_event(f"--- salvage track {t}: " + ", ".join(jobs))
            if on_track:
                on_track(t, codes)
            if watch and (cbm._drive_mem_read(cbm.WPSW, 1, tmp, proc_store, cancel_event) or b"\0")[0]:
                res["moved"] = t
                common.log_event(f"--- salvage: the disk was taken out or moved during track {t}, stopped")
                break
            if silent:
                det = cbm._run_bounded(["cbmctrl", "detect"], 10)
                if not det or det[0] != 0 or cbm.DRIVE not in dict(cbm.parse_detect(det[1])):
                    res["lost"] = t
                    common.log_event(f"--- salvage: drive {cbm.DRIVE} gone at track {t}")
                    break
    if not res["cancelled"] and not res["lost"] and not res["error"] and not res["moved"]:
        cbm.recover_head()                      # bump, track 18, `I`: the DOS starts afresh
    got40 = any(c in _SALVAGE_KEEP for t in range(36, 41) for c in res["tracks"].get(t, []))
    blocks = total if got40 else sum(d64.SECTORS_PER_TRACK[:35])
    res["image"] = bytes(data[:blocks * 256]) + bytes(errs[:blocks])
    return res


def _short_problem(code):
    """A read result in a few words, for the per-file list."""
    return {0x02: "no header", 0x03: "no sync", 0x04: "no data block", 0x05: "checksum wrong",
            0x09: "header checksum wrong", 0x0B: "wrong disk ID"}.get(code, f"error {code:02X}" if code else "not read")


def salvage_files(image):
    """Per-file result of a salvaged image (Antti, 2026-12-09: "per-file results are what's
    most often needed"). Follows the directory from 18/1 and each file's chain through the
    sectors Salvage read (error table: $01 read, $05 kept with a wrong checksum).
    Returns {"directory": "ok" | "partial" | "unread", "files": [{"name" (PETSCII as
    latin-1), "type", "blocks" (the directory's count), "chain" [(t, s)] as far as it read,
    "state": "whole" | "doubtful" (every block there, some with a wrong checksum) |
    "partial" | "lost", "note"}]}. DEL entries are left out (no data)."""
    tracks = 40 if len(image) > 175531 else 35
    nblocks = sum(d64.SECTORS_PER_TRACK[:tracks])
    errs = image[nblocks * 256:]

    def code(t, s):
        return errs[d64._blk(t, s)] if errs else 1

    def sector(t, s):
        o = d64._blk(t, s) * 256
        return image[o:o + 256]

    def valid(t, s):
        return 1 <= t <= tracks and 0 <= s < d64.SECTORS_PER_TRACK[t - 1]

    out = {"directory": "ok", "files": []}
    t, s, seen = 18, 1, set()
    while t:
        if not valid(t, s) or (t, s) in seen or code(t, s) not in _SALVAGE_KEEP:
            out["directory"] = "partial" if seen else "unread"
            break
        seen.add((t, s))
        blk = sector(t, s)
        for i in range(8):
            e = blk[32 * i:32 * i + 32]
            kind = d64.FILE_TYPES.get(e[2] & 0x07, "?")
            if e[2] == 0 or kind == "DEL":
                continue
            f = {"name": e[5:21].rstrip(b"\xa0").decode("latin-1"), "type": kind,
                 "blocks": e[30] | (e[31] << 8), "chain": [], "state": "whole", "note": ""}
            ct, cs, doubtful = e[3], e[4], 0
            while ct:
                if not valid(ct, cs) or (ct, cs) in f["chain"]:
                    f["state"] = "partial" if f["chain"] else "lost"
                    f["note"] = f"the chain goes wrong after block {len(f['chain'])}"
                    f["where"] = f"the chain goes wrong after block {len(f['chain'])}"
                    break
                c = code(ct, cs)
                if c not in _SALVAGE_KEEP:
                    f["state"] = "partial" if f["chain"] else "lost"
                    f["note"] = (f"block {len(f['chain']) + 1} (track {ct} sector {cs}) didn't read: "
                                 f"{health._sector_problem(c)}")
                    f["where"] = f"{ct}/{cs}: {_short_problem(c)}"
                    break
                doubtful += c == 0x05
                f["chain"].append((ct, cs))
                ct, cs = sector(ct, cs)[0], sector(ct, cs)[1]
            else:
                if doubtful:
                    f["state"] = "doubtful"
                    f["where"] = f"{doubtful} block{'s' if doubtful != 1 else ''} with a wrong checksum"
                    f["note"] = (f"{doubtful} block{'s' if doubtful != 1 else ''} kept with a wrong checksum: "
                                 f"some bytes may be wrong")
            out["files"].append(f)
        t, s = blk[0], blk[1]
    return out


def file_data(image, chain):
    """A file's bytes from its chain: 254 per block, the last block up to the index its link's
    sector byte gives."""
    out = bytearray()
    for n, (t, s) in enumerate(chain):
        o = d64._blk(t, s) * 256
        blk = image[o:o + 256]
        out += blk[2:] if n < len(chain) - 1 or blk[0] else blk[2:max(blk[1], 1) + 1]
    return bytes(out)


def describe_files(rep):
    """(summary, [lines]) for salvage_files' result: grouped by result, problems first, block
    counts aligned, each problem said once (Antti, 2026-12-09: "the info is good, layout
    could be better")."""
    if rep["directory"] == "unread":
        return "The directory didn't read, so there's no file list.", []
    states = ("whole", "doubtful", "partial", "lost")
    count = {k: sum(1 for f in rep["files"] if f["state"] == k) for k in states}
    summary = "Files: " + ", ".join(f"{count[k]} {k}" for k in states if count[k]) + "." \
        if rep["files"] else "Files: none listed."
    if rep["directory"] == "partial":
        summary += " Part of the directory didn't read: files listed there are missing."
    heads = {"lost": "Lost (the first block didn't read):", "partial": "Partial (read up to a block that didn't):",
             "doubtful": "Doubtful (every block there, some with a wrong checksum: some bytes may be wrong):",
             "whole": "Whole:"}
    width = max((len(f["name"]) for f in rep["files"]), default=0)
    lines = []
    for k in ("lost", "partial", "doubtful", "whole"):
        group = [f for f in rep["files"] if f["state"] == k]
        if not group:
            continue
        lines += ([""] if lines else []) + [heads[k]]
        for f in group:
            n, got = f["blocks"], len(f["chain"])
            size = (f"{got:>3} of {n}" if k == "partial" else f"{n:>3}") + f" block{'s' if n != 1 else ''}"
            line = f"  {f['name']:{width}}  {f['type']}  {size}"
            if f.get("where"):
                line += f"   {f['where']}"
            lines.append(line.rstrip())
    return summary, lines


def error_codes(image):
    """{track: [code per sector]} from a .d64's error table (Salvage's, Check health's or
    another tool's), or None for an image without one."""
    if len(image) not in (175531, 197376):
        return None
    tracks = 40 if len(image) == 197376 else 35
    errs = image[sum(d64.SECTORS_PER_TRACK[:tracks]) * 256:]
    return {t: list(errs[d64._blk(t, 0):d64._blk(t, 0) + d64.SECTORS_PER_TRACK[t - 1]])
            for t in range(1, tracks + 1)}


def image_map(image):
    """The track map and the per-file report for an image with an error table, as [(text,
    bad)] pieces for a Text widget (the left pane's image window, on demand: Antti,
    2026-12-09); None without a table. Blank means a sector no read reached (Salvage
    cancelled, a pulled disk)."""
    codes = error_codes(image)
    if codes is None:
        return None
    out = [(health.MAP_LEGEND + "\n", False)]
    if any(0 in c for c in codes.values()):
        out.append(("  blank not read\n", False))
    out.append(("\n", False))
    for t, c in codes.items():
        out += health.map_row(t, c)
    fsum, flines = describe_files(salvage_files(image))
    out.append((f"\n{fsum}\n" + ("\n" + "\n".join(flines) + "\n" if flines else ""), False))
    return out


def save_whole_files(rep, image, folder):
    """Write the whole files (PRG, SEQ, USR) into folder, named as cbmread names them
    (lower case, the type as extension). Returns the paths written."""
    os.makedirs(folder, exist_ok=True)
    written = []
    for f in rep["files"]:
        if f["state"] != "whole" or f["type"] not in ("PRG", "SEQ", "USR"):
            continue
        base = re.sub(r'[/\\:*?"<>|]', '_', f["name"].lower()) or "unnamed"
        path = os.path.join(folder, base + common.TYPE_EXT[f["type"]])
        n = 2
        while path in written or os.path.exists(path):
            path = os.path.join(folder, f"{base}-{n}{common.TYPE_EXT[f['type']]}")
            n += 1
        with open(path, "wb") as g:
            g.write(file_data(image, f["chain"]))
        written.append(path)
    return written


def describe_salvage(res):
    """(summary, [per-track lines]) for salvage_disk's result."""
    if res.get("error"):
        return f"Not started: {res['error']}.", []
    last = 40 if len(res["image"]) > 175531 else 35
    ok = sum(1 for t in range(1, last + 1) for c in res["tracks"].get(t, []) if c == 0x01)
    sums = sum(1 for t in range(1, last + 1) for c in res["tracks"].get(t, []) if c == 0x05)
    want = sum(d64.SECTORS_PER_TRACK[:last])
    lines = []
    for t in range(1, last + 1):
        if t not in res["tracks"]:
            continue
        codes = res["tracks"][t]
        if all(c == 0x01 for c in codes):
            continue
        if t == res.get("moved"):
            n = sum(1 for c in codes if c not in _SALVAGE_KEEP)
            lines.append(f"Track {t:2}: the disk was taken out or moved during this track; "
                         f"{n} sector{'s' if n != 1 else ''} not read")
            continue
        if not any(c in _SALVAGE_KEEP for c in codes):
            lines.append(f"Track {t:2}: nothing read ({health._sector_problem(codes[0])})")
            continue
        kinds = {}
        for sec, c in enumerate(codes):
            if c != 0x01:
                kinds.setdefault("kept, checksum wrong" if c == 0x05 else health._sector_problem(c), []).append(str(sec))
        lines.append(f"Track {t:2}: " + "; ".join(f"sector{'s' if len(v) > 1 else ''} {', '.join(v)}: {k}"
                                                 for k, v in kinds.items()))
    if res["cancelled"]:
        head = f"Cancelled after {len(res['tracks'])} tracks."
    elif res["lost"]:
        head = f"Drive {cbm.DRIVE} stopped answering at track {res['lost']}: switch it off and on again."
    elif res.get("moved"):
        head = (f"Stopped at track {res['moved']}: the disk was taken out or moved. What was read "
                f"before that is kept.")
    else:
        head = ""
    summary = (head + " " if head else "") + f"Read {ok} of {want} sectors" + (
        f", and kept {sums} more whose checksum was wrong (some of their bytes may be wrong)" if sums else "") + "."
    if not ok and not sums:
        summary += " Nothing on the disk could be read."
    return summary, lines


# Salvage's raw GCR captures of the sectors that didn't read cleanly, one JSON per run, for
# later analysis and repair (OPEN.md "Salvage, next steps").
SALVAGE_RAW_DIR = os.path.expanduser("~/Library/Application Support/Diskmasher/salvage-raw")
