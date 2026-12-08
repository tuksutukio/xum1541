"""Disk → Rebuild: the disk read, cross-links separated, files written back."""
import os
import re
import shutil
import tempfile
import threading
import tkinter as tk
from tkinter import ttk
from tkinter import messagebox

from dm import cbm
from dm import d64
from dm import tkutil


class RebuildOps:
    """Mixed into DiskMasher (dm/gui.py), whose methods and state these use through self."""

    def _rebuild_disk(self):
        """Disk → Rebuild…: read the disk, build a fresh image with the same files in the
        same order (rebuild_image), optionally format, write it back, read it back."""
        if self._no_listing("Rebuild disk"):
            return
        if not self.cbm_pane._entries:
            self._set_status("Refreshing…")
            def _refresh():
                raw = cbm.cbm_dir(cbm.DRIVE)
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
        tkutil._take_focus(dlg)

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
                pr = cbm.probe_disk(proc_store, cancel_event)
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
                err = cbm.read_disk_to_file(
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
                src = d64._read_bytes(original)
                info = d64.analyze_image(src)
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
                    hidden = d64.describe_hidden(info)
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
                links = [] if info["problems"] else d64.describe_cross_links({"cross_links": info["cross_links"]})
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
                err = d64.rebuild_image(src, built)
                if err:
                    o["error"] = f"Can't rebuild this disk: {err}"
                    return
                if cancel_event.is_set():
                    return

                if do_fmt:
                    step("format", "Formatting with 35 tracks…")
                    name, disk_id = d64.image_format_header(src)
                    o["touched"] = True
                    err = cbm.format_disk(name, disk_id, proc_store, cancel_event)
                    if cancel_event.is_set():
                        return
                    if err:
                        o["error"] = f"Formatting failed: {err}"
                        return

                step("write")
                o["touched"] = True
                err = cbm.write_image_to_disk(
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
                err = cbm.read_disk_to_file(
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
                got, want = d64._read_bytes(back)[:174848], d64._read_bytes(built)
                if got != want:
                    bad = [f"{t}/{s}" for t in range(1, 36) for s in range(d64.SECTORS_PER_TRACK[t - 1])
                           if got[d64._blk(t, s) * 256:d64._blk(t, s) * 256 + 256]
                           != want[d64._blk(t, s) * 256:d64._blk(t, s) * 256 + 256]]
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
