"""The drive layer: opencbm commands (bounded, streamed, stall-watched), resets, the
selected drive (DRIVE), listings, disk-change flags, the disk probe, file read/write,
format, drive memory and the job queue, the ROM check, Erase (drive/erase.s)."""
import hashlib
import os
import pty
import re
import subprocess
import tempfile
import time

from dm import common
from dm import d64


DRIVE = "8"   # the drive all operations use; changed only by DiskMasher._select_drive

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
                    common.log_event(f"--- stalled: no output for {stall_after} s from "
                              f"{' '.join(map(str, cmd))}; stopping it")
                    _on(f"\nNo progress for {stall_after} s: stopped.\n")
                    _stop_proc(proc)
                    break
            except OSError:
                break
        proc.wait()
        common.log_cmd(cmd, started, "STALLED" if stalled else f"exit {proc.returncode}", "".join(tail))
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
    common.log_event(f"--- retry after a stall: {' '.join(map(str, cmd))}")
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
    return (int(m.group(1)) if m else None), sum(d64.SECTORS_PER_TRACK[:tracks])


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
    if rc == 0 and size in common.IMAGE_FORMATS and copied is not None:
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
        b = d64._read_bytes(path)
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
    common.log_event(f"--- disk check on drive {DRIVE}")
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
            data = d64._read_bytes(p18) if os.path.exists(p18) else b""
            if r is None or r[0] != 0 or len(data) not in common.IMAGE_FORMATS or \
                    not re.search(r'\d+ blocks copied', r[1]):
                res["error"] = "could not read the directory track (18)"
                return res
            bam = data[d64._blk(18, 0) * 256:d64._blk(18, 0) * 256 + 256]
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
        data = d64._read_bytes(p36) if os.path.exists(p36) else b""
        if len(data) == 196608 and r[0] == 0 and re.search(r'\d+ blocks copied', r[1]):
            # No error table: d64copy left it out because nothing failed (seen on full
            # reads; single-track reads have so far always included one).
            res["t36_readable"], res["t36_ok"] = True, 17
            b = data[d64._blk(36, 0) * 256:d64._blk(37, 0) * 256]
            res["t36_data"] = any(any(b[i:i + 256]) and not (b[i] == 0x4B and not any(
                x != 1 for x in b[i + 1:i + 256])) for i in range(0, len(b), 256))
        elif len(data) == 197376:                    # 40 tracks + error bytes
            codes = [data[196608 + d64._blk(36, s)] for s in range(17)]
            res["t36_ok"] = sum(1 for c in codes if c == 1)
            res["t36_readable"] = res["t36_ok"] == 17
            res["t36_partial"] = 0 < res["t36_ok"] < 17
            for s in range(17):
                if codes[s] != 1:
                    continue
                b = data[d64._blk(36, s) * 256:d64._blk(36, s) * 256 + 256]
                if any(b) and not (b[0] == 0x4B and not any(x != 1 for x in b[1:])):
                    res["t36_data"] = True
    common.log_event(f"--- disk check result: {res}")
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


# Stock Commodore drive ROMs over the code our drive routines run through: the job loop, the
# job exit and END, the head stepper. Per region the first 8 hex digits of its SHA-256, one per
# variant: 1540, 1541 (901229-01, -02, -03, -05, -06AA), 1541-II, 1541C, 1570, 1571, 1571CR. From
# Antti's ROM collection (2026-12-02) and VICE's six drive ROMs (2026-12-09). Checked against
# the whole collection on 2026-12-09: 17 Commodore ROMs stock; all 24 speeder ROMs (JiffyDOS,
# DolphinDOS, SpeedDOS, DD2, TurboAccess) keep ROM_ENTRIES but change these by 1–69 bytes, so
# they ask; TurboTrans 3.x fails ROM_ENTRIES and is refused.
STOCK_ROM_REGIONS = {
    (0xF2B0, 0xF3B1): {"3fd047f9", "b687c214", "6a01138d"},                          # job loop
    (0xF969, 0xFA3B): {"61079ff2", "d6a0d629", "242a67e0", "e37e3dbe", "0a7efd7b"},  # job exit, END
    (0xFA3B, 0xFAC7): {"88d45230"},                                                  # stepper
}


def drive_rom_stock(tmp, proc_store=None, cancel_event=None):
    """True when the drive's ROM is a stock Commodore one around our drive code
    (STOCK_ROM_REGIONS), False when it's modified, None when it didn't answer. About 600
    bytes read with M-R."""
    for (a, e), known in STOCK_ROM_REGIONS.items():
        got = _drive_mem_read(a, e - a, tmp, proc_store, cancel_event)
        if got is None:
            return None
        if hashlib.sha256(got).hexdigest()[:8] not in known:
            return False
    return True


def drive_rom_problem(tmp, proc_store=None, cancel_event=None, confirm=None):
    """None when the drive's ROM holds what our drive code relies on (ROM_ENTRIES), else why
    not. A few dozen bytes read with M-R, a fraction of a second.
    confirm: when given and the ROM passes but isn't stock (a speeder ROM, drive_rom_stock),
    it's called (no arguments, from this thread) and the code runs only if it returns True
    (Antti, 2026-12-09: ask, and let the user go on). Without it, as before: no question."""
    for addr, (count, digest) in ROM_ENTRIES.items():
        got = _drive_mem_read(addr, count, tmp, proc_store, cancel_event)
        if got is None:
            return f"drive {DRIVE} didn't answer a ROM read"
        if hashlib.sha256(got).hexdigest() != digest:
            return (f"drive {DRIVE}'s ROM differs from the 1541/1571 ROMs our drive code was written "
                    f"for (at ${addr:04X}); nothing was run in the drive")
    if confirm is not None:
        stock = drive_rom_stock(tmp, proc_store, cancel_event)
        if stock is None:
            return f"drive {DRIVE} didn't answer a ROM read"
        if not stock:
            common.log_event(f"--- drive {DRIVE}: modified ROM (not a stock Commodore one around our drive code)")
            if not confirm():
                return f"not started: drive {DRIVE}'s ROM is modified (a speeder ROM?)"
            common.log_event(f"--- drive {DRIVE}: modified ROM, went on")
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
    data = d64._read_bytes(path)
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


def erase_tracks(tracks, on_progress=None, proc_store=None, cancel_event=None, confirm_rom=None):
    """Erase the given tracks (1–40) by writing sync-free bytes over each one, so the drive
    reads them as never formatted. Bumps the head first, so the controller knows where it
    is whatever is (or isn't) on the disk. Returns (ok, message).

    A 1571 is put in 1541 mode first (U0>M0, drive-1571-users-guide-1985 p.13): the drive
    code relies on the 1541-mode ROM's job exit at $F969. confirm_rom: drive_rom_problem's
    confirm (a question before running on a speeder ROM)."""
    common.log_event(f"--- erase tracks {tracks[0]}–{tracks[-1]} on drive {DRIVE}")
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
        rom = drive_rom_problem(tmp, proc_store, cancel_event, confirm_rom)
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
    common.log_event("--- erase done")
    return True, "done"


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


# --- CBM helpers ---

def _stop_proc(proc, grace=3.0):
    """Stop an opencbm process: SIGTERM, wait up to `grace` s, SIGKILL only if it is still alive.
    A hard kill mid-IEC-transaction is what has wedged the xum1541 before, so the
    gentle signal always gets its chance first."""
    if proc is None or proc.poll() is not None:
        return
    common.log_event(f"stopping pid {proc.pid} ({' '.join(map(str, proc.args)) if isinstance(proc.args, list) else proc.args}) with SIGTERM")
    try:
        proc.terminate()
    except Exception:
        return
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.1)
    common.log_event(f"pid {proc.pid} ignored SIGTERM for {grace:.0f}s: SIGKILL")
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
            common.log_cmd(cmd, started, f"exit {proc.returncode}", out)
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        _stop_proc(proc)
        out = ""
        try:
            out = proc.communicate(timeout=2)[0] or ""
        except Exception:
            pass
        common.log_cmd(cmd, started, f"HUNG past {timeout}s, stopped", out)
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
        common.log_event(f"--- 74 on drive {drive} again: still no disk, no recovery this time")
    elif out.startswith("74,") and drive == DRIVE:
        common.log_event(f"--- 74 on drive {drive}: bump, seek track 18, initialise, read again")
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
