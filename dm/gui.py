"""The main window (DiskMasher): menus, the status bar, the disk-change watch, and the
machinery every drive operation shares. The operations themselves, one _verb_noun method
each with its dialogs, are in the ops_*.py mixins."""
import configparser
import os
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import ttk
from tkinter import messagebox
from tkinter import font as tkfont

from dm import cbm
from dm import common
from dm import ops_dir
from dm import ops_disk
from dm import ops_files
from dm import ops_image
from dm import ops_rebuild
from dm import panes
from dm import tkutil


# --- Main window ---

# The drive operations live in mixins, one module per menu area (2026-12-08); this class
# keeps the window, the menus, the status bar, the disk watch and the shared machinery
# (_start_op, the task and progress windows, Cancel, reset and detect).
class DiskMasher(ops_files.FileOps, ops_image.ImageOps, ops_disk.DiskOps, ops_dir.DirOps,
                 ops_rebuild.RebuildOps, tk.Tk):
    def __init__(self):
        tkutil.set_app_name("Diskmasher")    # the menu bar's name, not "Python"
        super().__init__()
        self.title("Diskmasher")
        # Every dialog opens centered on the main window (Antti, 2026-12-01: they opened at
        # different places). One rule for all, nothing remembered per kind.
        self.bind_class("Toplevel", "<Map>", self._center_dialog, add="+")
        self.version = common.program_version()
        common.log_event(f"--- Diskmasher {self.version['text']} started")
        self._build_menubar()
        # One drive operation at a time: _start_op counts running operations; while any
        # runs, the drive menus and Write are disabled and a refresh waits for the end.
        self._ops = 0
        self._local_ops = 0             # of those, operations using the left pane's folder
        self._op_label = ""
        # Cancel handles of the running operation windows, for Quit (_on_close): dicts with
        # running(), proc_store, cancel_event and critical() (a directory write is under way).
        self._cancellables = []
        self._quitting = False
        self._have_drives = False       # set by detect and Cancel's bus check
        self._multi_drives = False      # the last detect found more than one drive
        self._stalls_at_start = cbm.STALL_COUNT
        cbm.STALL_HOOK = lambda msg: self.after(0, lambda: self._set_status(msg))
        self._refresh_pending = False
        # Disk change detection: a poll every DISK_WATCH_EVERY ms while the bus is idle. It
        # isn't an operation (no busy dot, menus stay usable); it holds _bus_lock for its
        # 0.05 s read, and an operation waits for that lock before its first command.
        self._bus_lock = threading.Lock()
        self._watch_busy = False
        self._watch_quiet = False       # a change was seen: quiet until the next listing
        self._watch_resets = cbm.RESET_COUNT    # resets sent up to the last listing
        self._watch_fails = 0           # failed reads in a row
        self._watch_paused = False      # the drive stopped answering: no polls until a listing
        self.after(cbm.DISK_WATCH_EVERY, self._watch_disk)
        self.geometry(self.DEFAULT_GEOMETRY)
        self.minsize(750, 420)
        self._build_toolbar()
        self._build_panes()
        self._build_statusbar()
        if common._C1541 is None:
            def _on_detect_done():
                self.cbm_pane.refresh()
                self._set_status("VICE/c1541 not found — disk image features unavailable.")
            self._detect_drives(on_done=_on_detect_done)
        else:
            self._detect_drives(on_done=self.cbm_pane.refresh)
        self._restore_prefs()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if not common._load_prefs().getboolean("startup", "hide_warning", fallback=False):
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

    DEFAULT_GEOMETRY = "1100x660+120+80"

    def _build_menubar(self):
        """The macOS menu bar: Help → About Diskmasher. The drive and file menus stay in the
        window. The app menu's own About item opens the same dialog (tkAboutDialog)."""
        menubar = tk.Menu(self)
        # The app menu (named "apple" for Tk): its own items come after About. The reset is
        # here because the menu bar stays reachable when the window is lost on a display
        # that's gone (Antti, 2026-12-09).
        app_menu = tk.Menu(menubar, name="apple", tearoff=False)
        app_menu.add_separator()
        app_menu.add_command(label="Reset Window and Preferences", command=self._reset_prefs)
        menubar.add_cascade(menu=app_menu)
        help_menu = tk.Menu(menubar, name="help", tearoff=False)
        help_menu.add_command(label="About Diskmasher", command=self._show_about)
        menubar.add_cascade(label="Help", menu=help_menu)
        self.configure(menu=menubar)
        try:
            self.createcommand("tkAboutDialog", self._show_about)
            # ⌘Q and Diskmasher → Quit: the same path as the window's close button, so they
            # save the prefs and ask while an operation runs (Antti, 2026-12-09).
            self.createcommand("tk::mac::Quit", self._on_close)
            # Help → Diskmasher Help (⌘?): Tk's standard Help item calls this (Antti, 2026-12-09:
            # a missing Help is what's annoying in many open-source and scene productions).
            self.createcommand("tk::mac::ShowHelp", self._show_help)
        except tk.TclError:
            pass

    USER_GUIDE_URL = "https://github.com/tuksutukio/xum1541/blob/main/USER-GUIDE.md"

    def _show_help(self):
        """The user guide on GitHub, `main`'s copy, in the default browser."""
        webbrowser.open(self.USER_GUIDE_URL)

    def about_text(self):
        v = self.version
        lines = [f"Version {v['text']}"]
        if v["time"]:
            lines.append(f"Program last changed {v['time']}" +
                         (", with uncommitted changes on top" if v["changes"] else ""))
        lines.append(f"Python {sys.version.split()[0]}, Tk {self.tk.call('info', 'patchlevel')}")
        lines.append(f"Running from {common._HERE}")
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
        dlg.bind("<Map>", lambda e: e.widget is dlg and tkutil._grab(dlg))
        tkutil._grab(dlg)
        tkutil._take_focus(dlg)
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
                cfg = common._load_prefs()
                if "startup" not in cfg:
                    cfg["startup"] = {}
                cfg["startup"]["hide_warning"] = "yes"
                common._save_prefs(cfg)
            dlg.destroy()
        ttk.Button(row, text="OK", command=ok, default="active").pack(side="right")
        dlg.bind("<Return>", ok)
        dlg.protocol("WM_DELETE_WINDOW", ok)

    def _reset_prefs(self):
        """App menu → Reset Window and Preferences: the prefs file emptied and applied at once
        (a reset at the next start would be overwritten by the window saved at quit): the
        window back to its first size and place, the split to where a first start puts it,
        the left pane to the home folder, "Before you start" shown at the next start, the
        saved drive unit gone. No question first: a question box hangs on the window, which
        may be the thing that's lost; nothing here touches a disk."""
        common._save_prefs(configparser.ConfigParser())
        common.log_event("--- Window and preferences reset")
        self.deiconify()
        self.geometry(self.DEFAULT_GEOMETRY)
        self.lift()
        self.focus_force()

        def split():
            try:
                right = self._paned.panes()[1]
                self._paned.sashpos(0, self.winfo_width() - self.nametowidget(right).winfo_reqwidth())
            except Exception:
                pass
        self.after(100, split)
        where = ""
        if self._local_ops:
            where = " The left pane stays where it is until the operation using it has finished."
        else:
            self.fs_pane._path = common.START_DIR
            self.fs_pane._load()
        self._set_status("Window and preferences reset; \"Before you start\" shows at the next start." + where)

    def _restore_prefs(self):
        cfg = common._load_prefs()
        unit = cfg.get("drive", "unit", fallback="").strip()
        if unit.isdigit() and 4 <= int(unit) <= 30:
            cbm.DRIVE = unit
            self.cbm_pane.drive_var.set(cbm.DRIVE)
            self.cbm_pane._drive_btn.configure(text=f"Drive {cbm.DRIVE}")
            self.cbm_pane._hdr.set(f"{cbm.DRIVE}:  (not refreshed)")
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
        """The close button, ⌘Q and Quit. While a drive operation runs, ask first (Antti,
        2026-12-09); Quit anyway stops it the way Cancel does before the window goes, so a
        d64copy can't outlive the app holding the xum1541. A directory write can't be cut."""
        if self._quitting:
            return
        if self._ops:
            live = [c for c in self._cancellables if c["running"]()]
            if any(c["critical"]() for c in live):
                messagebox.showinfo("Can't quit now",
                    f"{self._op_label} is writing the disk's directory, which can't be stopped "
                    f"half-way.\n\nQuit again when it has finished.", parent=self)
                return
            if not messagebox.askyesno("An operation is running",
                    f"{self._op_label} is still running. Quitting now stops it mid-way: a "
                    f"disk being written is left half-written.\n\nQuit anyway?",
                    icon="warning", default="no", parent=self):
                return
            self._quit_after_stopping(live)
            return
        self._save_window_prefs()
        self.destroy()

    def _quit_after_stopping(self, live):
        """Quit anyway: Cancel's steps without the window work: every cancel set, the running
        tool stopped (SIGTERM, then SIGKILL after 3 s), up to 10 s for the workers to end,
        `cbmctrl reset`, and then the window goes."""
        self._quitting = True
        common.log_event(f"--- Quit during {self._op_label}: stopping it")
        self._set_status(f"Quitting — stopping {self._op_label}…")
        for c in live:
            c["cancel_event"].set()

        def _run():
            for c in live:
                cbm._stop_proc(c["proc_store"][0])
            deadline = time.monotonic() + 10
            while self._ops and time.monotonic() < deadline:
                time.sleep(0.2)
            r = cbm._run_bounded(["cbmctrl", "reset"], 5)
            while r is not None and "LIBUSB_ERROR_ACCESS" in (r[1] or "") and time.monotonic() < deadline + 5:
                time.sleep(1)
                r = cbm._run_bounded(["cbmctrl", "reset"], 5)
            common.log_event("--- Quit")
            self.after(0, lambda: (self._save_window_prefs(), self.destroy()))
        threading.Thread(target=_run, daemon=True).start()

    def _save_window_prefs(self):
        cfg = common._load_prefs()
        if "window" not in cfg:
            cfg["window"] = {}
        if "panes" not in cfg:
            cfg["panes"] = {}
        cfg["window"]["geometry"] = self.wm_geometry()
        try:
            cfg["panes"]["sash"] = str(self._paned.sashpos(0))
        except Exception:
            pass
        common._save_prefs(cfg)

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
        self.fs_pane  = panes.FilesystemPane(paned)
        self.cbm_pane = panes.CbmDirPane(paned)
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
        if not common._C1541:
            return
        left_files = self.fs_pane.selected_files()
        image_exts = {".d64", ".d71", ".d81"}
        enabled = (len(left_files) == 1
                   and os.path.splitext(left_files[0][0])[1].lower() in image_exts
                   and os.path.getsize(left_files[0][1]) in common.IMAGE_FORMATS)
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
            self._stalls_at_start = cbm.STALL_COUNT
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
                    cbm.reset_and_settle()
                target()
            finally:
                self.after(0, lambda: self._end_op(local))
        threading.Thread(target=wrapper, daemon=True).start()

    def _watch_disk(self):
        """Disk change detection, on the Tk thread every DISK_WATCH_EVERY ms: when the bus is
        idle and the drive is a 1541 or 1570, read WPSW and the sensor in a thread (quietly),
        then act on disk_watch_step's answer."""
        self.after(cbm.DISK_WATCH_EVERY, self._watch_disk)
        model = getattr(self.cbm_pane, "models", {}).get(cbm.DRIVE, "")
        if (self._watch_busy or self._ops or self._refresh_pending or not self._have_drives
                or self._watch_paused or model not in cbm.DISK_WATCH_MODELS):
            return
        self._watch_busy = True
        drive = cbm.DRIVE

        resets = self._watch_resets

        def run():
            flags, failed = None, False
            try:
                with self._bus_lock:
                    if not self._ops:
                        flags = cbm.read_disk_flags(drive)
                        failed = flags is None
                        if flags and flags[0] and cbm.RESET_COUNT != resets:
                            # Set by our own reset, not a disk. With a disk in, ignored until
                            # the next listing, never cleared: the DOS forgets the disk ID at a
                            # reset (00 00) and learns it from the BAM on its next command,
                            # because of this flag; clearing it made every listing fail with
                            # 29 DISK ID MISMATCH until a reinsert (2026-12-03, after Write
                            # image). With the drive known empty there's no BAM to read, so
                            # clear it and listen again: otherwise an insertion after an
                            # operation that ended without a listing went unseen (2026-12-08,
                            # Write image's format refused on an empty drive).
                            if drive in cbm._NO_DISK:
                                cbm.clear_disk_flag(drive)
                                self.after(0, lambda: setattr(self, "_watch_resets", cbm.RESET_COUNT))
                            flags = None
            finally:
                self.after(0, lambda: self._watch_result(drive, flags, failed))
        threading.Thread(target=run, daemon=True).start()

    def _watch_result(self, drive, flags, failed=False):
        self._watch_busy = False
        self._watch_fails = self._watch_fails + 1 if failed else 0
        if self._watch_fails >= cbm.DISK_WATCH_FAILS and not self._ops:
            # 2026-12-04: the xum1541 went away with the app running, and the poll logged
            # "no xum1541 device found" for 11 hours (2,912 lines; the log rotated).
            self._watch_paused = True
            self._have_drives = False               # the dot turns grey
            self._show_busy(False)
            self.cbm_pane._hdr.set(f"{cbm.DRIVE}:  no answer")
            common.log_event(f"--- drive {cbm.DRIVE} stopped answering: disk-change watch paused")
            self._set_status(f"Drive {cbm.DRIVE} stopped answering (USB or power?). "
                             "Drive → Reset when it's back.")
            return
        if flags is None or drive != cbm.DRIVE or self._ops or self._watch_quiet or not flags[0]:
            return
        self._watch_quiet = True
        self.cbm_pane._hdr.set(f"{cbm.DRIVE}:  disk changed")
        common.log_event(f"--- disk change seen on drive {cbm.DRIVE}")
        self._disk_change_dialog()

    def _disk_change_dialog(self):
        """Modal: OK (default; Enter or Space) reads the directory, Escape or closing doesn't
        (the header then says "disk changed" until the next listing)."""
        dlg = tk.Toplevel(self)
        dlg.title("Disk change")
        dlg.resizable(False, False)
        dlg.transient(self)
        ttk.Label(dlg, padding=(16, 14, 16, 6), justify="left",
                  text=f"Disk change detected in drive {cbm.DRIVE}.\n\n"
                       "Close the lever, then OK to read the directory.").pack()
        ok = ttk.Button(dlg, text="OK", default="active")
        ok.pack(pady=(4, 12))

        def read():
            dlg.destroy()
            self._watch_refresh()

        def later():
            dlg.destroy()
            self._set_status(f"Disk changed in drive {cbm.DRIVE}: Drive → Refresh when it's in.")
        ok.configure(command=read)
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            dlg.bind(key, lambda e: read())
        dlg.bind("<Escape>", lambda e: later())
        dlg.protocol("WM_DELETE_WINDOW", later)
        dlg.read, dlg.later = read, later         # for the tests
        dlg.grab_set()
        tkutil._take_focus(dlg)
        ok.focus_set()

    def _watch_refresh(self):
        if self._ops:
            self._refresh_pending = True
            return

        def run():
            raw = cbm.cbm_dir(cbm.DRIVE)

            def done():
                self._set_status("")
                if not self.cbm_pane._apply_dir(raw):   # it says itself when there's no disk
                    self._set_status(f"Disk changed in drive {cbm.DRIVE}: listed.")
            self.after(0, done)
        self._start_op("Refreshing", run)

    def _watch_listed(self, raw):
        """After every listing (CbmDirPane._apply_dir): the watch listens again. With no
        readable disk the DOS couldn't read a BAM, so WPSW stays set and would hide the next
        insertion: clear it (safe then, see clear_disk_flag)."""
        self._watch_quiet = False
        self._watch_resets = cbm.RESET_COUNT
        if self._watch_paused and not raw.startswith("Error"):
            self._watch_paused, self._watch_fails = False, 0       # the drive answers again
            self._have_drives = True
            if not self._ops:
                self._show_busy(False)
        model = getattr(self.cbm_pane, "models", {}).get(cbm.DRIVE, "")
        if model in cbm.DISK_WATCH_MODELS and (raw.startswith("Error") or cbm.dir_drive_error(raw)) \
                and raw not in (cbm.NO_DRIVE,) and not raw.startswith(f"Error: drive {cbm.DRIVE} doesn't answer"):
            self._start_op("Clearing the disk-change flag", lambda: cbm.clear_disk_flag(cbm.DRIVE))

    def _end_op(self, local=False):
        if local:
            self._local_ops -= 1
            if self._local_ops == 0:
                self.fs_pane.set_frozen(False)
        self._ops -= 1
        if self._ops == 0:
            self._show_busy(False)
            # A stall during the operation is never hidden, even when the retry worked.
            stalls = cbm.STALL_COUNT - getattr(self, "_stalls_at_start", cbm.STALL_COUNT)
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
        err = common.LAST_RAW_ERROR and common.LAST_RAW_ERROR["time"] >= getattr(self, "_op_started", 0)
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

    def _ask_rom(self, what, cancel_event):
        """A confirm for drive_rom_problem, called from a worker: on a drive ROM that isn't a
        stock Commodore one (a speeder such as JiffyDOS) ask before our drive code runs
        (Antti, 2026-12-09). Default No; a Cancel meanwhile counts as No."""
        def confirm():
            text = (f"Drive {cbm.DRIVE}'s ROM isn't a stock Commodore one: the code our drive "
                    f"routine works with is changed, as in speeder ROMs such as JiffyDOS. {what} "
                    f"hasn't been tested with it.\n\nGo on anyway?")
            answer, asked = [False], threading.Event()

            def _ask():
                try:
                    answer[0] = messagebox.askyesno("Modified drive ROM", text, icon="warning", default="no")
                finally:
                    asked.set()
            self.after(0, _ask)
            while not asked.wait(0.2):
                if cancel_event.is_set():
                    return False
            return answer[0]
        return confirm

    def _set_status(self, msg):
        """Any new status replaces the raw error view at once. A text too wide for the status
        bar is cut to its first clause (status_gist): the full text belongs in the dialog or
        window that goes with it (Antti, 2026-12-03: long texts ran under the busy dot)."""
        lbl = getattr(self, "_status_lbl", None)
        if lbl is not None and msg:
            room = lbl.winfo_width() if lbl.winfo_width() > 50 else 1050
            if tkfont.nametofont("TkDefaultFont").measure(msg) > room - 8:
                msg = common.status_gist(msg) + "."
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
        err = common.LAST_RAW_ERROR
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
        self._cancellables = [c for c in getattr(self, "_cancellables", []) if c["running"]()] + [dict(
            running=lambda: bool(dlg.winfo_exists()), proc_store=proc_store,
            cancel_event=cancel_event, critical=lambda: crit["on"])]
        return set_msg, dlg.destroy, cancel_event, proc_store

    def _cancel_and_recover(self, proc_store, cancel_event):
        """The one cancel sequence, shared by _make_task_dialog and _make_progress_window.

        Sets cancel_event first: workers check it, stop after the current step and must not
        touch the bus again (no directory refresh), because this sequence owns the bus until
        it finishes. Then: SIGTERM → up to 3 s → SIGKILL, `cbmctrl reset`, a settle pause,
        and a `cbmctrl detect` probe that tells three outcomes apart."""
        cancel_event.set()
        common.log_event("--- Cancel pressed")
        self._set_status("Cancelling — stopping transfer…")

        def _run():
            cbm._stop_proc(proc_store[0])
            self.after(0, lambda: self._set_status("Cancelled — resetting bus…"))
            self._reset_and_check("Cancelled")

        self._start_op('Recovering the bus', _run)

    def _reset_and_check(self, what):
        """Worker side of Cancel's recovery and Drive → Reset: `cbmctrl reset` (every drive on
        the bus), a settle pause, and a `cbmctrl detect` probe that tells three outcomes
        apart: drives answer (refresh, which recovers a 74 head), the xum1541 doesn't answer
        (replug USB), or no drive answers (power, cable). `what` starts the status text."""
        cbm._run_bounded(["cbmctrl", "reset"], 5)
        cbm._NO_DISK.clear()        # Drive → Reset: the next 74 gets one recovery again
        time.sleep(2)   # drives run their power-on init after a reset
        r = cbm._run_bounded(["cbmctrl", "detect"], 5)
        # LIBUSB_ERROR_ACCESS: another opencbm program still holds the adapter (a worker's
        # last command finishing), not "no drive" (2026-12-02: a Cancel reported a missing
        # 1541 while a track read ran out). Wait for it, up to 10 s.
        deadline = time.monotonic() + 10
        while r is not None and "LIBUSB_ERROR_ACCESS" in (r[1] or "") and time.monotonic() < deadline:
            time.sleep(1)
            r = cbm._run_bounded(["cbmctrl", "detect"], 5)
        drives = cbm.parse_detect(r[1]) if r is not None and r[0] == 0 else []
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
        common.log_event("--- Drive → Reset")
        self._set_status("Resetting the bus…")
        self._start_op("Resetting", lambda: self._reset_and_check("Reset"))

    def _detect_drives(self, on_done=None):
        self._set_status("Detecting drives…")
        close = self._make_spinner("Detecting drives…")
        def _run():
            result = cbm.cbm_detect()
            def _done():
                close()
                drives = cbm.parse_detect(result) if not result.startswith("Error:") else []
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
                    if units and cbm.DRIVE not in units and self._select_drive(units[0], refresh=False,
                                                                           by_detect=True):
                        self._set_status(f"Detected {found}. Drive {units[0]} selected "
                                         f"(no drive answers at the previous one)."
                                         + (cbm.MULTI_DRIVE_NOTE if self._multi_drives else ""))
                    else:
                        self._set_status(f"Detected {found}. Using drive {cbm.DRIVE}."
                                         + (cbm.MULTI_DRIVE_NOTE if self._multi_drives else ""))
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
        unit = str(unit)
        if unit == cbm.DRIVE:
            return True
        self._close_stale()
        busy = (self._ops and not by_detect) or [
            w for w in self.winfo_children() if isinstance(w, tk.Toplevel) and w.winfo_exists()]
        if busy:
            self.cbm_pane.drive_var.set(cbm.DRIVE)
            messagebox.showinfo("Drive in use",
                "Close the open operation window first, then switch drives.")
            return False
        cbm.DRIVE = unit
        self.cbm_pane.drive_var.set(cbm.DRIVE)
        self.cbm_pane._drive_btn.configure(text=f"Drive {cbm.DRIVE}")
        self.cbm_pane.disk_name = ""
        self.cbm_pane._hdr.set(f"{cbm.DRIVE}:  (not refreshed)")
        cfg = common._load_prefs()
        cfg["drive"] = {"unit": cbm.DRIVE}
        common._save_prefs(cfg)
        if refresh:
            self._set_status(f"Using drive {cbm.DRIVE}.")
            self.cbm_pane.refresh()
        return True

    def _refresh_cbm(self):
        self._set_status("Refreshing…")
        close = self._make_spinner("Refreshing…")
        self.cbm_pane._hdr.set(f"{cbm.DRIVE}:  refreshing…")
        self.cbm_pane.lb.delete(0, tk.END)
        self.cbm_pane._status.set("")
        self.cbm_pane._entries = []
        def _run():
            raw = cbm.cbm_dir(cbm.DRIVE)
            def _done():
                close()
                if not raw.startswith("Error"):     # else _apply_dir says what's wrong
                    self._set_status("Refreshed." + (cbm.MULTI_DRIVE_NOTE if self._multi_drives else ""))
                self.cbm_pane._apply_dir(raw)           # adds "No disk…" when there's none
            self.after(0, _done)
        self._start_op('Refreshing', _run)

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
        txt.tag_configure("bad", foreground="#e5484d", wrap="none")     # the track map's bad sectors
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
            if isinstance(text, list):          # [(text, bad)]: a row of the track map
                for piece, bad in text:
                    txt.insert(tk.END, piece, ("bad",) if bad else ("raw",))
            elif raw:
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
        self._cancellables = [c for c in getattr(self, "_cancellables", []) if c["running"]()] + [dict(
            running=lambda: bool(prog.winfo_exists()) and not finished[0], proc_store=proc_store,
            cancel_event=cancel_event, critical=lambda: False)]

        return prog, pbar, close_btn, _append, proc_store, cancel_event

    def _pty_run(self, cmd, _append, proc_store=None):
        """Run cmd via pty, streaming output to _append on the Tk thread. Returns exit code.
        Call from a worker thread."""
        try:
            return cbm.stream_retrying(cmd, lambda t: self.after(0, lambda t=t: _append(t, True)), proc_store)
        except Exception as e:
            self.after(0, lambda: _append(f"\nError: {e}\n"))
            return 1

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
