"""Whole-disk images: Read to image (files), Write image to the disk, Read disk to image."""
import os
import re
import subprocess
import tempfile
import time
import tkinter as tk
from tkinter import ttk
from tkinter import messagebox

from dm import cbm
from dm import common
from dm import d64
from dm import tkutil


class ImageOps:
    """Mixed into DiskMasher (dm/gui.py), whose methods and state these use through self."""

    def _read_to_image(self):
        left_files = self.fs_pane.selected_files()
        image_exts = {".d64", ".d71", ".d81"}
        images = [(n, p) for n, p in left_files
                  if os.path.splitext(n)[1].lower() in image_exts
                  and os.path.getsize(p) in common.IMAGE_FORMATS]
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
            _r = subprocess.run([common._C1541, "-attach", img_path, "-dir"],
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
                    set_msg(f"[{i}/{total}]  {cbm.cbm_display(name)}")

                    per_dir = tempfile.mkdtemp(dir=tmp)
                    err = cbm.cbm_read_file(cbm.DRIVE, name, per_dir, proc_store, ftype)
                    if cancel_event.is_set():
                        break
                    if err:
                        errors.append(f"{cbm.cbm_display(name)}: {err}")
                        continue

                    tmp_files = [f for f in os.listdir(per_dir)
                                 if os.path.isfile(os.path.join(per_dir, f))]
                    if not tmp_files:
                        errors.append(f"{cbm.cbm_display(name)}: cbmread produced no file")
                        continue
                    local_file = os.path.join(per_dir, tmp_files[0])

                    tc = cbm.type_char(ftype) or "p"
                    r2 = subprocess.run(
                        [common._C1541, "-attach", img_path,
                         "-write", local_file, f"{name},{tc}"],
                        capture_output=True, text=True, timeout=30)
                    if r2.returncode != 0:
                        errors.append(
                            f"{cbm.cbm_display(name)}: {(r2.stderr.strip() or r2.stdout.strip() or 'c1541 error')}")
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

    def _disk_in_drive_text(self):
        """', "NAME" ID, N files' for the disk the right pane last listed, or ''."""
        name = self.cbm_pane.disk_name.strip()
        if not name:
            return ""
        n = len(self.cbm_pane._entries)
        return (f', "{cbm.cbm_display(name)}" {cbm.cbm_display(self.cbm_pane.disk_id)}, '
                f"{n} file{'s' if n != 1 else ''}" if n else f', "{cbm.cbm_display(name)}" (no files)')

    def _write_image_to_cbm(self, path):
        size     = os.path.getsize(path)
        fmt_info = common.IMAGE_FORMATS.get(size)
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
        tkutil._take_focus(dlg)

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
        dname, did = ("DISK", "01") if ext == ".d81" else d64.image_format_header(d64._read_bytes(path))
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
                  text=f"Overwrites everything on the disk in drive {cbm.DRIVE}{target}.\n"
                       "A write-protected disk is refused.").grid(row=2, column=0, columnspan=2, sticky="w")

        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=3, column=0, columnspan=2, pady=(4, 10))

        def _do_write():
            do_fmt = prefmt_var.get()
            if not messagebox.askyesno(
                    "Write disk image",
                    f"Write {basename} to drive {cbm.DRIVE}?\n\nEverything on the disk{target} is "
                    "overwritten. This cannot be undone.", icon="warning", parent=dlg):
                return
            dlg.destroy()
            prog, pbar, close_btn, _append, proc_store, cancel_event = \
                self._make_progress_window(f"Writing {basename}…")
            self._set_status(f"Writing {basename} to drive {cbm.DRIVE}…")

            def run():
                ok = True
                if do_fmt:
                    fmt_flag = ["-x"] if is_40track else []
                    fmt_cmd  = ["cbmforng"] + fmt_flag + ["-r", "2", cbm.DRIVE, f"{dname},{did}"]
                    self.after(0, lambda: _append(
                        f"Formatting the disk in drive {cbm.DRIVE} with {40 if is_40track else 35} tracks…\n"))
                    cbm._run_bounded(["cbmctrl", "reset"], 5)
                    rc = self._pty_run(fmt_cmd, _append, proc_store)
                    # Exit 0 isn't proof: on an empty drive cbmforng claimed OK (2026-12-02).
                    problem = cbm.format_check(dname) if rc == 0 and not cancel_event.is_set() else None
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
                    pr = cbm.probe_disk(proc_store, cancel_event, track18=False)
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
                        copy_cmd = ["imgcopy", path, cbm.DRIVE]
                    elif is_d71:
                        copy_cmd = ["d64copy", "--two-sided", "-d", "1571", path, cbm.DRIVE]
                    elif is_40track:
                        copy_cmd = ["d64copy", "--end-track", "40", path, cbm.DRIVE]
                    else:
                        copy_cmd = ["d64copy", path, cbm.DRIVE]
                    self.after(0, lambda: _append(f"\nCopying image…\n"))
                    cbm.reset_and_settle()
                    out = []
                    def _collect(t, raw=False):
                        out.append(t)
                        _append(t, raw)
                    rc = 1 if cancel_event.is_set() else self._pty_run(copy_cmd, _collect, proc_store)
                    cbm.after_d64copy(cancel_event)
                    text = "".join(out)
                    # d64copy exits 0 even after a [Fatal] (2026-11-25: writing to an erased
                    # disk stopped at once with 21,READ ERROR, exit 0), so judge by its
                    # "N blocks copied." line too.
                    ok = rc == 0 and not cancel_event.is_set() and "[Fatal]" not in text
                    if ok and copy_cmd[0] == "d64copy" and not is_d71:
                        copied, expected = cbm.blocks_copied(text, 40 if is_40track else 35)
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
                        self._set_status(f"Wrote {basename} to drive {cbm.DRIVE}.")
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
        tkutil._take_focus(dlg)

        info_frame = ttk.LabelFrame(dlg, text="Source", padding=(8, 4))
        info_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=10, pady=(10, 4))
        disk_lbl = hdr.split("  ", 1)[-1] if "  " in hdr else hdr
        ttk.Label(info_frame, font=("Menlo", 10), anchor="w",
                  text=f"Drive:    {cbm.DRIVE}\nDisk:     {disk_lbl}\nSave to:  {dest_dir}").pack(fill="x")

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
            res = cbm.probe_disk()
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
            self._set_status(f"Reading the disk in drive {cbm.DRIVE} to {fname}…")
            part = out_path + ".part"

            def run():
                cmd = ["d64copy", "-r", str(retries)]
                if is_40:
                    cmd += ["--end-track", "40"]
                cmd += [cbm.DRIVE, part]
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
                cbm.reset_and_settle()
                try:
                    rc = 1 if cancel_event.is_set() else cbm.stream_retrying(cmd, _text, proc_store, cancel_event)
                except OSError as e:
                    rc = 1
                    out.append(str(e))
                cbm.after_d64copy(cancel_event)
                text = "".join(out)
                size = os.path.getsize(part) if os.path.exists(part) else 0
                ok = (rc == 0 and size in common.IMAGE_FORMATS and not cancel_event.is_set()
                      and re.search(r'\d+ blocks copied', text))
                report, kept = [], None
                if ok:
                    os.replace(part, out_path)
                    copied, expected = cbm.blocks_copied(text, 40 if is_40 else 35)
                    if copied is not None and copied < expected:
                        report.append(f"{expected - copied} of {expected} blocks couldn't be "
                                      "read (marked in the image's error table).")
                    try:
                        report += d64.describe_image(d64.analyze_image(d64._read_bytes(out_path)))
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
