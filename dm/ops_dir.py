"""Directory editing: Sort, FB-ify, Make first, Rename disk and Undo, with the safety image."""
import math
import os
import re
import tkinter as tk
from tkinter import ttk
from tkinter import messagebox

from dm import cbm
from dm import common
from dm import diredit
from dm import tkutil


class DirOps:
    """Mixed into DiskMasher (dm/gui.py), whose methods and state these use through self."""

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
        tkutil._take_focus(dlg)
        ttk.Label(dlg, padding=(14, 12, 14, 4), justify="left",
                  text=f'Drive {cbm.DRIVE}, disk "{cbm.cbm_display(old)}" {cbm.cbm_display(self.cbm_pane.disk_id)}.\n'
                       "Only the name changes, in one sector; files and the ID stay as they are\n"
                       "(the ID is in every sector's header, which only Format writes).").grid(
            row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(dlg, text="New name:").grid(row=1, column=0, sticky="e", padx=(14, 4), pady=6)
        var = tk.StringVar(value=cbm.cbm_display(old))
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
            problem = diredit.disk_name_problem(new)
            if problem:
                messagebox.showerror("Rename disk", problem, parent=dlg)
                return
            dlg.destroy()
            set_msg, close, cancel_event, proc_store = self._make_task_dialog("Rename disk", "Starting…")
            self._set_status(f'Renaming the disk to "{new.upper()}"…')

            def run():
                try:
                    ok, msg = diredit.rename_disk(new, old, on_step=lambda t: set_msg(t), proc_store=proc_store,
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
        path, b = diredit.last_backup(diredit._petscii_key(name.encode("latin-1", "replace")),
                              diredit._petscii_key(self.cbm_pane.disk_id.encode("latin-1", "replace")))
        if not b:
            messagebox.showinfo("Undo", "There is no Sort, FB-ify or Make first of this disk to undo"
                                + (f' ("{cbm.cbm_display(name)}").' if name else "."), parent=self)
            return
        if b.get("op") == "undo":
            messagebox.showinfo("Undo", f'The last change to "{cbm.cbm_display(name)}" was already undone '
                                f"({b.get('made')}). Undo goes back one step only.", parent=self)
            return
        changed = diredit.listing_differences(self.cbm_pane._entries, b)
        if changed:
            # Said before asking (Antti, 2026-12-01). The worker's check on the drive, start
            # sectors included, still runs; the listing can't show those.
            messagebox.showinfo("Undo", f'Undo isn\'t possible: "{cbm.cbm_display(name)}" has changed since '
                                f"its last {diredit.describe_op(b)} ({b.get('made')}): {changed}.\n\nUndoing now "
                                "would bring back an old directory over sectors other files use.",
                                parent=self)
            return
        if not messagebox.askyesno("Undo",
                f'Undo the last change to "{cbm.cbm_display(name)}" on drive {cbm.DRIVE}?\n\n'
                + diredit.describe_backup(b) + "\n\nThis works only if the disk's files are as that change "
                "left them; otherwise nothing is done.", parent=self):
            return
        listing = self.cbm_pane._entries[:]
        set_msg, close, cancel_event, proc_store = self._make_task_dialog("Undo", "Starting…")
        self._set_status("Undoing the last rearrange…")

        def run():
            try:
                ok, msg = diredit.undo_rearrange(listing, on_step=lambda t: set_msg(t), proc_store=proc_store,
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
            messagebox.showinfo("Make first", f'"{cbm.cbm_display(name)}" is already the first file.')
            return
        if ftype.lower().rstrip("<") != "prg":       # "prg<" is locked: fine; "*prg" isn't
            messagebox.showinfo("Make first",
                f'"{cbm.cbm_display(name)}" is a {cbm.cbm_display(ftype)} file. LOAD"*" loads programs: pick a PRG.')
            return
        if not messagebox.askyesno("Make first",
                f'Move "{cbm.cbm_display(name)}" to the first directory slot on drive {cbm.DRIVE}?\n\n'
                'After a drive reset or power-on, LOAD"*",8 (or ,8,1) then loads it. The other '
                "files keep their order. Only the directory is rewritten; the original is saved "
                "to a backup first.", parent=self):
            return

        set_msg, close, cancel_event, proc_store = self._make_task_dialog(
            "Make first", f'Moving "{cbm.cbm_display(name)}" to the first slot…')
        self._set_status(f'Moving "{cbm.cbm_display(name)}" to the first directory slot…')

        def run():
            ok, msg, backup = diredit.move_to_first_slot(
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
                    pr = cbm.probe_disk(proc_store, cancel_event)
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
                    err = cbm.read_disk_to_file(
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
                    cbm.reset_and_settle()
                    # The disk check leaves the head on track 36; on a 35-track disk the DOS
                    # then answers 74 to everything after the reset until the head is
                    # recovered (1571, 2026-11-26: the old FB's scratch got 74).
                    if pr is not None:
                        cbm.recover_head()
                    fb_names = {n.upper() for n, _ in fb_files}
                    old = [n.upper() for _, n, _ in nonlocal_listing if n.upper() in fb_names]
                    o["replaced"] = bool(old)
                    if old and not cancel_event.is_set():
                        set_msg("Removing the old FB…", detail=d3)
                        o["touched"] = True
                        cbm._run_bounded(["cbmctrl", "command", cbm.DRIVE, "S0:" + ",".join(old)], 30)
                        code, st = cbm.drive_status()
                        if code != 1:
                            o["error"] = f"Removing the old FB failed (drive status: {st})."
                            return
                        # Writes right after a scratch failed with 74 until a reset (1541,
                        # 2026-11-26; opencbm-tools.md).
                        cbm.reset_and_settle()
                    for i, (name, path) in enumerate(fb_files, 1):
                        if cancel_event.is_set():
                            return
                        set_msg(f"[{i}/{len(fb_files)}]  Writing {name}",
                                fraction=(i - 1) / len(fb_files), detail=d3)
                        o["touched"] = True
                        err = cbm.cbm_write_file(cbm.DRIVE, path, name.lower(), proc_store)
                        if err:
                            o["error"] = f"Writing {name} failed: {err}"
                            return
                        o["fb_written"] = True
                    if cancel_event.is_set():
                        return
                    raw = cbm.cbm_dir(cbm.DRIVE)
                    _, _, nonlocal_listing, _ = cbm.parse_cbm_dir(raw)
                    if raw.startswith("Error"):
                        o["error"] = f"Reading the directory after writing FB failed: {raw}"
                        return

                d4 = f"{det('dir')} · Rewriting the directory"
                first = [n.encode("latin-1") for n, _ in fb_files]

                def choose(bodies):
                    return diredit.directory_sort_order(bodies, first=first, sort=sort), None
                ok, msg, backup = diredit.rewrite_directory(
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
                raw = cbm.cbm_dir(cbm.DRIVE)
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
        tkutil._take_focus(dlg)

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
        for plat in common.FB_PATHS:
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
                need, avail, there = self._fb_fit(common.FB_PATHS[plat_var.get()])
                text += f"\nFB needs:       {need} blocks"
                if there:
                    text += f"  (replaces {', '.join(cbm.cbm_display(n) for n in there)})"
                if avail is not None and need > avail:
                    verdict, ok = f"FB won't fit: needs {need}, {avail} free.", False
            info_var.set(text)
            verdict_var.set(verdict)
            sort_btn.configure(state="normal" if ok else "disabled")
        _update()

        def _do_sort():
            fb_files = common.FB_PATHS[plat_var.get()] if fb_var.get() else []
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

    def _fbify_disk(self, refreshed=False):
        if self._no_listing("FB-ify disk"):
            return
        if not self.cbm_pane._entries and self.cbm_pane.blocks_free() is None:
            if refreshed:       # still nothing listed (no disk): stop, never refresh again
                return          # (2026-12-02: it looped, each refresh bumping the head)
            self._set_status("Refreshing…")
            def _refresh():
                raw = cbm.cbm_dir(cbm.DRIVE)
                self.after(0, lambda: self.cbm_pane._apply_dir(raw))
                self.after(0, lambda: self._fbify_disk(refreshed=True))
            self._start_op('Refreshing', _refresh)
            return
        dlg = tk.Toplevel(self)
        dlg.title("FB-ify disk")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        tkutil._take_focus(dlg)

        plat_var = tk.StringVar(value="C64")

        plat_frame = ttk.LabelFrame(dlg, text="Platform", padding=(8, 4))
        plat_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(10, 4))
        for plat in common.FB_PATHS:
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
            fb_files = common.FB_PATHS[plat_var.get()]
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
                + (f"\nReplaces:       {', '.join(cbm.cbm_display(n) for n in there)}" if there else ""))
            if need <= avail:
                verdict_var.set("Fits.")
                proceed_btn.configure(state="normal")
            else:
                verdict_var.set(f"Won't fit — need {need}, have {avail}.")
                proceed_btn.configure(state="disabled")

        def _do_fbify():
            fb_files = common.FB_PATHS[plat_var.get()]
            entries  = self.cbm_pane._entries[:]
            image = get_image()
            dlg.destroy()
            self._arrange_disk("FB-ify", entries, False, fb_files, image)

        _update_info()
        dlg.wait_window()
