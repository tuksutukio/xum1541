#!/opt/homebrew/bin/python3.13
"""
diskmasher — CBM disk writing tool
Commander-style split view: filesystem navigator | CBM device directory
"""

import configparser
import glob
import hashlib
import json
import math
import os
import pty
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
from tkinter import font as tkfont

PREFS_FILE = os.path.expanduser("~/.config/diskmasher/prefs.ini")

def _load_prefs():
    cfg = configparser.ConfigParser()
    cfg.read(PREFS_FILE)
    return cfg

def _save_prefs(cfg):
    os.makedirs(os.path.dirname(PREFS_FILE), exist_ok=True)
    with open(PREFS_FILE, "w") as f:
        cfg.write(f)

DRIVE = "8"   # the drive all operations use; changed only by DiskMasher._select_drive
START_DIR = os.path.expanduser("~")


def start_dir(saved):
    """The left pane's first folder: the one it showed last time (prefs [left] folder), or
    if that's gone (per-project folders get wiped, Antti 2026-12-01) its nearest parent
    that still exists, else the home folder."""
    p = os.path.abspath(os.path.expanduser(saved)) if saved else ""
    while p and not os.path.isdir(p):
        parent = os.path.dirname(p)
        p = "" if parent == p else parent
    return p or START_DIR
RELEVANT_EXTENSIONS = {".d64", ".d71", ".d81", ".prg", ".seq", ".usr", ".t64", ".tap", ".crt"}
TYPE_EXT = {"PRG": ".prg", "SEQ": ".seq", "USR": ".usr", "REL": ".rel"}

_HERE = os.path.dirname(os.path.abspath(__file__))
def _find_c1541():
    """Find c1541 from an installed VICE app bundle. Returns (path, env) or (None, {})."""
    for vice_app in sorted(glob.glob("/Applications/VICE*"), reverse=True):
        script = os.path.join(vice_app, "bin", "c1541")
        if os.path.exists(script):
            return script, {}
    return None, {}
_C1541, _C1541_ENV = _find_c1541()
FB_PATHS = {     # also the order of the machine buttons, left to right; All stays last (Antti)
    "C64":       [("FB", os.path.join(_HERE, "fb", "fb64"))],
    "C128":      [("FB", os.path.join(_HERE, "fb", "fb128"))],
    "C16/Plus4": [("FB", os.path.join(_HERE, "fb", "fb16"))],
    "VIC-20": [
        ("FB",      os.path.join(_HERE, "fb", "fb")),
        ("FB20",    os.path.join(_HERE, "fb", "fb20")),
        ("FB20-3K", os.path.join(_HERE, "fb", "fb20-3k")),
        ("FB20-8K", os.path.join(_HERE, "fb", "fb20-8k")),
        ("FB20-MC", os.path.join(_HERE, "fb", "fb20-mc")),
    ],
    "All": [
        ("FB",      os.path.join(_HERE, "fb", "fb")),
        ("FB16",    os.path.join(_HERE, "fb", "fb16")),
        ("FB20",    os.path.join(_HERE, "fb", "fb20")),
        ("FB20-3K", os.path.join(_HERE, "fb", "fb20-3k")),
        ("FB20-8K", os.path.join(_HERE, "fb", "fb20-8k")),
        ("FB20-MC", os.path.join(_HERE, "fb", "fb20-mc")),
        ("FB64",    os.path.join(_HERE, "fb", "fb64")),
        ("FB128",   os.path.join(_HERE, "fb", "fb128")),
    ],
}

IMAGE_FORMATS = {
    174848: ("35-track d64",            ".d64", False, False),  # label, ext, is_40track, is_d71
    175531: ("35-track d64 +errorbytes",".d64", False, False),  # 174848 + 683 error bytes
    196608: ("40-track d64",            ".d64", True,  False),
    197376: ("40-track d64 +errorbytes",".d64", True,  False),  # 196608 + 768 error bytes
    349696: ("d71 two-sided",           ".d71", False, True),
    351062: ("d71 +errorbytes",         ".d71", False, True),   # 349696 + 1366 error bytes
    819200: ("d81 (1581)",              ".d81", False, False),
}

# --- Drive command log ---
# Every opencbm command goes into ~/Library/Logs/diskmasher.log with its duration, how it
# ended and its last output lines, to catch intermittent faults (2026-11-25: a track-36
# read that sometimes hung for 30 s and couldn't be reproduced from the command line).

LOG_FILE  = os.path.expanduser("~/Library/Logs/diskmasher.log")
_log_lock = threading.Lock()


def log_event(text):
    """Append one timestamped line; never raises. Rotates to .1 past 1 MB."""
    try:
        with _log_lock:
            os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 1_000_000:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            with open(LOG_FILE, "a") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text.rstrip() + "\n")
    except Exception:
        pass


# The last error a command reported, for the status bar's raw view (Antti, 2026-12-03: a
# click on an error in the status bar shows what the drive, opencbm or the xum1541 said).
LAST_RAW_ERROR = None       # {"time": monotonic, "text": "cbmctrl dir 8: 29, disk id mismatch,18,01"}
_RAW_ERROR_LINE = re.compile(r"^\s*([2-7]\d), ?\w|\[Fatal\]|USB error|LIBUSB_ERROR|\berror\b", re.I)


def raw_error_line(lines, outcome):
    """The line of a command's output that tells what went wrong, or None: a DOS error
    (codes 20–79), an opencbm [Fatal], a USB error; else the last line of a failed run."""
    hits = [l for l in lines if _RAW_ERROR_LINE.search(l) and not l.lower().startswith("00,")]
    if hits:
        return hits[-1]
    failed = not str(outcome).startswith("exit 0")
    return (lines[-1] if lines else str(outcome)) if failed else None


def log_cmd(cmd, started, outcome, output=""):
    """Log a finished command: duration, outcome (exit code, 'HUNG', 'stopped'…), last lines."""
    global LAST_RAW_ERROR
    lines = [l.strip() for l in (output or "").replace("\r", "\n").splitlines() if l.strip()]
    err = raw_error_line(lines, outcome)
    if err:
        name = " ".join(map(str, cmd[:3])) if cmd else "?"
        LAST_RAW_ERROR = {"time": time.monotonic(), "text": f"{name}: {err}"}
    tail  = " | ".join(lines[-3:])
    log_event(f"{' '.join(map(str, cmd))}  [{time.monotonic() - started:.1f}s, {outcome}]"
              + (f"  {tail}" if tail else ""))


# --- Version (the scheme of ivt's ivt_version.py, Antti 2026-10-21; for Diskmasher 2026-12-01) ---

VERSION = "0.1"     # major.minor by hand: the minor up for a new feature, 1.0 when Antti says so
# What the running program is made of: a commit touching any of these changes the version.
PROGRAM_FILES = ["diskmasher.py", "drive", "fb"]


def _git(root, *args):
    try:
        r = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def program_version(root=_HERE, files=PROGRAM_FILES):
    """{"version", "commit", "changes", "time", "text"}, e.g. text "0.1.29895123 (c9ebac1)":
    VERSION, then the minutes since 1970 (UTC) at the last commit that changed the program
    files (sortable; a commit of docs or tests leaves it alone; read from git at start, as a
    commit can't hold its own id), then that commit's short id, with "+changes" when the
    program files differ from it. Relies on main's history never being rewritten (no rebase
    or force-push). Everything "unknown" outside a git checkout or without git."""
    out = _git(root, "log", "-1", "--first-parent", "--format=%ct %h", "--", *files)
    if not out:
        return {"version": "unknown", "commit": "unknown", "changes": False, "time": None,
                "text": "unknown"}
    ct, commit = out.split()
    changes = bool(_git(root, "status", "--porcelain", "--", *files))
    version = f"{VERSION}.{int(ct) // 60}"
    return {"version": version, "commit": commit, "changes": changes,
            "time": time.strftime("%d.%m.%Y %H:%M", time.localtime(int(ct))),
            "text": f"{version} ({commit}{'+changes' if changes else ''})"}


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


def reset_and_settle():
    """`cbmctrl reset` + 2 s for the drive to re-initialise. Run before every d64copy:
    right after a cbmread/cbmwrite, d64copy can stall (tested 2026-11-25 on a 1571: a
    track-36 read hung every time, and a full 40-track read stalled at track 31 and left
    the drive unresponsive until a power cycle). A reset first fixed it. Also re-arms
    cbm_dir's 74 recovery (_NO_DISK): what follows may leave the head on a blank track."""
    _run_bounded(["cbmctrl", "reset"], 5)
    _NO_DISK.clear()
    time.sleep(2)


def after_d64copy(cancel_event=None):
    """reset_and_settle() after every d64copy, unless the run was cancelled (then the cancel
    sequence owns the bus and resets it itself). d64copy's fast-transfer code can leave a
    1571 at 2 MHz under its 1541-mode DOS (VIA 1 $1801 bit 5, PA5, the 1/2 MHz select, stays
    set: drive-1571-service-manual-1986 p.6 memory map and p.32 schematic); the DOS then
    reads fine but every file write fails with 74,DRIVE NOT READY,18,00 (controller job
    result $0F) until a reset. Seen twice on drive 8, 2026-11-25; a reset fixed it both times."""
    if cancel_event is None or not cancel_event.is_set():
        reset_and_settle()


STALL_AFTER = 45        # seconds without any output from a tool: it has stalled
STALLED = -900          # stream_cmd's return code when it stopped a silent tool
STALL_COUNT = 0         # stalls seen this session (the app reports them per operation)
STALL_HOOK = None       # set by the app: called (from a worker thread) with a retry message


def stream_cmd(cmd, on_text, proc_store=None, cwd=None, stall_after=None):
    """Run cmd under a pty (opencbm tools buffer their progress output on a pipe) and call
    on_text(chunk) from this thread as output arrives. Returns the exit code, or STALLED
    when the tool printed nothing for STALL_AFTER seconds and was stopped (_stop_proc:
    SIGTERM first). Normal gaps are a few seconds; two full d64copy reads stalled outright
    on 2026-11-26. A slow tool that still prints is left alone.
    Call from a worker thread; proc_store[0] holds the process while it runs."""
    import select as _select
    global STALL_COUNT
    stall_after = STALL_AFTER if stall_after is None else stall_after
    started, tail = time.monotonic(), []
    def _on(t):
        tail.append(t)
        del tail[:-20]
        on_text(t)
    master_fd, slave_fd = pty.openpty()
    try:
        proc = subprocess.Popen(cmd, stdout=slave_fd, stderr=slave_fd,
                                stdin=subprocess.DEVNULL, close_fds=True, cwd=cwd)
    finally:
        os.close(slave_fd)
    if proc_store is not None:
        proc_store[0] = proc
    stalled, last = False, time.monotonic()
    try:
        while True:
            try:
                r, _, _ = _select.select([master_fd], [], [], 1.0)
                if r:
                    chunk = os.read(master_fd, 4096)
                    if not chunk:
                        break
                    last = time.monotonic()
                    _on(chunk.decode("utf-8", errors="replace")
                        .replace("\r\n", "\n").replace("\r", "\n"))
                elif proc.poll() is not None:
                    break
                elif stall_after and time.monotonic() - last > stall_after:
                    stalled = True
                    STALL_COUNT += 1
                    log_event(f"--- stalled: no output for {stall_after} s from "
                              f"{' '.join(map(str, cmd))}; stopping it")
                    _on(f"\nNo progress for {stall_after} s: stopped.\n")
                    _stop_proc(proc)
                    break
            except OSError:
                break
        proc.wait()
        log_cmd(cmd, started, "STALLED" if stalled else f"exit {proc.returncode}", "".join(tail))
        return STALLED if stalled else proc.returncode
    finally:
        if proc_store is not None:
            proc_store[0] = None
        try:
            os.close(master_fd)
        except OSError:
            pass


def stream_retrying(cmd, on_text, proc_store=None, cancel_event=None, cwd=None,
                    before_retry=None):
    """stream_cmd, and once more after a reset if it stalled (not after a Cancel). For
    commands that are safe to repeat: full reads, image writes, formats, file reads
    (before_retry deletes a half-read file). Never for cbmwrite (a half-written file on
    the disk). Every retry is visible (Antti, 2026-11-26): in the tool's output stream
    (progress windows), through STALL_HOOK (the status bar), and in the log."""
    rc = stream_cmd(cmd, on_text, proc_store, cwd)
    if rc != STALLED or (cancel_event is not None and cancel_event.is_set()):
        return rc
    msg = (f"{os.path.basename(str(cmd[0]))} made no progress for {STALL_AFTER} s and was "
           "stopped. Resetting the drive and trying again (attempt 2 of 2)…")
    log_event(f"--- retry after a stall: {' '.join(map(str, cmd))}")
    on_text("\n" + msg + "\n")
    if STALL_HOOK:
        STALL_HOOK(msg)
    reset_and_settle()
    if cancel_event is not None and cancel_event.is_set():
        return rc
    if before_retry:
        before_retry()
    rc = stream_cmd(cmd, on_text, proc_store, cwd)
    if rc == STALLED:
        on_text("\nIt stalled again: giving up.\n")
    return rc


_D64COPY_PROGRESS = re.compile(r'(\d+):\s*\S*\s+(\d+)%\s+(\d+)/(\d+)')


def blocks_copied(text, tracks):
    """(copied, expected) from d64copy's 'N blocks copied.'; copied None if absent.
    Fewer than expected means sectors d64copy gave up on ('giving up...', still exit 0);
    they are marked in the image's error table."""
    m = None
    for m in re.finditer(r'(\d+) blocks copied', text or ""):
        pass
    return (int(m.group(1)) if m else None), sum(SECTORS_PER_TRACK[:tracks])


def read_disk_to_file(path, tracks, on_progress=None, proc_store=None, cancel_event=None,
                      stats=None):
    """Read the whole disk with d64copy (35 or 40 tracks) into `path`.
    on_progress(track, fraction) is called from this thread. Returns None when the read is
    complete, else an error string. d64copy creates the file at full size before reading,
    so completeness is judged from its output ('N blocks copied.') and exit code.
    If `stats` is a dict, it gets 'copied' and 'expected' block counts."""
    cmd = ["d64copy"] + (["--end-track", "40"] if tracks == 40 else []) + [DRIVE, path]
    out = []
    def _text(t):
        out.append(t)
        if on_progress:
            m = None
            for m in _D64COPY_PROGRESS.finditer(t):
                pass
            if m:
                on_progress(int(m.group(1)), int(m.group(3)) / max(1, int(m.group(4))))
    reset_and_settle()
    if cancel_event is not None and cancel_event.is_set():
        return "cancelled"      # nothing registered in proc_store yet: don't start d64copy
    try:
        rc = stream_retrying(cmd, _text, proc_store, cancel_event)
    except OSError as e:
        return str(e)
    after_d64copy(cancel_event)
    text = "".join(out)
    size = os.path.getsize(path) if os.path.exists(path) else 0
    copied, expected = blocks_copied(text, tracks)
    if stats is not None:
        stats.update(copied=copied, expected=expected)
    if rc == 0 and size in IMAGE_FORMATS and copied is not None:
        return None
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return lines[-1] if lines else f"d64copy exit code {rc}"


def write_image_to_disk(path, on_progress=None, proc_store=None, cancel_event=None):
    """Write a 35-track .d64 to the disk in DRIVE with d64copy, with progress like
    read_disk_to_file. Returns None when all 683 blocks were written, else an error string
    (d64copy exits 0 even after a [Fatal], so its output decides)."""
    out = []

    def _text(t):
        out.append(t)
        if on_progress:
            m = None
            for m in _D64COPY_PROGRESS.finditer(t):
                pass
            if m:
                on_progress(int(m.group(1)), int(m.group(3)) / max(1, int(m.group(4))))
    reset_and_settle()
    if cancel_event is not None and cancel_event.is_set():
        return "cancelled"
    try:
        rc = stream_retrying(["d64copy", path, DRIVE], _text, proc_store, cancel_event)
    except OSError as e:
        return str(e)
    after_d64copy(cancel_event)
    text = "".join(out)
    copied, expected = blocks_copied(text, 35)
    if rc == 0 and "[Fatal]" not in text and copied == expected:
        return None
    if copied is not None and copied != expected:
        return f"only {copied} of {expected} blocks were written"
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return lines[-1] if lines else f"d64copy exit code {rc}"


def format_disk(name, disk_id, proc_store=None, cancel_event=None, tracks=35):
    """cbmforng with this name and ID, as Write image's pre-format does; tracks=40 adds -x
    (40 tracks, SpeedDOS-style extended BAM). Returns None or an error string."""
    reset_and_settle()
    if cancel_event is not None and cancel_event.is_set():
        return "cancelled"
    out = []
    try:
        rc = stream_retrying(["cbmforng"] + (["-x"] if tracks == 40 else []) +
                             ["-r", "2", DRIVE, f"{name},{disk_id}"], out.append,
                             proc_store, cancel_event)
    except OSError as e:
        return str(e)
    text = "".join(out)
    if rc == 0 and "[Fatal]" not in text:
        return format_check(name)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return lines[-1] if lines else f"cbmforng exit code {rc}"


# --- Disk change detection (2026-12-03) ---
# The 1541 DOS latches every change of the write-protect sensor in WPSW ($1C), keeps the
# sensor's last state in LWPT ($1E, bit 4) and clears $1C when it reads the BAM (ROM END
# routine $F99C; c64-inside-commodore-dos p.219, p.281). Measured on Antti's 1541
# (HARDWARE-TESTS.md 2026-12-03): every insertion and every removal flips the sensor at least
# once, write-protected disks included; an empty drive and a seated write-enabled disk both
# read 1; the lever isn't sensed, and in from out can't be told by the sensor. So no
# automatic read: an empty drive makes the DOS retry with head movement (Antti, 2026-12-03:
# "auto-refresh after removal causes head-banging"); a dialog asks first. 1541 and 1570 only
# for now: the 1571's own mode and other drives may keep these elsewhere (OPEN.md).
DISK_WATCH_EVERY = 1000         # ms between polls (Antti, 2026-12-03: 1 s; the drive latches changes anyway)
DISK_WATCH_FAILS = 3            # failed reads in a row before the watch pauses (drive or adapter gone)
DISK_WATCH_MODELS = ("1540 or 1541", "1541", "1570")
WPSW = 0x1C                     # the 1541 DOS's disk-change flag
DISK_ID = 0x12                  # the disk ID the DOS learnt from the BAM (00 00 after a reset)


def read_disk_flags(drive=None):
    """(WPSW, LWPT) from the drive, or None. One quiet M-R of 3 bytes, no motor."""
    drive = drive or DRIVE
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "flags.bin")
        r = _run_bounded(["cbmctrl", "download", drive, "0x1c", "3", path], 5, quiet=True)
        if r is None or r[0] != 0 or not os.path.exists(path):
            return None
        b = _read_bytes(path)
    return (b[0], b[2] & 0x10) if len(b) == 3 else None


def clear_disk_flag(drive=None):
    """WPSW back to 0 after a refresh that found no readable disk: the DOS couldn't read a
    BAM, so it didn't, and the flag would stay 1, hiding the next insertion. Safe then: with
    no readable disk there's no BAM the DOS should re-read, and the next insertion sets it
    again. One byte written to drive RAM."""
    drive = drive or DRIVE
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "zero.bin")
        with open(path, "wb") as f:
            f.write(b"\x00")
        _run_bounded(["cbmctrl", "upload", drive, "0x1c", path], 5, quiet=True)


def duration_text(seconds):
    """A duration as minutes and seconds, "16 min 18 s" (Antti, 2026-12-03: no decimal
    minutes; in Finland, and Europe generally, only seconds take fractions)."""
    seconds = int(round(seconds))
    m, s = divmod(seconds, 60)
    return f"{m} min {s} s" if m else f"{s} s"


def status_gist(text):
    """The first clause of a message, for the status bar (Antti, 2026-12-03: long texts ran
    under the busy dot; the full text stays in the dialog or progress window)."""
    first = re.split(r"[,.;:]\s", text.strip(), maxsplit=1)[0].rstrip(".")
    return first


def format_check(name):
    """None when the disk lists under `name` after a format, else what to say. cbmforng's
    exit code isn't enough: on an empty drive it exited 0, printed `00, OK,00,00` and
    claimed a format (2026-12-02, 1541). A reset first, so the DOS reads the new BAM."""
    reset_and_settle()
    raw = cbm_dir(DRIVE)
    got = None if raw.startswith("Error") or dir_drive_error(raw) else parse_cbm_dir(raw)[0]
    if got is not None and got.strip().lower() == name.strip().lower():
        return None
    return (f"the formatter reported success, but drive {DRIVE} " +
            (f'lists the disk as "{cbm_display(got)}"' if got else "shows no readable disk") +
            " afterwards. Is there a write-enabled disk in the drive, with the lever closed?")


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
    if _C1541 is None:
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
        cmd = [_C1541, "-format", "rebuild,00", "d64", build, "-attach", build]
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
            r = subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, **_C1541_ENV},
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


def probe_disk(proc_store=None, cancel_event=None, track18=True):
    """The disk check (_probe_disk), then a reset: it runs d64copy (see after_d64copy)."""
    res = _probe_disk(proc_store, cancel_event, track18)
    after_d64copy(cancel_event)
    return res


def _probe_disk(proc_store=None, cancel_event=None, track18=True):
    """Quick read-only look at the disk in the drive (about 3 s per track on a 1571).

    Reads track 18 (BAM: name, double-sided flag, extended BAM) and track 36 (is the disk
    formatted beyond 35 tracks, and does that area hold data?). Returns a dict with error,
    double_sided, ext_bam, disk_name, t36_checked (False if the track-36 read timed out),
    t36_ok (sectors of 17 that read OK), t36_readable (all 17 OK: formatted and sound),
    t36_partial (some but not all: formatted once, now damaged; seen 2026-11-25 on a
    decayed 40-track disk, 8 of 17 OK, the rest checksum errors), t36_data. On a never-formatted track 36
    d64copy gives up quickly (whole check about 7 s on a 1571, 2026-11-25); the 30 s
    watchdog is only a safety net."""
    res = {"error": None, "double_sided": False, "ext_bam": None, "disk_name": "",
           "t36_readable": False, "t36_partial": False, "t36_ok": 0,
           "t36_data": False, "t36_checked": False}
    log_event(f"--- disk check on drive {DRIVE}")
    reset_and_settle()
    if cancel_event is not None and cancel_event.is_set():
        res["error"] = "cancelled"
        return res
    with tempfile.TemporaryDirectory() as tmp:
        if track18:
            p18 = os.path.join(tmp, "t18.d64")
            r = _run_bounded(["d64copy", "-s", "18", "-e", "18", DRIVE, p18], 30, proc_store)
            if cancel_event is not None and cancel_event.is_set():
                res["error"] = "cancelled"
                return res
            data = _read_bytes(p18) if os.path.exists(p18) else b""
            if r is None or r[0] != 0 or len(data) not in IMAGE_FORMATS or \
                    not re.search(r'\d+ blocks copied', r[1]):
                res["error"] = "could not read the directory track (18)"
                return res
            bam = data[_blk(18, 0) * 256:_blk(18, 0) * 256 + 256]
            res["double_sided"] = bam[3] == 0x80
            res["disk_name"] = bam[0x90:0xA0].rstrip(b"\xa0").decode("latin-1")
            res["ext_bam"] = ("SpeedDOS-style" if any(bam[0xC0:0xD4]) else
                              "DolphinDOS-style" if any(bam[0xAC:0xC0]) else None)
        p36 = os.path.join(tmp, "t36.d64")
        r = _run_bounded(["d64copy", "-s", "36", "-e", "36", "-r", "0", DRIVE, p36], 30, proc_store)
        if cancel_event is not None and cancel_event.is_set():
            res["error"] = "cancelled"
            return res
        if r is None:
            # The watchdog stopped d64copy. Don't guess "35 tracks" from that: callers
            # must tell the user the check failed (t36_checked stays False).
            reset_and_settle()
            return res
        res["t36_checked"] = True
        data = _read_bytes(p36) if os.path.exists(p36) else b""
        if len(data) == 196608 and r[0] == 0 and re.search(r'\d+ blocks copied', r[1]):
            # No error table: d64copy left it out because nothing failed (seen on full
            # reads; single-track reads have so far always included one).
            res["t36_readable"], res["t36_ok"] = True, 17
            b = data[_blk(36, 0) * 256:_blk(37, 0) * 256]
            res["t36_data"] = any(any(b[i:i + 256]) and not (b[i] == 0x4B and not any(
                x != 1 for x in b[i + 1:i + 256])) for i in range(0, len(b), 256))
        elif len(data) == 197376:                    # 40 tracks + error bytes
            codes = [data[196608 + _blk(36, s)] for s in range(17)]
            res["t36_ok"] = sum(1 for c in codes if c == 1)
            res["t36_readable"] = res["t36_ok"] == 17
            res["t36_partial"] = 0 < res["t36_ok"] < 17
            for s in range(17):
                if codes[s] != 1:
                    continue
                b = data[_blk(36, s) * 256:_blk(36, s) * 256 + 256]
                if any(b) and not (b[0] == 0x4B and not any(x != 1 for x in b[1:])):
                    res["t36_data"] = True
    log_event(f"--- disk check result: {res}")
    return res


# Drive code from drive/erase.s (built with cl65 -t none --start-addr 0x500); keep the two in
# step. Run as an execute job ($E0) from buffer 2, it overwrites one whole track with
# sync-free bytes and reports $01 OK or $08 write protected in job slot $02.
# The ROM code our drive routines rely on: the job exit at $F969 (erase.s and salv.s) and
# SYNC at $F556 (the routine salv.s's own wait copies). Checked before any of our code is
# uploaded (Antti, 2026-12-02: check the drive's ROM before running 6502 code in it): the
# bytes read from the drive must have these SHA-256 sums. Sums, not the bytes themselves:
# the ROM is Commodore's, and this repo is public. The same in all six ROMs VICE 3.9 ships
# for the 1540, 1541 (325302-01 + 901229-05, also read off Antti's drive), 1541-II
# (251968-03), 1570 (315090-01) and 1571 (310654-05, 318047-01).
ROM_ENTRIES = {0xF556: (24, "29244185145e0a94f462f045c92d368f9265b3dc0831549d2105e8a0501b0843"),
               0xF969: (16, "0d17a01dee9c18ccf0675f8a95661593dab9988cd945d88480ac437ec2477fd2")}


def drive_rom_problem(tmp, proc_store=None, cancel_event=None):
    """None when the drive's ROM holds what our drive code relies on (ROM_ENTRIES), else why
    not. A few dozen bytes read with M-R, a fraction of a second."""
    for addr, (count, digest) in ROM_ENTRIES.items():
        got = _drive_mem_read(addr, count, tmp, proc_store, cancel_event)
        if got is None:
            return f"drive {DRIVE} didn't answer a ROM read"
        if hashlib.sha256(got).hexdigest() != digest:
            return (f"drive {DRIVE}'s ROM differs from the 1541/1571 ROMs our drive code was written "
                    f"for (at ${addr:04X}); nothing was run in the drive")
    return None


ERASE_CODE = bytes.fromhex(
    "ad001c2910d005a9084c69f9a9558d011ca9ff8d031cad0c1c291f09c08d0c1c"
    "a220a000a95550feb88d011cc8d0f7cad0f450feb8ad0c1c09e08d0c1ca9008d"
    "031ca9014c69f9")
_JOB2, _HDR2, _BUF2 = 0x0002, 0x000A, 0x0500     # job slot, header table, buffer #2


def _drive_mem_write(addr, data, tmp, proc_store=None, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        return False      # the cancel sequence owns the bus now
    path = os.path.join(tmp, "upload.bin")
    with open(path, "wb") as f:
        f.write(data)
    r = _run_bounded(["cbmctrl", "upload", DRIVE, hex(addr), path], 10, proc_store)
    return r is not None and r[0] == 0


def _drive_mem_read(addr, count, tmp, proc_store=None, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        return None
    path = os.path.join(tmp, "download.bin")
    if os.path.exists(path):
        os.remove(path)
    r = _run_bounded(["cbmctrl", "download", DRIVE, hex(addr), str(count), path], 10,
                     proc_store)
    if r is None or r[0] != 0 or not os.path.exists(path):
        return None
    data = _read_bytes(path)
    return data if len(data) == count else None


def _drive_job(code, tmp, proc_store=None, cancel_event=None, timeout=20):
    """Put a job in slot 2 and wait for the controller to finish it. Returns the result
    byte ($01 = OK), or None if the drive didn't answer or the job didn't finish."""
    if not _drive_mem_write(_JOB2, bytes([code]), tmp, proc_store, cancel_event):
        return None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        b = _drive_mem_read(_JOB2, 1, tmp, proc_store, cancel_event)
        if b is None:
            return None
        if b[0] < 0x80:
            return b[0]
        if cancel_event is not None and cancel_event.is_set():
            return None
        time.sleep(0.1)
    return None


def recover_head(bump=True):
    """Get the drive out of 74,DRIVE NOT READY caused by where the head is, not by the disk.

    After a reset or disk change the DOS checks the drive by reading one sector header on
    whatever track the head is on (1541 ROM LC63D → LD00E, a seek job). If that track is
    unreadable (erased, unformatted, beyond track 35 on a 35-track disk, or the head lost
    between tracks) it sets its not-ready flag and answers 74 to everything until an `I`
    or a disk change, even once the head is back on a good track (found 2026-11-25 after a
    cancelled erase left the head on a blank track 12; a seek to 18 alone didn't help, `I`
    did). So: bump (head to track 1, position known), seek track 18, `I`. Returns the
    drive status text. Uses job slot 2 only; writes nothing to the disk."""
    with tempfile.TemporaryDirectory() as tmp:
        if bump and _drive_mem_write(_HDR2, bytes([1, 0]), tmp):
            _drive_job(0xC0, tmp)
        if _drive_mem_write(_HDR2, bytes([18, 0]), tmp):
            _drive_job(0xB0, tmp)
    _run_bounded(["cbmctrl", "command", DRIVE, "I"], 10)
    return drive_status()[1]


def erase_tracks(tracks, on_progress=None, proc_store=None, cancel_event=None):
    """Erase the given tracks (1–40) by writing sync-free bytes over each one, so the drive
    reads them as never formatted. Bumps the head first, so the controller knows where it
    is whatever is (or isn't) on the disk. Returns (ok, message).

    A 1571 is put in 1541 mode first (U0>M0, drive-1571-users-guide-1985 p.13): the drive
    code relies on the 1541-mode ROM's job exit at $F969."""
    log_event(f"--- erase tracks {tracks[0]}–{tracks[-1]} on drive {DRIVE}")
    reset_and_settle()
    if cancel_event is not None and cancel_event.is_set():
        return False, "cancelled"
    det = _run_bounded(["cbmctrl", "detect"], 10)
    model = dict(parse_detect(det[1])).get(DRIVE, "") if det and det[0] == 0 else ""
    if not model:
        return False, f"drive {DRIVE} does not answer"
    if not re.search(r'\b15(41|70|71)\b', model):
        return False, f"erasing is only implemented for 1541/1570/1571 drives, not {model}"
    if model.startswith(("1570", "1571")):
        _run_bounded(["cbmctrl", "command", DRIVE, "U0>M0"], 10)
        drive_status()
    with tempfile.TemporaryDirectory() as tmp:
        if cancel_event is not None and cancel_event.is_set():
            return False, "cancelled"
        rom = drive_rom_problem(tmp, proc_store, cancel_event)
        if rom:
            return False, rom
        if not _drive_mem_write(_BUF2, ERASE_CODE, tmp, proc_store, cancel_event) or \
                _drive_mem_read(_BUF2, len(ERASE_CODE), tmp, proc_store, cancel_event) != ERASE_CODE:
            return False, "could not load the erase routine into the drive"
        # Bump: head to track 1, a known position (the ROM sets its current track to 1;
        # LF37C in the 1541 ROM). The controller reads the slot's header track before
        # any job, so give it a valid one.
        r = (_drive_job(0xC0, tmp, proc_store, cancel_event)
             if _drive_mem_write(_HDR2, bytes([1, 0]), tmp, proc_store, cancel_event) else None)
        if r != 0x01:
            return False, ("cancelled" if cancel_event is not None and cancel_event.is_set()
                           else f"head bump failed (job result {r})")
        for i, t in enumerate(tracks):
            if cancel_event is not None and cancel_event.is_set():
                return False, "cancelled"
            if on_progress:
                on_progress(t, i / len(tracks))
            if not _drive_mem_write(_HDR2, bytes([t, 0]), tmp, proc_store, cancel_event):
                return False, f"drive stopped answering at track {t}"
            r = _drive_job(0xE0, tmp, proc_store, cancel_event)
            if r == 0x08:
                # A disk not fully in blocks the sensor and reads as protected (measured on the
                # 1541, 2026-12-03; an empty drive reads write-enabled), so the message doesn't
                # blame the disk alone.
                return False, (f"drive {DRIVE} reports write protect, so nothing was erased. Is there "
                               "a write-enabled disk in the drive, fully in and with the lever "
                               "closed? A disk not fully in reads as protected") if i == 0 else \
                              f"write protect at track {t}"
            if r != 0x01:
                if cancel_event is not None and cancel_event.is_set():
                    return False, "cancelled"
                return False, f"erasing track {t} failed (job result {r})"
        if on_progress:
            on_progress(tracks[-1], 1.0)
        if cancel_event is not None and cancel_event.is_set():
            return False, "cancelled"
    # Park the head on track 18 and re-read the BAM (the drive's copy is stale). A plain
    # reset would leave the head on the last, now blank, track: 74 until a disk change.
    recover_head(bump=False)
    log_event("--- erase done")
    return True, "done"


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
    reset_and_settle()
    if home:
        recover_head(bump=False)
    # A Cancel during the reset's 2 s settle: the cancel sequence owns the bus now. Starting
    # d64copy here held the adapter while the cancel's detect ran, which then failed with
    # LIBUSB_ERROR_ACCESS and reported no drive (2026-12-02, Check health on the 1541).
    if cancel_event is not None and cancel_event.is_set():
        return None, None, False
    rc = stream_cmd(["d64copy", "-s", str(track), "-e", str(track), "-r", "0", "-E", "always",
                     DRIVE, path], lambda t: None, proc_store, stall_after=HEALTH_TRACK_STALL)
    raw = _read_bytes(path) if os.path.exists(path) else b""
    if os.path.exists(path):
        os.remove(path)
    n, first = SECTORS_PER_TRACK[track - 1], _blk(track, 0)
    blocks = {174848: 683, 175531: 683, 196608: 768, 197376: 768}.get(len(raw))
    if blocks is None or first + n > blocks:
        return None, None, rc == STALLED
    data = raw[first * 256:(first + n) * 256]
    if len(raw) > blocks * 256:
        codes = list(raw[blocks * 256 + first:blocks * 256 + first + n])
    else:
        codes = [1] * n     # no error table: d64copy leaves it out when nothing failed
    return codes, data, rc == STALLED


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
    total = sum(SECTORS_PER_TRACK[:40])
    data, errs = bytearray(total * 256), bytearray(total)
    log_event(f"--- disk health check on drive {DRIVE}, tracks 1–{tracks}")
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
                first, n = _blk(t, 0), SECTORS_PER_TRACK[t - 1]
                data[first * 256:(first + n) * 256] = tdata
                errs[first:first + n] = bytes(codes)
            if stalled:
                res["stalls"].append(t)
            # The disk taken out or swapped (2026-12-08). The change flag can't tell: d64copy's
            # drive code sets it on every run. But d64copy reads track 18 through the DOS after
            # the reset, which leaves the disk ID in $12/$13 (00 00 when that read failed).
            # Tracks 1–35 only: beyond them a leftover 40-track format can carry another ID.
            ident = _drive_mem_read(DISK_ID, 2, tmp, proc_store, cancel_event) if t <= 35 else None
            if ident and ident != b"\0\0":
                if ref_id is None and not none_read(codes):
                    ref_id = ident
                elif ref_id is not None and ident != ref_id:
                    res["moved"] = (t, "another disk")
            elif ident and ref_id is not None and none_read(codes):
                res["moved"] = (t, "out")
            if res["moved"]:
                del res["tracks"][t]        # not this disk's result: no verdict, no track line
                log_event(f"--- health check: {'another disk' if res['moved'][1] != 'out' else 'no disk'}"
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
                log_event(f"--- health check: nothing reads on tracks 1 and 18, stopped")
                break
            if stalled:
                reset_and_settle()
                det = _run_bounded(["cbmctrl", "detect"], 10)
                if not det or det[0] != 0 or DRIVE not in dict(parse_detect(det[1])):
                    res["lost"] = t
                    log_event(f"--- health check: drive {DRIVE} gone after track {t}")
                    break
    if not res["cancelled"] and not res["lost"]:
        reset_and_settle()
        if max(res["tracks"], default=0) > 35 and not res["moved"]:
            recover_head()
    bam = data[_blk(18, 0) * 256:_blk(18, 0) * 256 + 256]
    res["ext_bam"] = any(bam[0xC0:0xD4]) or any(bam[0xAC:0xC0])     # SpeedDOS or DolphinDOS style
    blocks = total if extra_tracks(res) in ("full", "partial") else sum(SECTORS_PER_TRACK[:35])
    res["image"] = bytes(data[:blocks * 256]) + bytes(errs[:blocks])
    return res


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


def salvage_disk(on_track=None, proc_store=None, cancel_event=None, tracks=range(1, 41)):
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

    on_track(track, codes) after each track. Returns {"tracks": {t: [codes]}, "cancelled",
    "lost": track or None, "error": text or None, "raw": {(t, s): [raw GCR captures of
    sectors that didn't read cleanly]}, "image": .d64 with an error table, 40 tracks when
    anything read on 36–40}. Reads only; ends with the head on track 18 and an `I`."""
    res = {"tracks": {}, "cancelled": False, "lost": None, "error": None, "raw": {}, "moved": None}
    total = sum(SECTORS_PER_TRACK[:40])
    data, errs = bytearray(total * 256), bytearray(total)
    cancelled = lambda: cancel_event is not None and cancel_event.is_set()
    log_event(f"--- salvage read on drive {DRIVE}, tracks 1–40, drive code (salv.s)")
    reset_and_settle()
    det = _run_bounded(["cbmctrl", "detect"], 10)
    model = dict(parse_detect(det[1])).get(DRIVE, "") if det and det[0] == 0 else ""
    if not re.search(r'\b15(40|41|70|71)\b', model):
        res["error"] = (f"drive {DRIVE} does not answer" if not model else
                        f"salvage is only implemented for 1541/1570/1571 drives, not {model}")
    elif model.startswith(("1570", "1571")):
        _run_bounded(["cbmctrl", "command", DRIVE, "U0>M0"], 10)     # 1541 mode: our code
        drive_status()                                                # exits through $F969
    with tempfile.TemporaryDirectory() as tmp:
        if not res["error"]:
            res["error"] = drive_rom_problem(tmp, proc_store, cancel_event)
        if not res["error"] and (
                not _drive_mem_write(_BUF2, SALV_CODE, tmp, proc_store, cancel_event)
                or _drive_mem_read(_BUF2, len(SALV_CODE), tmp, proc_store, cancel_event) != SALV_CODE):
            res["error"] = "could not load the salvage routine into the drive"
        # A bump first: the controller then knows where the head is, whatever is on the disk.
        if not res["error"] and _drive_mem_write(_HDR2, bytes([1, 0]), tmp, proc_store, cancel_event):
            _drive_job(0xC0, tmp, proc_store, cancel_event)
        # The disk-change flag (WPSW, $1C; CLAUDE.md "Disk change detection"): the reset above
        # set it, and nothing here goes through the DOS, so it would stay set. Cleared now, a
        # set flag after a track means the disk was taken out or moved since (2026-12-08).
        # Safe: the closing recover_head() sends `I`, so the DOS learns the disk ID again.
        # 1541/1570 only, where we've measured it.
        watch = not res["error"] and re.search(r'\b15(40|41|70)\b', model) and \
            _drive_mem_write(WPSW, b"\x00", tmp, proc_store, cancel_event)
        for t in ([] if res["error"] else tracks):
            if cancelled():
                res["cancelled"] = True
                break
            n, first = SECTORS_PER_TRACK[t - 1], _blk(t, 0)
            codes, jobs, silent = [0] * n, [], False
            for sec in range(n):
                caps, got, fails = [], None, []
                for attempt in range(SALVAGE_TRIES):
                    if cancelled():
                        break
                    t0 = time.monotonic()
                    ok = (_drive_mem_write(_SALV_WANT, salvage_want(t, sec), tmp, proc_store, cancel_event)
                          and _drive_mem_write(_HDR2, bytes([t, sec]), tmp, proc_store, cancel_event))
                    r = _drive_job(0xE0, tmp, proc_store, cancel_event) if ok else None
                    if r is None:
                        silent = not cancelled()
                        break
                    code = r
                    if r == 0x01:
                        raw = (_drive_mem_read(_SALV_RAW, 256, tmp, proc_store, cancel_event) or b"") + \
                              (_drive_mem_read(0x01BA, 70, tmp, proc_store, cancel_event) or b"")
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
            if cancelled():
                res["cancelled"] = True
                break
            res["tracks"][t] = codes
            errs[first:first + n] = bytes(codes)
            # One line per track for analysis (Antti, 2026-12-02): each attempt's result and
            # how long the job took (not counting the buffer download).
            log_event(f"--- salvage track {t}: " + ", ".join(jobs))
            if on_track:
                on_track(t, codes)
            if watch and (_drive_mem_read(WPSW, 1, tmp, proc_store, cancel_event) or b"\0")[0]:
                res["moved"] = t
                log_event(f"--- salvage: the disk was taken out or moved during track {t}, stopped")
                break
            if silent:
                det = _run_bounded(["cbmctrl", "detect"], 10)
                if not det or det[0] != 0 or DRIVE not in dict(parse_detect(det[1])):
                    res["lost"] = t
                    log_event(f"--- salvage: drive {DRIVE} gone at track {t}")
                    break
    if not res["cancelled"] and not res["lost"] and not res["error"] and not res["moved"]:
        recover_head()                      # bump, track 18, `I`: the DOS starts afresh
    got40 = any(c in _SALVAGE_KEEP for t in range(36, 41) for c in res["tracks"].get(t, []))
    blocks = total if got40 else sum(SECTORS_PER_TRACK[:35])
    res["image"] = bytes(data[:blocks * 256]) + bytes(errs[:blocks])
    return res


def describe_salvage(res):
    """(summary, [per-track lines]) for salvage_disk's result."""
    if res.get("error"):
        return f"Not started: {res['error']}.", []
    last = 40 if len(res["image"]) > 175531 else 35
    ok = sum(1 for t in range(1, last + 1) for c in res["tracks"].get(t, []) if c == 0x01)
    sums = sum(1 for t in range(1, last + 1) for c in res["tracks"].get(t, []) if c == 0x05)
    want = sum(SECTORS_PER_TRACK[:last])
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
            lines.append(f"Track {t:2}: nothing read ({_sector_problem(codes[0])})")
            continue
        kinds = {}
        for sec, c in enumerate(codes):
            if c != 0x01:
                kinds.setdefault("kept, checksum wrong" if c == 0x05 else _sector_problem(c), []).append(str(sec))
        lines.append(f"Track {t:2}: " + "; ".join(f"sector{'s' if len(v) > 1 else ''} {', '.join(v)}: {k}"
                                                 for k, v in kinds.items()))
    if res["cancelled"]:
        head = f"Cancelled after {len(res['tracks'])} tracks."
    elif res["lost"]:
        head = f"Drive {DRIVE} stopped answering at track {res['lost']}: switch it off and on again."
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
    return "not read" if code == 0 else _job_error(code)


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
        return (f"Nothing reads on tracks 1 and 18: no disk in drive {DRIVE}, or the disk isn't "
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
        verdict = (f"Drive {DRIVE} stopped answering after track {res['lost']}: switch it off and "
                   f"on again. {bad} bad sectors on the {done} tracks read.")
    elif not bad and not unread:
        verdict = (f"Healthy: all {sum(SECTORS_PER_TRACK[:last])} sectors read on the first try{shape}"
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


# --- Directory editing (job queue, buffer 2) ---

DIR_BACKUP_DIR = os.path.expanduser("~/Library/Application Support/Diskmasher/directory-backups")
# Salvage's raw GCR captures of the sectors that didn't read cleanly, one JSON per run, for
# later analysis and repair (OPEN.md "Salvage, next steps").
SALVAGE_RAW_DIR = os.path.expanduser("~/Library/Application Support/Diskmasher/salvage-raw")


def _job_error(code):
    """Controller job result → DOS error text (codes: c64-inside-commodore-dos p.103)."""
    names = {0x02: "20, READ ERROR (header not found)", 0x03: "21, READ ERROR (no sync)",
             0x04: "22, READ ERROR (data block not found)", 0x05: "23, READ ERROR (checksum)",
             0x07: "25, WRITE ERROR (verify)", 0x08: "26, WRITE PROTECT ON",
             0x09: "27, READ ERROR (header checksum)", 0x0B: "29, DISK ID MISMATCH",
             0x0F: "74, DRIVE NOT READY"}
    return names.get(code, "no answer from the drive" if code is None else f"job result ${code:02X}")


def _read_sector(t, s, tmp, proc_store=None, cancel_event=None):
    """(bytes, None) or (None, error text). Job $80 into buffer 2, then download it."""
    if not _drive_mem_write(_HDR2, bytes([t, s]), tmp, proc_store, cancel_event):
        return None, "no answer from the drive"
    r = _drive_job(0x80, tmp, proc_store, cancel_event)
    if r != 0x01:
        return None, _job_error(r)
    data = _drive_mem_read(_BUF2, 256, tmp, proc_store, cancel_event)
    return (data, None) if data else (None, "no answer from the drive")


def _write_sector(t, s, data, tmp):
    """None or error text. Upload to buffer 2, then job $90. Not cancellable on purpose."""
    if not _drive_mem_write(_BUF2, data, tmp) or not _drive_mem_write(_HDR2, bytes([t, s]), tmp):
        return "no answer from the drive"
    r = _drive_job(0x90, tmp)
    return None if r == 0x01 else _job_error(r)


def _petscii_key(raw):
    """A loose comparison key for a file name: letters and digits only, lower case. Raw
    directory bytes ($41–$5A and $C1–$DA are letters) and cbmctrl's listing (which shows
    them lower and upper case) give the same key."""
    out = []
    for b in raw:
        if 0x41 <= b <= 0x5A or 0x61 <= b <= 0x7A or 0xC1 <= b <= 0xDA:
            out.append(chr((b & 0x1F) + 0x60))
        elif 0x30 <= b <= 0x39:
            out.append(chr(b))
    return "".join(out)


def _entry_name(body):
    """The name bytes of a 30-byte directory entry body, without the $A0 padding."""
    return bytes(body[3:19]).rstrip(b"\xa0")


def directory_sort_order(bodies, first=(), sort=True):
    """A new order (indices into `bodies`, the listed entries' 30-byte bodies in directory
    order) for Sort and FB-ify. Entries whose name is in `first` (raw PETSCII names, e.g.
    b"FB") come first, in the order `first` gives; then, with sort, closed or open PRGs
    A–Z, then every other type A–Z (Antti, 2026-11-26); without sort, the rest keep their
    order. A–Z compares the raw PETSCII name bytes, so digits and spaces sort before
    letters, as on a C64; equal names keep their order."""
    rank = {n: i for i, n in enumerate(first)}
    head = sorted((i for i, b in enumerate(bodies) if _entry_name(b) in rank),
                  key=lambda i: rank[_entry_name(bodies[i])])
    rest = [i for i in range(len(bodies)) if i not in head]
    if sort:
        rest.sort(key=lambda i: ((bodies[i][0] & 0x07) != 0x02, _entry_name(bodies[i])))
    return head + rest


def reorder_directory(sectors, order):
    """The directory sectors (256-byte blocks in chain order) rewritten so the listed
    entries (type byte not 0) come in `order` (indices into the listed entries) from the
    first slot on, followed by the unlisted (scratched or empty) slots in their old order.
    Only bytes 2–31 of each 32-byte slot move: the chain links and the BAM are untouched,
    and so is every file's data. Pure: no drive access; used for disks and images alike."""
    slots = [(i, k) for i in range(len(sectors)) for k in range(8)]

    def body(i, k):
        return bytes(sectors[i][32 * k + 2:32 * k + 32])
    listed = [body(i, k) for i, k in slots if sectors[i][32 * k + 2] != 0]
    unlisted = [body(i, k) for i, k in slots if sectors[i][32 * k + 2] == 0]
    if sorted(order) != list(range(len(listed))):
        raise ValueError("order must name every listed entry once")
    new = [bytearray(sec) for sec in sectors]
    for (i, k), b in zip(slots, [listed[j] for j in order] + unlisted):
        new[i][32 * k + 2:32 * k + 32] = b
    return [bytes(sec) for sec in new]


def _read_directory(tmp, proc_store=None, cancel_event=None):
    """Bump, seek 18 (the drive learns the disk ID), read 18/0 and the directory chain from
    18/1 with sector jobs. Returns (bam, [(t, s, data)], None) or (None, None, error);
    error "cancelled" after a Cancel."""
    def cancelled():
        return cancel_event is not None and cancel_event.is_set()
    ok = (_drive_mem_write(_HDR2, bytes([1, 0]), tmp, proc_store, cancel_event)
          and _drive_job(0xC0, tmp, proc_store, cancel_event) == 0x01
          and _drive_mem_write(_HDR2, bytes([18, 0]), tmp, proc_store, cancel_event))
    r = _drive_job(0xB0, tmp, proc_store, cancel_event) if ok else None
    if cancelled():
        return None, None, "cancelled"
    if r != 0x01:
        return None, None, f"can't find track 18: {_job_error(r)}"
    bam, err = _read_sector(18, 0, tmp, proc_store, cancel_event)
    if err:
        return None, None, ("cancelled" if cancelled() else f"reading 18/0: {err}")
    sectors, t, s = [], 18, 1
    while t:
        if t != 18 or s >= 19 or any(x[1] == s for x in sectors) or len(sectors) >= 18:
            return None, None, "the directory chain is broken; nothing was changed"
        data, err = _read_sector(t, s, tmp, proc_store, cancel_event)
        if err:
            return None, None, ("cancelled" if cancelled() else f"reading 18/{s}: {err}")
        sectors.append((t, s, data))
        t, s = data[0], data[1]
    return bam, sectors, None


def _save_dir_backup(bam, sectors, what, meta=None):
    """Save the directory sectors (as read, before a rewrite) to DIR_BACKUP_DIR; returns the
    path. meta: see rewrite_directory."""
    os.makedirs(DIR_BACKUP_DIR, exist_ok=True)
    disk = re.sub(r'[^a-z0-9_-]+', "_", bam[0x90:0xA0].rstrip(b"\xa0")
                  .decode("latin-1").lower()).strip("_") or "disk"
    backup = os.path.join(DIR_BACKUP_DIR, f"{disk}-{time.strftime('%Y%m%d-%H%M%S')}.json")
    n = 2
    while os.path.exists(backup):             # two rewrites in the same second
        backup = backup.rsplit(".", 1)[0].rsplit("~", 1)[0] + f"~{n}.json"
        n += 1
    with open(backup, "w") as f:
        json.dump({"drive": DRIVE, "disk_name": bam[0x90:0xA0].hex(),
                   "disk_id": bam[0xA2:0xA4].hex(), "made": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "note": f"original directory sectors before: {what}; Disk → Undo uses it",
                   **(meta or {}),
                   "sectors": {f"{t}/{s}": data.hex() for t, s, data in sectors}}, f, indent=1)
    log_event(f"--- directory backup: {backup}")
    return backup


def _mark_backup_unused(path):
    """A backup whose rewrite never wrote anything: kept for the record, but last_backup
    (Disk → Undo) skips it."""
    try:
        with open(path) as f:
            b = json.load(f)
        b["unused"] = "nothing was written (write protect)"
        with open(path, "w") as f:
            json.dump(b, f, indent=1)
        log_event(f"--- directory backup not used: {path}")
    except (OSError, ValueError):
        pass


def _listed_bodies(sectors):
    """The listed entries' 30-byte bodies (type byte not 0), in directory order."""
    return [bytes(data[32 * k + 2:32 * k + 32]) for _, _, data in sectors for k in range(8)
            if data[32 * k + 2] != 0]


def rewrite_directory(listing, choose, what, on_step=None, proc_store=None, cancel_event=None,
                      enter_critical=None, meta=None):
    """Rewrite the directory on the disk in DRIVE in a new order; file data and the BAM are
    not touched. The engine of Make first, Sort and FB-ify.

    listing: the right pane's entries [(blocks, name, type)] in directory order; the
    directory read from the disk must match it (else the disk was changed since).
    choose(bodies) gets the listed entries' 30-byte bodies and returns (order, None), or
    (None, reason) to refuse; `order` is for reorder_directory. what: words for the backup
    note and the log ("sort the directory").
    Steps: reset, bump + seek 18 (the drive learns the disk ID), read the chain from 18/1,
    check, save the original sectors to DIR_BACKUP_DIR, write only the changed sectors
    (enter_critical() is called first and turns Cancel off), read them back, `I`.
    meta: extra fields for the backup, for undo_rearrange: "op" ("sort", "fb-ify", "make
    first", "undo") and for FB-ify "added" (the FB files' names) and "replaced" (an older
    FB was scratched first).
    Returns (ok, message, backup): message is None when it worked (the caller words it),
    "unchanged" when the directory is already in that order (nothing written)."""
    def step(text):
        if on_step:
            on_step(text)

    def cancelled():
        return cancel_event is not None and cancel_event.is_set()

    log_event(f"--- {what} on drive {DRIVE}")
    step("Preparing the drive…")
    reset_and_settle()
    if cancelled():
        return False, "cancelled", None
    det = _run_bounded(["cbmctrl", "detect"], 10)
    model = dict(parse_detect(det[1])).get(DRIVE, "") if det and det[0] == 0 else ""
    if not re.search(r'\b15(41|70|71)\b', model):
        return False, (f"drive {DRIVE} does not answer" if not model else
                       f"only implemented for 1541/1570/1571 drives, not {model}"), None
    if model.startswith(("1570", "1571")):
        _run_bounded(["cbmctrl", "command", DRIVE, "U0>M0"], 10)
        drive_status()

    with tempfile.TemporaryDirectory() as tmp:
        step("Reading the directory…")
        bam, sectors, err = _read_directory(tmp, proc_store, cancel_event)
        if err:
            return False, err, None
        bodies = _listed_bodies(sectors)
        same = len(bodies) == len(listing) and all(
            (b[28] | (b[29] << 8)) == blocks and
            _petscii_key(_entry_name(b)) == _petscii_key(name.encode("latin-1", "replace"))
            for b, (blocks, name, _) in zip(bodies, listing))
        if not same:
            return False, ("the directory on the disk doesn't match the listing (was the disk "
                           "changed?); refresh and try again"), None
        order, refusal = choose(bodies)
        if refusal:
            return False, refusal, None
        new = reorder_directory([data for _, _, data in sectors], order)
        changed = [i for i in range(len(sectors)) if new[i] != sectors[i][2]]
        if not changed:
            # FB-ify on a disk where FB lands first anyway still added files: keep a backup
            # so Undo can remove them.
            return True, "unchanged", (_save_dir_backup(bam, sectors, what, meta)
                                       if meta and meta.get("added") else None)

        # From here on Cancel is off (enter_critical, from the task dialog): a directory
        # must never be left half rewritten.
        if cancelled() or (enter_critical is not None and not enter_critical()):
            return False, "cancelled", None
        backup = _save_dir_backup(bam, sectors, what, meta)

        step("Writing the directory…")
        for n, i in enumerate(changed):       # not cancellable: never leave half a directory
            err = _write_sector(sectors[i][0], sectors[i][1], new[i], tmp)
            if err and n == 0 and err.startswith("26,") and not (meta and meta.get("added")):
                # Write protect on the first sector: nothing was written, so the backup
                # must not offer an Undo of a change that never happened (2026-12-03).
                _mark_backup_unused(backup)
                return False, f"drive {DRIVE} reports write protect ({err})", None
            if err:
                return False, (f"writing 18/{sectors[i][1]} failed: {err}. The original "
                               f"directory is saved in {backup}"), backup
        step("Checking what was written…")
        for i in changed:
            data, err = _read_sector(sectors[i][0], sectors[i][1], tmp)
            if err or data != new[i]:
                return False, (f"18/{sectors[i][1]} doesn't read back as written "
                               f"({err or 'different bytes'}). The original directory is "
                               f"saved in {backup}"), backup
    _run_bounded(["cbmctrl", "command", DRIVE, "I"], 10)
    drive_status()
    log_event(f"--- done: {what}")
    return True, None, backup


def move_to_first_slot(index, listing, on_step=None, proc_store=None, cancel_event=None,
                       enter_critical=None):
    """Move the `index`th listed file to the first directory slot, so LOAD"*" loads it
    (after a drive reset or power-on, "*" means the first file in the directory). The
    other files keep their order (scratched slots move behind them); file data and the
    BAM are not touched. See rewrite_directory. Returns (ok, message, backup)."""
    if not 0 <= index < len(listing):
        return False, "no such file in the listing", None
    if index == 0:
        return True, f'"{listing[0][1]}" is already the first file', None
    picked = {}

    def choose(bodies):
        b = bodies[index]
        picked["name"] = _entry_name(b).decode("latin-1")
        if b[0] & 0x87 != 0x82:
            return None, (f'"{picked["name"]}" is not a properly closed PRG file; LOAD"*" '
                          "loads programs")
        return [index] + [i for i in range(len(bodies)) if i != index], None

    ok, msg, backup = rewrite_directory(listing, choose, f"move listed file {index} to the "
                                        "first directory slot", on_step, proc_store,
                                        cancel_event, enter_critical, meta={"op": "make first"})
    if ok:
        msg = f'"{picked["name"]}" is now the first file: LOAD"*" loads it'
    return ok, msg, backup


def disk_name_problem(name):
    """Why `name` can't be a disk name as typed, or None: at most 16 characters, plain
    ASCII $20–$5A once uppercased (letters typed in either case become unshifted PETSCII
    letters, as Format makes them), no quote (it would break the listing's header)."""
    if not name.strip():
        return "The name can't be empty."
    bad = sorted({c for c in name if not (" " <= c.upper() <= "Z") or c == '"'})
    if bad:
        return "The name can't contain " + " ".join(repr(c) for c in bad) + "."
    if len(name) > 16:
        return f"The name is {len(name)} characters; at most 16 fit."
    return None


def rename_disk(new_name, expect, on_step=None, proc_store=None, cancel_event=None,
                enter_critical=None):
    """Change the disk name in the BAM (18/0 $90–$9F) of the disk in DRIVE; nothing else
    (Antti, 2026-12-01: rename without rewriting an image). The ID stays: it's also in
    every sector header, which only a format writes. expect: the name the right pane
    shows; a different disk in the drive is refused. Steps: reset, read 18/0 with sector
    jobs, check, save a backup of 18/0, write it (enter_critical first: Cancel off),
    read it back, then `I`, so the DOS reads the BAM afresh: it keeps a copy in drive RAM
    and writes that back with the next save, which would bring the old name back.
    Returns (ok, message)."""
    def step(text):
        if on_step:
            on_step(text)

    def cancelled():
        return cancel_event is not None and cancel_event.is_set()

    problem = disk_name_problem(new_name)
    if problem:
        return False, problem[0].lower() + problem[1:].rstrip(".")
    raw = new_name.upper().encode("ascii")
    log_event(f"--- rename disk on drive {DRIVE} to {new_name!r}")
    step("Preparing the drive…")
    reset_and_settle()
    if cancelled():
        return False, "cancelled"
    det = _run_bounded(["cbmctrl", "detect"], 10)
    model = dict(parse_detect(det[1])).get(DRIVE, "") if det and det[0] == 0 else ""
    if not re.search(r'\b15(41|70|71)\b', model):
        return False, (f"drive {DRIVE} does not answer" if not model else
                       f"only implemented for 1541/1570/1571 drives, not {model}")
    if model.startswith(("1570", "1571")):
        _run_bounded(["cbmctrl", "command", DRIVE, "U0>M0"], 10)
        drive_status()
    with tempfile.TemporaryDirectory() as tmp:
        step("Reading the disk name…")
        bam, sectors, err = _read_directory(tmp, proc_store, cancel_event)
        if err:
            return False, err
        if _petscii_key(bam[0x90:0xA0]) != _petscii_key(expect.encode("latin-1", "replace")):
            return False, ("the disk in the drive isn't the one listed (was it swapped?); "
                           "refresh and try again")
        new = bytearray(bam)
        new[0x90:0xA0] = raw.ljust(16, b"\xa0")
        if bytes(new) == bytes(bam):
            return True, "the disk already has that name"
        if cancelled() or (enter_critical is not None and not enter_critical()):
            return False, "cancelled"
        backup = _save_dir_backup(bam, [(18, 0, bam)], f"rename the disk to {new_name!r}",
                                  {"op": "rename"})
        step("Writing the new name…")
        err = _write_sector(18, 0, bytes(new), tmp)
        if err:
            return False, f"writing 18/0 failed: {err}. The old BAM is saved in {backup}"
        step("Checking what was written…")
        data, err = _read_sector(18, 0, tmp)
        if err or data != bytes(new):
            return False, (f"18/0 doesn't read back as written ({err or 'different bytes'}). "
                           f"The old BAM is saved in {backup}")
    _run_bounded(["cbmctrl", "command", DRIVE, "I"], 10)
    drive_status()
    log_event("--- done: rename disk")
    return True, f'the disk is now called "{new_name.upper()}"'


def _backup_bodies(b):
    """The listed entries' bodies of a directory backup, in its directory order."""
    secs, out, t, s = b["sectors"], [], 18, 1
    while t and f"{t}/{s}" in secs:
        data = bytes.fromhex(secs[f"{t}/{s}"])
        out += _listed_bodies([(t, s, data)])
        t, s = data[0], data[1]
    return out


def last_backup(name_key, id_key):
    """(path, backup dict) of the newest directory backup for a disk, or (None, None).
    name_key, id_key: _petscii_key of the disk name and ID (raw BAM bytes or cbmctrl text
    both work). Undo's own backups count too: when the newest is one, the last change was
    already undone, and Undo offers nothing (it goes back one step only; 2026-12-01, Antti
    saw a second Undo offer the FB-ify again)."""
    best = (None, None)
    for path in glob.glob(os.path.join(DIR_BACKUP_DIR, "*.json")):
        try:
            with open(path) as f:
                b = json.load(f)
        except (OSError, ValueError):
            continue
        if b.get("op") == "rename" or b.get("unused"):   # a renamed BAM, or nothing written
            continue
        if (_petscii_key(bytes.fromhex(b.get("disk_name", ""))) != name_key or
                _petscii_key(bytes.fromhex(b.get("disk_id", ""))) != id_key):
            continue
        if best[1] is None or (b.get("made", ""), path) > (best[1].get("made", ""), best[0]):
            best = (path, b)
    return best


def describe_op(b):
    return {"sort": "Sort", "fb-ify": "FB-ify", "make first": "Make first"}.get(b.get("op"), "rearrange")


def listing_differences(listing, b):
    """What differs between the right pane's listing [(blocks, name, type)] and a backup's
    entries (or those entries without the files FB-ify added): '' when the listing matches
    either, else e.g. 'new on the disk: NEW'. Names, types and sizes only; undo_rearrange
    checks the start sectors on the drive."""
    then = _backup_bodies(b)
    added = {n.upper().encode("latin-1") for n in b.get("added", [])}

    def key_body(x):
        return (_petscii_key(_entry_name(x)), FILE_TYPES.get(x[0] & 0x07, "?").lower(), x[28] | x[29] << 8)
    now = sorted((_petscii_key(n.encode("latin-1", "replace")), t.lower().strip("*<"), bl)
                 for bl, n, t in listing)
    full = sorted(key_body(x) for x in then)
    less = sorted(key_body(x) for x in then if _entry_name(x) not in added)
    if now in (full, less):
        return ""
    names_now = {k[0] for k in now}
    names_then = {k[0] for k in full}
    shown = {_petscii_key(n.encode("latin-1", "replace")): cbm_display(n) for _, n, _ in listing}
    shown.update({_petscii_key(_entry_name(x)): cbm_display(_entry_name(x).decode("latin-1")).upper()
                  for x in then})
    gone = sorted(shown[k] for k in names_then - names_now)
    new = sorted(shown[k] for k in names_now - names_then)
    return "; ".join(p for p in (("new on the disk: " + ", ".join(new)) if new else "",
                                 ("not on the disk any more: " + ", ".join(gone)) if gone else "",
                                 "files were rewritten" if not new and not gone else "") if p)


def describe_backup(b):
    """A sentence about what undoing this backup does."""
    op = b.get("op")
    what = {"sort": "Sort", "fb-ify": "FB-ify", "make first": "Make first"}.get(op, "a rearrange")
    text = f"{what} on {b.get('made', '?')}: undo puts the files back in their order from before"
    if b.get("added"):
        text += " and removes " + ", ".join(f'"{n}"' for n in b["added"])
        if b.get("replaced"):
            text += (". The FB that was there before was replaced and can't be brought back: "
                     "FB-ify again if you want one")
    return text + "."


def undo_rearrange(listing, on_step=None, proc_store=None, cancel_event=None, enter_critical=None):
    """Disk → Undo: put the directory back in its order from before the last Sort, FB-ify or
    Make first, and remove the FB files FB-ify added (Antti, 2026-12-01). Never writes old
    bytes back: it checks that the disk holds exactly the entries the backup knew (names,
    types, start sectors, sizes; file data doesn't matter, as the entries still point
    where they did), scratches the added FB files, then reorders the current entries with
    rewrite_directory. If anything else changed since (a file saved, scratched or
    replaced), it refuses: an old directory would point at freed or reused sectors, which
    makes cross-links. Returns (ok, message)."""
    def step(text):
        if on_step:
            on_step(text)

    def cancelled():
        return cancel_event is not None and cancel_event.is_set()

    step("Preparing the drive…")
    reset_and_settle()
    if cancelled():
        return False, "cancelled"
    with tempfile.TemporaryDirectory() as tmp:
        step("Reading the directory…")
        bam, sectors, err = _read_directory(tmp, proc_store, cancel_event)
    if err:
        return False, err
    path, b = last_backup(_petscii_key(bam[0x90:0xA0]), _petscii_key(bam[0xA2:0xA4]))
    if not b:
        return False, "there is no Sort, FB-ify or Make first of this disk to undo"
    if b.get("op") == "undo":
        return False, f"the last change to this disk was already undone ({b.get('made')}): nothing to undo"
    now, then = _listed_bodies(sectors), _backup_bodies(b)
    added = {n.upper().encode("latin-1") for n in b.get("added", [])}
    target = [x for x in then if _entry_name(x) not in added]
    if sorted(now) == sorted(target):       # the added files are gone (or there were none)
        if now == target:
            return False, "the directory is already in its order from before: nothing to undo"
        remove = False
    elif sorted(now) == sorted(then):       # as the backup left it, FB files still there
        remove = bool(added)
    else:
        names_then = {_entry_name(x).decode("latin-1") for x in then}
        names_now = {_entry_name(x).decode("latin-1") for x in now}
        gone, new = sorted(names_then - names_now), sorted(names_now - names_then)
        why = "; ".join(p for p in (
            ("not on the disk any more: " + ", ".join(gone)) if gone else "",
            ("new on the disk: " + ", ".join(new)) if new else "",
            "files were rewritten or moved" if not gone and not new else "") if p)
        return False, ("the disk has changed since (" + why + "). Undo would bring back an old "
                       "directory that points at sectors in use by other files, so nothing was done")
    removed = []
    if remove:
        step("Removing " + ", ".join(sorted(n.decode("latin-1") for n in added)) + "…")
        for name in sorted(added):
            if cancelled():
                return False, "cancelled"
            _run_bounded(["cbmctrl", "command", DRIVE, "S0:" + name.decode("latin-1")], 30)
            code, st = drive_status()
            if code != 1:
                return False, f"removing {name.decode('latin-1')} failed (drive status: {st})"
            removed.append(name.decode("latin-1"))
        reset_and_settle()
        raw = cbm_dir(DRIVE)
        if raw.startswith("Error"):
            return False, f"reading the directory after removing FB failed: {raw}"
        _, _, listing, _ = parse_cbm_dir(raw)

    def choose(bodies):
        left, order = list(range(len(bodies))), []
        for x in target:
            i = next((i for i in left if bodies[i] == x), None)
            if i is None:
                return None, "the directory changed while undoing"
            left.remove(i)
            order.append(i)
        return (order + left), None
    ok, msg, _ = rewrite_directory(listing, choose, f"undo ({b.get('op', 'rearrange')} of {b.get('made')})",
                                   on_step, proc_store, cancel_event, enter_critical,
                                   meta={"op": "undo", "undid": os.path.basename(path)})
    if not ok:
        return False, msg + (f" ({', '.join(removed)} already removed)" if removed else "")
    parts = (["the old order is back"] if msg != "unchanged" else []) + \
            ([f"removed {', '.join(removed)}"] if removed else [])
    return True, "Undone: " + " and ".join(parts or ["nothing needed changing"]) + "." + (
        " The FB replaced back then can't be brought back." if b.get("replaced") and removed else "")


def _parented(show):
    """A messagebox function that, given no parent, gets the window in use: the focused
    window's toplevel, else the main window (Antti, 2026-12-02: File menu messages opened in
    the middle of the screen). These are native macOS alerts, not Toplevels, so the
    <Map> centring never sees them; with a parent, Tk shows them attached to it."""
    def wrapper(*args, **kw):
        root = tk._default_root
        if "parent" not in kw and root is not None:
            top = root
            try:
                w = root.focus_get()
                if w is not None and w.winfo_toplevel().winfo_viewable():
                    top = w.winfo_toplevel()
            except (KeyError, tk.TclError):     # focus_get fails on some popup widgets
                pass
            kw["parent"] = top
        return show(*args, **kw)
    wrapper.__wrapped__ = show
    return wrapper


for _name in ("showinfo", "showwarning", "showerror", "askyesno", "askokcancel",
              "askyesnocancel", "askretrycancel", "askquestion"):
    if not hasattr(getattr(messagebox, _name), "__wrapped__"):
        setattr(messagebox, _name, _parented(getattr(messagebox, _name)))


def _copy_to_clipboard(widget, lines, what):
    """Put lines (one per line) on the clipboard and say so in the status bar. ⌘C / ⇧⌘C in
    the panes (Antti, 2026-11-26)."""
    app = widget.winfo_toplevel()
    if not lines:
        if hasattr(app, "_set_status"):
            app._set_status("Nothing selected to copy.")
        return
    app.clipboard_clear()
    app.clipboard_append("\n".join(lines))
    if hasattr(app, "_set_status"):
        app._set_status(f"Copied {lines[0]}" if len(lines) == 1 else f"Copied {len(lines)} {what}.")


def _grab(dlg):
    """grab_set() if Tk allows it now (not while the window isn't viewable)."""
    try:
        dlg.grab_set()
    except tk.TclError:
        pass


def _take_focus(dlg):
    """Make a new dialog the active window. On macOS a Toplevel opened from a menu isn't
    activated by itself, so the first click on it only activates it and does nothing else
    (Antti, 2026-11-26: the FB-ify dialog's C64 radio button took two presses). Once Tk is
    idle, focus goes to the widget that last asked for it inside the dialog (e.g. a name
    field), else the dialog itself."""
    dlg.lift()
    dlg.after_idle(lambda: dlg.winfo_exists() and dlg.focus_lastfor().focus_force())


def _bind_mac_multiselect(lb):
    """Make Command-click toggle items in extended-select Listbox (macOS convention)."""
    def _cmd_click(event):
        idx = lb.nearest(event.y)
        if idx in lb.curselection():
            lb.selection_clear(idx)
        else:
            lb.selection_set(idx)
        lb.event_generate("<<ListboxSelect>>")
        return "break"
    lb.bind("<Command-Button-1>", _cmd_click)


# --- CBM helpers ---

def _stop_proc(proc, grace=3.0):
    """Stop an opencbm process: SIGTERM, wait up to `grace` s, SIGKILL only if it is still alive.
    A hard kill mid-IEC-transaction is what has wedged the xum1541 before, so the
    gentle signal always gets its chance first."""
    if proc is None or proc.poll() is not None:
        return
    log_event(f"stopping pid {proc.pid} ({' '.join(map(str, proc.args)) if isinstance(proc.args, list) else proc.args}) with SIGTERM")
    try:
        proc.terminate()
    except Exception:
        return
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.1)
    log_event(f"pid {proc.pid} ignored SIGTERM for {grace:.0f}s: SIGKILL")
    try:
        proc.kill()
    except Exception:
        pass


# Every `cbmctrl reset` the app sends: a reset restarts the DOS, whose first check then
# reports a disk change that didn't happen (2026-12-03: the dialog fired after Write image's
# closing reset). The disk-change watch ignores, and clears, a flag set since a reset.
RESET_COUNT = 0


def _run_bounded(cmd, timeout, proc_store=None, quiet=False):
    """Run a short command. Returns (returncode, output), or None if it hung past `timeout`.
    Unlike subprocess.run(timeout=…), a hung process is stopped with _stop_proc, not SIGKILL.
    With proc_store, the process sits in proc_store[0] while it runs, so Cancel can stop it.
    quiet: not logged when it works (the disk-change poll, every second)."""
    global RESET_COUNT
    if cmd[:2] == ["cbmctrl", "reset"]:
        RESET_COUNT += 1
    started = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace")
    except OSError as e:
        return -1, str(e)
    if proc_store is not None:
        proc_store[0] = proc
    try:
        out, _ = proc.communicate(timeout=timeout)
        if not quiet or proc.returncode != 0:
            log_cmd(cmd, started, f"exit {proc.returncode}", out)
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        _stop_proc(proc)
        out = ""
        try:
            out = proc.communicate(timeout=2)[0] or ""
        except Exception:
            pass
        log_cmd(cmd, started, f"HUNG past {timeout}s, stopped", out)
        return None
    finally:
        if proc_store is not None:
            proc_store[0] = None


def parse_detect(text):
    """[(unit, model)] from `cbmctrl detect` output, e.g. ' 8: 1571' → [("8", "1571")].
    The model is the whole rest of the line: opencbm can't tell a 1541 from a 1540 by its
    ROM and says "1540 or 1541" (seen 2026-11-26 on a light beige 1541)."""
    return [(u, m.strip()) for u, m in
            re.findall(r'^[ \t]*(\d+):[ \t]*(\S[^\n]*)', text or "", re.M)]


def cbm_detect():
    """`cbmctrl detect` output; "" when no drive answers (exit 1, no output), "Error: …"
    when it hangs or reports an error (e.g. no xum1541 on USB)."""
    r = _run_bounded(["cbmctrl", "detect"], 5)
    if r is None:
        return "Error: cbmctrl detect didn't answer in 5 s (replug the xum1541's USB cable)"
    rc, out = r[0], (r[1] or "").strip()
    if rc != 0 and out:
        return f"Error: {out.splitlines()[-1]}"
    return out


def drive_status(drive=None, timeout=120):
    """Read the drive's error channel; returns (code, text), code None if unreadable.
    `cbmctrl command` returns as soon as the command is sent and the drive works on
    afterwards (V0 returned in 0.1 s, the status read then waited 2.7 s), so reading the
    status is how to wait until a command has finished, before the next bus request."""
    r = _run_bounded(["cbmctrl", "status", drive or DRIVE], timeout)
    if r is None or r[0] != 0:
        return None, (r[1].strip() if r else "status read timed out")
    text = r[1].strip()
    m = re.match(r'\s*(\d+)\s*,', text)
    return (int(m.group(1)) if m else None), text


def _cbm_dir_once(drive):
    """`cbmctrl dir` output (a drive error like 74 comes back as text, with exit 0), or
    "Error: …" when it hangs or fails."""
    r = _run_bounded(["cbmctrl", "dir", drive], 30)
    if r is None:
        return "Error: cbmctrl dir didn't answer in 30 s"
    rc, out = r[0], (r[1] or "").strip()
    if rc != 0 and not out:
        # What a switched-off or unplugged drive looks like: exit 1, no output.
        return NO_ANSWER.format(drive=drive)
    if rc != 0:
        return f"Error: {out.splitlines()[-1]}"
    return out


# One drive on the bus at a time (Antti, 2026-11-26): with a second device, d64copy reads
# took ~75 % longer on both a 1541 and a 1571, and both early stalls seen on a 1571 had two
# drives on the bus (opencbm-tools.md). Advice only: the Drive menu still offers them all.
MULTI_DRIVE_NOTE = ("  More than one drive is on the bus: transfers are slower and less reliable. "
                    "Switch off and unplug the drives you're not using.")

NO_ANSWER = "Error: drive {drive} doesn't answer. Is it switched on and connected?"
NO_DRIVE = ("Error: no drive answers on the bus. Switch one on (or check the cable), "
            "then use Drive → Detect.")
OTHER_DRIVES = "Error: drive {drive} doesn't answer. {others} {verb}: choose it in the Drive menu."


# Drives whose last recovery from 74 still found no disk (cbm_dir). Not recovered again
# until a listing reads: with no disk, every recovery bumped the head and the `I` made the
# DOS retry its read with more head movement (Antti, 2026-12-02: FB-ify with no disk
# refreshed in a loop, bumping each time).
_NO_DISK = set()


def cbm_dir(drive=None):
    """Directory listing. On 74,DRIVE NOT READY, tries recover_head() once and reads again:
    the DOS says 74 when the head sits on an unreadable track (see recover_head). If that
    still gives 74, the drive is taken to be empty, and later 74s aren't recovered until a
    listing reads (a disk put in is seen by the DOS itself, through the lever)."""
    drive = drive or DRIVE
    out = _cbm_dir_once(drive)
    if out.startswith("74,") and drive == DRIVE and drive in _NO_DISK:
        log_event(f"--- 74 on drive {drive} again: still no disk, no recovery this time")
    elif out.startswith("74,") and drive == DRIVE:
        log_event(f"--- 74 on drive {drive}: bump, seek track 18, initialise, read again")
        recover_head()
        out = _cbm_dir_once(drive)
        if out.startswith("74,"):
            _NO_DISK.add(drive)
    if not out.startswith(("74,", "Error")):
        _NO_DISK.discard(drive)
    if out == NO_ANSWER.format(drive=drive):
        # Is it this drive or the whole bus? A detect takes 0.1 s and tells.
        others = [u for u, _ in parse_detect(cbm_detect())]
        if not others:
            return NO_DRIVE
        return OTHER_DRIVES.format(drive=drive, verb="answers" if len(others) == 1 else "answer",
                                   others="Drive " + ", ".join(others) if len(others) == 1
                                   else "Drives " + ", ".join(others))
    return out


def cbm_display(text):
    """A name, ID or type from `cbmctrl dir` as a Commodore shows it at power-up.

    cbmctrl converts PETSCII to ASCII as the lowercase character set shows it: unshifted
    letters ($41–$5A, what you type) come out lowercase and shifted ones ($C1–$DA)
    uppercase. On the C64's default (uppercase/graphics) set the unshifted letters are
    capitals, so swapping the case gives the familiar listing ("MATRIX"  PRG). Shifted
    letters, graphics characters there, show as lowercase for now. Display only: the
    names passed to cbmread/cbmwrite stay as cbmctrl gave them, since those tools
    convert again."""
    return text.swapcase()


def cbm_command_name(name):
    """A name from `cbmctrl dir` as it must appear in a DOS command (`cbmctrl command`
    sends its text raw, no PETSCII conversion), or None when that can't be done reliably.

    Unshifted letters, which cbmctrl lists in lowercase, are PETSCII $41–$5A, the same
    bytes as ASCII capitals, so they're sent uppercased. Shifted letters (listed in
    uppercase) and graphics characters have no safe ASCII form, and wildcard or separator
    characters would change what the command means."""
    if any(c.isupper() or not (" " <= c.upper() <= "_") or c in ',":=*?' for c in name):
        return None
    return name.upper()


def new_name_problem(new, existing):
    """Why `new` can't be a file name on the disk, or None. `existing`: names as cbmctrl
    lists them. Same character rules as the Format check, plus no DOS command characters."""
    if not new:
        return "Type a name."
    if len(new) > 16:
        return f"The name is {len(new)} characters; at most 16 fit."
    bad = sorted({c for c in new if not (" " <= c.upper() <= "Z") or c in ',":=*?'})
    if bad:
        return "The name can't contain " + " ".join(repr(c) for c in bad) + "."
    if new.upper() in {(cbm_command_name(n) or n.upper()) for n in existing}:
        return f'"{new.upper()}" is already on the disk.'
    return None


def dir_drive_error(raw):
    """(header, status note) when `cbmctrl dir` gave a drive error instead of a listing, else
    None. The note is added to the status bar's text (Antti, 2026-12-02: keep the bus status
    and drive model there).

    No disk (or the lever open) on a 1541 answers 74,DRIVE NOT READY, and 21,READ ERROR
    after an `I` (the log at start-up, 2026-12-02); a 1541 can't sense a disk, so an
    unformatted or badly damaged one says the same. Other codes (20, 22, 23, 27, 29) mean
    a disk is there but its directory track doesn't read. A listing with a header is never
    an error here, even with a status line after it."""
    if parse_cbm_dir(raw)[0] or parse_cbm_dir(raw)[2]:
        return None
    m = re.search(r"^\s*(\d\d),\s*([^,]*),(\d+),(\d+)\s*$", raw, re.M)
    if not m or int(m.group(1)) < 20:
        return None
    code, text, t, s = m.group(1), m.group(2).strip().upper(), m.group(3), m.group(4)
    if code in ("74", "21"):
        return "no readable disk", f"No disk in drive {DRIVE} (or one it can't read)."
    return (f"directory unreadable ({code})",
            f"Drive {DRIVE}: the directory can't be read ({code},{text},{t},{s}).")


def parse_cbm_dir(raw):
    lines = raw.splitlines()
    entries, disk_name, disk_id, blocks_free = [], "", "", None
    for line in lines:
        # Header: name, then ID and DOS type; some disks show a single field there
        # (the Lykia disk: `0 ."- lykia - c64   " 2022`), so the second one is optional.
        m = re.match(r'\s*\d+\s+\."(.+?)"\s+(\S+)(?:\s+(\S+))?', line)
        if m:
            disk_name = m.group(1).strip()
            disk_id   = " ".join(g for g in m.group(2, 3) if g)
            continue
        m = re.match(r'\s*(\d+)\s+"(.+?)"\s+(\S+)', line)
        if m:
            entries.append((int(m.group(1)), m.group(2).strip(), m.group(3).strip()))
            continue
        m = re.match(r'\s*(\d+)\s+blocks free', line)
        if m:
            blocks_free = int(m.group(1))
    return disk_name, disk_id, entries, blocks_free


_OPENCBM_FAILURE = re.compile(
    r'\[Fatal\]|error status|error (reading|writing)|FILE NOT FOUND', re.I)

def _opencbm_error(output):
    """The failure lines in cbmread/cbmwrite output, or None. Both tools can exit 0 on a
    failed transfer and only print a [Warning] (tested 2026-11-25: cbmread on a file whose
    chain reaches track 36 gave '67,ILLEGAL TRACK OR SECTOR,36,00', exit 0, no file).
    Not every [Warning] is a failure: 'could not identify drive, using no turbo' (seen
    right after a drive power cycle) still transfers the file."""
    bad = [l.strip() for l in (output or "").splitlines() if _OPENCBM_FAILURE.search(l)]
    return " / ".join(bad) or None


def type_char(ftype):
    """The DOS type letter for a listing type ("prg", "SEQ", "*seq", "usr<"), or None."""
    return {"PRG": "p", "SEQ": "s", "USR": "u", "REL": "r"}.get(ftype.strip("*<").upper())


def cbm_read_file(drive, cbm_name, dest_dir, proc_store=None, ftype=None):
    """Read a single file from CBM drive into dest_dir. Returns error string or None.
    Success means: no failure line in cbmread's output, and the file it names exists.
    Pass the listing's ftype: cbmread opens a plain name as PRG, so a SEQ or USR file
    fails with 64 FILE TYPE MISMATCH unless the name carries its type ("name,s"; tested
    2026-11-25, drive 9). The local file then gets .seq/.usr, which cbmwrite reads back
    as the type. A stalled read is stopped and tried once more (stream_retrying), after
    deleting the half-read local file by its exact name."""
    t = type_char(ftype) if ftype else None
    arg = f"{cbm_name},{t}" if t in ("p", "s", "u") else cbm_name
    out = []

    def _partial():
        m = re.search(r'-> (.+?)\s*$', "".join(out), re.M)
        if m:
            p = os.path.join(dest_dir, m.group(1))
            if os.path.isfile(p):
                os.remove(p)
        out.clear()
    try:
        rc = stream_retrying(["cbmread", drive, arg], out.append, proc_store, cwd=dest_dir,
                             before_retry=_partial)
    except Exception as e:
        return str(e)
    text = "".join(out)
    if rc == STALLED:
        _partial()
        return f"cbmread made no progress for {STALL_AFTER} s, twice, and was stopped"
    err = _opencbm_error(text)
    if err:
        return err
    if rc != 0:
        return text.strip() or f"cbmread returned {rc}"
    m = re.search(r'-> (.+?)\s*$', text, re.M)
    if not m or not os.path.isfile(os.path.join(dest_dir, m.group(1))):
        return "cbmread reported success but wrote no file"
    return None


WRITE_TYPES = {".prg": "P", ".seq": "S", ".usr": "U"}


def cbm_write_file(drive, local_path, cbm_name=None, proc_store=None):
    """Write a local file to CBM drive, optionally with a specific CBM filename. The file
    type is passed explicitly (-f) from the local name's extension: cbmwrite itself cuts
    the name to 16 characters before reading the extension, so "012-userdata2.usr" (17)
    became a PRG (1541, 2026-11-26; opencbm-tools.md)."""
    ftype = WRITE_TYPES.get(os.path.splitext(local_path)[1].lower())
    cmd = (["cbmwrite"] + (["-f", ftype] if ftype else []) + (["-o", cbm_name] if cbm_name else [])
           + [drive, local_path])
    out = []
    try:
        rc = stream_cmd(cmd, out.append, proc_store)       # no retry: see stream_retrying
    except Exception as e:
        return str(e)
    text = "".join(out)
    if rc == STALLED:
        return (f"cbmwrite made no progress for {STALL_AFTER} s and was stopped. The disk may "
                "now hold a half-written file, listed with * before its type: don't scratch "
                "it, validate the disk instead")
    err = _opencbm_error(text)
    if err:
        return err
    if rc != 0:
        return text.strip() or f"cbmwrite returned {rc}"
    return None


def _fmt_size(n):
    if n < 1024:    return f"{n} B"
    if n < 1024**2: return f"{n//1024} KB"
    return f"{n/1024**2:.1f} MB"

def _deselect_if_empty(lb, click_y, update_fn):
    idx = lb.nearest(click_y)
    if idx < 0:
        lb.selection_clear(0, tk.END)
        update_fn()
        return
    bbox = lb.bbox(idx)
    if bbox and click_y > bbox[1] + bbox[3]:
        lb.selection_clear(0, tk.END)
        update_fn()


def _safe_filename(name):
    """Strip characters unsafe for local filenames."""
    return re.sub(r'[/\\:*?"<>|]', '_', name)


# --- Left pane: filesystem navigator ---

class FilesystemPane(ttk.Frame):
    def __init__(self, parent, **kw):
        super().__init__(parent, **kw)
        self._path = start_dir(_load_prefs().get("left", "folder", fallback=""))
        self._saved_path = self._path
        self._entries = []
        self._build()
        self._load()

    def _build(self):
        self._hdr = tk.StringVar()
        ttk.Label(self, textvariable=self._hdr, anchor="w",
                  padding=(6, 3)).pack(fill="x")

        nav = ttk.Frame(self)
        nav.pack(fill="x")
        file_btn  = self._file_btn = ttk.Menubutton(nav, text="File")
        file_menu = tk.Menu(file_btn, tearoff=False)
        file_menu.add_command(label="New directory…", command=self._mkdir)
        file_menu.add_command(label="New image…",     command=self._new_image,
                              state="normal" if _C1541 else "disabled")
        file_menu.add_separator()
        file_menu.add_command(label="Move to Trash…", command=self._trash_selected)
        file_btn["menu"] = file_menu
        file_btn.pack(side="left", padx=4, pady=2)
        self._refresh_btn = ttk.Button(nav, text="Refresh", command=self._load)
        self._refresh_btn.pack(side="left", padx=2, pady=2)
        self._write_btn = ttk.Button(nav, text="Write →", command=lambda: self.event_generate("<<WriteRequest>>"))
        self._write_btn.pack(side="right", padx=4, pady=2)

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True)

        self.lb = tk.Listbox(frame, font=("Menlo", 11),
                             selectmode="extended", exportselection=False,
                             activestyle="none", relief="flat", bd=0,
                             highlightthickness=0)
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.lb.yview)
        self.lb.configure(yscrollcommand=vsb.set)
        self.lb.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        # While an operation uses this folder, a "Frozen" bindtag in front swallows clicks and
        # keys (set_frozen); the listbox itself stays enabled so _load can still refill it.
        self.bind_class("Frozen", "<Button>", lambda e: "break")
        self.bind_class("Frozen", "<B1-Motion>", lambda e: "break")
        self.bind_class("Frozen", "<Key>", lambda e: "break")
        self._lb_fg = self.lb.cget("foreground")
        self.lb.bind("<Double-1>",        self._on_double)
        self.lb.bind("<Return>",          self._on_double)
        self.lb.bind("<Command-Up>",      lambda e: self._go_up())
        self.lb.bind("<Command-BackSpace>", lambda e: self._trash_selected())
        self.lb.bind("<Command-c>",       lambda e: self.copy_selected(full=False) or "break")
        self.lb.bind("<Command-v>",       lambda e: self.paste_locate(follow=False) or "break")
        self.lb.bind("<KeyPress>",        self._on_type_key)
        self._typed, self._typed_at = "", 0.0
        for seq in ("<Command-V>", "<Shift-Command-v>", "<Shift-Command-V>"):
            self.lb.bind(seq, lambda e: self.paste_locate(follow=True) or "break")
        for seq in ("<Command-C>", "<Shift-Command-c>", "<Shift-Command-C>"):
            self.lb.bind(seq, lambda e: self.copy_selected(full=True) or "break")
        self.lb.bind("<<ListboxSelect>>", lambda e: self._update_sel())
        self.lb.bind("<Button-1>",        lambda e: self.after(0, lambda: _deselect_if_empty(self.lb, e.y, self._update_sel)))
        _bind_mac_multiselect(self.lb)

        self._stats_var = tk.StringVar()
        self._sel_var   = tk.StringVar()
        ttk.Label(self, textvariable=self._stats_var, anchor="w", padding=(6, 2)).pack(fill="x")
        ttk.Label(self, textvariable=self._sel_var,   anchor="w", padding=(6, 2)).pack(fill="x")

    def set_frozen(self, frozen):
        """Lock the pane while a drive operation reads from or writes into its folder."""
        tags = [t for t in self.lb.bindtags() if t != "Frozen"]
        self.lb.bindtags(tuple((["Frozen"] if frozen else []) + tags))
        self.lb.configure(foreground="#808080" if frozen else self._lb_fg)
        for b in (self._file_btn, self._refresh_btn):
            b.configure(state="disabled" if frozen else "normal")

    def _update_sel(self):
        files = self.selected_files()
        if not files:
            self._sel_var.set("")
            return
        image_exts = {".d64", ".d71", ".d81"}
        images = [(n, p) for n, p in files if os.path.splitext(n)[1].lower() in image_exts]
        prgs   = [(n, p) for n, p in files if os.path.splitext(n)[1].lower() not in image_exts]
        if images and prgs:
            self._sel_var.set("Mixed selection — images and files can't be written together.")
        elif len(images) > 1:
            self._sel_var.set(f"{len(images)} images selected — write supports one at a time.")
        elif len(images) == 1:
            name, path = images[0]
            size = os.path.getsize(path)
            fmt  = IMAGE_FORMATS.get(size)
            if fmt:
                label, _, _, _ = fmt
                kb = size // 1024
                base_msg = f"1 image: {label}, {kb} kB"
                self._sel_var.set(base_msg)
                if _C1541:
                    self._query_image_blocks_free(path, base_msg)
            else:
                self._sel_var.set(f"1 image: unknown format ({size:,} bytes)")
        else:
            total_bytes  = sum(os.path.getsize(p) for _, p in prgs)
            total_blocks = math.ceil(total_bytes / 254)
            kb = total_bytes // 1024
            n  = len(prgs)
            self._sel_var.set(f"{n} file{'s' if n > 1 else ''} selected,  {total_blocks} blocks ({kb} kB)")
        self.event_generate("<<SelectionChanged>>")

    def _query_image_blocks_free(self, path, base_msg):
        self._img_query_path = path
        def _run():
            try:
                r = subprocess.run([_C1541, "-attach", path, "-dir"],
                                   capture_output=True, text=True, timeout=5)
                m = re.search(r'(\d+)\s+blocks?\s+free', r.stdout, re.IGNORECASE)
                if m:
                    blocks = int(m.group(1))
                    def _update():
                        if getattr(self, '_img_query_path', None) == path:
                            self._sel_var.set(f"{base_msg}  ·  {blocks} blocks free")
                    self.after(0, _update)
            except Exception:
                pass
        threading.Thread(target=_run, daemon=True).start()

    def _remember_folder(self):
        """Save the current folder for the next start, when it changed (at every change, not
        at close: a quit that skips the close handler would lose it)."""
        if self._path == getattr(self, "_saved_path", None):
            return
        self._saved_path = self._path
        try:
            cfg = _load_prefs()
            if "left" not in cfg:
                cfg["left"] = {}
            cfg["left"]["folder"] = self._path
            _save_prefs(cfg)
        except Exception:
            pass

    def _load(self, select_name=None):
        """List the current folder. A `..` entry comes first (except at /); select_name,
        if given, is selected and scrolled into view (the folder we just came up from)."""
        self._remember_folder()
        self._hdr.set(self._path)
        self.lb.delete(0, tk.END)
        self._entries = []
        parent = os.path.dirname(self._path)
        if parent != self._path:
            self._entries.append(("..", True, parent))
            self.lb.insert(tk.END, "  ../")
        try:
            raw = sorted(os.scandir(self._path),
                         key=lambda e: (not e.is_dir(), e.name.lower()))
        except PermissionError:
            return
        visible = [(e, e.is_dir()) for e in raw
                   if not e.name.startswith(".")
                   and (e.is_dir() or os.path.splitext(e.name)[1].lower() in RELEVANT_EXTENSIONS)]
        col_w = max((len(e.name) + (1 if d else 0) for e, d in visible), default=20) + 2
        total_kb = 0
        for e, is_dir in visible:
            if is_dir:
                self._entries.append((e.name, True, e.path))
                self.lb.insert(tk.END, f"  {e.name + '/':<{col_w}}")
            else:
                sz_bytes = e.stat().st_size
                total_kb += sz_bytes // 1024
                sz = _fmt_size(sz_bytes)
                self._entries.append((e.name, False, e.path))
                self.lb.insert(tk.END, f"  {e.name:<{col_w}} {sz:>8}")
        files_only = [e for e, d in visible if not d]
        dirs_only  = [e for e, d in visible if d]
        parts = []
        if dirs_only:  parts.append(f"{len(dirs_only)} folder{'s' if len(dirs_only) > 1 else ''}")
        if files_only: parts.append(f"{len(files_only)} file{'s' if len(files_only) > 1 else ''}  ·  {total_kb} kB")
        self._stats_var.set("  ·  ".join(parts) if parts else "")
        self._sel_var.set("")
        if select_name is not None:
            for i, (n, _, _) in enumerate(self._entries):
                if n == select_name and n != "..":
                    self.lb.selection_set(i)
                    self.lb.see(i)
                    break

    def _on_double(self, _event):
        sel = self.lb.curselection()
        if not sel:
            return
        name, is_dir, path = self._entries[sel[0]]
        if name == "..":
            self._go_up()
        elif is_dir:
            self._path = path
            self._load()
        elif _C1541 and os.path.splitext(name)[1].lower() in {".d64", ".d71", ".d81"}:
            self._open_image_view(path, name)

    def _open_image_view(self, path, name):
        dlg = tk.Toplevel(self)
        dlg.title(name)
        dlg.resizable(True, True)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)
        dlg.geometry("480x340")      # placed by _center_dialog

        ttk.Button(dlg, text="Close", command=dlg.destroy).pack(side="bottom", pady=6)

        frame = ttk.Frame(dlg)
        frame.pack(fill="both", expand=True, padx=6, pady=(6, 0))
        txt = tk.Text(frame, font=("Menlo", 11), state="disabled",
                      relief="flat", bd=0, highlightthickness=0, wrap="none")
        vsb = ttk.Scrollbar(frame, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)

        _noise = re.compile(
            r'^(OPENCBM:|D\d{2} disk image |Unit \d+ drive \d+:|Loading directory image|/\S+$)',
            re.IGNORECASE)

        def _run():
            try:
                r = subprocess.run([_C1541, "-attach", path, "-dir"],
                                   capture_output=True, text=True, timeout=10)
                lines = [l for l in r.stdout.splitlines() if not _noise.match(l)]
                output = "\n".join(lines).strip() or r.stderr.strip() or "(no output)"
            except Exception as e:
                output = str(e)
            def _fill():
                txt.configure(state="normal")
                txt.insert("1.0", output)
                txt.configure(state="disabled")
            try:
                dlg.after(0, _fill)
            except Exception:
                pass
        threading.Thread(target=_run, daemon=True).start()

    def _go_up(self):
        parent = os.path.dirname(self._path)
        if parent != self._path:
            came_from = os.path.basename(self._path)
            self._path = parent
            self._load(select_name=came_from)

    def _trash_selected(self):
        """Move the selected files and folders to the macOS Trash (Finder's Put Back works).
        For clearing out test and intermediate files without leaving the app; copying,
        moving and renaming stay with the Finder (README, "Local pane")."""
        items = [(n, d, p) for i in self.lb.curselection()
                 for n, d, p in [self._entries[i]] if n != ".."]
        if not items:
            messagebox.showinfo("Move to Trash", "Select the files or folders to move first.")
            return
        lines = []
        for n, d, p in items[:12]:
            if d:
                try:
                    k = sum(len(fs) + len(ds) for _, ds, fs in os.walk(p))
                except OSError:
                    k = 0
                lines.append(f"  {n}/" + (f"  ({k} item{'s' if k != 1 else ''} inside)" if k else "  (empty)"))
            else:
                lines.append(f"  {n}")
        if len(items) > 12:
            lines.append(f"  … and {len(items) - 12} more")
        what = (f'"{items[0][0]}"' if len(items) == 1 else f"these {len(items)} items")
        # OK is the default (Antti, 2026-11-25): the Trash is recoverable (Finder's Put Back).
        if not messagebox.askokcancel("Move to Trash",
                f"Move {what} to the Trash?\n\n" + "\n".join(lines),
                icon="warning", default="ok"):
            return
        paths = [p for _, _, p in items]
        try:
            if os.path.exists("/usr/bin/trash"):
                r = subprocess.run(["/usr/bin/trash", *paths],
                                   capture_output=True, text=True, timeout=60)
            else:   # before macOS 15: ask the Finder
                script = ("on run argv\n tell application \"Finder\"\n"
                          "  repeat with p in argv\n delete (POSIX file p as alias)\n end repeat\n"
                          " end tell\nend run")
                r = subprocess.run(["osascript", "-e", script, *paths],
                                   capture_output=True, text=True, timeout=60)
            failed = [p for p in paths if os.path.lexists(p)]
        except Exception as e:
            r, failed = None, paths
            err = str(e)
        else:
            err = (r.stderr or r.stdout or "").strip()
        self._load()
        if failed:
            messagebox.showerror("Move to Trash",
                "Couldn't move to the Trash:\n" +
                "\n".join("  " + os.path.basename(p) for p in failed[:12]) +
                (f"\n\n{err}" if err else "") +
                "\n\nNothing was deleted for good.")

    def _mkdir(self):
        dlg = tk.Toplevel(self)
        dlg.title("New folder")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)
        dlg.geometry("320x80")      # placed by _center_dialog
        ttk.Label(dlg, text="Folder name:", padding=(12, 10)).pack(side="left")
        name_var = tk.StringVar()
        entry = ttk.Entry(dlg, textvariable=name_var, width=20)
        entry.pack(side="left", padx=(0, 8))
        entry.focus_set()
        def _do():
            name = name_var.get().strip()
            if not name:
                dlg.destroy()
                return
            path = os.path.join(self._path, name)
            try:
                os.mkdir(path)
                self._load()
            except OSError as e:
                messagebox.showerror("Mkdir failed", str(e))
            dlg.destroy()
        entry.bind("<Return>", lambda e: _do())
        ttk.Button(dlg, text="OK", command=_do).pack(side="left")

    def _new_image(self):
        dlg = tk.Toplevel(self)
        dlg.title("New disk image")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)

        # --- image type ---
        type_frame = ttk.LabelFrame(dlg, text="Image type", padding=(8, 4))
        type_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(10, 4))
        type_var = tk.StringVar(value="d64")
        for fmt in ("d64", "d71", "d81"):
            rb = ttk.Radiobutton(type_frame, text=fmt, variable=type_var, value=fmt,
                                 command=lambda: _on_type())
            if fmt != "d64":
                rb.configure(state="disabled")
            rb.pack(side="left", padx=8)

        # --- disk identity ---
        id_frame = ttk.LabelFrame(dlg, text="Disk", padding=(8, 4))
        id_frame.grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=4)

        ttk.Label(id_frame, text="Disk name:").grid(row=0, column=0, sticky="e", padx=4, pady=3)
        diskname_var = tk.StringVar()
        ttk.Entry(id_frame, textvariable=diskname_var, width=18).grid(row=0, column=1, sticky="w", padx=4)

        ttk.Label(id_frame, text="Disk ID:").grid(row=1, column=0, sticky="e", padx=4, pady=3)
        diskid_var = tk.StringVar(value="00")
        ttk.Entry(id_frame, textvariable=diskid_var, width=4).grid(row=1, column=1, sticky="w", padx=4)


        # --- filename ---
        out_frame = ttk.LabelFrame(dlg, text="Output", padding=(8, 4))
        out_frame.grid(row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=4)
        ttk.Label(out_frame, text="Filename:").grid(row=0, column=0, sticky="e", padx=4, pady=3)
        fname_var = tk.StringVar()
        fname_entry = ttk.Entry(out_frame, textvariable=fname_var, width=24)
        fname_entry.grid(row=0, column=1, sticky="w", padx=4)

        # bidirectional sync: diskname ↔ filename
        _syncing = [False]
        def _sync_name_to_file(*_):
            if _syncing[0]: return
            _syncing[0] = True
            raw = diskname_var.get().strip()
            if raw:
                safe = re.sub(r'[^a-zA-Z0-9_-]', '_', raw).lower()
                fname_var.set(f"{safe}.{type_var.get()}")
            _syncing[0] = False
        def _sync_file_to_name(*_):
            if _syncing[0]: return
            _syncing[0] = True
            raw = fname_var.get().strip()
            base = re.sub(r'\.[^.]+$', '', raw)
            if base and not diskname_var.get().strip():
                diskname_var.set(base[:16])
            _syncing[0] = False
        diskname_var.trace_add("write", _sync_name_to_file)
        fname_var.trace_add("write",    _sync_file_to_name)

        def _on_type():
            fmt = type_var.get()
            state = "normal" if fmt == "d64" else "disabled"
            track_35.configure(state=state)
            track_40.configure(state=state)
            # update filename extension
            cur = fname_var.get().strip()
            if cur:
                base = re.sub(r'\.[^.]+$', '', cur)
                _syncing[0] = True
                fname_var.set(f"{base}.{fmt}")
                _syncing[0] = False

        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=3, column=0, columnspan=2, pady=(4, 10))

        def _do():
            if not _C1541:
                messagebox.showerror("c1541 not found",
                    "VICE is not installed. Install VICE to create disk images.")
                return
            diskname = diskname_var.get().strip()[:16] or "unnamed"
            disk_id  = (diskid_var.get().strip()[:2] or "00").lower()
            fmt      = type_var.get()
            fname    = fname_var.get().strip()
            if not fname:
                fname = f"{re.sub(r'[^a-zA-Z0-9_-]', '_', diskname).lower()}.{fmt}"
            if not fname.lower().endswith(f".{fmt}"):
                fname += f".{fmt}"
            out_path = os.path.join(self._path, fname)
            dlg.destroy()

            r = subprocess.run(
                [_C1541, "-format", f"{diskname.lower()},{disk_id}", fmt, out_path],
                capture_output=True, text=True)
            if r.returncode != 0:
                messagebox.showerror("Create failed", r.stderr.strip() or r.stdout.strip())
                return
            self._load()

        ttk.Button(btn_frame, text="Create", command=_do).pack(side="left", padx=8)
        ttk.Button(btn_frame, text="Cancel", command=dlg.destroy).pack(side="left", padx=8)

    def current_dir(self):
        return self._path

    TYPE_PAUSE = 1.0        # seconds: a longer pause between keys starts a new search
    _MODIFIERS = 0x04 | 0x08 | 0x10     # Control, Mod1 (⌘ on macOS), Mod2 (⌥ on macOS)

    def _on_type_key(self, event):
        """Type-to-select, as in Finder (Antti, 2026-11-26; Tk's Listbox has none): printable
        keys without ⌘/⌃/⌥ go to type_select. Other keys (arrows, Return, shortcuts) pass."""
        ch = event.char
        if len(ch) != 1 or not ch.isprintable() or event.state & self._MODIFIERS:
            return None
        self.type_select(ch, time.monotonic())
        return "break"

    def type_select(self, ch, now):
        """Add ch to the typed prefix (or start a new one after TYPE_PAUSE) and select the
        first name, folders and files alike, that starts with it, ignoring case. No match:
        the selection stays."""
        if now - self._typed_at > self.TYPE_PAUSE:
            self._typed = ""
        self._typed_at = now
        self._typed += ch.lower()
        for i, (name, _, _) in enumerate(self._entries):
            if name != ".." and name.lower().startswith(self._typed):
                self.lb.selection_clear(0, tk.END)
                self.lb.selection_set(i)
                self.lb.activate(i)
                self.lb.see(i)
                self._update_sel()
                return i
        return None

    def paste_locate(self, follow=False):
        """Find what the clipboard names and select it (Antti, 2026-11-26). ⌘V (follow=False):
        file names in the current folder only; a full path counts by its last part. ⇧⌘V
        (follow=True): paths; the pane opens the folder of the first full path (~ allowed)
        first. Lookup: exact, then ignoring case. The status bar says what wasn't found, and
        when a file exists but isn't listed (not a Commodore file). Antti's rule: ⌘ for
        files, ⇧⌘ for paths and folders, as with ⌘C / ⇧⌘C."""
        app = self.winfo_toplevel()
        say = getattr(app, "_set_status", lambda t: None)
        try:
            text = self.clipboard_get()
        except tk.TclError:
            say("The clipboard has no text to look for.")
            return
        wanted = []
        for line in text.splitlines():
            line = line.strip().strip("'\"")
            if not line:
                continue
            p = os.path.expanduser(line).rstrip("/") or "/"
            folder_, name_ = os.path.split(p) if os.path.isabs(p) else (None, line)
            wanted.append((folder_ if follow else None, name_))
        if not wanted:
            say("The clipboard has no text to look for.")
            return
        folder = next((f for f, _ in wanted if f), None)
        prefix = ("No path on the clipboard; looked in this folder. "
                  if follow and folder is None else "")
        if folder is not None:
            if not os.path.isdir(folder):
                say(f"No such folder: {folder}")
                return
            if os.path.normpath(folder) != os.path.normpath(self._path):
                self._path = folder
                self._load()
        names = [e[0] for e in self._entries]
        self.lb.selection_clear(0, tk.END)
        found, missing, hidden = [], [], []
        for f, n in wanted:
            if f is not None and os.path.normpath(f) != os.path.normpath(self._path):
                missing.append(n)
                continue
            i = names.index(n) if n in names else next(
                (k for k, x in enumerate(names) if x.lower() == n.lower() and x != ".."), None)
            if i is not None:
                found.append(i)
            elif os.path.exists(os.path.join(self._path, n)):
                hidden.append(n)
            else:
                missing.append(n)
        for i in found:
            self.lb.selection_set(i)
        if found:
            self.lb.see(found[0])
            self.lb.activate(found[0])
        self._update_sel()
        notes = []
        if hidden:          # file names stay exactly as they are: no capitalising
            notes.append(f"Here but not listed (not a Commodore file): {', '.join(hidden)}.")
        if missing:
            notes.append(f"Not found: {', '.join(missing)}.")
        say(prefix + " ".join([f"Selected {len(found)}." if found else "Nothing selected."] + notes))

    def copy_selected(self, full):
        """⌘C: the selected names; ⇧⌘C (full=True): their full paths. Folders too, not "..";
        one per line."""
        picked = [self._entries[i] for i in self.lb.curselection() if self._entries[i][0] != ".."]
        _copy_to_clipboard(self, [path if full else name for name, _, path in picked],
                           "paths" if full else "names")

    def selected_files(self):
        """Return list of (name, path) for selected non-directory entries."""
        result = []
        for i in self.lb.curselection():
            name, is_dir, path = self._entries[i]
            if not is_dir:
                result.append((name, path))
        return result


# --- Right pane: CBM directory ---

class CbmDirPane(ttk.Frame):
    def __init__(self, parent, **kw):
        super().__init__(parent, **kw)
        self._entries = []
        self._build()

    def copy_selected(self):
        """⌘C (and ⇧⌘C: a file on the drive has no Mac path): the selected names as shown,
        upper case as on a Commodore; one per line."""
        _copy_to_clipboard(self, [cbm_display(self._entries[i][1]) for i in self.lb.curselection()],
                           "names")

    def _build(self):
        self._hdr = tk.StringVar(value=f"{DRIVE}:  (not refreshed)")
        self.no_disk = False            # the last listing said "no readable disk" (74/21)
        self.problem = None             # the header text when the last listing was a drive error
        self.disk_name = ""
        self.disk_id = ""
        ttk.Label(self, textvariable=self._hdr, anchor="w",
                  padding=(6, 3)).pack(fill="x")

        nav = ttk.Frame(self)
        nav.pack(fill="x")

        read_btn  = ttk.Menubutton(nav, text="← Read")
        read_menu = tk.Menu(read_btn, tearoff=False)
        read_menu.add_command(label="Read file(s)", command=lambda: self.event_generate("<<ReadRequest>>"))
        read_menu.add_command(label="Read image",   command=lambda: self.event_generate("<<ReadImageRequest>>"))
        read_menu.add_command(label="Read to image…",
                              command=lambda: self.event_generate("<<ReadToImageRequest>>"),
                              state="disabled")
        read_menu.add_separator()
        read_menu.add_command(label="Salvage image (last resort)…",
                              command=lambda: self.event_generate("<<SalvageRequest>>"))
        read_btn["menu"] = read_menu
        self._read_menu = read_menu
        read_btn.pack(side="left", padx=4, pady=2)

        drive_btn  = ttk.Menubutton(nav, text="Drive")
        drive_menu = tk.Menu(drive_btn, tearoff=False)
        drive_menu.add_command(label="Detect",  command=lambda: self.event_generate("<<DetectRequest>>"))
        drive_menu.add_command(label="Refresh", command=lambda: self.event_generate("<<RefreshRequest>>"))
        drive_menu.add_command(label="Reset",   command=lambda: self.event_generate("<<ResetRequest>>"))
        drive_btn["menu"] = drive_menu
        self._drive_menu = drive_menu
        self.drive_var   = tk.StringVar(value=DRIVE)
        self._drive_btn  = drive_btn
        self.set_drives([])
        drive_btn.pack(side="right", padx=4, pady=2)

        disk_btn  = ttk.Menubutton(nav, text="Disk")
        disk_menu = tk.Menu(disk_btn, tearoff=False)
        # Three sections by what they do to the disk, each under a heading (a disabled item),
        # so nobody has to guess which ones destroy the contents (Antti, 2026-12-02).
        disk_menu.add_command(label="Reads only", state="disabled")
        disk_menu.add_command(label="Check health…", command=lambda: self.event_generate("<<HealthRequest>>"))
        disk_menu.add_separator()
        disk_menu.add_command(label="Changes the disk", state="disabled")
        disk_menu.add_command(label="Rename…",  command=lambda: self.event_generate("<<RenameDiskRequest>>"))
        disk_menu.add_command(label="FB-ify…",  command=lambda: self.event_generate("<<FBifyRequest>>"))
        disk_menu.add_command(label="Sort…",    command=lambda: self.event_generate("<<SortRequest>>"))
        disk_menu.add_command(label="Rebuild…", command=lambda: self.event_generate("<<RebuildRequest>>"))
        disk_menu.add_command(label="Undo Sort / FB-ify / Make first…",
                              command=lambda: self.event_generate("<<UndoRequest>>"))
        disk_menu.add_separator()
        disk_menu.add_command(label="Erases everything on the disk", state="disabled")
        disk_menu.add_command(label="Format…",  command=lambda: self.event_generate("<<FormatRequest>>"))
        disk_menu.add_command(label="Test for reuse…",
                              command=lambda: self.event_generate("<<ReuseTestRequest>>"))
        disk_menu.add_command(label="Erase…",   command=lambda: self.event_generate("<<EraseRequest>>"))
        disk_btn["menu"] = disk_menu
        disk_btn.pack(side="right", padx=2, pady=2)

        file_btn  = ttk.Menubutton(nav, text="File")
        file_menu = tk.Menu(file_btn, tearoff=False)
        file_menu.add_command(label="Scratch…", command=lambda: self.event_generate("<<ScratchRequest>>"))
        file_menu.add_command(label="Rename…",  command=lambda: self.event_generate("<<RenameRequest>>"))
        file_menu.add_command(label="Copy…",    command=lambda: self.event_generate("<<CopyRequest>>"))
        file_menu.add_command(label="Make first (LOAD\"*\")…",
                              command=lambda: self.event_generate("<<MakeFirstRequest>>"))
        file_btn["menu"] = file_menu
        file_btn.pack(side="right", padx=2, pady=2)
        self._menubuttons = [read_btn, drive_btn, disk_btn, file_btn]

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True)

        self.lb = tk.Listbox(frame, font=("Menlo", 11),
                             selectmode="extended", exportselection=False,
                             activestyle="none", relief="flat", bd=0,
                             highlightthickness=0)
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.lb.yview)
        self.lb.configure(yscrollcommand=vsb.set)
        self.lb.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.lb.bind("<<ListboxSelect>>", lambda e: self._update_sel_status())
        for seq in ("<Command-c>", "<Command-C>", "<Shift-Command-c>", "<Shift-Command-C>"):
            self.lb.bind(seq, lambda e: self.copy_selected() or "break")
        self.lb.bind("<Button-1>",        lambda e: self.after(0, lambda: _deselect_if_empty(self.lb, e.y, self._update_sel_status)))
        _bind_mac_multiselect(self.lb)

        self._status     = tk.StringVar(value="")
        self._sel_status = tk.StringVar(value="")
        ttk.Label(self, textvariable=self._status,    anchor="w", padding=(6, 2)).pack(fill="x")
        ttk.Label(self, textvariable=self._sel_status, anchor="w", padding=(6, 2)).pack(fill="x")

    def set_drives(self, drives):
        """Rebuild the drive choices under Detect/Refresh from [(unit, model)]."""
        self.models = dict(drives)          # for the disk-change watch
        m = self._drive_menu
        if m.index("end") is not None and m.index("end") > 2:
            m.delete(3, "end")
        m.add_separator()
        if not drives:
            m.add_command(label="(no drives detected)", state="disabled")
        for unit, model in drives:
            m.add_radiobutton(label=f"Use drive {unit}: {model}", value=unit,
                              variable=self.drive_var,
                              command=lambda: self.event_generate("<<DriveSelected>>"))
        self.drive_var.set(DRIVE)
        self._drive_btn.configure(text=f"Drive {DRIVE}")

    def _apply_dir(self, raw):
        """Apply a raw cbm_dir result to the UI. Must be called on the main thread.
        Returns True when it reported an error in the status bar itself."""
        app = self.winfo_toplevel()
        if hasattr(app, "_watch_listed"):
            app.after(0, lambda: app._watch_listed(raw))
        problem = None if raw.startswith("Error") else dir_drive_error(raw)
        if problem:
            # No disk, or no directory to show (Antti, 2026-12-02): say so in place of the
            # name and ID, not as an empty ""; the status bar keeps what it said (the bus,
            # the drive model) and adds a note. Progress text ("Refreshing…") is replaced.
            self.disk_name, self.disk_id, self._entries = "", "", []
            self.no_disk = problem[0] == "no readable disk"
            self.problem = problem[0]
            self._hdr.set(f"{DRIVE}:  {problem[0]}")
            self.lb.delete(0, tk.END)
            self._status.set("")
            self._sel_status.set("")
            app = self.winfo_toplevel()
            now = app._sv.get().strip()
            app._set_status(problem[1] if not now or now.endswith("…") else f"{now}  {problem[1]}")
            return True
        if raw.startswith("Error"):
            app = self.winfo_toplevel()
            no_answer = raw == NO_DRIVE or raw.startswith(f"Error: drive {DRIVE} doesn't answer")
            self._hdr.set(f"{DRIVE}:  no answer" if no_answer else f"{DRIVE}:  error")
            self._status.set("")
            self._sel_status.set("")
            app._set_status(raw[len("Error: "):])
            if raw == NO_DRIVE:
                app._have_drives = False     # the dot turns grey at the end of the refresh
            return True
        self.no_disk, self.problem = False, None
        disk_name, disk_id, entries, blocks_free = parse_cbm_dir(raw)
        self.disk_name = disk_name     # last disk name read; the header text can say "refreshing…"
        # The ID alone: its two characters, without the DOS type. Not split(): the Lykia disk
        # lists it as one field, "2022", and Undo looked for a backup of ID 2022 (2026-12-08).
        self.disk_id = disk_id[:2] if disk_id else ""
        self._hdr.set(f'{DRIVE}:  "{cbm_display(disk_name)}"  {cbm_display(disk_id)}')
        if blocks_free is not None:
            kb_free = blocks_free * 254 // 1024
            self._status.set(f"{len(entries)} files  ·  {blocks_free} blocks ({kb_free} kB) free")
        else:
            self._status.set("")
        self._entries = entries
        self.lb.delete(0, tk.END)
        for blk, name, ftype in entries:
            quoted = f'"{cbm_display(name)}"'
            self.lb.insert(tk.END, f"  {blk:>4}  {quoted:<18}  {cbm_display(ftype)}")
        self._sel_status.set("")

    def refresh(self):
        app = self.winfo_toplevel()
        if app._ops:                    # the bus is busy: refresh when it's free
            app._refresh_pending = True
            return
        self._hdr.set(f"{DRIVE}:  refreshing…")
        self.lb.delete(0, tk.END)
        self._status.set("")
        self._entries = []

        def _run():
            raw = cbm_dir(DRIVE)
            self.after(0, lambda: self._apply_dir(raw))

        app._start_op("Refreshing", _run)

    def _update_sel_status(self):
        sel = self.lb.curselection()
        if not sel:
            self._sel_status.set("")
            return
        entries = [self._entries[i] for i in sel]
        total_blocks = sum(blk for blk, _, _ in entries)
        kb = total_blocks * 254 // 1024
        n = len(entries)
        self._sel_status.set(f"{n} file{'s' if n > 1 else ''} selected,  {total_blocks} blocks ({kb} kB)")

    def selected_entries(self):
        return [self._entries[i] for i in self.lb.curselection()]

    def blocks_free(self):
        m = re.search(r'·\s*(\d+)\s*blocks', self._status.get())
        return int(m.group(1)) if m else None


# --- Main window ---

class DiskMasher(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Diskmasher")
        # Every dialog opens centered on the main window (Antti, 2026-12-01: they opened at
        # different places). One rule for all, nothing remembered per kind.
        self.bind_class("Toplevel", "<Map>", self._center_dialog, add="+")
        self.version = program_version()
        log_event(f"--- Diskmasher {self.version['text']} started")
        self._build_menubar()
        # One drive operation at a time: _start_op counts running operations; while any
        # runs, the drive menus and Write are disabled and a refresh waits for the end.
        self._ops = 0
        self._local_ops = 0             # of those, operations using the left pane's folder
        self._op_label = ""
        self._have_drives = False       # set by detect and Cancel's bus check
        self._multi_drives = False      # the last detect found more than one drive
        self._stalls_at_start = STALL_COUNT
        global STALL_HOOK               # a stalled tool's retry shows in the status bar at once
        STALL_HOOK = lambda msg: self.after(0, lambda: self._set_status(msg))
        self._refresh_pending = False
        # Disk change detection: a poll every DISK_WATCH_EVERY ms while the bus is idle. It
        # isn't an operation (no busy dot, menus stay usable); it holds _bus_lock for its
        # 0.05 s read, and an operation waits for that lock before its first command.
        self._bus_lock = threading.Lock()
        self._watch_busy = False
        self._watch_quiet = False       # a change was seen: quiet until the next listing
        self._watch_resets = RESET_COUNT    # resets sent up to the last listing
        self._watch_fails = 0           # failed reads in a row
        self._watch_paused = False      # the drive stopped answering: no polls until a listing
        self.after(DISK_WATCH_EVERY, self._watch_disk)
        self.geometry("1100x660+120+80")
        self.minsize(750, 420)
        self._build_toolbar()
        self._build_panes()
        self._build_statusbar()
        if _C1541 is None:
            def _on_detect_done():
                self.cbm_pane.refresh()
                self._set_status("VICE/c1541 not found — disk image features unavailable.")
            self._detect_drives(on_done=_on_detect_done)
        else:
            self._detect_drives(on_done=self.cbm_pane.refresh)
        self._restore_prefs()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if not _load_prefs().getboolean("startup", "hide_warning", fallback=False):
            self.after(300, self._show_startup_warning)

    STARTUP_PARAGRAPHS = (
        "Diskmasher works with real floppy disks, many of them 30 to 40 years old.",
        "Old magnetic media is fragile. The coating weakens and can start to shed, and any "
        "read or write, even in a healthy drive, can damage such a disk beyond repair. A "
        "shedding disk can also leave dirt on the drive's head that harms the next disk.")
    STARTUP_BULLETS = (
        "If a disk's contents matter, read it to an image first, before anything else, a "
        "health check included. Every pass over a fragile disk can be its last, so make the "
        "first one count.",
        "Keep rare originals write-protected (opaque tape over the notch).",
        "If a disk scrapes, squeaks or reads with many errors, stop and clean the head.",
        "For best results, have only one drive on the serial bus at a time: switch the "
        "others off and unplug them (a switched-off drive can still load the bus).")
    STARTUP_CLOSING = "You use Diskmasher at your own risk."
    STARTUP_WARNING = "\n\n".join(STARTUP_PARAGRAPHS + ("\n".join("• " + b for b in STARTUP_BULLETS),
                                                        STARTUP_CLOSING))

    def _center_dialog(self, event):
        """Center a Toplevel on the main window the first time it's shown."""
        w = event.widget
        if not isinstance(w, tk.Toplevel) or getattr(w, "_centered", False):
            return
        w._centered = True
        try:
            w.update_idletasks()
            ww, wh = w.winfo_width(), w.winfo_height()
            x = self.winfo_rootx() + (self.winfo_width() - ww) // 2
            y = self.winfo_rooty() + (self.winfo_height() - wh) // 2
            x = max(0, min(x, w.winfo_screenwidth() - ww))
            y = max(0, min(y, w.winfo_screenheight() - wh))
            w.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass

    def _build_menubar(self):
        """The macOS menu bar: Help → About Diskmasher. The drive and file menus stay in the
        window. The app menu's own About item opens the same dialog (tkAboutDialog)."""
        menubar = tk.Menu(self)
        help_menu = tk.Menu(menubar, name="help", tearoff=False)
        help_menu.add_command(label="About Diskmasher", command=self._show_about)
        menubar.add_cascade(label="Help", menu=help_menu)
        self.configure(menu=menubar)
        try:
            self.createcommand("tkAboutDialog", self._show_about)
        except tk.TclError:
            pass

    def about_text(self):
        v = self.version
        lines = [f"Version {v['text']}"]
        if v["time"]:
            lines.append(f"Program last changed {v['time']}" +
                         (", with uncommitted changes on top" if v["changes"] else ""))
        lines.append(f"Python {sys.version.split()[0]}, Tk {self.tk.call('info', 'patchlevel')}")
        lines.append(f"Running from {_HERE}")
        return "\n".join(lines)

    def _show_about(self):
        messagebox.showinfo("About Diskmasher", "Diskmasher", detail=self.about_text(), parent=self)

    def _show_startup_warning(self):
        """The warning about old media at start-up, until "Don't show again" is ticked
        (Antti, 2026-11-26); stored as [startup] hide_warning in prefs.ini."""
        dlg = tk.Toplevel(self)
        dlg.title("Before you start")
        dlg.resizable(False, False)
        dlg.transient(self)
        # Modal (Antti, 2026-11-26: the main window stayed usable behind it). Opened right
        # after start-up the window may not be on screen yet, and a grab on a window that
        # isn't viewable doesn't hold; so grab again once it's mapped.
        dlg.bind("<Map>", lambda e: e.widget is dlg and _grab(dlg))
        _grab(dlg)
        _take_focus(dlg)
        # Paragraphs as labels, bullets as a "•" column beside a wrapped text column, so a
        # wrapped bullet line starts under its text, not under the bullet.
        body = ttk.Frame(dlg, padding=(18, 16, 18, 6))
        body.pack(fill="x")
        width = 460
        for text in self.STARTUP_PARAGRAPHS:
            ttk.Label(body, text=text, wraplength=width, justify="left").pack(anchor="w", pady=(0, 10))
        bullets = ttk.Frame(body)
        bullets.pack(anchor="w", fill="x", pady=(0, 10))
        for i, text in enumerate(self.STARTUP_BULLETS):
            ttk.Label(bullets, text="•").grid(row=i, column=0, sticky="nw", padx=(4, 8), pady=(0, 4))
            ttk.Label(bullets, text=text, wraplength=width - 24, justify="left").grid(
                row=i, column=1, sticky="w", pady=(0, 4))
        ttk.Label(body, text=self.STARTUP_CLOSING, wraplength=width, justify="left").pack(anchor="w")
        hide = tk.BooleanVar(value=False)
        row = ttk.Frame(dlg, padding=(18, 4, 18, 14))
        row.pack(fill="x")
        ttk.Checkbutton(row, text="Don't show again", variable=hide).pack(side="left")

        def ok(_event=None):
            if hide.get():
                cfg = _load_prefs()
                if "startup" not in cfg:
                    cfg["startup"] = {}
                cfg["startup"]["hide_warning"] = "yes"
                _save_prefs(cfg)
            dlg.destroy()
        ttk.Button(row, text="OK", command=ok, default="active").pack(side="right")
        dlg.bind("<Return>", ok)
        dlg.protocol("WM_DELETE_WINDOW", ok)

    def _restore_prefs(self):
        global DRIVE
        cfg = _load_prefs()
        unit = cfg.get("drive", "unit", fallback="").strip()
        if unit.isdigit() and 4 <= int(unit) <= 30:
            DRIVE = unit
            self.cbm_pane.drive_var.set(DRIVE)
            self.cbm_pane._drive_btn.configure(text=f"Drive {DRIVE}")
            self.cbm_pane._hdr.set(f"{DRIVE}:  (not refreshed)")
        if "window" in cfg:
            geo = cfg["window"].get("geometry")
            if geo:
                self.geometry(geo)
        if "panes" in cfg:
            sash = cfg["panes"].get("sash")
            if sash:
                try:
                    self.after(50, lambda: self._paned.sashpos(0, int(sash)))
                except Exception:
                    pass

    def _on_close(self):
        cfg = _load_prefs()
        if "window" not in cfg:
            cfg["window"] = {}
        if "panes" not in cfg:
            cfg["panes"] = {}
        cfg["window"]["geometry"] = self.wm_geometry()
        try:
            cfg["panes"]["sash"] = str(self._paned.sashpos(0))
        except Exception:
            pass
        _save_prefs(cfg)
        self.destroy()

    def _build_toolbar(self):
        pass

    def _build_panes(self):
        # No grip mark in the middle of the separator (Antti, 2026-12-02: it serves no
        # purpose, the whole separator drags): the sash layouts without their grip element.
        style = ttk.Style(self)
        for orient, part in (("Horizontal", "hsash"), ("Vertical", "vsash")):
            try:
                style.layout(f"{orient}.Sash", [(f"Sash.{part}", {"sticky": "nswe"})])
            except tk.TclError:         # a theme without these elements: leave it as it is
                pass
        paned = ttk.PanedWindow(self, orient="horizontal")
        self._paned = paned
        paned.pack(fill="both", expand=True, padx=4, pady=4)
        self.fs_pane  = FilesystemPane(paned)
        self.cbm_pane = CbmDirPane(paned)
        paned.add(self.fs_pane,  weight=1)
        paned.add(self.cbm_pane, weight=0)
        self.fs_pane.bind("<<WriteRequest>>",        self._when_free(self._write_to_cbm))
        self.fs_pane.bind("<<SelectionChanged>>",    lambda e: self._update_read_to_image_state())
        self.cbm_pane.bind("<<DetectRequest>>",  self._when_free(self._detect_drives))
        self.cbm_pane.bind("<<DriveSelected>>",
                           lambda e: self._select_drive(self.cbm_pane.drive_var.get()))
        self.cbm_pane.bind("<<RefreshRequest>>", self._when_free(self._refresh_cbm))
        self.cbm_pane.bind("<<ResetRequest>>",   self._when_free(self._reset_bus))
        self.cbm_pane.bind("<<ReadRequest>>",   self._when_free(self._read_from_cbm))
        self.cbm_pane.bind("<<FormatRequest>>", self._when_free(self._format_disk))
        self.cbm_pane.bind("<<FBifyRequest>>",    self._when_free(self._fbify_disk))
        self.cbm_pane.bind("<<SortRequest>>",     self._when_free(self._sort_disk))
        self.cbm_pane.bind("<<RebuildRequest>>",  self._when_free(self._rebuild_disk))
        self.cbm_pane.bind("<<EraseRequest>>",    self._when_free(self._erase_disk))
        self.cbm_pane.bind("<<HealthRequest>>",   self._when_free(self._health_disk))
        self.cbm_pane.bind("<<ReuseTestRequest>>", self._when_free(self._reuse_test_disk))
        self.cbm_pane.bind("<<SalvageRequest>>",  self._when_free(self._salvage_image))
        self.cbm_pane.bind("<<UndoRequest>>",     self._when_free(self._undo_disk))
        self.cbm_pane.bind("<<RenameDiskRequest>>", self._when_free(self._rename_disk))
        self.cbm_pane.bind("<<ReadImageRequest>>",   self._when_free(self._read_image_from_cbm))
        self.cbm_pane.bind("<<ReadToImageRequest>>", self._when_free(self._read_to_image))
        self.cbm_pane.bind("<<ScratchRequest>>",     self._when_free(self._scratch_files))
        self.cbm_pane.bind("<<RenameRequest>>",      self._when_free(lambda: self._rename_or_copy(False)))
        self.cbm_pane.bind("<<CopyRequest>>",        self._when_free(lambda: self._rename_or_copy(True)))
        self.cbm_pane.bind("<<MakeFirstRequest>>",   self._when_free(self._make_first))

    def _update_read_to_image_state(self):
        if not _C1541:
            return
        left_files = self.fs_pane.selected_files()
        image_exts = {".d64", ".d71", ".d81"}
        enabled = (len(left_files) == 1
                   and os.path.splitext(left_files[0][0])[1].lower() in image_exts
                   and os.path.getsize(left_files[0][1]) in IMAGE_FORMATS)
        self.cbm_pane._read_menu.entryconfigure(2, state="normal" if enabled else "disabled")

    def _build_statusbar(self):
        # Flat, with a separator line above (sunken borders glared in dark mode), and the
        # right end padded so the dot clears the window's rounded corner.
        bar = ttk.Frame(self, padding=(6, 2, 14, 5))
        bar.pack(fill="x", side="bottom")
        ttk.Separator(self, orient="horizontal").pack(fill="x", side="bottom")
        self._build_busy_indicator(bar).pack(side="right")
        self._sv = tk.StringVar(value="Ready.  |  Multi-select: shift-click or cmd-click")
        # width=1: the label takes the room left of the dot and clips a long text, instead of
        # pushing it under the dot (Antti, 2026-12-03).
        lbl = ttk.Label(bar, textvariable=self._sv, anchor="w", width=1)
        self._status_lbl = lbl
        lbl.pack(fill="x", side="left", expand=True)
        lbl.bind("<Button-1>", lambda e: self._toggle_raw_error())
        self._status_text, self._raw_showing = self._sv.get(), False

    IDLE_GREEN, BUSY_RED, NO_DRIVE_GREY = "#27ae60", "#d62c1a", "#9a9a9a"
    # Idle after an operation that ended with an error: a click on the status bar shows it
    # (Antti, 2026-12-03).
    ERROR_YELLOW = "#e6b800"

    def _build_busy_indicator(self, parent):
        """A dot at the right of the status bar: flashing red while a drive operation runs
        (_show_busy), green when idle, grey when the last detect (or Cancel's bus check)
        found no drive. The status text says what's running."""
        box = ttk.Frame(parent)
        bg = ttk.Style().lookup("TFrame", "background") or "systemWindowBackgroundColor"
        self._busy_dot = tk.Canvas(box, width=12, height=12, highlightthickness=0, bg=bg)
        self._busy_oval = self._busy_dot.create_oval(1, 1, 11, 11, fill=self.NO_DRIVE_GREY,
                                                     outline="")
        self._busy_dot.pack(side="left")
        self._busy_blink = None
        return box

    def _blink(self):
        on = self._busy_dot.itemcget(self._busy_oval, "state") == "hidden"
        self._busy_dot.itemconfigure(self._busy_oval, state="normal" if on else "hidden")
        self._busy_blink = self.after(500, self._blink)

    def _start_op(self, label, target, local=False, fresh=False):
        """Run `target` in a worker thread as a drive operation. Call from the Tk thread.
        Operations started while one runs (a refresh at its end, Cancel's recovery) count
        as part of it; the bus is free again when the count is back to 0. local=True: the
        operation reads from or writes into the left pane's folder, so that pane is frozen
        until it ends (other operations leave it usable). fresh=True: reset the bus first
        (reset_and_settle), so the operation starts from a known drive state: transfer tools
        leave a 1571 in states that trip up the next command (2 MHz after d64copy/cbmread,
        71 after a Copy), and a reset always cured them. Operations whose worker already
        starts with a reset (disk check, d64copy, erase, Make first, Format) don't need it."""
        self._ops += 1
        if self._ops == 1:
            self._op_started = time.monotonic()     # the raw error view shows errors since
            self._op_label = label
            self._stalls_at_start = STALL_COUNT
            self._show_busy(True)
        if local:
            self._local_ops += 1
            if self._local_ops == 1:
                self.fs_pane.set_frozen(True)

        def wrapper():
            try:
                with self._bus_lock:        # a disk-change poll may be reading: let it finish
                    pass
                if fresh:
                    reset_and_settle()
                target()
            finally:
                self.after(0, lambda: self._end_op(local))
        threading.Thread(target=wrapper, daemon=True).start()

    def _watch_disk(self):
        """Disk change detection, on the Tk thread every DISK_WATCH_EVERY ms: when the bus is
        idle and the drive is a 1541 or 1570, read WPSW and the sensor in a thread (quietly),
        then act on disk_watch_step's answer."""
        self.after(DISK_WATCH_EVERY, self._watch_disk)
        model = getattr(self.cbm_pane, "models", {}).get(DRIVE, "")
        if (self._watch_busy or self._ops or self._refresh_pending or not self._have_drives
                or self._watch_paused or model not in DISK_WATCH_MODELS):
            return
        self._watch_busy = True
        drive = DRIVE

        resets = self._watch_resets

        def run():
            flags, failed = None, False
            try:
                with self._bus_lock:
                    if not self._ops:
                        flags = read_disk_flags(drive)
                        failed = flags is None
                        if flags and flags[0] and RESET_COUNT != resets:
                            # Set by our own reset, not a disk. With a disk in, ignored until
                            # the next listing, never cleared: the DOS forgets the disk ID at a
                            # reset (00 00) and learns it from the BAM on its next command,
                            # because of this flag; clearing it made every listing fail with
                            # 29 DISK ID MISMATCH until a reinsert (2026-12-03, after Write
                            # image). With the drive known empty there's no BAM to read, so
                            # clear it and listen again: otherwise an insertion after an
                            # operation that ended without a listing went unseen (2026-12-08,
                            # Write image's format refused on an empty drive).
                            if drive in _NO_DISK:
                                clear_disk_flag(drive)
                                self.after(0, lambda: setattr(self, "_watch_resets", RESET_COUNT))
                            flags = None
            finally:
                self.after(0, lambda: self._watch_result(drive, flags, failed))
        threading.Thread(target=run, daemon=True).start()

    def _watch_result(self, drive, flags, failed=False):
        self._watch_busy = False
        self._watch_fails = self._watch_fails + 1 if failed else 0
        if self._watch_fails >= DISK_WATCH_FAILS and not self._ops:
            # 2026-12-04: the xum1541 went away with the app running, and the poll logged
            # "no xum1541 device found" for 11 hours (2,912 lines; the log rotated).
            self._watch_paused = True
            self._have_drives = False               # the dot turns grey
            self._show_busy(False)
            self.cbm_pane._hdr.set(f"{DRIVE}:  no answer")
            log_event(f"--- drive {DRIVE} stopped answering: disk-change watch paused")
            self._set_status(f"Drive {DRIVE} stopped answering (USB or power?). "
                             "Drive → Reset when it's back.")
            return
        if flags is None or drive != DRIVE or self._ops or self._watch_quiet or not flags[0]:
            return
        self._watch_quiet = True
        self.cbm_pane._hdr.set(f"{DRIVE}:  disk changed")
        log_event(f"--- disk change seen on drive {DRIVE}")
        self._disk_change_dialog()

    def _disk_change_dialog(self):
        """Modal: OK (default; Enter or Space) reads the directory, Escape or closing doesn't
        (the header then says "disk changed" until the next listing)."""
        dlg = tk.Toplevel(self)
        dlg.title("Disk change")
        dlg.resizable(False, False)
        dlg.transient(self)
        ttk.Label(dlg, padding=(16, 14, 16, 6), justify="left",
                  text=f"Disk change detected in drive {DRIVE}.\n\n"
                       "Close the lever, then OK to read the directory.").pack()
        ok = ttk.Button(dlg, text="OK", default="active")
        ok.pack(pady=(4, 12))

        def read():
            dlg.destroy()
            self._watch_refresh()

        def later():
            dlg.destroy()
            self._set_status(f"Disk changed in drive {DRIVE}: Drive → Refresh when it's in.")
        ok.configure(command=read)
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            dlg.bind(key, lambda e: read())
        dlg.bind("<Escape>", lambda e: later())
        dlg.protocol("WM_DELETE_WINDOW", later)
        dlg.read, dlg.later = read, later         # for the tests
        dlg.grab_set()
        _take_focus(dlg)
        ok.focus_set()

    def _watch_refresh(self):
        if self._ops:
            self._refresh_pending = True
            return

        def run():
            raw = cbm_dir(DRIVE)

            def done():
                self._set_status("")
                if not self.cbm_pane._apply_dir(raw):   # it says itself when there's no disk
                    self._set_status(f"Disk changed in drive {DRIVE}: listed.")
            self.after(0, done)
        self._start_op("Refreshing", run)

    def _watch_listed(self, raw):
        """After every listing (CbmDirPane._apply_dir): the watch listens again. With no
        readable disk the DOS couldn't read a BAM, so WPSW stays set and would hide the next
        insertion: clear it (safe then, see clear_disk_flag)."""
        self._watch_quiet = False
        self._watch_resets = RESET_COUNT
        if self._watch_paused and not raw.startswith("Error"):
            self._watch_paused, self._watch_fails = False, 0       # the drive answers again
            self._have_drives = True
            if not self._ops:
                self._show_busy(False)
        model = getattr(self.cbm_pane, "models", {}).get(DRIVE, "")
        if model in DISK_WATCH_MODELS and (raw.startswith("Error") or dir_drive_error(raw)) \
                and raw not in (NO_DRIVE,) and not raw.startswith(f"Error: drive {DRIVE} doesn't answer"):
            self._start_op("Clearing the disk-change flag", lambda: clear_disk_flag(DRIVE))

    def _end_op(self, local=False):
        if local:
            self._local_ops -= 1
            if self._local_ops == 0:
                self.fs_pane.set_frozen(False)
        self._ops -= 1
        if self._ops == 0:
            self._show_busy(False)
            # A stall during the operation is never hidden, even when the retry worked.
            stalls = STALL_COUNT - getattr(self, "_stalls_at_start", STALL_COUNT)
            if stalls:
                self._set_status(f"{stalls} stall{'s' if stalls > 1 else ''} (see the log) · "
                                 + self._sv.get().rstrip())
            if self._refresh_pending:
                self._refresh_pending = False
                self.cbm_pane.refresh()

    def _show_busy(self, busy):
        state = "disabled" if busy else "normal"
        for b in self.cbm_pane._menubuttons + [self.fs_pane._write_btn]:
            b.configure(state=state)
        if self._busy_blink:
            self.after_cancel(self._busy_blink)
            self._busy_blink = None
        err = LAST_RAW_ERROR and LAST_RAW_ERROR["time"] >= getattr(self, "_op_started", 0)
        self._busy_dot.itemconfigure(self._busy_oval, state="normal",
                                     fill=self.BUSY_RED if busy else
                                     self.NO_DRIVE_GREY if not self._have_drives else
                                     getattr(self, "ERROR_YELLOW", self.IDLE_GREEN) if err else
                                     self.IDLE_GREEN)
        if busy:
            self._blink()

    def _when_free(self, fn):
        """For the menu events: run fn only while no drive operation runs, after closing
        the finished progress windows of earlier operations."""
        def handler(_e=None):
            if self._ops:
                self.bell()
                self._set_status(f"Drive busy ({self._op_label}): try again when it has finished.")
                return
            self._close_stale()
            fn()
        return handler

    def _close_stale(self):
        """Close progress windows whose operation has finished (marked by their _finish)."""
        for w in self.winfo_children():
            if isinstance(w, tk.Toplevel) and getattr(w, "_stale", False):
                w.destroy()

    def _set_status(self, msg):
        """Any new status replaces the raw error view at once. A text too wide for the status
        bar is cut to its first clause (status_gist): the full text belongs in the dialog or
        window that goes with it (Antti, 2026-12-03: long texts ran under the busy dot)."""
        lbl = getattr(self, "_status_lbl", None)
        if lbl is not None and msg:
            room = lbl.winfo_width() if lbl.winfo_width() > 50 else 1050
            if tkfont.nametofont("TkDefaultFont").measure(msg) > room - 8:
                msg = status_gist(msg) + "."
        self._status_text, self._raw_showing = msg, False
        self._sv.set(msg)

    def _toggle_raw_error(self):
        """A click on the status bar: show the raw error behind it (what the drive, opencbm or
        the xum1541 said, LAST_RAW_ERROR), if one came since the latest operation began;
        another click brings the status back. Nothing happens without an error."""
        if self._raw_showing:
            self._raw_showing = False
            self._sv.set(self._status_text)
            return
        err = LAST_RAW_ERROR
        if err and err["time"] >= getattr(self, "_op_started", 0):
            self._raw_showing = True
            self._sv.set(err["text"])

    def _make_spinner(self, message):
        """Small progress overlay with no cancel. Returns close_fn. Not modal: the busy flag
        (_start_op) keeps the drive controls locked, and the left pane stays usable."""
        dlg = tk.Toplevel(self)
        dlg.title("")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.protocol("WM_DELETE_WINDOW", lambda: None)
        dlg.geometry("320x90")      # placed by _center_dialog
        ttk.Label(dlg, text=message, padding=(16, 12)).pack()
        pb = ttk.Progressbar(dlg, mode="indeterminate", length=280)
        pb.pack(padx=16, pady=(0, 12))
        pb.start(10)
        return dlg.destroy

    def _make_task_dialog(self, title, message):
        """Progress dialog with Cancel button. Not modal (no grab): the busy flag keeps the
        drive controls locked while it runs, and the left pane stays usable for browsing.
        Returns (set_msg, close_fn, cancel_event, proc_store).

        set_msg(msg, fraction=None, detail=None) may be called from any thread. With a
        fraction (0–1) the bar shows real progress plus an estimate of the time left;
        without one it goes back to the busy animation. `detail` is a second, smaller line
        (e.g. "Step 2 of 4"); pass "" to clear it. An elapsed-time counter runs throughout,
        so a long step never looks like a hang."""
        cancel_event = threading.Event()
        proc_store   = [None]

        dlg = tk.Toplevel(self)
        dlg.title(title)
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.protocol("WM_DELETE_WINDOW", lambda: None)
        dlg.geometry("440x160")      # placed by _center_dialog

        detail_var = tk.StringVar(value="")
        msg_var    = tk.StringVar(value=message)
        time_var   = tk.StringVar(value="0:00")
        ttk.Label(dlg, textvariable=detail_var, foreground="gray",
                  padding=(16, 8, 16, 0)).pack(anchor="w")
        ttk.Label(dlg, textvariable=msg_var, padding=(16, 2, 16, 6)).pack(anchor="w")
        pb = ttk.Progressbar(dlg, mode="indeterminate", length=400, maximum=1000)
        pb.pack(padx=16)
        pb.start(10)
        ttk.Label(dlg, textvariable=time_var, foreground="gray",
                  padding=(16, 2, 16, 0)).pack(anchor="e")

        started = time.monotonic()
        state   = {"determinate": False, "frac_since": None}

        def _tick():
            if not dlg.winfo_exists():
                return
            el = int(time.monotonic() - started)
            text = f"{el // 60}:{el % 60:02d} elapsed"
            fs = state["frac_since"]
            if state["determinate"] and fs:
                t0, f0, f1 = fs
                ran = time.monotonic() - t0
                rate = (f1 - f0) / max(0.001, ran)
                est = state.setdefault("estimates", [])
                if rate > 0:
                    est.append((1 - f1) / rate)
                    del est[:-5]
                # Shown only once it has settled (Antti, 2026-11-26): the step has run
                # 15 s and is 10 % done, and the last five estimates agree within 20 %.
                if (ran >= 15 and f1 >= f0 + 0.10 and len(est) == 5
                        and max(est) <= 1.2 * min(est)):
                    left = int(est[-1])
                    text += f"  ·  about {left // 60}:{left % 60:02d} left"
            time_var.set(text)
            dlg.after(1000, _tick)
        dlg.after(1000, _tick)

        def _cancel():
            cancel_btn.configure(state="disabled")
            self._cancel_and_recover(proc_store, cancel_event)

        cancel_btn = ttk.Button(dlg, text="Cancel", command=_cancel)
        cancel_btn.pack(pady=(4, 8))

        # A step that must not be interrupted (writing a directory) calls enter_critical()
        # from the worker: under the lock, either Cancel already won (returns False, do
        # nothing) or Cancel is off from now on (returns True). No race either way.
        crit_lock, crit = threading.Lock(), {"on": False}
        _cancel_plain = _cancel

        def _cancel():
            with crit_lock:
                if crit["on"]:
                    return
                _cancel_plain()
        cancel_btn.configure(command=_cancel)

        def enter_critical():
            with crit_lock:
                if cancel_event.is_set():
                    return False
                crit["on"] = True
            self.after(0, lambda: dlg.winfo_exists() and cancel_btn.configure(state="disabled"))
            return True

        def set_msg(msg, fraction=None, detail=None):
            def _apply():
                if not dlg.winfo_exists():
                    return
                msg_var.set(msg)
                new_step = detail is not None and detail != detail_var.get()
                if detail is not None:
                    detail_var.set(detail)
                if fraction is None:
                    if state["determinate"]:
                        pb.configure(mode="indeterminate", value=0)
                        pb.start(10)
                        state.update(determinate=False, frac_since=None)
                else:
                    if not state["determinate"]:
                        pb.stop()
                        pb.configure(mode="determinate")
                        state.update(determinate=True,
                                     frac_since=(time.monotonic(), fraction, fraction))
                    else:
                        t0, f0, f_prev = state["frac_since"]
                        if new_step or fraction < f_prev:
                            # A new step starts over: measure its own pace, not the last
                            # step's (Sort's step 3 inherited step 2's start and showed
                            # 25 minutes left for a 5-minute read, 2026-11-26).
                            state["frac_since"] = (time.monotonic(), fraction, fraction)
                            state["estimates"] = []
                        else:
                            state["frac_since"] = (t0, f0, fraction)
                    pb.configure(value=int(fraction * 1000))
            self.after(0, _apply)

        set_msg.enter_critical = enter_critical
        return set_msg, dlg.destroy, cancel_event, proc_store

    def _cancel_and_recover(self, proc_store, cancel_event):
        """The one cancel sequence, shared by _make_task_dialog and _make_progress_window.

        Sets cancel_event first: workers check it, stop after the current step and must not
        touch the bus again (no directory refresh), because this sequence owns the bus until
        it finishes. Then: SIGTERM → up to 3 s → SIGKILL, `cbmctrl reset`, a settle pause,
        and a `cbmctrl detect` probe that tells three outcomes apart."""
        cancel_event.set()
        log_event("--- Cancel pressed")
        self._set_status("Cancelling — stopping transfer…")

        def _run():
            _stop_proc(proc_store[0])
            self.after(0, lambda: self._set_status("Cancelled — resetting bus…"))
            self._reset_and_check("Cancelled")

        self._start_op('Recovering the bus', _run)

    def _reset_and_check(self, what):
        """Worker side of Cancel's recovery and Drive → Reset: `cbmctrl reset` (every drive on
        the bus), a settle pause, and a `cbmctrl detect` probe that tells three outcomes
        apart: drives answer (refresh, which recovers a 74 head), the xum1541 doesn't answer
        (replug USB), or no drive answers (power, cable). `what` starts the status text."""
        _run_bounded(["cbmctrl", "reset"], 5)
        _NO_DISK.clear()        # Drive → Reset: the next 74 gets one recovery again
        time.sleep(2)   # drives run their power-on init after a reset
        r = _run_bounded(["cbmctrl", "detect"], 5)
        # LIBUSB_ERROR_ACCESS: another opencbm program still holds the adapter (a worker's
        # last command finishing), not "no drive" (2026-12-02: a Cancel reported a missing
        # 1541 while a track read ran out). Wait for it, up to 10 s.
        deadline = time.monotonic() + 10
        while r is not None and "LIBUSB_ERROR_ACCESS" in (r[1] or "") and time.monotonic() < deadline:
            time.sleep(1)
            r = _run_bounded(["cbmctrl", "detect"], 5)
        drives = parse_detect(r[1]) if r is not None and r[0] == 0 else []
        self._have_drives = bool(drives)        # the dot turns grey without drives
        if drives:
            found = ", ".join(f"{dev}: {model}" for dev, model in drives)
            def _ok():
                self.cbm_pane.set_drives(drives)
                self._set_status(f"{what} — bus OK ({found}).")
                self.cbm_pane.refresh()
            self.after(0, _ok)
        elif r is None:
            self.after(0, lambda: (
                self._set_status("xum1541 unresponsive — replug USB cable."),
                messagebox.showerror("Bus unresponsive",
                    "The xum1541 did not answer a drive scan.\n\n"
                    "Replug its USB cable to recover. If that isn't enough, "
                    "power-cycle the drive too.")))
        else:
            self.after(0, lambda: (
                self.cbm_pane.set_drives([]),
                self._set_status(f"{what} — no drive answers."),
                messagebox.showwarning("No drive",
                    "The xum1541 responds, but no drive answered the scan.\n\n"
                    "Check the drive's power and the IEC cable.")))

    def _reset_bus(self):
        """Drive → Reset: put the bus and every drive back to idle (stops a drive that keeps
        spinning, clears a stuck state), then detect and refresh."""
        log_event("--- Drive → Reset")
        self._set_status("Resetting the bus…")
        self._start_op("Resetting", lambda: self._reset_and_check("Reset"))

    def _detect_drives(self, on_done=None):
        self._set_status("Detecting drives…")
        close = self._make_spinner("Detecting drives…")
        def _run():
            result = cbm_detect()
            def _done():
                close()
                drives = parse_detect(result) if not result.startswith("Error:") else []
                self.cbm_pane.set_drives(drives)
                self._have_drives = bool(drives)
                if not result:
                    self._set_status("No drives detected.")
                elif result.startswith("Error:"):
                    self._set_status(result)
                else:
                    found = ", ".join(f"{u}: {m}" for u, m in drives)
                    units = [u for u, _ in drives]
                    self._multi_drives = len(drives) > 1
                    if units and DRIVE not in units and self._select_drive(units[0], refresh=False,
                                                                           by_detect=True):
                        self._set_status(f"Detected {found}. Drive {units[0]} selected "
                                         f"(no drive answers at the previous one)."
                                         + (MULTI_DRIVE_NOTE if self._multi_drives else ""))
                    else:
                        self._set_status(f"Detected {found}. Using drive {DRIVE}."
                                         + (MULTI_DRIVE_NOTE if self._multi_drives else ""))
                if on_done:
                    on_done()
            self.after(0, _done)
        self._start_op('Detecting drives', _run)

    def _select_drive(self, unit, refresh=True, by_detect=False):
        """Make `unit` the drive every operation uses. Refused while an operation runs or its
        window is open, so a running Sort or copy can't switch drives halfway. by_detect:
        called from Detect's own finish, which still counts as running, so the running
        count is ignored (2026-11-26: with drive 9 off, Detect found only 8 and refused to
        switch to it "while an operation runs", the Detect itself). Finished progress
        windows are closed rather than blocking. Returns True if switched."""
        global DRIVE
        unit = str(unit)
        if unit == DRIVE:
            return True
        self._close_stale()
        busy = (self._ops and not by_detect) or [
            w for w in self.winfo_children() if isinstance(w, tk.Toplevel) and w.winfo_exists()]
        if busy:
            self.cbm_pane.drive_var.set(DRIVE)
            messagebox.showinfo("Drive in use",
                "Close the open operation window first, then switch drives.")
            return False
        DRIVE = unit
        self.cbm_pane.drive_var.set(DRIVE)
        self.cbm_pane._drive_btn.configure(text=f"Drive {DRIVE}")
        self.cbm_pane.disk_name = ""
        self.cbm_pane._hdr.set(f"{DRIVE}:  (not refreshed)")
        cfg = _load_prefs()
        cfg["drive"] = {"unit": DRIVE}
        _save_prefs(cfg)
        if refresh:
            self._set_status(f"Using drive {DRIVE}.")
            self.cbm_pane.refresh()
        return True

    def _refresh_cbm(self):
        self._set_status("Refreshing…")
        close = self._make_spinner("Refreshing…")
        self.cbm_pane._hdr.set(f"{DRIVE}:  refreshing…")
        self.cbm_pane.lb.delete(0, tk.END)
        self.cbm_pane._status.set("")
        self.cbm_pane._entries = []
        def _run():
            raw = cbm_dir(DRIVE)
            def _done():
                close()
                if not raw.startswith("Error"):     # else _apply_dir says what's wrong
                    self._set_status("Refreshed." + (MULTI_DRIVE_NOTE if self._multi_drives else ""))
                self.cbm_pane._apply_dir(raw)           # adds "No disk…" when there's none
            self.after(0, _done)
        self._start_op('Refreshing', _run)

    def _rename_disk(self):
        """Disk → Rename…: a new disk name in the BAM (rename_disk), about 5 seconds."""
        if self._no_listing("Rename disk"):
            return
        old = self.cbm_pane.disk_name.strip()
        if not old:
            messagebox.showinfo("Rename disk", "Refresh the right pane first: no disk is listed.", parent=self)
            return
        dlg = tk.Toplevel(self)
        dlg.title("Rename disk")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)
        ttk.Label(dlg, padding=(14, 12, 14, 4), justify="left",
                  text=f'Drive {DRIVE}, disk "{cbm_display(old)}" {cbm_display(self.cbm_pane.disk_id)}.\n'
                       "Only the name changes, in one sector; files and the ID stay as they are\n"
                       "(the ID is in every sector's header, which only Format writes).").grid(
            row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(dlg, text="New name:").grid(row=1, column=0, sticky="e", padx=(14, 4), pady=6)
        var = tk.StringVar(value=cbm_display(old))
        ent = ttk.Entry(dlg, textvariable=var, width=20)
        ent.grid(row=1, column=1, sticky="w", padx=(0, 14))
        ent.select_range(0, tk.END)
        ent.focus_set()
        ttk.Label(dlg, foreground="gray", justify="left", padding=(14, 0, 14, 4),
                  text="Up to 16 characters. Undo won't find this disk's earlier Sort or\n"
                       "FB-ify after a rename: they are kept under the old name.").grid(
            row=2, column=0, columnspan=2, sticky="w")

        def _go(event=None):
            new = var.get().strip()
            problem = disk_name_problem(new)
            if problem:
                messagebox.showerror("Rename disk", problem, parent=dlg)
                return
            dlg.destroy()
            set_msg, close, cancel_event, proc_store = self._make_task_dialog("Rename disk", "Starting…")
            self._set_status(f'Renaming the disk to "{new.upper()}"…')

            def run():
                try:
                    ok, msg = rename_disk(new, old, on_step=lambda t: set_msg(t), proc_store=proc_store,
                                          cancel_event=cancel_event, enter_critical=set_msg.enter_critical)
                except Exception as e:
                    ok, msg = False, f"unexpected error: {e}"

                def done():
                    close()
                    if cancel_event.is_set() and msg == "cancelled":
                        return          # _cancel_and_recover reports and refreshes
                    text = msg[0].upper() + msg[1:] + "."
                    self._set_status(text if ok else f"Rename not done: {msg}.")
                    if not ok:
                        messagebox.showerror("Rename disk", f"Not done: {msg}.")
                    self.cbm_pane.refresh()
                self.after(0, done)
            self._start_op("Rename disk", run)

        btns = ttk.Frame(dlg)
        btns.grid(row=3, column=0, columnspan=2, pady=(6, 10))
        ttk.Button(btns, text="Rename", command=_go).pack(side="left", padx=8)
        ttk.Button(btns, text="Cancel", command=dlg.destroy).pack(side="left", padx=8)
        ent.bind("<Return>", _go)
        dlg.wait_window()

    def _undo_disk(self):
        """Disk → Undo Sort / FB-ify / Make first: undo_rearrange, after saying what the last
        rearrange of this disk was (from the backups; the drive check comes in the worker)."""
        if self._no_listing("Undo"):
            return
        name = self.cbm_pane.disk_name
        path, b = last_backup(_petscii_key(name.encode("latin-1", "replace")),
                              _petscii_key(self.cbm_pane.disk_id.encode("latin-1", "replace")))
        if not b:
            messagebox.showinfo("Undo", "There is no Sort, FB-ify or Make first of this disk to undo"
                                + (f' ("{cbm_display(name)}").' if name else "."), parent=self)
            return
        if b.get("op") == "undo":
            messagebox.showinfo("Undo", f'The last change to "{cbm_display(name)}" was already undone '
                                f"({b.get('made')}). Undo goes back one step only.", parent=self)
            return
        changed = listing_differences(self.cbm_pane._entries, b)
        if changed:
            # Said before asking (Antti, 2026-12-01). The worker's check on the drive, start
            # sectors included, still runs; the listing can't show those.
            messagebox.showinfo("Undo", f'Undo isn\'t possible: "{cbm_display(name)}" has changed since '
                                f"its last {describe_op(b)} ({b.get('made')}): {changed}.\n\nUndoing now "
                                "would bring back an old directory over sectors other files use.",
                                parent=self)
            return
        if not messagebox.askyesno("Undo",
                f'Undo the last change to "{cbm_display(name)}" on drive {DRIVE}?\n\n'
                + describe_backup(b) + "\n\nThis works only if the disk's files are as that change "
                "left them; otherwise nothing is done.", parent=self):
            return
        listing = self.cbm_pane._entries[:]
        set_msg, close, cancel_event, proc_store = self._make_task_dialog("Undo", "Starting…")
        self._set_status("Undoing the last rearrange…")

        def run():
            try:
                ok, msg = undo_rearrange(listing, on_step=lambda t: set_msg(t), proc_store=proc_store,
                                         cancel_event=cancel_event, enter_critical=set_msg.enter_critical)
            except Exception as e:
                ok, msg = False, f"unexpected error: {e}"

            def done():
                close()
                if cancel_event.is_set() and msg == "cancelled":
                    return              # _cancel_and_recover reports and refreshes
                text = msg[0].upper() + msg[1:] + ("" if msg.endswith(".") else ".")
                self._set_status(text)
                if ok:
                    messagebox.showinfo("Undo", text)
                else:
                    messagebox.showerror("Undo", f"Not done: {msg}" + ("" if msg.endswith(".") else "."))
                self.cbm_pane.refresh()
            self.after(0, done)

        self._start_op("Undo", run)

    def _make_first(self):
        """File → Make first (LOAD"*"): move the selected file to the first directory slot.
        Only the directory is rewritten (move_to_first_slot); the others keep their order."""
        sel = self.cbm_pane.lb.curselection()
        if len(sel) != 1:
            messagebox.showinfo("Make first", "Select one file in the right pane first.")
            return
        index = sel[0]
        listing = self.cbm_pane._entries[:]
        blocks, name, ftype = listing[index]
        if index == 0:
            messagebox.showinfo("Make first", f'"{cbm_display(name)}" is already the first file.')
            return
        if ftype.lower().rstrip("<") != "prg":       # "prg<" is locked: fine; "*prg" isn't
            messagebox.showinfo("Make first",
                f'"{cbm_display(name)}" is a {cbm_display(ftype)} file. LOAD"*" loads programs: pick a PRG.')
            return
        if not messagebox.askyesno("Make first",
                f'Move "{cbm_display(name)}" to the first directory slot on drive {DRIVE}?\n\n'
                'After a drive reset or power-on, LOAD"*",8 (or ,8,1) then loads it. The other '
                "files keep their order. Only the directory is rewritten; the original is saved "
                "to a backup first.", parent=self):
            return

        set_msg, close, cancel_event, proc_store = self._make_task_dialog(
            "Make first", f'Moving "{cbm_display(name)}" to the first slot…')
        self._set_status(f'Moving "{cbm_display(name)}" to the first directory slot…')

        def run():
            ok, msg, backup = move_to_first_slot(
                index, listing, on_step=lambda t: set_msg(t), proc_store=proc_store,
                cancel_event=cancel_event, enter_critical=set_msg.enter_critical)

            def done():
                close()
                if cancel_event.is_set() and msg == "cancelled":
                    return              # _cancel_and_recover reports and refreshes
                self._set_status(msg[0].upper() + msg[1:] + ".")
                if ok:
                    if backup:
                        messagebox.showinfo("Make first", msg[0].upper() + msg[1:] + ".")
                else:
                    messagebox.showerror("Make first",
                        f"Not done: {msg}." + ("" if backup else "\n\nThe disk was not changed."))
                self.cbm_pane.refresh()
            self.after(0, done)

        self._start_op('Make first', run)

    def _rename_or_copy(self, copy):
        """File → Rename… / Copy…: the drive's own R and C commands (R0:NEW=OLD, C0:NEW=OLD).
        Copy makes a second file on the same disk; the drive copies it by itself, with no
        way to stop it halfway, so there's no Cancel."""
        verb = "Copy" if copy else "Rename"
        sel = self.cbm_pane.lb.curselection()
        if len(sel) != 1:
            messagebox.showinfo(verb, "Select one file in the right pane first.")
            return
        listing = self.cbm_pane._entries[:]
        blocks, name, ftype = listing[sel[0]]
        old = cbm_command_name(name)
        if old is None:
            messagebox.showerror(verb, f'"{cbm_display(name)}" contains graphics or special '
                                 "characters that can't be typed into a drive command reliably.")
            return
        if copy:
            if type_char(ftype) not in ("p", "s", "u") or ftype.startswith("*"):
                messagebox.showerror(verb, f"Only closed PRG, SEQ and USR files can be copied "
                                           f"(this one is {cbm_display(ftype)}).")
                return
            free = self.cbm_pane.blocks_free()
            if free is not None and blocks > free:
                messagebox.showerror(verb, f"Not enough room: the copy needs {blocks} blocks, "
                                           f"{free} are free.")
                return
        new = cbm_display(name) if not copy else ""
        while True:
            new = simpledialog.askstring(
                verb, f'{"New name for" if not copy else "Name for the copy of"} '
                      f'"{cbm_display(name)}":', initialvalue=new, parent=self)
            if new is None:
                return
            new = new.rstrip()
            problem = new_name_problem(new, [n for _, n, _ in listing])
            if not problem:
                break
            messagebox.showerror(verb, problem, parent=self)
        new = new.upper()
        cmd = f"{'C' if copy else 'R'}0:{new}={old}"
        what = f'"{cbm_display(name)}" → "{new}"'
        close = self._make_spinner(f"Copying {what}…" if copy else f"Renaming {what}…")
        self._set_status(f"{'Copying' if copy else 'Renaming'} {what}…")

        def run():
            log_event(f"--- {verb} {what} on drive {DRIVE}")
            r = _run_bounded(["cbmctrl", "command", DRIVE, cmd], 10)
            # The drive answers once it's done; a copy of a long file takes a while.
            code, st = drive_status(timeout=600 if copy else 60) if r and r[0] == 0 \
                else (None, (r[1].strip() if r else "cbmctrl command didn't answer"))
            # After a C (and maybe R) command, cbmwrite failed with 71,DIR ERROR,01,04 until
            # a bus reset; I wasn't enough (2026-11-26, drive 9, 1571). The disk's BAM was fine.
            reset_and_settle()

            def done():
                close()
                if code == 0:
                    self._set_status(f"{'Copied' if copy else 'Renamed'} {what}.")
                else:
                    self._set_status(f"{verb} failed: {st}")
                    messagebox.showerror(verb, f"{verb} failed: {st}")
                self.cbm_pane.refresh()
            self.after(0, done)

        self._start_op("Copying" if copy else "Renaming", run, fresh=True)

    def _scratch_files(self):
        entries = self.cbm_pane.selected_entries()
        if not entries:
            messagebox.showinfo("Scratch", "Select one or more files in the right pane first.")
            return
        names = [name for _, name, _ in entries]
        odd = [cbm_display(n) for n in names if cbm_command_name(n) is None]
        if odd:
            messagebox.showerror("Scratch",
                "These names contain graphics or special characters that can't be typed into "
                "a drive command reliably, so Diskmasher won't scratch them:\n\n" + "\n".join(odd))
            return
        confirm = messagebox.askyesno(
            "Scratch files",
            f"Scratch {len(names)} file{'s' if len(names) > 1 else ''} from drive {DRIVE}?\n\n"
            + "\n".join(cbm_display(n) for n in names))
        if not confirm:
            return

        total = len(names)
        set_msg, close, cancel_event, proc_store = self._make_task_dialog(
            "Scratching files…", f"Scratching {total} file{'s' if total > 1 else ''}…")
        self._set_status(f"Scratching {total} file{'s' if total > 1 else ''}…")

        def run():
            errors = []
            ok = 0
            for i, name in enumerate(names, 1):
                if cancel_event.is_set():
                    break
                set_msg(f"[{i}/{total}]  {cbm_display(name)}")
                proc = subprocess.Popen(
                    ["cbmctrl", "command", DRIVE, f"S:{cbm_command_name(name)}"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                proc_store[0] = proc
                proc.communicate(timeout=30)
                proc_store[0] = None
                if cancel_event.is_set():
                    break
                code, st = drive_status()      # waits until the drive has finished
                if proc.returncode != 0 or code != 1:
                    errors.append(f"{cbm_display(name)}: {st}")
                else:
                    ok += 1
                    raw = cbm_dir(DRIVE)
                    self.after(0, lambda r=raw: self.cbm_pane._apply_dir(r))
            # After a cancel the bus belongs to the cancel sequence, which refreshes itself.
            raw = None if cancel_event.is_set() else cbm_dir(DRIVE)
            def done():
                close()
                if raw is not None:
                    self.cbm_pane._apply_dir(raw)
                if cancel_event.is_set():
                    self._set_status(f"Scratch cancelled after {ok} file{'s' if ok != 1 else ''}.")
                elif errors:
                    messagebox.showerror("Scratch errors", "Failed to scratch:\n" + "\n".join(errors))
                    self._set_status("Scratch completed with errors.")
                else:
                    self._set_status(f"Scratched {total} file{'s' if total > 1 else ''}.")
            self.after(0, done)

        self._start_op('Scratching', run, fresh=True)

    def _read_from_cbm(self):
        entries = self.cbm_pane.selected_entries()
        if not entries:
            messagebox.showinfo("Read", "Select one or more files in the right pane first.")
            return
        dest_dir = self.fs_pane.current_dir()
        total    = len(entries)
        set_msg, close, cancel_event, proc_store = self._make_task_dialog(
            "Reading files…", f"Reading from drive {DRIVE}…")
        self._set_status(f"Reading {total} file{'s' if total > 1 else ''}…")

        def run():
            errors = []
            ok = 0
            for i, (blk, name, ftype) in enumerate(entries, 1):
                if cancel_event.is_set():
                    break
                set_msg(f"[{i}/{total}]  {cbm_display(name)}")
                err = cbm_read_file(DRIVE, name, dest_dir, proc_store, ftype)
                if cancel_event.is_set():
                    break
                if err:
                    errors.append(f"{cbm_display(name)}: {err}")
                else:
                    ok += 1
                    self.after(0, self.fs_pane._load)
            def done():
                close()
                self.fs_pane._load()
                if errors:
                    messagebox.showerror("Read errors", "\n".join(errors))
                if cancel_event.is_set():
                    self._set_status(f"Cancelled after reading {ok} file{'s' if ok != 1 else ''}.")
                else:
                    self._set_status(f"Read {ok} file(s) to {dest_dir}" +
                                     (f" ({len(errors)} error(s))" if errors else "."))
            self.after(0, done)

        self._start_op('Reading files', run, local=True, fresh=True)

    def _read_to_image(self):
        left_files = self.fs_pane.selected_files()
        image_exts = {".d64", ".d71", ".d81"}
        images = [(n, p) for n, p in left_files
                  if os.path.splitext(n)[1].lower() in image_exts
                  and os.path.getsize(p) in IMAGE_FORMATS]
        if len(images) != 1:
            messagebox.showinfo("Read to image",
                "Select exactly one recognised disk image in the left pane.")
            return
        entries = self.cbm_pane.selected_entries()
        if not entries:
            messagebox.showinfo("Read to image",
                "Select one or more files in the right pane first.")
            return

        img_name, img_path = images[0]
        total       = len(entries)
        need_blocks = sum(b for b, _, _ in entries)

        # Pre-flight: writable?
        if not os.access(img_path, os.W_OK):
            messagebox.showerror("Read to image",
                f"{img_name} is read-only.")
            return

        # Pre-flight: enough blocks free? (c1541 on a local file is fast)
        try:
            _r = subprocess.run([_C1541, "-attach", img_path, "-dir"],
                                capture_output=True, text=True, timeout=5)
            _m = re.search(r'(\d+)\s+blocks?\s+free', _r.stdout, re.IGNORECASE)
            img_free = int(_m.group(1)) if _m else None
        except Exception:
            img_free = None

        if img_free is not None and need_blocks > img_free:
            messagebox.showerror("Read to image",
                f"Not enough space: need {need_blocks} blocks, "
                f"image has {img_free} free.")
            return

        set_msg, close, cancel_event, proc_store = self._make_task_dialog(
            "Reading to image",
            f"Reading {total} file{'s' if total > 1 else ''} into {img_name}…")
        self._set_status(f"Reading to {img_name}…")

        def run():
            errors = []
            ok     = 0
            with tempfile.TemporaryDirectory() as tmp:
                for i, (blk, name, ftype) in enumerate(entries, 1):
                    if cancel_event.is_set():
                        break
                    set_msg(f"[{i}/{total}]  {cbm_display(name)}")

                    per_dir = tempfile.mkdtemp(dir=tmp)
                    err = cbm_read_file(DRIVE, name, per_dir, proc_store, ftype)
                    if cancel_event.is_set():
                        break
                    if err:
                        errors.append(f"{cbm_display(name)}: {err}")
                        continue

                    tmp_files = [f for f in os.listdir(per_dir)
                                 if os.path.isfile(os.path.join(per_dir, f))]
                    if not tmp_files:
                        errors.append(f"{cbm_display(name)}: cbmread produced no file")
                        continue
                    local_file = os.path.join(per_dir, tmp_files[0])

                    tc = type_char(ftype) or "p"
                    r2 = subprocess.run(
                        [_C1541, "-attach", img_path,
                         "-write", local_file, f"{name},{tc}"],
                        capture_output=True, text=True, timeout=30)
                    if r2.returncode != 0:
                        errors.append(
                            f"{cbm_display(name)}: {(r2.stderr.strip() or r2.stdout.strip() or 'c1541 error')}")
                    else:
                        ok += 1

            def done():
                close()
                self.after(0, self.fs_pane._update_sel)
                if errors:
                    messagebox.showerror("Read to image errors", "\n".join(errors))
                if cancel_event.is_set():
                    self._set_status(
                        f"Cancelled after reading {ok} file{'s' if ok != 1 else ''} to image.")
                else:
                    self._set_status(
                        f"Read {ok} file{'s' if ok != 1 else ''} into {img_name}" +
                        (f" ({len(errors)} error(s))" if errors else "."))
            self.after(0, done)

        self._start_op('Reading to image', run, local=True, fresh=True)

    def _write_to_cbm(self):
        files = self.fs_pane.selected_files()
        if not files:
            messagebox.showinfo("Write", "Select one or more files in the left pane first.")
            return
        image_exts = {".d64", ".d71", ".d81"}
        images = [(n, p) for n, p in files if os.path.splitext(n)[1].lower() in image_exts]
        prgs   = [(n, p) for n, p in files if os.path.splitext(n)[1].lower() not in image_exts]
        if images and prgs:
            messagebox.showerror("Mixed selection",
                                 "Select either disk images or individual files, not both.")
            return
        if len(images) > 1:
            messagebox.showerror("One at a time", "Select only one disk image at a time.")
            return
        if images:
            self._write_image_to_cbm(images[0][1])
            return
        total = len(files)
        set_msg, close, cancel_event, proc_store = self._make_task_dialog(
            "Writing files…", f"Writing to drive {DRIVE}…")
        self._set_status(f"Writing {total} file{'s' if total > 1 else ''}…")

        def run():
            errors = []
            ok = 0
            for i, (name, path) in enumerate(files, 1):
                if cancel_event.is_set():
                    break
                cbm_name = os.path.splitext(name)[0].lower()[:16]
                set_msg(f"[{i}/{total}]  {name}")
                err = cbm_write_file(DRIVE, path, cbm_name, proc_store)
                if cancel_event.is_set():
                    break
                if err:
                    errors.append(f"{name}: {err}")
                else:
                    ok += 1
                    raw = cbm_dir(DRIVE)
                    self.after(0, lambda r=raw: self.cbm_pane._apply_dir(r))
            def done():
                close()
                if not cancel_event.is_set():
                    self.cbm_pane.refresh()
                if errors:
                    messagebox.showerror("Write errors", "\n".join(errors))
                if cancel_event.is_set():
                    self._set_status(f"Cancelled after writing {ok} file{'s' if ok != 1 else ''}.")
                else:
                    self._set_status(f"Wrote {ok} file(s) to drive {DRIVE}" +
                                     (f" ({len(errors)} error(s))" if errors else "."))
            self.after(0, done)

        self._start_op('Writing files', run, local=True, fresh=True)

    def _disk_in_drive_text(self):
        """', "NAME" ID, N files' for the disk the right pane last listed, or ''."""
        name = self.cbm_pane.disk_name.strip()
        if not name:
            return ""
        n = len(self.cbm_pane._entries)
        return (f', "{cbm_display(name)}" {cbm_display(self.cbm_pane.disk_id)}, '
                f"{n} file{'s' if n != 1 else ''}" if n else f', "{cbm_display(name)}" (no files)')

    def _write_image_to_cbm(self, path):
        size     = os.path.getsize(path)
        fmt_info = IMAGE_FORMATS.get(size)
        if not fmt_info:
            messagebox.showerror("Unknown format",
                f"File size {size:,} bytes doesn't match any known disk image format.")
            return
        fmt_label, ext, is_40track, is_d71 = fmt_info
        basename = os.path.basename(path)

        dlg = tk.Toplevel(self)
        dlg.title("Write disk image")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)

        info_frame = ttk.LabelFrame(dlg, text="Image", padding=(8, 4))
        info_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(10, 4))
        ttk.Label(info_frame, text=f"File:    {basename}",  font=("Menlo", 10), anchor="w").pack(fill="x")
        ttk.Label(info_frame, text=f"Format:  {fmt_label}", font=("Menlo", 10), anchor="w").pack(fill="x")
        if is_d71:
            ttk.Label(info_frame, text="Requires 1571 drive.", font=("Menlo", 10),
                      foreground="orange", anchor="w").pack(fill="x")

        fmt_frame = ttk.LabelFrame(dlg, text="Pre-format disk", padding=(8, 4))
        fmt_frame.grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=4)
        prefmt_var = tk.BooleanVar(value=is_40track)
        ttk.Checkbutton(fmt_frame, text="Format disk before writing",
                        variable=prefmt_var, command=lambda: _toggle()).grid(
            row=0, column=0, columnspan=4, sticky="w")
        dname, did = ("DISK", "01") if ext == ".d81" else image_format_header(_read_bytes(path))
        hdr_lbl = ttk.Label(fmt_frame, text=f'With the image\'s name and ID: "{dname}" {did}',
                            font=("Menlo", 10), anchor="w")
        hdr_lbl.grid(row=1, column=0, columnspan=4, sticky="w", padx=4, pady=4)

        def _toggle():
            hdr_lbl.configure(state="normal" if prefmt_var.get() else "disabled")
        _toggle()

        # What gets overwritten (Antti, 2026-12-01): every sector of the disk in the drive,
        # as last listed in the right pane (a disk swapped since isn't known).
        target = self._disk_in_drive_text()
        ttk.Label(dlg, padding=(12, 4, 12, 0), justify="left", foreground="#b03000",
                  text=f"Overwrites everything on the disk in drive {DRIVE}{target}.\n"
                       "A write-protected disk is refused.").grid(row=2, column=0, columnspan=2, sticky="w")

        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=3, column=0, columnspan=2, pady=(4, 10))

        def _do_write():
            do_fmt = prefmt_var.get()
            if not messagebox.askyesno(
                    "Write disk image",
                    f"Write {basename} to drive {DRIVE}?\n\nEverything on the disk{target} is "
                    "overwritten. This cannot be undone.", icon="warning", parent=dlg):
                return
            dlg.destroy()
            prog, pbar, close_btn, _append, proc_store, cancel_event = \
                self._make_progress_window(f"Writing {basename}…")
            self._set_status(f"Writing {basename} to drive {DRIVE}…")

            def run():
                ok = True
                if do_fmt:
                    fmt_flag = ["-x"] if is_40track else []
                    fmt_cmd  = ["cbmforng"] + fmt_flag + ["-r", "2", DRIVE, f"{dname},{did}"]
                    self.after(0, lambda: _append(
                        f"Formatting the disk in drive {DRIVE} with {40 if is_40track else 35} tracks…\n"))
                    _run_bounded(["cbmctrl", "reset"], 5)
                    rc = self._pty_run(fmt_cmd, _append, proc_store)
                    # Exit 0 isn't proof: on an empty drive cbmforng claimed OK (2026-12-02).
                    problem = format_check(dname) if rc == 0 and not cancel_event.is_set() else None
                    if rc != 0 or problem:
                        self.after(0, lambda p=problem: _append(
                            f"\nNot formatted{': ' + p if p else ''}. Nothing was written.\n"))
                        ok = False

                if cancel_event.is_set():
                    ok = False
                if ok and is_40track and not do_fmt:
                    # Writing tracks 36–40 onto a disk not formatted that far gives seek
                    # errors (opencbm-tools.md), so check the target first.
                    self.after(0, lambda: _append("Checking that the disk has track 36…\n"))
                    pr = probe_disk(proc_store, cancel_event, track18=False)
                    if cancel_event.is_set():
                        ok = False
                    elif not pr["t36_checked"]:
                        self.after(0, lambda: _append(
                            "\nCouldn't check track 36 (the read timed out). Write again with "
                            "'Pre-format' ticked (it uses cbmforng -x).\n"))
                        ok = False
                    elif pr["t36_partial"]:
                        n36 = pr["t36_ok"]
                        self.after(0, lambda: _append(
                            f"\nTrack 36 is damaged ({n36} of 17 sectors readable). Write again "
                            "with 'Pre-format' ticked (it uses cbmforng -x).\n"))
                        ok = False
                    elif not pr["t36_readable"]:
                        self.after(0, lambda: _append(
                            "\nThis disk isn't formatted beyond track 35. Write again with "
                            "'Pre-format' ticked (it uses cbmforng -x).\n"))
                        ok = False
                    else:
                        self.after(0, lambda: _append("Track 36 is there.\n"))
                if ok:
                    if ext == ".d81":
                        copy_cmd = ["imgcopy", path, DRIVE]
                    elif is_d71:
                        copy_cmd = ["d64copy", "--two-sided", "-d", "1571", path, DRIVE]
                    elif is_40track:
                        copy_cmd = ["d64copy", "--end-track", "40", path, DRIVE]
                    else:
                        copy_cmd = ["d64copy", path, DRIVE]
                    self.after(0, lambda: _append(f"\nCopying image…\n"))
                    reset_and_settle()
                    out = []
                    def _collect(t, raw=False):
                        out.append(t)
                        _append(t, raw)
                    rc = 1 if cancel_event.is_set() else self._pty_run(copy_cmd, _collect, proc_store)
                    after_d64copy(cancel_event)
                    text = "".join(out)
                    # d64copy exits 0 even after a [Fatal] (2026-11-25: writing to an erased
                    # disk stopped at once with 21,READ ERROR, exit 0), so judge by its
                    # "N blocks copied." line too.
                    ok = rc == 0 and not cancel_event.is_set() and "[Fatal]" not in text
                    if ok and copy_cmd[0] == "d64copy" and not is_d71:
                        copied, expected = blocks_copied(text, 40 if is_40track else 35)
                        if copied != expected:
                            ok = False
                            self.after(0, lambda: _append(
                                f"\nOnly {copied or 0} of {expected} blocks were written.\n"))
                    elif ok and not re.search(r'\d+ blocks copied', text):
                        ok = False
                    if not ok and not cancel_event.is_set() and not do_fmt and \
                            re.search(r'\b2[0-3],READ ERROR|\b74,', text):
                        self.after(0, lambda: _append(
                            "\nThe disk doesn't look formatted. Write again with "
                            "'Pre-format' ticked.\n"))

                def done():
                    pbar.stop()
                    pbar.pack_forget()
                    if cancel_event.is_set():
                        _append("\nCancelled. The disk is incomplete.\n")
                        prog.title("Write cancelled")
                    elif ok:
                        _append("\nDone.\n")
                        prog.title("Write complete")
                        self._set_status(f"Wrote {basename} to drive {DRIVE}.")
                        self.after(1500, self.cbm_pane.refresh)
                    else:
                        _append("\nWrite failed.\n")
                        prog.title("Write failed")
                        self._set_status("Write failed.")
                        # The pane shows what's in the drive now, and the listing re-arms the
                        # disk-change watch after this operation's resets (2026-12-08).
                        self.after(1500, self.cbm_pane.refresh)
                    prog._finish()
                self.after(0, done)

            self._start_op('Writing image', run, local=True)

        ttk.Button(btn_frame, text="Write", command=_do_write).pack(side="left", padx=8)
        ttk.Button(btn_frame, text="Cancel", command=dlg.destroy).pack(side="left", padx=8)
        dlg.wait_window()

    def _read_image_from_cbm(self):
        hdr      = self.cbm_pane._hdr.get()
        m        = re.search(r'"(.+?)"', hdr)
        diskname = self.cbm_pane.disk_name.strip() or (m.group(1).strip() if m else "disk")
        dest_dir = self.fs_pane.current_dir()

        dlg = tk.Toplevel(self)
        dlg.title("Read disk to image")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)

        info_frame = ttk.LabelFrame(dlg, text="Source", padding=(8, 4))
        info_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(10, 4))
        disk_lbl = hdr.split("  ", 1)[-1] if "  " in hdr else hdr
        ttk.Label(info_frame, font=("Menlo", 10), anchor="w",
                  text=f"Drive:    {DRIVE}\nDisk:     {disk_lbl}\nSave to:  {dest_dir}").pack(fill="x")

        out_frame = ttk.LabelFrame(dlg, text="Output", padding=(8, 4))
        out_frame.grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=4)
        ttk.Label(out_frame, text="Filename:").grid(row=0, column=0, sticky="e", padx=4, pady=4)
        fname_var = tk.StringVar(value=f"{re.sub(r'[^a-zA-Z0-9_-]', '_', diskname).lower()}.d64")
        fname_entry = ttk.Entry(out_frame, textvariable=fname_var, width=26)
        fname_entry.grid(row=0, column=1, sticky="w", padx=4)
        ext40_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(out_frame, text="40-track  (--end-track 40)", variable=ext40_var,
                        command=lambda: _explain()).grid(
            row=1, column=0, columnspan=2, sticky="w", padx=4, pady=4)
        ttk.Label(out_frame, text="Retries:").grid(row=2, column=0, sticky="e", padx=4, pady=4)
        retry_var = tk.IntVar(value=5)
        ttk.Spinbox(out_frame, from_=0, to=100, textvariable=retry_var,
                    width=6).grid(row=2, column=1, sticky="w", padx=4)

        check_frame = ttk.LabelFrame(dlg, text="Disk check", padding=(8, 4))
        check_frame.grid(row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=4)
        check_var = tk.StringVar(value="Checking the disk (tracks 18 and 36)…")
        check_lbl = ttk.Label(check_frame, textvariable=check_var, justify="left", wraplength=380)
        check_lbl.pack(anchor="w")
        # Busy bar + seconds counter while the check runs (it takes 5–10 s), so the
        # dialog doesn't look stuck; both go away when the result arrives.
        check_bar = ttk.Progressbar(check_frame, mode="indeterminate", length=380)
        check_bar.pack(anchor="w", pady=(4, 0))
        check_bar.start(10)
        check_started = time.monotonic()

        def _tick_check():
            if probe or not dlg.winfo_exists():
                return
            check_var.set(f"Checking the disk (tracks 18 and 36)…  "
                          f"{int(time.monotonic() - check_started)} s")
            dlg.after(1000, _tick_check)
        dlg.after(1000, _tick_check)

        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=3, column=0, columnspan=2, pady=(4, 10))
        read_btn = ttk.Button(btn_frame, text="Read image", state="disabled",
                              command=lambda: _do_read())
        read_btn.pack(side="left", padx=8)
        ttk.Button(btn_frame, text="Cancel", command=dlg.destroy).pack(side="left", padx=8)
        probe = {}

        def _explain():
            """Say what the check found and whether the chosen track count fits it."""
            if not probe:
                return
            if probe["error"]:
                msg, warn = (f"Couldn't check the disk ({probe['error']}). "
                             "Choose the track count yourself."), False
            elif probe["double_sided"]:
                msg, warn = ("Double-sided (1571) disk. Reading both sides to .d71 isn't "
                             "supported yet, and a .d64 would hold only one side."), True
            elif not probe["t36_checked"]:
                msg = ("Couldn't check track 36 (the read timed out), so it's unknown whether "
                       "this is a 40-track disk. Tick 40-track to be safe: on a 35-track disk "
                       "the extra tracks just read as errors.")
                warn = not ext40_var.get()
            elif probe["t36_partial"]:
                msg = (f"Track 36 is formatted but partly unreadable ({probe['t36_ok']} of 17 "
                       "sectors read): a 40-track disk that has decayed. Reading 40 tracks keeps "
                       "what survives; the errors are recorded in the image.")
                warn = not ext40_var.get()
            elif probe["t36_readable"]:
                what = "holds data" if probe["t36_data"] else "is formatted but empty"
                msg = f"Track 36 {what}: this is a 40-track disk."
                warn = not ext40_var.get()
                if warn:
                    msg += " A 35-track image would leave tracks 36–40 out."
            else:
                msg, warn = "Standard 35-track disk.", False
            if probe.get("ext_bam"):
                msg += f" Extended BAM: {probe['ext_bam']}."
            msg += "  Reading takes about a minute."
            check_var.set(msg)
            check_lbl.configure(foreground="red" if warn else "")

        def _probed(res):
            if not dlg.winfo_exists():
                return
            probe.update(res)
            check_bar.stop()
            check_bar.pack_forget()
            ext40_var.set(bool(res["t36_readable"] or res["t36_partial"]))
            read_btn.configure(state="disabled" if res["double_sided"] and not res["error"]
                               else "normal")
            _explain()

        def _probe():
            res = probe_disk()
            self.after(0, lambda: _probed(res))
        self._start_op('Reading image', _probe)

        def _do_read():
            if str(read_btn.cget("state")) == "disabled":
                return
            fname = fname_var.get().strip() or f"{diskname}.d64"
            if not fname.lower().endswith((".d64", ".d71", ".d81")):
                fname += ".d64"
            out_path  = os.path.join(dest_dir, fname)
            if os.path.exists(out_path) and not messagebox.askyesno(
                    "Replace image?", f"{fname} already exists. Replace it?", parent=dlg):
                return
            is_40     = ext40_var.get()
            retries   = retry_var.get()
            dlg.destroy()
            prog, pbar, close_btn, _append, proc_store, cancel_event = \
                self._make_progress_window(f"Reading disk to {fname}…")
            self._set_status(f"Reading the disk in drive {DRIVE} to {fname}…")
            part = out_path + ".part"

            def run():
                cmd = ["d64copy", "-r", str(retries)]
                if is_40:
                    cmd += ["--end-track", "40"]
                cmd += [DRIVE, part]
                self.after(0, lambda: _append(f"Running: {' '.join(cmd)}\n\n"))
                out = []
                def _text(t):
                    out.append(t)
                    # d64copy announces that it creates the file at full size before reading
                    # ("[Warning] growing image file to 683 blocks", every new file): not a
                    # problem, but it reads like one (Antti, 2026-12-01). Kept in `out`.
                    t = re.sub(r'\[Warning\] growing image file to \d+ blocks\n?', '', t)
                    if t:
                        self.after(0, lambda t=t: _append(t, True))
                reset_and_settle()
                try:
                    rc = 1 if cancel_event.is_set() else stream_retrying(cmd, _text, proc_store, cancel_event)
                except OSError as e:
                    rc = 1
                    out.append(str(e))
                after_d64copy(cancel_event)
                text = "".join(out)
                size = os.path.getsize(part) if os.path.exists(part) else 0
                ok = (rc == 0 and size in IMAGE_FORMATS and not cancel_event.is_set()
                      and re.search(r'\d+ blocks copied', text))
                report, kept = [], None
                if ok:
                    os.replace(part, out_path)
                    copied, expected = blocks_copied(text, 40 if is_40 else 35)
                    if copied is not None and copied < expected:
                        report.append(f"{expected - copied} of {expected} blocks couldn't be "
                                      "read (marked in the image's error table).")
                    try:
                        report += describe_image(analyze_image(_read_bytes(out_path)))
                    except (ValueError, OSError) as e:
                        report.append(f"(no analysis: {e})")
                elif os.path.exists(part):
                    # d64copy fills the file to full size up front, so a partial read
                    # looks complete. Keep it (a failing disk may not read again) but
                    # under a name that says what it is.
                    base, ext = os.path.splitext(out_path)
                    kept, n = f"{base}-incomplete{ext}", 2
                    while os.path.exists(kept):
                        kept, n = f"{base}-incomplete-{n}{ext}", n + 1
                    os.replace(part, kept)

                def done():
                    pbar.stop()
                    pbar.pack_forget()
                    if ok:
                        _append(f"\nSaved: {out_path}\n\n" + "".join(f"{l}\n" for l in report))
                        prog.title("Read complete")
                        self._set_status(f"Saved {fname}.")
                    else:
                        _append("\nCancelled." if cancel_event.is_set() else "\nRead failed.")
                        _append(f" Partial image kept as {os.path.basename(kept)}.\n" if kept else "\n")
                        prog.title("Read cancelled" if cancel_event.is_set() else "Read failed")
                        if not cancel_event.is_set():
                            self._set_status("Read failed.")
                    self.fs_pane._load()
                    prog._finish()
                self.after(0, done)

            self._start_op('Reading image', run, local=True)

        fname_entry.bind("<Return>", lambda e: _do_read())
        dlg.wait_window()

    def _make_progress_window(self, title):
        """Return (prog, pbar, close_btn, _append, proc_store, cancel_event): a progress Toplevel.
        proc_store[0] holds the running Popen (set by _pty_run) so Cancel stops the right one;
        after a cancel, workers must check cancel_event and leave the bus alone."""
        self._close_stale()
        prog = tk.Toplevel(self)
        prog.title(title)
        prog.geometry("680x380")
        prog.minsize(500, 280)
        prog.transient(self)
        prog.resizable(True, True)

        pbar = ttk.Progressbar(prog, mode="indeterminate", length=400)
        pbar.pack(padx=6, pady=(6, 2), fill="x")
        pbar.start(50)

        proc_store   = [None]
        cancel_event = threading.Event()
        finished     = [False]

        btn_row = ttk.Frame(prog)
        btn_row.pack(side="bottom", pady=(2, 8))

        txt_frame = ttk.Frame(prog)
        txt_frame.pack(fill="both", expand=True, padx=6, pady=(2, 2))
        # Our own messages wrap at word boundaries (Antti, 2026-12-01: long report lines
        # needed sideways scrolling); the tools' output (tag "raw": progress bars, cbmforng's
        # tables) keeps its lines whole.
        txt = tk.Text(txt_frame, font=("Menlo", 10), state="disabled",
                      wrap="word", relief="flat", bd=0)
        txt.tag_configure("raw", wrap="none")
        txt.tag_configure("bullet", lmargin2=tkfont.Font(font=("Menlo", 10)).measure("• "))
        vsb = ttk.Scrollbar(txt_frame, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=vsb.set)
        txt.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        def _cancel():
            if finished[0] or cancel_event.is_set():
                return
            cancel_btn.configure(state="disabled")
            _append("\nCancelling…\n")
            self._cancel_and_recover(proc_store, cancel_event)

        def _on_close_button():
            # The window's close button: cancel while running, plain close once finished.
            if finished[0]:
                prog.destroy()
            else:
                _cancel()

        cancel_btn = ttk.Button(btn_row, text="Cancel", command=_cancel)
        cancel_btn.pack(side="left", padx=6)
        close_btn = ttk.Button(btn_row, text="Close", state="disabled", command=prog.destroy)
        close_btn.pack(side="left", padx=6)

        prog.protocol("WM_DELETE_WINDOW", _on_close_button)

        def _append(text, raw=False):
            txt.configure(state="normal")
            if raw:
                txt.insert(tk.END, text, ("raw",))
            else:
                # "• " lines get a hanging indent: wrapped lines start under the text.
                for line in text.splitlines(keepends=True):
                    txt.insert(tk.END, line, ("bullet",) if line.startswith("• ") else ())
            txt.see(tk.END)
            txt.configure(state="disabled")

        def _finish():
            finished[0] = True
            prog._stale = True          # closed by the next drive action (_close_stale)
            cancel_btn.configure(state="disabled")
            close_btn.configure(state="normal")

        prog._finish = _finish

        return prog, pbar, close_btn, _append, proc_store, cancel_event

    def _pty_run(self, cmd, _append, proc_store=None):
        """Run cmd via pty, streaming output to _append on the Tk thread. Returns exit code.
        Call from a worker thread."""
        try:
            return stream_retrying(cmd, lambda t: self.after(0, lambda t=t: _append(t, True)), proc_store)
        except Exception as e:
            self.after(0, lambda: _append(f"\nError: {e}\n"))
            return 1

    def _format_disk(self):
        if not self._disk_seems_there("Format disk"):
            return
        dlg = tk.Toplevel(self)
        dlg.title("Format disk")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)

        # --- Tool selector ---
        tool_var = tk.StringVar(value="cbmforng")
        tool_frame = ttk.LabelFrame(dlg, text="Tool", padding=(8, 4))
        tool_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(10, 4))
        ttk.Radiobutton(tool_frame, text="cbmforng", variable=tool_var, value="cbmforng",
                        command=lambda: _on_tool_change()).pack(side="left", padx=8)
        ttk.Radiobutton(tool_frame, text="cbmformat", variable=tool_var, value="cbmformat",
                        command=lambda: _on_tool_change()).pack(side="left", padx=8)

        # --- Disk name / ID ---
        info_frame = ttk.LabelFrame(dlg, text="Disk", padding=(8, 4))
        info_frame.grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=4)
        ttk.Label(info_frame, text="Name:").grid(row=0, column=0, sticky="e", padx=4, pady=4)
        name_var = tk.StringVar(value="DISKNAME")
        name_entry = ttk.Entry(info_frame, textvariable=name_var, width=18)
        name_entry.grid(row=0, column=1, sticky="w", padx=4)
        ttk.Label(info_frame, text="ID:").grid(row=0, column=2, sticky="e", padx=(12, 4))
        id_var = tk.StringVar(value="01")
        id_entry = ttk.Entry(info_frame, textvariable=id_var, width=5)
        id_entry.grid(row=0, column=3, sticky="w", padx=4)

        # --- Options ---
        opt_frame = ttk.LabelFrame(dlg, text="Options", padding=(8, 4))
        opt_frame.grid(row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=4)

        ext_var      = tk.BooleanVar(value=False)
        clear_var    = tk.BooleanVar(value=False)
        verify_var   = tk.BooleanVar(value=False)
        original_var = tk.BooleanVar(value=False)
        status_var   = tk.BooleanVar(value=True)
        progress_var = tk.BooleanVar(value=False)

        ttk.Checkbutton(opt_frame, text="40-track extended  (-x)",      variable=ext_var     ).grid(row=0, column=0, sticky="w", pady=2)
        # No "No head bump (-n)" option (removed 2026-12-01): without the bump cbmforng takes
        # wherever the head is for track 1. After a health check (head left on 18) a -n format
        # stepped past the inner stop (metal-on-metal noise) and wrote tracks in the wrong
        # places, while the old format stayed on the real track 18. Diskmasher's operations
        # leave the head anywhere, so the bump is always needed.
        ttk.Checkbutton(opt_frame, text="Demagnetize first  (-c)",       variable=clear_var   ).grid(row=2, column=0, sticky="w", pady=2)
        ttk.Checkbutton(opt_frame, text="Verify after write (-v)",       variable=verify_var  ).grid(row=3, column=0, sticky="w", pady=2)
        ttk.Checkbutton(opt_frame, text="Original fill pattern (-o)",    variable=original_var).grid(row=4, column=0, sticky="w", pady=2)
        ttk.Checkbutton(opt_frame, text="Show drive status (-s)",        variable=status_var  ).grid(row=5, column=0, sticky="w", pady=2)
        progress_cb = ttk.Checkbutton(opt_frame, text="Progress indicator (-p, cbmformat only)",
                                      variable=progress_var)
        progress_cb.grid(row=6, column=0, sticky="w", pady=2)

        # --- Retries (cbmforng only) ---
        retry_frame = ttk.Frame(dlg)
        retry_frame.grid(row=3, column=0, columnspan=2, sticky="w", padx=18, pady=(2, 6))
        retry_label = ttk.Label(retry_frame, text="Retries (-r):")
        retry_label.pack(side="left")
        retry_var = tk.IntVar(value=2)
        retry_spin = ttk.Spinbox(retry_frame, from_=0, to=10, textvariable=retry_var, width=4)
        retry_spin.pack(side="left", padx=6)

        def _on_tool_change():
            is_forng = tool_var.get() == "cbmforng"
            state = "normal" if is_forng else "disabled"
            retry_label.configure(state=state)
            retry_spin.configure(state=state)
            progress_cb.configure(state="disabled" if is_forng else "normal")

        # --- Buttons ---
        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=4, column=0, columnspan=2, pady=(4, 10))

        def _do_format():
            dname = name_var.get().strip() or "DISKNAME"
            did   = id_var.get().strip() or "01"
            problem = format_header_problem(dname, did)
            if problem:
                messagebox.showerror("Format", problem, parent=dlg)
                return
            tool  = tool_var.get()
            cmd   = [tool]
            if ext_var.get():      cmd.append("-x")
            if clear_var.get():    cmd.append("-c")
            if verify_var.get():   cmd.append("-v")
            if original_var.get(): cmd.append("-o")
            if status_var.get():   cmd.append("-s")
            if tool == "cbmformat" and progress_var.get():
                cmd.append("-p")
            if tool == "cbmforng":
                cmd += ["-r", str(retry_var.get())]
            cmd += [DRIVE, f"{dname},{did}"]
            dlg.destroy()

            prog, pbar, close_btn, _append, proc_store, cancel_event = self._make_progress_window(
                f"Formatting the disk in drive {DRIVE} with {40 if ext_var.get() else 35} tracks…")
            self._set_status(f"Formatting the disk in drive {DRIVE} with {40 if ext_var.get() else 35} "
                             f"tracks ({tool})…")

            def run():
                _run_bounded(["cbmctrl", "reset"], 5)
                rc = 1 if cancel_event.is_set() else self._pty_run(cmd, _append, proc_store)
                ok = rc == 0 and not cancel_event.is_set()
                # Exit 0 isn't proof: on an empty drive cbmforng claimed OK (2026-12-02).
                problem = format_check(dname) if ok else None

                def done():
                    pbar.stop()
                    pbar.pack_forget()
                    if cancel_event.is_set():
                        # The cancel sequence resets the bus and refreshes on its own.
                        _append("\nCancelled. The disk is not usable until formatted again.\n")
                        prog.title("Format cancelled")
                        prog._finish()
                        return
                    if ok and problem:
                        _append(f"\nNot formatted: {problem}\n")
                        prog.title("Format failed")
                        self._set_status("Format failed: " + problem)
                    elif ok:
                        _append("\nDone.\n")
                        prog.title("Format complete")
                        self._set_status("Format complete.")
                    else:
                        _append("\nFormat failed.\n")
                        prog.title("Format failed")
                        self._set_status("Format failed.")
                    def _reset_and_refresh():
                        # In a thread: a hung reset must not freeze the UI.
                        _run_bounded(["cbmctrl", "reset"], 5)
                        self.after(0, self.cbm_pane.refresh)
                    self._start_op("Resetting the drive",
                                   lambda: (time.sleep(1.5), _reset_and_refresh()))
                    prog._finish()

                self.after(0, done)

            self._start_op('Formatting', run)

        ttk.Button(btn_frame, text="Format", command=_do_format).pack(side="left", padx=8)
        ttk.Button(btn_frame, text="Cancel", command=dlg.destroy).pack(side="left", padx=8)

        name_entry.bind("<Return>", lambda e: _do_format())
        id_entry.bind("<Return>",   lambda e: _do_format())

        dlg.wait_window()

    def _erase_disk(self):
        """Disk → Erase…: wipe tracks 36–40 (a 40-track disk becomes a clean 35-track one) or
        the whole disk (1–40, as if never formatted). Drive code: erase_tracks()."""
        if not self._disk_seems_there("Erase disk"):
            return
        dlg = tk.Toplevel(self)
        dlg.title("Erase disk")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)

        name = self.cbm_pane.disk_name.strip()
        ttk.Label(dlg, padding=(14, 12, 14, 4), justify="left",
                  text=f"Drive {DRIVE}" + (f', disk "{name}"' if name else "") + ".\n"
                       "Erasing overwrites whole tracks: nothing on them can be read back.").grid(
            row=0, column=0, sticky="w")
        what = tk.StringVar(value="all")
        box = ttk.LabelFrame(dlg, text="Erase", padding=(8, 4))
        box.grid(row=1, column=0, sticky="ew", padx=10, pady=4)
        ttk.Radiobutton(box, variable=what, value="all",
                        text="Whole disk (tracks 1–40)").grid(row=0, column=0, sticky="w")
        ttk.Label(box, foreground="gray", justify="left",
                  text="Everything is gone and the disk reads as never formatted.\n"
                       "Format it before use.").grid(
            row=1, column=0, sticky="w", padx=(22, 0), pady=(0, 6))
        ttk.Radiobutton(box, variable=what, value="extra",
                        text="Tracks 36–40 only").grid(row=2, column=0, sticky="w")
        ttk.Label(box, foreground="gray", justify="left",
                  text="Makes a 40-track disk a clean 35-track one. Files on tracks 1–35\n"
                       "stay; anything reaching into tracks 36–40 is lost.").grid(
            row=3, column=0, sticky="w", padx=(22, 0), pady=(0, 4))

        def _go():
            tracks = list(range(36, 41)) if what.get() == "extra" else list(range(1, 41))
            label = "tracks 36–40" if tracks[0] == 36 else "the whole disk"
            if not messagebox.askyesno("Erase disk",
                    f"Erase {label} on drive {DRIVE}" + (f' ("{name}")' if name else "") +
                    "?\n\nThis cannot be undone.", icon="warning", parent=dlg):
                return
            dlg.destroy()
            self._run_erase(tracks, label)

        btns = ttk.Frame(dlg)
        btns.grid(row=2, column=0, pady=(6, 10))
        ttk.Button(btns, text="Erase…", command=_go).pack(side="left", padx=8)
        ttk.Button(btns, text="Cancel", command=dlg.destroy).pack(side="left", padx=8)
        dlg.wait_window()

    def _run_erase(self, tracks, label):
        set_msg, close, cancel_event, proc_store = self._make_task_dialog(
            "Erasing", f"Erasing {label}…")
        self._set_status(f"Erasing {label} on drive {DRIVE}…")

        def run():
            ok, msg = erase_tracks(
                tracks, lambda t, f: set_msg(f"Erasing track {t}…", f,
                                             f"Tracks {tracks[0]}–{tracks[-1]}"),
                proc_store, cancel_event)
            check = None
            if ok and not cancel_event.is_set():
                set_msg("Checking the result…", None, "")
                check = probe_disk(proc_store, cancel_event, track18=tracks[0] == 36)

            def done():
                close()
                if cancel_event.is_set():
                    # _cancel_and_recover resets the bus and refreshes the pane.
                    messagebox.showinfo("Erase cancelled",
                        "Erasing was cancelled. The track being written when you cancelled "
                        "may be partly erased; erase again to finish the job.")
                    return
                if not ok:
                    self._set_status(f"Erase failed: {status_gist(msg)}.")
                    messagebox.showerror("Erase failed", f"Erase failed: {msg}.")
                    self.cbm_pane.refresh()
                    return
                if tracks[0] == 36:
                    if check and not check["error"] and check["t36_checked"] and check["t36_ok"] == 0:
                        text = "Tracks 36–40 erased. The disk now checks as a 35-track disk."
                    else:
                        text = ("Tracks 36–40 were written, but the check afterwards didn't "
                                "confirm it: " + (check["error"] if check and check["error"] else
                                "track 36 check timed out" if check and not check["t36_checked"]
                                else f"{check['t36_ok'] if check else '?'} of 17 sectors on track "
                                     f"36 still read") + ".")
                else:
                    text = ("Disk erased: tracks 1–40 hold nothing readable now. "
                            "Format it before use.")
                self._set_status(text)
                messagebox.showinfo("Erase complete", text)
                self.cbm_pane.refresh()
            self.after(0, done)

        self._start_op('Erasing', run)

    def _no_listing(self, title):
        """True (after saying so) when the right pane shows no disk or an unreadable directory:
        Rename, Sort, FB-ify, Rebuild and Undo need a listing (Antti, 2026-12-02: their menu
        items just closed, without a word)."""
        problem = getattr(self.cbm_pane, "problem", None)
        if not problem:
            return False
        if self.cbm_pane.no_disk:
            text = (f"No disk in drive {DRIVE}, or one it can't read.\n\nPut a disk in, close the "
                    "lever, and use Drive → Refresh.")
        else:
            text = (f"The directory of the disk in drive {DRIVE} can't be read ({problem}).\n\n"
                    f"{title} needs it. To keep what still reads, use Read → Salvage image.")
        messagebox.showinfo(title, text, parent=self)
        return True

    def _disk_seems_there(self, title):
        """False when the last listing said "no readable disk" and the user doesn't confirm
        a disk is in. For the operations that run the head over every track (Antti,
        2026-12-02: Test for reuse erased and formatted an empty drive). A 1541 can't sense a
        disk, so an unformatted one looks the same: ask, don't refuse; default No."""
        if not getattr(self.cbm_pane, "no_disk", False):
            return True
        return messagebox.askyesno(title,
            f"Drive {DRIVE} looked empty at the last refresh (no readable disk).\n\n"
            "An empty drive and an unformatted disk look the same to Diskmasher. Is there a disk "
            "in, with the lever closed?", icon="warning", default="no", parent=self)

    def _health_disk(self):
        """Disk → Check health…: reads only (check_disk_health): every sector once without
        retries, one track at a time; bad sectors per track. Destructive testing is Test for
        reuse…, salvaging is Read → Salvage image… (split 2026-12-02, Antti: one dialog mixing
        repair and rescue could make someone erase a disk and expect its data back)."""
        if not self._disk_seems_there("Check disk health"):
            return
        name = self.cbm_pane.disk_name.strip()
        if not messagebox.askokcancel("Check disk health",
                f"Check drive {DRIVE}" + (f', disk "{cbm_display(name)}"' if name else "") + "?\n\n"
                "Reads every sector once, one track at a time, without retries, so weak sectors "
                "show up. Nothing is written. About 5 minutes; a damaged disk takes longer.\n\n"
                "The check is itself a full pass over the disk. If its contents matter, read it "
                "to an image first (Read image, or Salvage image for a disk that won't read).",
                parent=self):
            return
        self._run_health(None, None)

    def _reuse_test_disk(self):
        """Disk → Test for reuse…: Erase, format, then check_disk_health. Answers whether the
        disk is still good blank media; never brings old contents back (2026-12-02)."""
        if not self._disk_seems_there("Test for reuse"):
            return
        dlg = tk.Toplevel(self)
        dlg.title("Test for reuse")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)

        name = self.cbm_pane.disk_name.strip()
        ttk.Label(dlg, padding=(14, 12, 14, 4), justify="left",
                  text=f"Drive {DRIVE}" + (f', disk "{cbm_display(name)}"' if name else "") + ".\n\n"
                       "ERASES EVERYTHING ON THE DISK. Nothing can be salvaged afterwards.\n\n"
                       "Erases every track, formats the disk, then reads every sector once\n"
                       "without retries. It tells whether the disk is still good for new data;\n"
                       "it doesn't bring back a damaged disk or what was on it. About 8 minutes.").grid(
            row=0, column=0, sticky="w")
        box = ttk.LabelFrame(dlg, text="New format", padding=(8, 4))
        box.grid(row=1, column=0, sticky="ew", padx=10, pady=4)
        ttk.Label(box, text="Name:").grid(row=0, column=0, sticky="e", padx=(4, 4))
        safe_name = _format_safe(name.upper().encode("latin-1", "replace")) and name
        name_var = tk.StringVar(value=cbm_display(safe_name) if safe_name else "DISKNAME")   # as Format shows it
        ttk.Entry(box, textvariable=name_var, width=18).grid(row=0, column=1, sticky="w")
        ttk.Label(box, text="ID:").grid(row=0, column=2, sticky="e", padx=(12, 4))
        did = self.cbm_pane.disk_id
        id_var = tk.StringVar(value=cbm_display(did) if len(did) == 2 and _format_safe(did.upper().encode()) else "01")
        ttk.Entry(box, textvariable=id_var, width=5).grid(row=0, column=3, sticky="w", pady=(0, 4))
        forty = tk.BooleanVar(value=False)
        ttk.Checkbutton(box, variable=forty, text="40 tracks (cbmforng -x)").grid(
            row=1, column=0, columnspan=4, sticky="w", padx=(4, 0), pady=(0, 4))

        def _go():
            dname, dname_id = name_var.get().strip() or "DISKNAME", id_var.get().strip() or "01"
            problem = format_header_problem(dname, dname_id)
            if problem:
                messagebox.showerror("Test for reuse", problem, parent=dlg)
                return
            if not messagebox.askyesno("Test for reuse",
                    f"Erase drive {DRIVE}" + (f' ("{cbm_display(name)}")' if name else "") +
                    ", format it and test it?\n\nEverything on the disk is lost for good.",
                    icon="warning", default="no", parent=dlg):
                return
            header = (dname, dname_id, 40 if forty.get() else 35)
            dlg.destroy()
            self._run_health(header, None)

        btns = ttk.Frame(dlg)
        btns.grid(row=2, column=0, pady=(6, 10))
        ttk.Button(btns, text="Erase and test", command=_go).pack(side="left", padx=8)
        ttk.Button(btns, text="Cancel", command=dlg.destroy).pack(side="left", padx=8)
        dlg.wait_window()

    def _salvage_image(self):
        """Read → Salvage image…: salvage_disk into a .d64 in the left pane's folder."""
        if not self._disk_seems_there("Salvage image"):
            return
        name = self.cbm_pane.disk_name.strip()
        base = re.sub(r'[^a-zA-Z0-9_-]', '_', name or "disk").lower()
        dest_dir = self.fs_pane.current_dir()
        img_path = os.path.join(dest_dir, f"{base}_salvage.d64")
        n = 2
        while os.path.exists(img_path):
            img_path = os.path.join(dest_dir, f"{base}_salvage-{n}.d64")
            n += 1
        if not messagebox.askokcancel("Salvage image",
                f"Salvage what still reads from the disk in drive {DRIVE}" +
                (f' ("{cbm_display(name)}")' if name else "") + "?\n\n"
                "A last resort for a disk that won't read normally. Drive-side code reads every "
                "sector, finding it by its track and sector number only, so a damaged header or a "
                "dead directory track doesn't stop it. A sector that fails is tried up to nine "
                "times. Keeps what reads, and sectors whose checksum failed (marked; some of their "
                "bytes may be wrong). Nothing is written to the disk. About 15 minutes.\n\n"
                f"Saves {os.path.basename(img_path)} in the left pane's folder, with an error "
                "table marking what didn't read.", parent=self):
            return
        self._run_salvage(img_path)

    def _run_salvage(self, image_path):
        prog, pbar, close_btn, _append, proc_store, cancel_event = self._make_progress_window(
            f"Salvaging the disk in drive {DRIVE}")
        say = lambda t: self.after(0, lambda t=t: _append(t))
        self._set_status(f"Salvaging the disk in drive {DRIVE} to {os.path.basename(image_path)}…")
        started = time.monotonic()
        self.after(0, lambda: (pbar.stop(), pbar.configure(mode="determinate", maximum=40, value=0)))

        def track_line(t, codes):
            if t == 36:
                say("Tracks 36–40, beyond the standard 35:\n")
            got = sum(1 for c in codes if c == 0x01)
            kept = sum(1 for c in codes if c == 0x05)
            text = (f"{got}/{len(codes)}" + (f", {kept} with a wrong checksum" if kept else "")
                    if got or kept else f"nothing ({_sector_problem(codes[0])})")
            say(f"Track {t:2}: {text}\n")
            self.after(0, lambda: pbar.configure(value=t))

        def run():
            say("Reading every sector with drive-side code…\n")
            res = salvage_disk(track_line, proc_store, cancel_event)
            err, raw_path = None, None
            if res["raw"]:
                try:
                    os.makedirs(SALVAGE_RAW_DIR, exist_ok=True)
                    raw_path = os.path.join(SALVAGE_RAW_DIR, time.strftime("%Y-%m-%d-%H%M%S-") +
                                            os.path.splitext(os.path.basename(image_path))[0] + ".json")
                    with open(raw_path, "w") as f:
                        json.dump({"drive": DRIVE, "image": image_path,
                                   "sectors": {f"{t}/{s}": caps for (t, s), caps in sorted(res["raw"].items())}},
                                  f, indent=1)
                except OSError as e:
                    raw_path = None
                    log_event(f"--- salvage: couldn't save the raw captures: {e}")
            if any(c in _SALVAGE_KEEP for codes in res["tracks"].values() for c in codes):
                try:
                    with open(image_path, "wb") as f:
                        f.write(res["image"])
                except OSError as e:
                    err = str(e)

            def done():
                summary, lines = describe_salvage(res)
                _append(f"\n{summary}\n")
                if lines:
                    _append("\n" + "\n".join(lines) + "\n")
                if err:
                    _append(f"\nCouldn't save the image: {err}\n")
                elif os.path.exists(image_path):
                    _append(f"\nSaved: {image_path}\n")
                    self.fs_pane._load(os.path.basename(image_path))
                if raw_path:
                    _append(f"Raw reads of the sectors that didn't read cleanly: {raw_path}\n")
                _append(f"\nTook {duration_text(time.monotonic() - started)}.\n")
                prog.title("Salvage " + ("cancelled" if res["cancelled"] else "done"))
                self._set_status(summary)
                pbar.stop()
                pbar.pack_forget()
                prog._finish()
                if not res["lost"] and not cancel_event.is_set():
                    self.cbm_pane.refresh()
            self.after(0, done)

        self._start_op("Salvaging", run, local=True)

    def _run_health(self, header, image_path):
        """The health check's worker, in a progress window. header: (name, ID) to erase and
        format first (name, ID, 35 or 40 tracks), or None; image_path: where to save what was
        read, or None."""
        prog, pbar, close_btn, _append, proc_store, cancel_event = self._make_progress_window(
            f"Checking disk health on drive {DRIVE}")
        say = lambda t: self.after(0, lambda t=t: _append(t))
        self._set_status(f"Checking disk health on drive {DRIVE}…")
        started = time.monotonic()

        def track_line(t, codes, stalled):
            if t == 36:
                say("Tracks 36–40, beyond the standard 35:\n")
            if codes is None:
                text = "no answer"
            elif t > 35 and not any(c == 1 for c in codes):
                text = "not formatted"
            else:
                bad = [f"{s}: {_sector_problem(c)}" for s, c in enumerate(codes) if c != 1]
                text = "all OK" if not bad else "; ".join(bad)
            say(f"Track {t:2}: {text}" + ("  (hung; reset)" if stalled else "") + "\n")
            self.after(0, lambda: pbar.configure(value=t))

        def run():
            prep = None
            if header:
                say("Erasing all 40 tracks, including any old format beyond track 35…\n")
                ok, msg = erase_tracks(list(range(1, 41)), None, proc_store, cancel_event)
                if not ok:
                    prep = f"Erase failed: {msg}"
                elif not cancel_event.is_set():
                    say(f"Formatting as {header[0].upper()},{header[1].upper()} with {header[2]} tracks…\n")
                    err = format_disk(header[0], header[1], proc_store, cancel_event, tracks=header[2])
                    if err:
                        prep = f"Format failed: {err}"
            res = None
            if not prep and not cancel_event.is_set():
                self.after(0, lambda: (pbar.stop(), pbar.configure(mode="determinate", maximum=40, value=0)))
                say("Reading every track once, without retries…\n")
                res = check_disk_health(40, track_line, proc_store, cancel_event)
                if image_path and res["tracks"] and not res["empty"] and not cancel_event.is_set():
                    try:
                        with open(image_path, "wb") as f:
                            f.write(res["image"])
                    except OSError as e:
                        say(f"\nCouldn't save the image: {e}\n")

            def done():
                pbar.stop()
                pbar.pack_forget()
                took = duration_text(time.monotonic() - started)
                if cancel_event.is_set():
                    if res is not None:
                        # Cancelled while reading: what was read so far still counts (a
                        # failing disk is often cancelled because it's slow).
                        verdict, lines = describe_health(res)
                        _append(f"\n{verdict}\n" + ("\n" + "\n".join(lines) + "\n" if lines else ""))
                    else:
                        verdict = "Cancelled."
                        _append("\nCancelled." + (" The disk was being erased or formatted: format it "
                                                   "before use." if header else "") + "\n")
                    prog.title("Health check cancelled")
                    self._set_status(verdict if res is not None else "Health check cancelled.")
                    prog._finish()
                    return
                if prep:
                    _append(f"\n{prep}.\n")
                    prog.title("Health check failed")
                    self._set_status(prep.split(":")[0] + ": " + status_gist(prep.split(":", 1)[1]) + "."
                                     if ":" in prep else prep + ".")
                    prog._finish()
                    self.cbm_pane.refresh()
                    return
                verdict, lines = describe_health(res)
                _append(f"\n{verdict}\n")
                if lines:
                    _append("\n" + "\n".join(lines) + "\n")
                if image_path and os.path.exists(image_path):
                    _append(f"\nSaved what was read: {image_path}\n")
                    self.fs_pane._load(os.path.basename(image_path))
                _append(f"\n{'Erased, formatted and checked' if header else 'Checked'} in {took}.\n")
                prog.title("Disk health: " + ("healthy" if verdict.startswith("Healthy") else "problems found"))
                self._set_status(verdict)
                prog._finish()
                if not res["lost"]:
                    self.cbm_pane.refresh()
            self.after(0, done)

        self._start_op("Checking disk health", run, local=bool(image_path))

    def _add_image_frame(self, dlg, row):
        """The 'Safety copy' section of the Sort and FB-ify dialogs: an optional full disk
        image, read before anything is changed (Antti, 2026-11-26: if the disk ever becomes
        unreadable, the image can be written to another one). The directory alone is always
        backed up, which is enough to undo the reordering itself.
        Returns a function giving the image path, or None when not wanted; call it before
        destroying dlg."""
        hdr      = self.cbm_pane._hdr.get()
        m        = re.search(r'"(.+?)"', hdr)
        diskname = re.sub(r'[^a-zA-Z0-9_-]', '_', self.cbm_pane.disk_name.strip()
                          or (m.group(1).strip() if m else "disk")).lower()
        dest_dir = self.fs_pane.current_dir()
        default  = os.path.join(dest_dir, f"{diskname}_backup.d64")
        n = 2
        while os.path.exists(default):   # never offer to overwrite an earlier backup
            default = os.path.join(dest_dir, f"{diskname}_backup-{n}.d64")
            n += 1

        frame = ttk.LabelFrame(dlg, text="Safety copy", padding=(8, 4))
        frame.grid(row=row, column=0, columnspan=2, sticky="ew", padx=10, pady=4)
        ttk.Label(frame, foreground="gray", justify="left",
                  text="Only the directory is rewritten, and it's backed up first.\n"
                       "A full image (1–2 minutes) lets you restore the whole disk\n"
                       "onto another one if this disk ever fails.").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))
        var = tk.BooleanVar(value=False)
        ttk.Checkbutton(frame, text="Save a full disk image first", variable=var,
                        command=lambda: _toggle()).grid(row=1, column=0, columnspan=3, sticky="w")
        ttk.Label(frame, text="Path:").grid(row=2, column=0, sticky="e", padx=4, pady=4)
        path_var = tk.StringVar(value=default)
        entry = ttk.Entry(frame, textvariable=path_var, width=34)
        entry.grid(row=2, column=1, sticky="ew", padx=4)

        def _toggle():
            entry.configure(state="normal" if var.get() else "disabled")
        _toggle()
        return lambda: (path_var.get().strip() or default) if var.get() else None

    def _fb_fit(self, fb_files):
        """(blocks FB needs, blocks available, FB names already on the disk). FB files
        already there are replaced, so their blocks count as available."""
        need = sum(math.ceil(os.path.getsize(p) / 254) for _, p in fb_files)
        names = {n.upper() for n, _ in fb_files}
        there = [(b, n) for b, n, _ in self.cbm_pane._entries if n.upper() in names]
        bf = self.cbm_pane.blocks_free()
        return need, (None if bf is None else bf + sum(b for b, _ in there)), [n for _, n in there]

    def _arrange_disk(self, verb, listing, sort, fb_files, image_path):
        """Shared worker of Sort and FB-ify: rewrite the directory only (rewrite_directory).

        Steps, each only if wanted: save a full image (probe + d64copy; nothing changes if
        it fails), write the FB files (an FB already on the disk is scratched first), then
        the new directory order: FB files first, then with sort PRGs A–Z and the rest A–Z,
        else the rest in their old order. File data is never moved or rewritten."""
        set_msg, close, cancel_event, proc_store = self._make_task_dialog(
            f"{verb} disk", "Starting…")
        self._set_status(f"{verb} disk…")
        # One step per line of text the dialog shows, so the count goes up as the text changes.
        steps = ((["check"] if image_path or fb_files else []) + (["image"] if image_path else [])
                 + (["fb"] if fb_files else []) + ["dir"])

        def det(what):
            return f"Step {steps.index(what) + 1} of {len(steps)}"

        def run():
            o = {"error": None, "image": None, "msg": None, "touched": False, "backup": None}

            def done():
                close()
                if cancel_event.is_set() and not o["touched"]:
                    return              # _cancel_and_recover reports and refreshes
                saved = f"\n\nDisk image: {o['image']}" if o["image"] else ""
                if o["error"]:
                    state = ("The disk was not changed." if not o["touched"] else
                             "The FB files were written, but the directory order wasn't "
                             "changed." if o.get("fb_written") and not o["backup"] else
                             "The disk may have been changed: refresh to see it." if not o["backup"]
                             else "")
                    messagebox.showerror(f"{verb} not done",
                                         f"{o['error']}" + (f"\n\n{state}" if state else "") + saved)
                    self._set_status(f"{verb} not done.")
                else:
                    self._set_status(o["msg"] + (f" Image saved: {os.path.basename(o['image'])}"
                                                 if o["image"] else ""))
                if o["image"]:
                    self.fs_pane._load()
                self.cbm_pane.refresh()

            try:
                nonlocal_listing = listing
                if image_path and os.path.exists(image_path):
                    o["error"] = f"{os.path.basename(image_path)} already exists."
                    return
                pr = None
                if image_path or fb_files:
                    # The disk check: the image needs it for 35/40 tracks, FB to refuse a
                    # double-sided disk (the file would be written by the drive's 1541-mode
                    # DOS, which knows one side only; untested, so not allowed).
                    set_msg("Reading tracks 18 and 36…", detail=f"{det('check')} · Checking the disk")
                    pr = probe_disk(proc_store, cancel_event)
                    if cancel_event.is_set():
                        return
                    if pr["error"]:
                        o["error"] = f"Could not check the disk: {pr['error']}."
                        return
                    if fb_files and pr["double_sided"]:
                        o["error"] = ("This is a double-sided (1571) disk: adding FB to one isn't "
                                      "supported yet. Sort without FB works.")
                        return
                if image_path:
                    d2 = f"{det('image')} · Saving a full disk image"
                    set_msg("Starting…", detail=d2)
                    tracks = 40 if (pr["t36_readable"] or pr["t36_partial"]) else 35
                    part = image_path + ".part"
                    stats = {}
                    err = read_disk_to_file(
                        part, tracks,
                        lambda t, fr: set_msg(f"Track {t} of {tracks}", fraction=fr, detail=d2),
                        proc_store, cancel_event, stats)
                    if cancel_event.is_set() or err:
                        if os.path.exists(part):
                            os.unlink(part)
                        if err:
                            o["error"] = f"Saving the disk image failed ({err})."
                        return
                    os.rename(part, image_path)
                    o["image"] = image_path
                    if stats.get("copied") is not None and stats["copied"] < stats["expected"]:
                        o["error"] = (f"{stats['expected'] - stats['copied']} of {stats['expected']} "
                                      "blocks couldn't be read, so the image isn't a full copy. "
                                      "Stopped before changing anything.")
                        return

                if fb_files:
                    d3 = f"{det('fb')} · Writing FB"
                    set_msg("Preparing the drive…", detail=d3)
                    reset_and_settle()
                    # The disk check leaves the head on track 36; on a 35-track disk the DOS
                    # then answers 74 to everything after the reset until the head is
                    # recovered (1571, 2026-11-26: the old FB's scratch got 74).
                    if pr is not None:
                        recover_head()
                    fb_names = {n.upper() for n, _ in fb_files}
                    old = [n.upper() for _, n, _ in nonlocal_listing if n.upper() in fb_names]
                    o["replaced"] = bool(old)
                    if old and not cancel_event.is_set():
                        set_msg("Removing the old FB…", detail=d3)
                        o["touched"] = True
                        _run_bounded(["cbmctrl", "command", DRIVE, "S0:" + ",".join(old)], 30)
                        code, st = drive_status()
                        if code != 1:
                            o["error"] = f"Removing the old FB failed (drive status: {st})."
                            return
                        # Writes right after a scratch failed with 74 until a reset (1541,
                        # 2026-11-26; opencbm-tools.md).
                        reset_and_settle()
                    for i, (name, path) in enumerate(fb_files, 1):
                        if cancel_event.is_set():
                            return
                        set_msg(f"[{i}/{len(fb_files)}]  Writing {name}",
                                fraction=(i - 1) / len(fb_files), detail=d3)
                        o["touched"] = True
                        err = cbm_write_file(DRIVE, path, name.lower(), proc_store)
                        if err:
                            o["error"] = f"Writing {name} failed: {err}"
                            return
                        o["fb_written"] = True
                    if cancel_event.is_set():
                        return
                    raw = cbm_dir(DRIVE)
                    _, _, nonlocal_listing, _ = parse_cbm_dir(raw)
                    if raw.startswith("Error"):
                        o["error"] = f"Reading the directory after writing FB failed: {raw}"
                        return

                d4 = f"{det('dir')} · Rewriting the directory"
                first = [n.encode("latin-1") for n, _ in fb_files]

                def choose(bodies):
                    return directory_sort_order(bodies, first=first, sort=sort), None
                ok, msg, backup = rewrite_directory(
                    nonlocal_listing, choose, f"{verb.lower()} the directory",
                    on_step=lambda t: set_msg(t, detail=d4), proc_store=proc_store,
                    cancel_event=cancel_event, enter_critical=set_msg.enter_critical,
                    meta={"op": verb.lower(), "added": [n for n, _ in fb_files],
                          "replaced": bool(o.get("replaced"))})
                o["backup"] = backup
                if cancel_event.is_set() and msg == "cancelled":
                    return
                if not ok:
                    o["error"] = msg[0].upper() + msg[1:] + "."
                    o["touched"] = o["touched"] or bool(backup)
                    return
                o["touched"] = True
                if msg == "unchanged":
                    o["msg"] = (f"{verb}: FB written; the directory was already in order."
                                if fb_files else "The directory was already in order: nothing written.")
                else:
                    o["msg"] = (f"{verb} done: only the directory was rewritten "
                                f"(backup: {os.path.basename(backup)}).")
            except Exception as e:
                o["error"] = f"Unexpected error: {e}"
            finally:
                self.after(0, done)

        self._start_op(verb, run, local=bool(image_path))

    def _sort_disk(self):
        if self._no_listing("Sort disk"):
            return
        if not self.cbm_pane._entries:
            self._set_status("Refreshing…")
            def _refresh():
                raw = cbm_dir(DRIVE)
                self.after(0, lambda: self.cbm_pane._apply_dir(raw))
                self.after(0, lambda: self._sort_disk() if self.cbm_pane._entries else
                           self._no_listing("Sort disk") or
                           self._set_status("Nothing to sort: the disk has no files."))
            self._start_op('Refreshing', _refresh)
            return
        entries = self.cbm_pane._entries[:]

        dlg = tk.Toplevel(self)
        dlg.title("Sort disk")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)

        fb_var   = tk.BooleanVar(value=False)
        plat_var = tk.StringVar(value="C64")

        fb_frame = ttk.LabelFrame(dlg, text="FB file browser", padding=(8, 4))
        fb_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(10, 4))
        ttk.Checkbutton(fb_frame, text="Add FB as first file",
                        variable=fb_var, command=lambda: _update()).grid(
            row=0, column=0, columnspan=2, sticky="w")

        plat_frame = ttk.LabelFrame(dlg, text="Platform", padding=(8, 4))
        plat_frame.grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=4)
        plat_radios = []
        for plat in FB_PATHS:
            rb = ttk.Radiobutton(plat_frame, text=plat, variable=plat_var, value=plat,
                                 command=lambda: _update())
            rb.pack(side="left", padx=8)
            plat_radios.append(rb)

        info_frame = ttk.LabelFrame(dlg, text="Disk", padding=(8, 6))
        info_frame.grid(row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=4)
        n_prg = sum(1 for _, _, t in entries if "prg" in t.lower())
        n_del = sum(1 for _, _, t in entries if "del" in t.lower())
        info_var, verdict_var = tk.StringVar(), tk.StringVar()
        ttk.Label(info_frame, textvariable=info_var, font=("Menlo", 10),
                  justify="left").pack(anchor="w")
        ttk.Label(info_frame, textvariable=verdict_var, font=("Menlo", 10, "bold"),
                  justify="left").pack(anchor="w")

        get_image = self._add_image_frame(dlg, row=3)

        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=4, column=0, columnspan=2, pady=(4, 10))
        sort_btn = ttk.Button(btn_frame, text="Sort", command=lambda: _do_sort())
        sort_btn.pack(side="left", padx=8)
        ttk.Button(btn_frame, text="Cancel", command=dlg.destroy).pack(side="left", padx=8)

        def _update():
            for rb in plat_radios:
                rb.configure(state="normal" if fb_var.get() else "disabled")
            text = (f"Files on disk:  {len(entries)}\n"
                    f"PRG files:      {n_prg}  (first, A–Z)\n"
                    f"Other types:    {len(entries) - n_prg}  (then A–Z)")
            verdict, ok = "", True
            if fb_var.get():
                need, avail, there = self._fb_fit(FB_PATHS[plat_var.get()])
                text += f"\nFB needs:       {need} blocks"
                if there:
                    text += f"  (replaces {', '.join(cbm_display(n) for n in there)})"
                if avail is not None and need > avail:
                    verdict, ok = f"FB won't fit: needs {need}, {avail} free.", False
            info_var.set(text)
            verdict_var.set(verdict)
            sort_btn.configure(state="normal" if ok else "disabled")
        _update()

        def _do_sort():
            fb_files = FB_PATHS[plat_var.get()] if fb_var.get() else []
            image = get_image()
            if n_del and not messagebox.askokcancel("Sort disk",
                    f"This disk has {n_del} DEL entr{'y' if n_del == 1 else 'ies'}. They are "
                    "often separator lines or directory art, which sorting would scramble: "
                    "they'd be sorted A–Z with the other non-PRG files.\n\nSort anyway?",
                    parent=dlg):
                return
            dlg.destroy()
            self._arrange_disk("Sort", entries, True, fb_files, image)

        dlg.wait_window()

    def _rebuild_disk(self):
        """Disk → Rebuild…: read the disk, build a fresh image with the same files in the
        same order (rebuild_image), optionally format, write it back, read it back."""
        if self._no_listing("Rebuild disk"):
            return
        if not self.cbm_pane._entries:
            self._set_status("Refreshing…")
            def _refresh():
                raw = cbm_dir(DRIVE)
                self.after(0, lambda: self.cbm_pane._apply_dir(raw))
                self.after(0, lambda: self._rebuild_disk() if self.cbm_pane._entries else
                           self._no_listing("Rebuild disk") or
                           self._set_status("Nothing to rebuild: the disk has no files."))
            self._start_op('Refreshing', _refresh)
            return
        entries = self.cbm_pane._entries[:]

        dlg = tk.Toplevel(self)
        dlg.title("Rebuild disk")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)

        about = ttk.LabelFrame(dlg, text="What it does", padding=(8, 6))
        about.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 4))
        ttk.Label(about, justify="left", wraplength=420, text=(
            "Reads the whole disk, builds a fresh copy of it on the Mac with the same files "
            "in the same order, each in one piece, and writes that back to every sector. "
            "Then it reads the disk again and compares. About 5 minutes.\n\n"
            "Disks with read errors in files, REL, GEOS or DEL entries, 40 tracks or two "
            "sides are refused before anything is written.")).pack(anchor="w")

        fmt_frame = ttk.LabelFrame(dlg, text="Format", padding=(8, 4))
        fmt_frame.grid(row=1, column=0, sticky="ew", padx=10, pady=4)
        fmt_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(fmt_frame, text="Format the disk first (same name and ID)",
                        variable=fmt_var).pack(anchor="w")
        ttk.Label(fmt_frame, foreground="gray", justify="left", wraplength=420, text=(
            "Writing an image rewrites each sector's data; only a format rewrites the "
            "sector headers too.")).pack(anchor="w")

        hdr      = self.cbm_pane._hdr.get()
        m        = re.search(r'"(.+?)"', hdr)
        diskname = re.sub(r'[^a-zA-Z0-9_-]', '_', self.cbm_pane.disk_name.strip()
                          or (m.group(1).strip() if m else "disk")).lower()
        dest_dir = self.fs_pane.current_dir()
        default  = os.path.join(dest_dir, f"{diskname}_original.d64")
        n = 2
        while os.path.exists(default):
            default = os.path.join(dest_dir, f"{diskname}_original-{n}.d64")
            n += 1
        img_frame = ttk.LabelFrame(dlg, text="Image of the original disk", padding=(8, 4))
        img_frame.grid(row=2, column=0, sticky="ew", padx=10, pady=4)
        keep_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(img_frame, text="Keep it afterwards (always kept if writing fails)",
                        variable=keep_var).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(img_frame, text="Path:").grid(row=1, column=0, sticky="e", padx=4, pady=4)
        path_var = tk.StringVar(value=default)
        ttk.Entry(img_frame, textvariable=path_var, width=40).grid(row=1, column=1, sticky="ew")

        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=3, column=0, pady=(4, 10))

        def _go():
            path = path_var.get().strip() or default
            keep, do_fmt = keep_var.get(), fmt_var.get()
            if os.path.exists(path):
                messagebox.showerror("Rebuild disk", f"{os.path.basename(path)} already exists.",
                                     parent=dlg)
                return
            dlg.destroy()
            self._run_rebuild(entries, path, keep, do_fmt)

        ttk.Button(btn_frame, text="Rebuild", command=_go).pack(side="left", padx=8)
        ttk.Button(btn_frame, text="Cancel", command=dlg.destroy).pack(side="left", padx=8)
        dlg.wait_window()

    def _run_rebuild(self, listing, image_path, keep, do_fmt):
        """The worker of Disk → Rebuild. Steps: check, read, build (nothing on the disk has
        changed until here), [format], write, read back and compare. Once the disk is
        touched, a failure keeps the original image whatever `keep` says."""
        set_msg, close, cancel_event, proc_store = self._make_task_dialog("Rebuild disk",
                                                                          "Starting…")
        self._set_status("Rebuilding the disk…")
        steps = ["check", "read", "build"] + (["format"] if do_fmt else []) + ["write", "verify"]
        words = {"check": "Checking the disk", "read": "Reading the whole disk",
                 "build": "Building the new image", "format": "Formatting",
                 "write": "Writing the new image", "verify": "Reading it back to compare"}

        def step(what, msg="Starting…"):
            set_msg(msg, detail=f"Step {steps.index(what) + 1} of {len(steps)} · {words[what]}")

        def run():
            o = {"error": None, "touched": False, "image": None, "msg": None}
            tmp = tempfile.mkdtemp(prefix="diskmasher-rebuild-")
            original = os.path.join(tmp, "original.d64")

            def done():
                close()
                if cancel_event.is_set() and not o["touched"]:
                    return              # _cancel_and_recover reports and refreshes
                saved = f"\n\nImage of the original disk: {o['image']}" if o["image"] else ""
                if o["error"] or cancel_event.is_set():
                    err = o["error"] or "Cancelled."
                    state = ("The disk was not changed." if not o["touched"] else
                             "The disk was changed and may be incomplete: write the image of "
                             "the original back with Write image.")
                    (messagebox.showinfo if o.get("declined") else messagebox.showerror)(
                        "Rebuild not done", f"{err}\n\n{state}{saved}")
                    self._set_status("Rebuild not done.")
                else:
                    self._set_status(o["msg"] + (f" Original image: {os.path.basename(o['image'])}"
                                                 if o["image"] else ""))
                if o["image"]:
                    self.fs_pane._load()
                if not cancel_event.is_set():
                    self.cbm_pane.refresh()

            try:
                step("check", "Reading tracks 18 and 36…")
                pr = probe_disk(proc_store, cancel_event)
                if cancel_event.is_set():
                    return
                if pr["error"]:
                    o["error"] = f"Could not check the disk: {pr['error']}."
                    return
                if pr["double_sided"]:
                    o["error"] = "This is a double-sided (1571) disk; Rebuild handles one side only."
                    return
                if pr["t36_readable"] or pr["t36_partial"]:
                    o["error"] = "This disk has tracks beyond 35; Rebuild handles 35-track disks only."
                    return

                step("read")
                stats = {}
                err = read_disk_to_file(
                    original, 35,
                    lambda t, fr: set_msg(f"Track {t} of 35", fraction=fr,
                                          detail=f"Step 2 of {len(steps)} · {words['read']}"),
                    proc_store, cancel_event, stats)
                if cancel_event.is_set():
                    return
                if err or stats.get("copied") != stats.get("expected"):
                    o["error"] = (f"Reading the disk failed ({err})." if err else
                                  f"{stats['expected'] - stats['copied']} blocks couldn't be read.")
                    return
                o["read_ok"] = True
                src = _read_bytes(original)
                info = analyze_image(src)
                names = [x["name"].upper() for x in info["files"]]
                if len(names) != len(listing) or any(
                        a != b.upper() for a, (_, b, _) in zip(names, listing)
                        if a.isascii() and b.isascii()):
                    o["error"] = ("The disk doesn't match the directory shown (was it swapped?). "
                                  "Refresh and try again.")
                    return

                def ask(title, text, default="yes"):
                    """A yes/no question on the Tk thread; None if cancelled meanwhile."""
                    answer, asked = [False], threading.Event()

                    def _ask():
                        try:
                            answer[0] = messagebox.askyesno(title, text, icon="warning", default=default)
                        finally:
                            asked.set()
                    self.after(0, _ask)
                    while not asked.wait(0.2):
                        if cancel_event.is_set():
                            return None
                    return answer[0]

                if info["problems"]:          # refused below anyway: ask nothing first
                    hidden = []
                else:
                    hidden = describe_hidden(info)
                if hidden:
                    # Games and demos keep loader data outside the files and load it by
                    # track and sector (Antti, 2026-12-01): Rebuild would lose it and move
                    # every file. No is the default.
                    a = ask("Data outside the files", hidden[0] + "\n\nRebuild copies only the files in "
                            "the directory and puts them in new places. If this disk has its own loader "
                            "(most games and demos), the rebuilt disk won't work: copy it with Read to "
                            "image and Write image instead.\n\nRebuild anyway and lose that data?",
                            default="no")
                    if a is None:
                        return
                    if not a:
                        o["error"] = "Rebuild stopped: the disk has data outside its files."
                        o["declined"] = True
                        return
                    o["dropped"] = len(info["hidden"])
                links = [] if info["problems"] else describe_cross_links({"cross_links": info["cross_links"]})
                if links:
                    # Ask first (Antti, 2026-11-27: detect, report, and Rebuild asks).
                    a = ask("Cross-linked files",
                            "\n\n".join(links) + "\n\nThe shared data most likely belonged to "
                            "only one of them; check both files afterwards.\n\nGo on with Rebuild?")
                    if a is None:
                        return
                    if not a:
                        o["error"] = "Rebuild stopped: the cross-linked files were left as they are."
                        o["declined"] = True
                        return
                    o["separated"] = links

                step("build", "Copying the files into a fresh image…")
                built = os.path.join(tmp, "rebuilt.d64")
                err = rebuild_image(src, built)
                if err:
                    o["error"] = f"Can't rebuild this disk: {err}"
                    return
                if cancel_event.is_set():
                    return

                if do_fmt:
                    step("format", "Formatting with 35 tracks…")
                    name, disk_id = image_format_header(src)
                    o["touched"] = True
                    err = format_disk(name, disk_id, proc_store, cancel_event)
                    if cancel_event.is_set():
                        return
                    if err:
                        o["error"] = f"Formatting failed: {err}"
                        return

                step("write")
                o["touched"] = True
                err = write_image_to_disk(
                    built,
                    lambda t, fr: set_msg(f"Track {t} of 35", fraction=fr,
                                          detail=f"Step {steps.index('write') + 1} of {len(steps)}"
                                                 f" · {words['write']}"),
                    proc_store, cancel_event)
                if cancel_event.is_set():
                    return
                if err:
                    o["error"] = f"Writing the new image failed: {err}"
                    return

                step("verify")
                back = os.path.join(tmp, "readback.d64")
                stats = {}
                err = read_disk_to_file(
                    back, 35,
                    lambda t, fr: set_msg(f"Track {t} of 35", fraction=fr,
                                          detail=f"Step {len(steps)} of {len(steps)} · {words['verify']}"),
                    proc_store, cancel_event, stats)
                if cancel_event.is_set():
                    return
                if err or stats.get("copied") != stats.get("expected"):
                    o["error"] = ("Reading the rebuilt disk back failed "
                                  f"({err or str(stats['expected'] - stats['copied']) + ' blocks unreadable'}).")
                    return
                got, want = _read_bytes(back)[:174848], _read_bytes(built)
                if got != want:
                    bad = [f"{t}/{s}" for t in range(1, 36) for s in range(SECTORS_PER_TRACK[t - 1])
                           if got[_blk(t, s) * 256:_blk(t, s) * 256 + 256]
                           != want[_blk(t, s) * 256:_blk(t, s) * 256 + 256]]
                    o["error"] = (f"The disk doesn't read back as written: {len(bad)} sector(s) "
                                  f"differ ({', '.join(bad[:8])}{'…' if len(bad) > 8 else ''}).")
                    return
                o["msg"] = "Rebuild done: every sector written and read back identical." + (
                    " Cross-linked files now have their own copies; check them." if o.get("separated") else "") + (
                    f" {o['dropped']} sector(s) of data outside the files were left out." if o.get("dropped") else "")
            except Exception as e:
                o["error"] = f"Unexpected error: {e}"
            finally:
                failed = o["error"] or cancel_event.is_set()
                # Only a complete read is worth keeping (d64copy creates the file at
                # full size before it reads anything).
                if o.get("read_ok") and (keep or (failed and o["touched"])):
                    try:
                        shutil.move(original, image_path)
                        o["image"] = image_path
                    except OSError as e:
                        o["error"] = (o["error"] or "") + f"\n\nCould not save the image: {e} (kept in {tmp})"
                        tmp = None
                if tmp:
                    shutil.rmtree(tmp, ignore_errors=True)
                self.after(0, done)

        self._start_op("Rebuild", run, local=True)

    def _fbify_disk(self, refreshed=False):
        if self._no_listing("FB-ify disk"):
            return
        if not self.cbm_pane._entries and self.cbm_pane.blocks_free() is None:
            if refreshed:       # still nothing listed (no disk): stop, never refresh again
                return          # (2026-12-02: it looped, each refresh bumping the head)
            self._set_status("Refreshing…")
            def _refresh():
                raw = cbm_dir(DRIVE)
                self.after(0, lambda: self.cbm_pane._apply_dir(raw))
                self.after(0, lambda: self._fbify_disk(refreshed=True))
            self._start_op('Refreshing', _refresh)
            return
        dlg = tk.Toplevel(self)
        dlg.title("FB-ify disk")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        _take_focus(dlg)

        plat_var = tk.StringVar(value="C64")

        plat_frame = ttk.LabelFrame(dlg, text="Platform", padding=(8, 4))
        plat_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(10, 4))
        for plat in FB_PATHS:
            ttk.Radiobutton(plat_frame, text=plat, variable=plat_var, value=plat,
                            command=lambda: _update_info()).pack(side="left", padx=8)

        info_frame = ttk.LabelFrame(dlg, text="Disk", padding=(8, 6))
        info_frame.grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=4)
        info_var    = tk.StringVar()
        verdict_var = tk.StringVar()
        ttk.Label(info_frame, textvariable=info_var,    font=("Menlo", 10),
                  justify="left").pack(anchor="w")
        ttk.Label(info_frame, textvariable=verdict_var, font=("Menlo", 10, "bold"),
                  justify="left").pack(anchor="w")

        get_image = self._add_image_frame(dlg, row=2)

        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=3, column=0, columnspan=2, pady=(4, 10))
        proceed_btn = ttk.Button(btn_frame, text="FB-ify", command=lambda: _do_fbify())
        proceed_btn.pack(side="left", padx=8)
        ttk.Button(btn_frame, text="Cancel", command=dlg.destroy).pack(side="left", padx=8)

        def _update_info():
            fb_files = FB_PATHS[plat_var.get()]
            need, avail, there = self._fb_fit(fb_files)
            entries = self.cbm_pane._entries
            if avail is None:
                info_var.set("Disk info unavailable — refresh first.")
                verdict_var.set("")
                proceed_btn.configure(state="disabled")
                return
            n_files = len(fb_files)
            info_var.set(
                f"Files on disk:  {len(entries)}  (keep their order, after FB)\n"
                f"Blocks free:    {self.cbm_pane.blocks_free()}\n"
                f"FB cost:        {need} blocks  ({n_files} file{'s' if n_files > 1 else ''})"
                + (f"\nReplaces:       {', '.join(cbm_display(n) for n in there)}" if there else ""))
            if need <= avail:
                verdict_var.set("Fits.")
                proceed_btn.configure(state="normal")
            else:
                verdict_var.set(f"Won't fit — need {need}, have {avail}.")
                proceed_btn.configure(state="disabled")

        def _do_fbify():
            fb_files = FB_PATHS[plat_var.get()]
            entries  = self.cbm_pane._entries[:]
            image = get_image()
            dlg.destroy()
            self._arrange_disk("FB-ify", entries, False, fb_files, image)

        _update_info()
        dlg.wait_window()

def _check_single_instance():
    import atexit, signal
    pid_file = os.path.expanduser("~/.diskmasher.pid")
    if os.path.exists(pid_file):
        try:
            with open(pid_file) as f:
                old_pid = int(f.read().strip())
            os.kill(old_pid, 0)  # raises if not running
            # Another instance is live — ask what to do
            probe = tk.Tk()
            probe.withdraw()
            kill_it = messagebox.askyesnocancel(
                "Diskmasher already running",
                f"Diskmasher (PID {old_pid}) is already running.\n\n"
                "Kill it and start fresh?",
                parent=probe)
            probe.destroy()
            if kill_it is None:
                return False      # Cancel — don't start
            if kill_it:
                try:
                    os.kill(old_pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                return False      # No — don't start
        except (ValueError, ProcessLookupError, PermissionError):
            pass  # stale PID file — proceed

    with open(pid_file, "w") as f:
        f.write(str(os.getpid()))
    atexit.register(lambda: os.unlink(pid_file) if os.path.exists(pid_file) else None)
    return True

if __name__ == "__main__":
    if _check_single_instance():
        app = DiskMasher()
        app.mainloop()
