"""Disk → Check health: every track read once, without retries, and the verdict."""
import os
import tempfile

from dm import cbm
from dm import common
from dm import d64


# --- Disk health check ---

HEALTH_TRACK_STALL = 30     # seconds without output from a one-track read: it hangs


def read_track_raw(track, tmp, proc_store=None, home=False, cancel_event=None):
    """One `d64copy -s T -e T -r 0 -E always` read: no retries, so a weak sector shows as
    an error instead of being read on the third try. Returns (codes, data, stalled): one
    error code per sector (1 = OK, 0 = not read, else the controller's job result as in
    _job_error) or None when no image came back; data is the track's bytes or None.
    A whole-disk d64copy read hung on a damaged disk and left a 1541 dead until a power
    cycle (2026-11-30), while one-track reads of the same disk never did: a no-sync track
    gives up in 5–7 s, and a hang after an error clears with a reset.
    home: seek track 18 and `I` after the reset, before reading. After a reset the DOS
    learns the disk ID from the track the head is on; on a disk whose tracks 36–40 hold an
    older format with another ID, a read of 36 left that ID learnt, and the next d64copy
    failed with 29, DISK ID MISMATCH,18,00 (every other track 37–40, 2026-12-01)."""
    path = os.path.join(tmp, f"t{track:02}.d64")
    cbm.reset_and_settle()
    if home:
        cbm.recover_head(bump=False)
    # A Cancel during the reset's 2 s settle: the cancel sequence owns the bus now. Starting
    # d64copy here held the adapter while the cancel's detect ran, which then failed with
    # LIBUSB_ERROR_ACCESS and reported no drive (2026-12-02, Check health on the 1541).
    if cancel_event is not None and cancel_event.is_set():
        return None, None, False
    rc = cbm.stream_cmd(["d64copy", "-s", str(track), "-e", str(track), "-r", "0", "-E", "always",
                     cbm.DRIVE, path], lambda t: None, proc_store, stall_after=HEALTH_TRACK_STALL)
    raw = d64._read_bytes(path) if os.path.exists(path) else b""
    if os.path.exists(path):
        os.remove(path)
    n, first = d64.SECTORS_PER_TRACK[track - 1], d64._blk(track, 0)
    blocks = {174848: 683, 175531: 683, 196608: 768, 197376: 768}.get(len(raw))
    if blocks is None or first + n > blocks:
        return None, None, rc == cbm.STALLED
    data = raw[first * 256:(first + n) * 256]
    if len(raw) > blocks * 256:
        codes = list(raw[blocks * 256 + first:blocks * 256 + first + n])
    else:
        codes = [1] * n     # no error table: d64copy leaves it out when nothing failed
    return codes, data, rc == cbm.STALLED


def check_disk_health(tracks=40, on_track=None, proc_store=None, cancel_event=None):
    """Read every track once, one track at a time, without retries (read_track_raw).
    on_track(track, codes, stalled) is called from this thread after each track. Returns
    {"tracks": {t: codes or None}, "stalls": [t], "lost": None or the track after which
    the drive stopped answering, "cancelled": bool, "image": a .d64 with an error table
    holding whatever was read (40 tracks when tracks 36–40 hold a format, else 35)}.
    After a hang it resets; if detect then finds no drive, it stops (only a power cycle
    helps). Tracks 36–40 are read too (about 30 s more): describe_health tells a 35-track
    disk from a 40-track one or a decayed 40-track format by them. Reading beyond 35
    leaves the head there, and a 35-track disk then answers 74 (CLAUDE.md), so it ends
    with recover_head().

    When no sector reads on track 1, track 18 is read next; nothing there either sets
    "empty" and stops: no disk, or an unformatted one (a 1541 can't tell them apart). Each
    such track costs the DOS's read retries, about 8 s of head movement (Antti, 2026-12-02:
    a check of an empty drive). A damaged disk loses single sectors there (2026-12-02's
    scratched flippy), not both whole tracks."""
    res = {"tracks": {}, "stalls": [], "lost": None, "cancelled": False, "empty": False, "moved": None}
    ref_id = None
    none_read = lambda codes: not codes or not any(c == 1 for c in codes)
    total = sum(d64.SECTORS_PER_TRACK[:40])
    data, errs = bytearray(total * 256), bytearray(total)
    common.log_event(f"--- disk health check on drive {cbm.DRIVE}, tracks 1–{tracks}")
    order = list(range(1, tracks + 1))
    with tempfile.TemporaryDirectory() as tmp:
        while order:
            t = order.pop(0)
            if t in res["tracks"]:          # track 18, read early as the probe
                continue
            if cancel_event is not None and cancel_event.is_set():
                res["cancelled"] = True
                break
            codes, tdata, stalled = read_track_raw(t, tmp, proc_store, home=t > 36, cancel_event=cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                res["cancelled"] = True
                break
            res["tracks"][t] = codes
            if codes is not None:
                first, n = d64._blk(t, 0), d64.SECTORS_PER_TRACK[t - 1]
                data[first * 256:(first + n) * 256] = tdata
                errs[first:first + n] = bytes(codes)
            if stalled:
                res["stalls"].append(t)
            # The disk taken out or swapped (2026-12-08). The change flag can't tell: d64copy's
            # drive code sets it on every run. But d64copy reads track 18 through the DOS after
            # the reset, which leaves the disk ID in $12/$13 (00 00 when that read failed).
            # Tracks 1–35 only: beyond them a leftover 40-track format can carry another ID.
            ident = cbm._drive_mem_read(cbm.DISK_ID, 2, tmp, proc_store, cancel_event) if t <= 35 else None
            if ident and ident != b"\0\0":
                if ref_id is None and not none_read(codes):
                    ref_id = ident
                elif ref_id is not None and ident != ref_id:
                    res["moved"] = (t, "another disk")
            elif ident and ref_id is not None and none_read(codes):
                res["moved"] = (t, "out")
            if res["moved"]:
                del res["tracks"][t]        # not this disk's result: no verdict, no track line
                common.log_event(f"--- health check: {'another disk' if res['moved'][1] != 'out' else 'no disk'}"
                          f" at track {t}, stopped")
                break
            if on_track:
                on_track(t, codes, stalled)
            if t == 1 and none_read(codes) and 18 in order:
                order.remove(18)
                order.insert(0, 18)
            elif t == 18 and list(res["tracks"]) == [1, 18] and none_read(res["tracks"][1]) \
                    and none_read(codes):
                res["empty"] = True
                common.log_event(f"--- health check: nothing reads on tracks 1 and 18, stopped")
                break
            if stalled:
                cbm.reset_and_settle()
                det = cbm._run_bounded(["cbmctrl", "detect"], 10)
                if not det or det[0] != 0 or cbm.DRIVE not in dict(cbm.parse_detect(det[1])):
                    res["lost"] = t
                    common.log_event(f"--- health check: drive {cbm.DRIVE} gone after track {t}")
                    break
    if not res["cancelled"] and not res["lost"]:
        cbm.reset_and_settle()
        if max(res["tracks"], default=0) > 35 and not res["moved"]:
            cbm.recover_head()
    bam = data[d64._blk(18, 0) * 256:d64._blk(18, 0) * 256 + 256]
    res["ext_bam"] = any(bam[0xC0:0xD4]) or any(bam[0xAC:0xC0])     # SpeedDOS or DolphinDOS style
    blocks = total if extra_tracks(res) in ("full", "partial") else sum(d64.SECTORS_PER_TRACK[:35])
    res["image"] = bytes(data[:blocks * 256]) + bytes(errs[:blocks])
    return res


# One character per sector for the track map in the progress windows (Antti, 2026-12-09:
# plain ASCII, good in the normal text colour, bad in red; "c, h and s are easy to remember").
SECTOR_MARKS = {0x01: ".", 0x02: "h", 0x03: "s", 0x04: "d", 0x05: "c", 0x09: "k", 0x0B: "i", 0x00: " "}
# Two lines: about 81 characters of Menlo 10 fit the 680 px progress window (measured).
MAP_LEGEND = ("  . read   h no header   s no sync   d no data block\n"
              "  c checksum wrong   k header checksum wrong   i wrong disk ID   x other")


def map_marks(codes):
    """[(text, bad)] for a run of sector results."""
    pieces = []
    for c in codes:
        mark, bad = SECTOR_MARKS.get(c, "x"), c not in (0x00, 0x01)
        if pieces and pieces[-1][1] == bad:
            pieces[-1] = (pieces[-1][0] + mark, bad)
        else:
            pieces.append((mark, bad))
    return pieces


def map_tail(codes, note=""):
    """The end of a map row: padding to 21 sectors, the count, a note."""
    ok = sum(1 for c in codes if c == 0x01)
    return [(" " * (21 - len(codes)) + f"  {ok:2}/{len(codes)}" + (f"  {note}" if note else "") + "\n", False)]


def map_head(track):
    return [(f"Track {track:2}  ", False)]


def map_row(track, codes, note=""):
    """One track as a row of the map: [(text, bad)] pieces for the progress window, e.g.
    "Track 15  sssss…  0/21". codes None: the read didn't answer. note: said after the count."""
    if codes is None:
        return [(f"Track {track:2}  no answer" + (f"  {note}" if note else "") + "\n", False)]
    return map_head(track) + map_marks(codes) + map_tail(codes, note)


def extra_tracks(res):
    """What tracks 36–40 hold, from check_disk_health's result: None (not read), "none"
    (no sector read: a 35-track disk), "full" (every sector OK: a 40-track disk) or
    "partial" (some read, some not: a 40-track format, decayed or damaged; a 35-track
    format leaves an old one in place, and Erase removes it)."""
    got = [res["tracks"][t] for t in range(36, 41) if t in res["tracks"]]
    if not got:
        return None
    codes = [c for track in got if track for c in track]
    if not any(c == 1 for c in codes):
        return "none"
    return "full" if len(got) == 5 and all(got) and all(c == 1 for c in codes) else "partial"


def _sector_problem(code):
    return "not read" if code == 0 else cbm._job_error(code)


def describe_health(res):
    """(verdict, details): a one-line verdict and per-track lines for check_disk_health's
    result. A sector counts as bad when its code isn't 1, a track when no image came back.
    Tracks 36–40 count only when they hold a format the disk uses (extra_tracks, and the
    BAM's 40-track extension); a leftover older 40-track format is only mentioned."""
    extra = extra_tracks(res)
    # Tracks 36–40 readable, but the BAM has no 40-track extension: a 35-track format over an
    # older 40-track one, which a 35-track format leaves in place (2026-12-01).
    leftover = extra in ("full", "partial") and not res.get("ext_bam", True)
    last = 40 if extra in ("full", "partial") and not leftover else 35
    bad, lines, unread = 0, [], []
    for t in range(1, last + 1):
        if t not in res["tracks"]:
            continue
        codes = res["tracks"][t]
        hang = " (the read hung after this)" if t in res["stalls"] else ""
        if codes is None:
            unread.append(t)
            lines.append(f"Track {t:2}: no answer{hang}")
            continue
        wrong = [(s, c) for s, c in enumerate(codes) if c != 1]
        bad += len(wrong)
        if wrong:
            kinds = {}
            for s, c in wrong:
                kinds.setdefault(_sector_problem(c), []).append(str(s))
            lines.append(f"Track {t:2}: " + "; ".join(
                f"sector{'s' if len(v) > 1 else ''} {', '.join(v)}: {k}" for k, v in kinds.items()) + hang)
        elif hang:
            lines.append(f"Track {t:2}: all OK{hang}")
    done = len(res["tracks"])
    shape = " (a 35-track disk)" if extra == "none" or leftover else \
        " (a 40-track disk)" if extra == "full" else ""
    note = (" Tracks 36–40 still hold " + ("an older" if extra == "full" else "part of an older") +
            " 40-track format that this disk's BAM doesn't use: harmless for the standard DOS; "
            "Erase removes it.") if leftover else ""
    if res.get("empty"):
        return (f"Nothing reads on tracks 1 and 18: no disk in drive {cbm.DRIVE}, or the disk isn't "
                "formatted. Stopped there, to spare the drive. To check an unformatted disk, tick "
                "\"Erase and format first\"."), []
    if res["cancelled"]:
        verdict = f"Cancelled after {done} tracks: {bad} bad sectors so far."
    elif res.get("moved"):
        t, how = res["moved"]
        verdict = (f"Stopped at track {t}: " + ("the disk was taken out (nothing read, and the drive "
                   "couldn't read the directory track either)" if how == "out" else
                   "another disk is in the drive") + f". Not a verdict on the disk; check it again. "
                   f"{bad} bad sectors on the {done} tracks read.")
    elif res["lost"]:
        verdict = (f"Drive {cbm.DRIVE} stopped answering after track {res['lost']}: switch it off and "
                   f"on again. {bad} bad sectors on the {done} tracks read.")
    elif not bad and not unread:
        verdict = (f"Healthy: all {sum(d64.SECTORS_PER_TRACK[:last])} sectors read on the first try{shape}"
                   + (f"; the read hung {len(res['stalls'])} time(s) and recovered." if res["stalls"] else ".")
                   + note)
    else:
        main = [t for t, c in res["tracks"].items() if t <= 35 and (c is None or any(x != 1 for x in c))]
        if extra == "partial" and not main:
            n_ok = sum(1 for t in range(36, 41) for c in (res["tracks"].get(t) or []) if c == 1)
            verdict = (f"Tracks 1–35 healthy: all 683 sectors read on the first try. Tracks 36–40 hold a "
                       f"partly unreadable 40-track format ({n_ok} of 85 sectors read): fine for the "
                       f"standard DOS, which never uses them; Erase removes it, and a 40-track format "
                       f"renews it.")
        else:
            bad_tracks = sorted({t for t, c in res["tracks"].items() if t <= last and
                                 (c is None or any(x != 1 for x in c))})
            verdict = (f"{bad} bad sector{'s' if bad != 1 else ''}"
                       + (f" and {len(unread)} unreadable track{'s' if len(unread) != 1 else ''}" if unread else "")
                       + f" on {len(bad_tracks)} track{'s' if len(bad_tracks) != 1 else ''}"
                       + f" ({_track_ranges(bad_tracks)}). Don't trust this disk with data." + note)
    return verdict, lines


def _track_ranges(ts):
    out, i = [], 0
    while i < len(ts):
        j = i
        while j + 1 < len(ts) and ts[j + 1] == ts[j] + 1:
            j += 1
        out.append(f"{ts[i]}–{ts[j]}" if j > i else str(ts[i]))
        i = j + 1
    return ", ".join(out)
