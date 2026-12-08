"""Directory editing on the drive: Sort, FB-ify and Make first (rewrite_directory),
Rename, the directory backups and Undo."""
import glob
import json
import os
import re
import tempfile
import time

from dm import cbm
from dm import common
from dm import d64


# --- Directory editing (job queue, buffer 2) ---

DIR_BACKUP_DIR = os.path.expanduser("~/Library/Application Support/Diskmasher/directory-backups")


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
    ok = (cbm._drive_mem_write(cbm._HDR2, bytes([1, 0]), tmp, proc_store, cancel_event)
          and cbm._drive_job(0xC0, tmp, proc_store, cancel_event) == 0x01
          and cbm._drive_mem_write(cbm._HDR2, bytes([18, 0]), tmp, proc_store, cancel_event))
    r = cbm._drive_job(0xB0, tmp, proc_store, cancel_event) if ok else None
    if cancelled():
        return None, None, "cancelled"
    if r != 0x01:
        return None, None, f"can't find track 18: {cbm._job_error(r)}"
    bam, err = cbm._read_sector(18, 0, tmp, proc_store, cancel_event)
    if err:
        return None, None, ("cancelled" if cancelled() else f"reading 18/0: {err}")
    sectors, t, s = [], 18, 1
    while t:
        if t != 18 or s >= 19 or any(x[1] == s for x in sectors) or len(sectors) >= 18:
            return None, None, "the directory chain is broken; nothing was changed"
        data, err = cbm._read_sector(t, s, tmp, proc_store, cancel_event)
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
        json.dump({"drive": cbm.DRIVE, "disk_name": bam[0x90:0xA0].hex(),
                   "disk_id": bam[0xA2:0xA4].hex(), "made": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "note": f"original directory sectors before: {what}; Disk → Undo uses it",
                   **(meta or {}),
                   "sectors": {f"{t}/{s}": data.hex() for t, s, data in sectors}}, f, indent=1)
    common.log_event(f"--- directory backup: {backup}")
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
        common.log_event(f"--- directory backup not used: {path}")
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

    common.log_event(f"--- {what} on drive {cbm.DRIVE}")
    step("Preparing the drive…")
    cbm.reset_and_settle()
    if cancelled():
        return False, "cancelled", None
    det = cbm._run_bounded(["cbmctrl", "detect"], 10)
    model = dict(cbm.parse_detect(det[1])).get(cbm.DRIVE, "") if det and det[0] == 0 else ""
    if not re.search(r'\b15(41|70|71)\b', model):
        return False, (f"drive {cbm.DRIVE} does not answer" if not model else
                       f"only implemented for 1541/1570/1571 drives, not {model}"), None
    if model.startswith(("1570", "1571")):
        cbm._run_bounded(["cbmctrl", "command", cbm.DRIVE, "U0>M0"], 10)
        cbm.drive_status()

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
            err = cbm._write_sector(sectors[i][0], sectors[i][1], new[i], tmp)
            if err and n == 0 and err.startswith("26,") and not (meta and meta.get("added")):
                # Write protect on the first sector: nothing was written, so the backup
                # must not offer an Undo of a change that never happened (2026-12-03).
                _mark_backup_unused(backup)
                return False, f"drive {cbm.DRIVE} reports write protect ({err})", None
            if err:
                return False, (f"writing 18/{sectors[i][1]} failed: {err}. The original "
                               f"directory is saved in {backup}"), backup
        step("Checking what was written…")
        for i in changed:
            data, err = cbm._read_sector(sectors[i][0], sectors[i][1], tmp)
            if err or data != new[i]:
                return False, (f"18/{sectors[i][1]} doesn't read back as written "
                               f"({err or 'different bytes'}). The original directory is "
                               f"saved in {backup}"), backup
    cbm._run_bounded(["cbmctrl", "command", cbm.DRIVE, "I"], 10)
    cbm.drive_status()
    common.log_event(f"--- done: {what}")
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
    common.log_event(f"--- rename disk on drive {cbm.DRIVE} to {new_name!r}")
    step("Preparing the drive…")
    cbm.reset_and_settle()
    if cancelled():
        return False, "cancelled"
    det = cbm._run_bounded(["cbmctrl", "detect"], 10)
    model = dict(cbm.parse_detect(det[1])).get(cbm.DRIVE, "") if det and det[0] == 0 else ""
    if not re.search(r'\b15(41|70|71)\b', model):
        return False, (f"drive {cbm.DRIVE} does not answer" if not model else
                       f"only implemented for 1541/1570/1571 drives, not {model}")
    if model.startswith(("1570", "1571")):
        cbm._run_bounded(["cbmctrl", "command", cbm.DRIVE, "U0>M0"], 10)
        cbm.drive_status()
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
        err = cbm._write_sector(18, 0, bytes(new), tmp)
        if err:
            return False, f"writing 18/0 failed: {err}. The old BAM is saved in {backup}"
        step("Checking what was written…")
        data, err = cbm._read_sector(18, 0, tmp)
        if err or data != bytes(new):
            return False, (f"18/0 doesn't read back as written ({err or 'different bytes'}). "
                           f"The old BAM is saved in {backup}")
    cbm._run_bounded(["cbmctrl", "command", cbm.DRIVE, "I"], 10)
    cbm.drive_status()
    common.log_event("--- done: rename disk")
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
        return (_petscii_key(_entry_name(x)), d64.FILE_TYPES.get(x[0] & 0x07, "?").lower(), x[28] | x[29] << 8)
    now = sorted((_petscii_key(n.encode("latin-1", "replace")), t.lower().strip("*<"), bl)
                 for bl, n, t in listing)
    full = sorted(key_body(x) for x in then)
    less = sorted(key_body(x) for x in then if _entry_name(x) not in added)
    if now in (full, less):
        return ""
    names_now = {k[0] for k in now}
    names_then = {k[0] for k in full}
    shown = {_petscii_key(n.encode("latin-1", "replace")): cbm.cbm_display(n) for _, n, _ in listing}
    shown.update({_petscii_key(_entry_name(x)): cbm.cbm_display(_entry_name(x).decode("latin-1")).upper()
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
    cbm.reset_and_settle()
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
            cbm._run_bounded(["cbmctrl", "command", cbm.DRIVE, "S0:" + name.decode("latin-1")], 30)
            code, st = cbm.drive_status()
            if code != 1:
                return False, f"removing {name.decode('latin-1')} failed (drive status: {st})"
            removed.append(name.decode("latin-1"))
        cbm.reset_and_settle()
        raw = cbm.cbm_dir(cbm.DRIVE)
        if raw.startswith("Error"):
            return False, f"reading the directory after removing FB failed: {raw}"
        _, _, listing, _ = cbm.parse_cbm_dir(raw)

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
