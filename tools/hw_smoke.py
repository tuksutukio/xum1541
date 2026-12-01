"""Hardware smoke run: Diskmasher's engine functions against a real drive and a SACRIFICIAL disk
(2026-12-01; the first piece of OPEN.md's "Hardware test suite").

usage: hw_smoke.py --disk NAME [--drive 8]

It FORMATS the disk in the drive, so it starts only when the disk's current name is NAME (as
cbmctrl dir shows it). Then: write PRG/SEQ/USR files (one from a 17-character local name, the
cbmwrite type cut), read them back and compare, the drive's own Copy and Rename each followed by
a write (the 71,DIR ERROR case, fixed by a reset), scratch, Sort, Undo, FB-ify (engine part),
Undo, Rename disk, and a full read whose analysis must be clean and hold every file's data.
Prints PASS/FAIL per step and a summary; exit code 1 if anything failed.
"""
import argparse
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import diskmasher as d  # noqa: E402

results = []


def check(label, ok, detail=""):
    results.append((label, ok))
    print(f"{time.strftime('%H:%M:%S')}  {'PASS' if ok else 'FAIL'}  {label}" + (f": {detail}" if detail else ""),
          flush=True)
    return ok


def listing():
    raw = d.cbm_dir(d.DRIVE)
    name, disk_id, entries, free = d.parse_cbm_dir(raw)
    return name, entries, free, raw


def names():
    return [n for _, n, _ in listing()[1]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--disk", required=True, help="the name of the sacrificial disk now in the drive")
    ap.add_argument("--drive", default="8")
    a = ap.parse_args()
    d.DRIVE = a.drive
    print(f"Diskmasher {d.program_version()['text']}, drive {d.DRIVE}", flush=True)
    d.reset_and_settle()
    name, entries, free, raw = listing()
    if d._petscii_key(name.encode()) != d._petscii_key(a.disk.encode()):
        sys.exit(f"the disk in drive {d.DRIVE} is {name!r}, not {a.disk!r}: stopped, nothing written")
    tmp = tempfile.mkdtemp(prefix="hw-smoke-")
    t0 = time.monotonic()

    # 1. Format: a known state.
    err = d.format_disk("smoke", "sm")
    name, entries, free, _ = listing()
    check("format", not err and name == "smoke" and not entries and free == 664, err or f"{name} {free} free")

    # 2. Write every type; one local name of 17 characters (cbmwrite read the type from the
    #    name cut to 16 before the -f fix, 2026-11-26).
    data = {"p.prg": bytes([1, 8]) + bytes(range(256)) * 3, "s.seq": b"SEQ LINE\r" * 60,
            "u.usr": bytes(range(255, -1, -1)) * 2, "abcdefghijklm.usr": b"LONG NAME USR\r" * 30}
    cbm = {"p.prg": "p", "s.seq": "s", "u.usr": "u", "abcdefghijklm.usr": "longname"}
    want = {"p": "prg", "s": "seq", "u": "usr", "longname": "usr"}
    d.reset_and_settle()
    for local, content in data.items():
        path = os.path.join(tmp, local)
        with open(path, "wb") as f:
            f.write(content)
        err = d.cbm_write_file(d.DRIVE, path, cbm[local])
        check(f"write {local} as {cbm[local]}", not err, err or "")
    got = {n: t for _, n, t in listing()[1]}
    check("types (incl. the 17-character local name)", all(got.get(n) == t for n, t in want.items()), str(got))

    # 3. Read back and compare.
    back = os.path.join(tmp, "back")
    os.mkdir(back)
    d.reset_and_settle()
    for local, content in data.items():
        n = cbm[local]
        err = d.cbm_read_file(d.DRIVE, n, back, ftype=want[n])
        f = os.path.join(back, f"{n}.{want[n]}")
        same = not err and os.path.isfile(f) and open(f, "rb").read() == content
        check(f"read back {n}", same, err or ("" if same else "data differs"))

    # 4. The drive's Copy and Rename, each followed by a write (71,DIR ERROR without the reset).
    for cmd, newname in (("C0:COPY=P", "after-c"), ("R0:RENAMED=COPY", "after-r")):
        d._run_bounded(["cbmctrl", "command", d.DRIVE, cmd], 10)
        code, st = d.drive_status(timeout=600)
        d.reset_and_settle()                      # what the app does after C and R
        path = os.path.join(tmp, f"{newname}.prg")
        with open(path, "wb") as f:
            f.write(bytes([1, 8]) + newname.encode() * 40)
        err = d.cbm_write_file(d.DRIVE, path, newname)
        check(f"{cmd} then a write", code == 0 and not err, f"status {st}" + (f"; write: {err}" if err else ""))
    check("copy and rename in the listing", {"renamed", "after-c", "after-r"} <= set(names()), str(names()))

    # 5. Scratch.
    d._run_bounded(["cbmctrl", "command", d.DRIVE, "S:AFTER-R"], 30)
    code, st = d.drive_status()
    check("scratch", code == 1 and "after-r" not in names(), st)

    # 6. Sort, then Undo.
    before = names()
    d.reset_and_settle()
    ok, msg, _ = d.rewrite_directory(listing()[1], lambda b: (d.directory_sort_order(b), None),
                                     "smoke: sort", meta={"op": "sort"})
    sorted_now = names()
    check("sort", ok and sorted_now[:3] == ["after-c", "p", "renamed"], f"{msg or ''} {sorted_now}")
    ok, msg = d.undo_rearrange(listing()[1])
    check("undo the sort", ok and names() == before, f"{msg} {names()}")

    # 7. FB-ify (engine part: write FB, put it first, record it), then Undo.
    d.reset_and_settle()
    err = d.cbm_write_file(d.DRIVE, d.FB_PATHS["C64"][0][1], "fb")
    ok, msg, _ = d.rewrite_directory(listing()[1], lambda b: (d.directory_sort_order(b, first=[b"FB"], sort=False), None),
                                     "smoke: fb-ify", meta={"op": "fb-ify", "added": ["FB"], "replaced": False})
    check("fb-ify", not err and ok and names()[0] == "fb", f"{err or msg or ''} {names()}")
    ok, msg = d.undo_rearrange(listing()[1])
    check("undo the fb-ify", ok and names() == before, f"{msg} {names()}")

    # 8. Rename the disk.
    ok, msg = d.rename_disk("smoke done", "smoke")
    check("rename disk", ok and listing()[0] == "smoke done", msg)

    # 9. A full read: clean analysis, every file's data intact.
    img = os.path.join(tmp, "final.d64")
    stats = {}
    err = d.read_disk_to_file(img, 35, stats=stats)
    check("full read", not err and stats.get("copied") == 683, err or str(stats))
    if not err:
        raw = open(img, "rb").read()
        info = d.analyze_image(raw)
        clean = not (info["cross_links"] or info["free_but_used"] or info["hidden"] or info["problems"])
        check("analysis clean", clean, "; ".join(d.describe_image(info)[1:]))
        files = {e[5:21].rstrip(b"\xa0").decode("latin-1").lower(): e for _, e in d._listed_entries(raw)}
        ok = all(d.image_file_data(raw, files[cbm[k]][3], files[cbm[k]][4]) ==
                 (v[2:] if k.endswith(".prg") else v) or
                 d.image_file_data(raw, files[cbm[k]][3], files[cbm[k]][4]) == v
                 for k, v in data.items())
        check("every file's data on the disk", ok)
        bam = d._blk(18, 0) * 256
        bam_free = sum(raw[bam + 4 * t] for t in range(1, 36) if t != 18)
        check("BAM free count matches the listing", bam_free == listing()[2], f"{bam_free} vs {listing()[2]}")

    bad = [label for label, ok in results if not ok]
    print(f"{time.strftime('%H:%M:%S')}  done in {time.monotonic() - t0:.0f} s: {len(results) - len(bad)} passed, "
          f"{len(bad)} failed" + (f" ({', '.join(bad)})" if bad else ""), flush=True)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
