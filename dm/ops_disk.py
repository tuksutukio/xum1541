"""Format, Erase, Check health, Test for reuse and Salvage."""
import json
import os
import re
import time
import tkinter as tk
from tkinter import ttk
from tkinter import messagebox

from dm import cbm
from dm import common
from dm import d64
from dm import health
from dm import salvage
from dm import tkutil


class DiskOps:
    """Mixed into DiskMasher (dm/gui.py), whose methods and state these use through self."""

    def _format_disk(self):
        if not self._disk_seems_there("Format disk"):
            return
        dlg = tk.Toplevel(self)
        dlg.title("Format disk")
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()
        tkutil._take_focus(dlg)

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
            problem = d64.format_header_problem(dname, did)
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
            cmd += [cbm.DRIVE, f"{dname},{did}"]
            dlg.destroy()

            prog, pbar, close_btn, _append, proc_store, cancel_event = self._make_progress_window(
                f"Formatting the disk in drive {cbm.DRIVE} with {40 if ext_var.get() else 35} tracks…")
            self._set_status(f"Formatting the disk in drive {cbm.DRIVE} with {40 if ext_var.get() else 35} "
                             f"tracks ({tool})…")

            def run():
                cbm._run_bounded(["cbmctrl", "reset"], 5)
                rc = 1 if cancel_event.is_set() else self._pty_run(cmd, _append, proc_store)
                ok = rc == 0 and not cancel_event.is_set()
                # Exit 0 isn't proof: on an empty drive cbmforng claimed OK (2026-12-02).
                problem = cbm.format_check(dname) if ok else None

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
                        cbm._run_bounded(["cbmctrl", "reset"], 5)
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
        tkutil._take_focus(dlg)

        name = self.cbm_pane.disk_name.strip()
        ttk.Label(dlg, padding=(14, 12, 14, 4), justify="left",
                  text=f"Drive {cbm.DRIVE}" + (f', disk "{name}"' if name else "") + ".\n"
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
                    f"Erase {label} on drive {cbm.DRIVE}" + (f' ("{name}")' if name else "") +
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
        self._set_status(f"Erasing {label} on drive {cbm.DRIVE}…")

        def run():
            ok, msg = cbm.erase_tracks(
                tracks, lambda t, f: set_msg(f"Erasing track {t}…", f,
                                             f"Tracks {tracks[0]}–{tracks[-1]}"),
                proc_store, cancel_event, self._ask_rom("Erase", cancel_event))
            check = None
            if ok and not cancel_event.is_set():
                set_msg("Checking the result…", None, "")
                check = cbm.probe_disk(proc_store, cancel_event, track18=tracks[0] == 36)

            def done():
                close()
                if cancel_event.is_set():
                    # _cancel_and_recover resets the bus and refreshes the pane.
                    messagebox.showinfo("Erase cancelled",
                        "Erasing was cancelled. The track being written when you cancelled "
                        "may be partly erased; erase again to finish the job.")
                    return
                if not ok:
                    self._set_status(f"Erase failed: {common.status_gist(msg)}.")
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
            text = (f"No disk in drive {cbm.DRIVE}, or one it can't read.\n\nPut a disk in, close the "
                    "lever, and use Drive → Refresh.")
        else:
            text = (f"The directory of the disk in drive {cbm.DRIVE} can't be read ({problem}).\n\n"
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
            f"Drive {cbm.DRIVE} looked empty at the last refresh (no readable disk).\n\n"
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
                f"Check drive {cbm.DRIVE}" + (f', disk "{cbm.cbm_display(name)}"' if name else "") + "?\n\n"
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
        tkutil._take_focus(dlg)

        name = self.cbm_pane.disk_name.strip()
        ttk.Label(dlg, padding=(14, 12, 14, 4), justify="left",
                  text=f"Drive {cbm.DRIVE}" + (f', disk "{cbm.cbm_display(name)}"' if name else "") + ".\n\n"
                       "ERASES EVERYTHING ON THE DISK. Nothing can be salvaged afterwards.\n\n"
                       "Erases every track, formats the disk, then reads every sector once\n"
                       "without retries. It tells whether the disk is still good for new data;\n"
                       "it doesn't bring back a damaged disk or what was on it. About 8 minutes.").grid(
            row=0, column=0, sticky="w")
        box = ttk.LabelFrame(dlg, text="New format", padding=(8, 4))
        box.grid(row=1, column=0, sticky="ew", padx=10, pady=4)
        ttk.Label(box, text="Name:").grid(row=0, column=0, sticky="e", padx=(4, 4))
        safe_name = d64._format_safe(name.upper().encode("latin-1", "replace")) and name
        name_var = tk.StringVar(value=cbm.cbm_display(safe_name) if safe_name else "DISKNAME")   # as Format shows it
        ttk.Entry(box, textvariable=name_var, width=18).grid(row=0, column=1, sticky="w")
        ttk.Label(box, text="ID:").grid(row=0, column=2, sticky="e", padx=(12, 4))
        did = self.cbm_pane.disk_id
        id_var = tk.StringVar(value=cbm.cbm_display(did) if len(did) == 2 and d64._format_safe(did.upper().encode()) else "01")
        ttk.Entry(box, textvariable=id_var, width=5).grid(row=0, column=3, sticky="w", pady=(0, 4))
        forty = tk.BooleanVar(value=False)
        ttk.Checkbutton(box, variable=forty, text="40 tracks (cbmforng -x)").grid(
            row=1, column=0, columnspan=4, sticky="w", padx=(4, 0), pady=(0, 4))

        def _go():
            dname, dname_id = name_var.get().strip() or "DISKNAME", id_var.get().strip() or "01"
            problem = d64.format_header_problem(dname, dname_id)
            if problem:
                messagebox.showerror("Test for reuse", problem, parent=dlg)
                return
            if not messagebox.askyesno("Test for reuse",
                    f"Erase drive {cbm.DRIVE}" + (f' ("{cbm.cbm_display(name)}")' if name else "") +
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
                f"Salvage what still reads from the disk in drive {cbm.DRIVE}" +
                (f' ("{cbm.cbm_display(name)}")' if name else "") + "?\n\n"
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
            f"Salvaging the disk in drive {cbm.DRIVE}")
        say = lambda t: self.after(0, lambda t=t: _append(t))
        self._set_status(f"Salvaging the disk in drive {cbm.DRIVE} to {os.path.basename(image_path)}…")
        started = time.monotonic()
        self.after(0, lambda: (pbar.stop(), pbar.configure(mode="determinate", maximum=40, value=0)))

        # The map row grows sector by sector (Antti, 2026-12-09: "livelier"); tracks 36–40
        # are written whole at the track's end, since on a 35-track disk they're just
        # "not formatted", not a red row.
        def sector_mark(t, s, code):
            if t > 35:
                return
            say(health.map_head(t) + health.map_marks([code]) if s == 0 else health.map_marks([code]))

        def track_line(t, codes):
            if t == 36:
                say("Tracks 36–40, beyond the standard 35:\n")
            if t > 35 and not any(c in salvage._SALVAGE_KEEP for c in codes):
                say(f"Track {t:2}  not formatted\n")
            elif t > 35:
                say(health.map_row(t, codes))
            else:
                say(health.map_tail(codes))
            self.after(0, lambda: pbar.configure(value=t))

        def run():
            say("Reading every sector with drive-side code…\n" + health.MAP_LEGEND + "\n\n")
            res = salvage.salvage_disk(track_line, proc_store, cancel_event,
                                       confirm_rom=self._ask_rom("Salvage", cancel_event),
                                       on_sector=sector_mark)
            err, raw_path = None, None
            if res["raw"]:
                try:
                    os.makedirs(salvage.SALVAGE_RAW_DIR, exist_ok=True)
                    raw_path = os.path.join(salvage.SALVAGE_RAW_DIR, time.strftime("%Y-%m-%d-%H%M%S-") +
                                            os.path.splitext(os.path.basename(image_path))[0] + ".json")
                    with open(raw_path, "w") as f:
                        json.dump({"drive": cbm.DRIVE, "image": image_path,
                                   "sectors": {f"{t}/{s}": caps for (t, s), caps in sorted(res["raw"].items())}},
                                  f, indent=1)
                except OSError as e:
                    raw_path = None
                    common.log_event(f"--- salvage: couldn't save the raw captures: {e}")
            if any(c in salvage._SALVAGE_KEEP for codes in res["tracks"].values() for c in codes):
                try:
                    with open(image_path, "wb") as f:
                        f.write(res["image"])
                except OSError as e:
                    err = str(e)
            # Per file (2026-12-09), only after a complete read: a cancelled run's unread
            # tracks would make files look lost. The whole ones are saved next to the image.
            files, saved, files_err = None, [], None
            complete = not (res["cancelled"] or res["lost"] or res["error"] or res.get("moved"))
            if complete and not err and os.path.exists(image_path):
                files = salvage.salvage_files(res["image"])
                if any(f["state"] == "whole" for f in files["files"]):
                    folder, n = os.path.splitext(image_path)[0] + "-files", 2
                    while os.path.exists(folder):
                        folder, n = os.path.splitext(image_path)[0] + f"-files-{n}", n + 1
                    try:
                        saved = salvage.save_whole_files(files, res["image"], folder)
                    except OSError as e:
                        files_err = str(e)

            def done():
                summary, _ = salvage.describe_salvage(res)     # per-track details: the map shows them
                _append(f"\n{summary}\n")
                if files is not None:
                    # A blank line after the count (Antti, 2026-12-09)
                    fsum, flines = salvage.describe_files(files)
                    _append(f"\n{fsum}\n" + ("\n" + "\n".join(flines) + "\n" if flines else ""))
                # Where things went, once, at the end (Antti: the image was named twice)
                if err:
                    _append(f"\nCouldn't save the image: {err}\n")
                elif os.path.exists(image_path):
                    _append(f"\nSaved the image: {image_path}\n")
                    if saved:
                        _append(f"and the {len(saved)} whole file{'s' if len(saved) != 1 else ''}: "
                                f"{os.path.dirname(saved[0])}\n")
                    self.fs_pane._load(os.path.basename(image_path))
                if files_err:
                    _append(f"\nCouldn't save the whole files: {files_err}\n")
                if raw_path:
                    _append(f"Raw reads of the sectors that didn't read cleanly: {raw_path}\n")
                _append(f"\nTook {common.duration_text(time.monotonic() - started)}.\n")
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
            f"Checking disk health on drive {cbm.DRIVE}")
        say = lambda t: self.after(0, lambda t=t: _append(t))
        self._set_status(f"Checking disk health on drive {cbm.DRIVE}…")
        started = time.monotonic()

        def track_line(t, codes, stalled):
            if t == 36:
                say("Tracks 36–40, beyond the standard 35:\n")
            hung = "(hung; reset)" if stalled else ""
            if codes is not None and t > 35 and not any(c == 1 for c in codes):
                say(f"Track {t:2}  not formatted" + (f"  {hung}" if hung else "") + "\n")
            else:
                say(health.map_row(t, codes, hung))
            self.after(0, lambda: pbar.configure(value=t))

        def run():
            prep = None
            if header:
                say("Erasing all 40 tracks, including any old format beyond track 35…\n")
                ok, msg = cbm.erase_tracks(list(range(1, 41)), None, proc_store, cancel_event,
                                           self._ask_rom("Test for reuse", cancel_event))
                if not ok:
                    prep = f"Erase failed: {msg}"
                elif not cancel_event.is_set():
                    say(f"Formatting as {header[0].upper()},{header[1].upper()} with {header[2]} tracks…\n")
                    err = cbm.format_disk(header[0], header[1], proc_store, cancel_event, tracks=header[2])
                    if err:
                        prep = f"Format failed: {err}"
            res = None
            if not prep and not cancel_event.is_set():
                self.after(0, lambda: (pbar.stop(), pbar.configure(mode="determinate", maximum=40, value=0)))
                say("Reading every track once, without retries…\n" + health.MAP_LEGEND + "\n\n")
                res = health.check_disk_health(40, track_line, proc_store, cancel_event)
                if image_path and res["tracks"] and not res["empty"] and not cancel_event.is_set():
                    try:
                        with open(image_path, "wb") as f:
                            f.write(res["image"])
                    except OSError as e:
                        say(f"\nCouldn't save the image: {e}\n")

            def done():
                pbar.stop()
                pbar.pack_forget()
                took = common.duration_text(time.monotonic() - started)
                if cancel_event.is_set():
                    if res is not None:
                        # Cancelled while reading: what was read so far still counts (a
                        # failing disk is often cancelled because it's slow).
                        verdict, _ = health.describe_health(res)
                        _append(f"\n{verdict}\n")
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
                    self._set_status(prep.split(":")[0] + ": " + common.status_gist(prep.split(":", 1)[1]) + "."
                                     if ":" in prep else prep + ".")
                    prog._finish()
                    self.cbm_pane.refresh()
                    return
                verdict, _ = health.describe_health(res)       # per-track details: the map shows them
                _append(f"\n{verdict}\n")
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
