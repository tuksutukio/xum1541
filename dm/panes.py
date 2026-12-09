"""The two panes: the Mac's files on the left (FilesystemPane), the drive's directory
on the right (CbmDirPane)."""
import math
import os
import re
import subprocess
import threading
import time
import tkinter as tk
from tkinter import ttk
from tkinter import messagebox

from dm import cbm
from dm import common
from dm import salvage
from dm import tkutil


# --- Left pane: filesystem navigator ---

class FilesystemPane(ttk.Frame):
    def __init__(self, parent, **kw):
        super().__init__(parent, **kw)
        self._path = common.start_dir(common._load_prefs().get("left", "folder", fallback=""))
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
                              state="normal" if common._C1541 else "disabled")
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
        self.lb.bind("<Button-1>",        lambda e: self.after(0, lambda: tkutil._deselect_if_empty(self.lb, e.y, self._update_sel)))
        tkutil._bind_mac_multiselect(self.lb)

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
            fmt  = common.IMAGE_FORMATS.get(size)
            if fmt:
                label, _, _, _ = fmt
                kb = size // 1024
                base_msg = f"1 image: {label}, {kb} kB"
                self._sel_var.set(base_msg)
                if common._C1541:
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
                r = subprocess.run([common._C1541, "-attach", path, "-dir"],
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
            cfg = common._load_prefs()
            if "left" not in cfg:
                cfg["left"] = {}
            cfg["left"]["folder"] = self._path
            common._save_prefs(cfg)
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
                   and (e.is_dir() or os.path.splitext(e.name)[1].lower() in common.RELEVANT_EXTENSIONS)]
        col_w = max((len(e.name) + (1 if d else 0) for e, d in visible), default=20) + 2
        total_kb = 0
        for e, is_dir in visible:
            if is_dir:
                self._entries.append((e.name, True, e.path))
                self.lb.insert(tk.END, f"  {e.name + '/':<{col_w}}")
            else:
                sz_bytes = e.stat().st_size
                total_kb += sz_bytes // 1024
                sz = tkutil._fmt_size(sz_bytes)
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
        elif common._C1541 and os.path.splitext(name)[1].lower() in {".d64", ".d71", ".d81"}:
            self._open_image_view(path, name)

    def _open_image_view(self, path, name):
        dlg = tk.Toplevel(self)
        dlg.title(name)
        dlg.resizable(True, True)
        dlg.transient(self)
        dlg.grab_set()
        tkutil._take_focus(dlg)
        dlg.geometry("480x340")      # placed by _center_dialog

        # The track map on demand (Antti, 2026-12-09): for an image with an error table (a
        # Salvage or a read with errors kept), Track map shows each sector's result and the
        # per-file report in place of the listing; the button goes back. Greyed without one.
        btn_row = ttk.Frame(dlg)
        btn_row.pack(side="bottom", pady=6)
        note = ttk.Label(dlg, text="", foreground="gray")
        note.pack(side="bottom")
        map_btn = ttk.Button(btn_row, text="Track map", state="disabled")
        map_btn.pack(side="left", padx=6)
        ttk.Button(btn_row, text="Close", command=dlg.destroy).pack(side="left", padx=6)

        frame = ttk.Frame(dlg)
        frame.pack(fill="both", expand=True, padx=6, pady=(6, 0))
        txt = tk.Text(frame, font=("Menlo", 11), state="disabled",
                      relief="flat", bd=0, highlightthickness=0, wrap="none")
        txt.tag_configure("bad", foreground="#e5484d")
        vsb = ttk.Scrollbar(frame, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)

        _noise = re.compile(
            r'^(OPENCBM:|D\d{2} disk image |Unit \d+ drive \d+:|Loading directory image|/\S+$)',
            re.IGNORECASE)
        view = {"listing": "", "map": None, "showing": "listing"}

        def _show(which):
            view["showing"] = which
            txt.configure(state="normal")
            txt.delete("1.0", tk.END)
            if which == "map":
                txt.configure(font=("Menlo", 10))
                for piece, bad in view["map"]:
                    txt.insert(tk.END, piece, ("bad",) if bad else ())
                # 81 characters of Menlo 10 need about 680 px (the progress windows' width)
                # It grows around its centre, not from the top-left (Antti, 2026-12-09), and stays on screen.
                w, h = dlg.winfo_width(), dlg.winfo_height()
                if w < 720 or h < 600:
                    nw, nh = max(w, 720), max(h, 600)
                    # wm_geometry's +x+y, the same frame geometry() sets (winfo_rooty is the
                    # content's top, below the title bar: the window crept down by that much)
                    m = re.match(r"\d+x\d+\+(-?\d+)\+(-?\d+)", dlg.wm_geometry())
                    gx, gy = (int(m.group(1)), int(m.group(2))) if m else (dlg.winfo_rootx(), dlg.winfo_rooty())
                    x = gx + (w - nw) // 2
                    y = gy + (h - nh) // 2
                    x = max(0, min(x, dlg.winfo_screenwidth() - nw))
                    y = max(0, min(y, dlg.winfo_screenheight() - nh))
                    dlg.geometry(f"{nw}x{nh}+{x}+{y}")
                map_btn.configure(text="Directory")
            else:
                txt.configure(font=("Menlo", 11))
                txt.insert("1.0", view["listing"])
                map_btn.configure(text="Track map")
            txt.configure(state="disabled")

        map_btn.configure(command=lambda: _show("listing" if view["showing"] == "map" else "map"))

        def _run():
            try:
                r = subprocess.run([common._C1541, "-attach", path, "-dir"],
                                   capture_output=True, text=True, timeout=10)
                lines = [l for l in r.stdout.splitlines() if not _noise.match(l)]
                output = "\n".join(lines).strip() or r.stderr.strip() or "(no output)"
            except Exception as e:
                output = str(e)
            try:
                with open(path, "rb") as f:
                    image_map = salvage.image_map(f.read()) if path.lower().endswith(".d64") else None
            except Exception:
                image_map = None

            def _fill():
                view["listing"], view["map"] = output, image_map
                _show("listing")
                if image_map is not None:
                    map_btn.configure(state="normal")
                else:
                    note.configure(text="No track map: the image has no error table "
                                        "(no per-sector results).")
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
        tkutil._take_focus(dlg)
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
        tkutil._take_focus(dlg)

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
            # update filename extension (until 2026-12-08 this first reached for two radio
            # buttons, a 35/40-track choice no longer in the dialog: NameError on every click)
            cur = fname_var.get().strip()
            if cur:
                base = re.sub(r'\.[^.]+$', '', cur)
                _syncing[0] = True
                fname_var.set(f"{base}.{fmt}")
                _syncing[0] = False

        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=3, column=0, columnspan=2, pady=(4, 10))

        def _do():
            if not common._C1541:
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
                [common._C1541, "-format", f"{diskname.lower()},{disk_id}", fmt, out_path],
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
        tkutil._copy_to_clipboard(self, [path if full else name for name, _, path in picked],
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
        tkutil._copy_to_clipboard(self, [cbm.cbm_display(self._entries[i][1]) for i in self.lb.curselection()],
                           "names")

    def _build(self):
        self._hdr = tk.StringVar(value=f"{cbm.DRIVE}:  (not refreshed)")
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
        self.drive_var   = tk.StringVar(value=cbm.DRIVE)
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
        self.lb.bind("<Button-1>",        lambda e: self.after(0, lambda: tkutil._deselect_if_empty(self.lb, e.y, self._update_sel_status)))
        tkutil._bind_mac_multiselect(self.lb)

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
        self.drive_var.set(cbm.DRIVE)
        self._drive_btn.configure(text=f"Drive {cbm.DRIVE}")

    def _apply_dir(self, raw):
        """Apply a raw cbm_dir result to the UI. Must be called on the main thread.
        Returns True when it reported an error in the status bar itself."""
        app = self.winfo_toplevel()
        if hasattr(app, "_watch_listed"):
            app.after(0, lambda: app._watch_listed(raw))
        problem = None if raw.startswith("Error") else cbm.dir_drive_error(raw)
        if problem:
            # No disk, or no directory to show (Antti, 2026-12-02): say so in place of the
            # name and ID, not as an empty ""; the status bar keeps what it said (the bus,
            # the drive model) and adds a note. Progress text ("Refreshing…") is replaced.
            self.disk_name, self.disk_id, self._entries = "", "", []
            self.no_disk = problem[0] == "no readable disk"
            self.problem = problem[0]
            self._hdr.set(f"{cbm.DRIVE}:  {problem[0]}")
            self.lb.delete(0, tk.END)
            self._status.set("")
            self._sel_status.set("")
            app = self.winfo_toplevel()
            now = app._sv.get().strip()
            app._set_status(problem[1] if not now or now.endswith("…") else f"{now}  {problem[1]}")
            return True
        if raw.startswith("Error"):
            app = self.winfo_toplevel()
            no_answer = raw == cbm.NO_DRIVE or raw.startswith(f"Error: drive {cbm.DRIVE} doesn't answer")
            self._hdr.set(f"{cbm.DRIVE}:  no answer" if no_answer else f"{cbm.DRIVE}:  error")
            self._status.set("")
            self._sel_status.set("")
            app._set_status(raw[len("Error: "):])
            if raw == cbm.NO_DRIVE:
                app._have_drives = False     # the dot turns grey at the end of the refresh
            return True
        self.no_disk, self.problem = False, None
        disk_name, disk_id, entries, blocks_free = cbm.parse_cbm_dir(raw)
        self.disk_name = disk_name     # last disk name read; the header text can say "refreshing…"
        # The ID alone: its two characters, without the DOS type. Not split(): the Lykia disk
        # lists it as one field, "2022", and Undo looked for a backup of ID 2022 (2026-12-08).
        self.disk_id = disk_id[:2] if disk_id else ""
        self._hdr.set(f'{cbm.DRIVE}:  "{cbm.cbm_display(disk_name)}"  {cbm.cbm_display(disk_id)}')
        if blocks_free is not None:
            kb_free = blocks_free * 254 // 1024
            self._status.set(f"{len(entries)} files  ·  {blocks_free} blocks ({kb_free} kB) free")
        else:
            self._status.set("")
        self._entries = entries
        self.lb.delete(0, tk.END)
        for blk, name, ftype in entries:
            quoted = f'"{cbm.cbm_display(name)}"'
            self.lb.insert(tk.END, f"  {blk:>4}  {quoted:<18}  {cbm.cbm_display(ftype)}")
        self._sel_status.set("")

    def refresh(self):
        app = self.winfo_toplevel()
        if app._ops:                    # the bus is busy: refresh when it's free
            app._refresh_pending = True
            return
        self._hdr.set(f"{cbm.DRIVE}:  refreshing…")
        self.lb.delete(0, tk.END)
        self._status.set("")
        self._entries = []

        def _run():
            raw = cbm.cbm_dir(cbm.DRIVE)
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
