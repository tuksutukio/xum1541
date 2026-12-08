"""Read and write files, Scratch, Rename/Copy: the per-file drive operations."""
import os
import subprocess
from tkinter import messagebox
from tkinter import simpledialog

from dm import cbm
from dm import common


class FileOps:
    """Mixed into DiskMasher (dm/gui.py), whose methods and state these use through self."""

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
        old = cbm.cbm_command_name(name)
        if old is None:
            messagebox.showerror(verb, f'"{cbm.cbm_display(name)}" contains graphics or special '
                                 "characters that can't be typed into a drive command reliably.")
            return
        if copy:
            if cbm.type_char(ftype) not in ("p", "s", "u") or ftype.startswith("*"):
                messagebox.showerror(verb, f"Only closed PRG, SEQ and USR files can be copied "
                                           f"(this one is {cbm.cbm_display(ftype)}).")
                return
            free = self.cbm_pane.blocks_free()
            if free is not None and blocks > free:
                messagebox.showerror(verb, f"Not enough room: the copy needs {blocks} blocks, "
                                           f"{free} are free.")
                return
        new = cbm.cbm_display(name) if not copy else ""
        while True:
            new = simpledialog.askstring(
                verb, f'{"New name for" if not copy else "Name for the copy of"} '
                      f'"{cbm.cbm_display(name)}":', initialvalue=new, parent=self)
            if new is None:
                return
            new = new.rstrip()
            problem = cbm.new_name_problem(new, [n for _, n, _ in listing])
            if not problem:
                break
            messagebox.showerror(verb, problem, parent=self)
        new = new.upper()
        cmd = f"{'C' if copy else 'R'}0:{new}={old}"
        what = f'"{cbm.cbm_display(name)}" → "{new}"'
        close = self._make_spinner(f"Copying {what}…" if copy else f"Renaming {what}…")
        self._set_status(f"{'Copying' if copy else 'Renaming'} {what}…")

        def run():
            common.log_event(f"--- {verb} {what} on drive {cbm.DRIVE}")
            r = cbm._run_bounded(["cbmctrl", "command", cbm.DRIVE, cmd], 10)
            # The drive answers once it's done; a copy of a long file takes a while.
            code, st = cbm.drive_status(timeout=600 if copy else 60) if r and r[0] == 0 \
                else (None, (r[1].strip() if r else "cbmctrl command didn't answer"))
            # After a C (and maybe R) command, cbmwrite failed with 71,DIR ERROR,01,04 until
            # a bus reset; I wasn't enough (2026-11-26, drive 9, 1571). The disk's BAM was fine.
            cbm.reset_and_settle()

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
        odd = [cbm.cbm_display(n) for n in names if cbm.cbm_command_name(n) is None]
        if odd:
            messagebox.showerror("Scratch",
                "These names contain graphics or special characters that can't be typed into "
                "a drive command reliably, so Diskmasher won't scratch them:\n\n" + "\n".join(odd))
            return
        confirm = messagebox.askyesno(
            "Scratch files",
            f"Scratch {len(names)} file{'s' if len(names) > 1 else ''} from drive {cbm.DRIVE}?\n\n"
            + "\n".join(cbm.cbm_display(n) for n in names))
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
                set_msg(f"[{i}/{total}]  {cbm.cbm_display(name)}")
                proc = subprocess.Popen(
                    ["cbmctrl", "command", cbm.DRIVE, f"S:{cbm.cbm_command_name(name)}"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                proc_store[0] = proc
                proc.communicate(timeout=30)
                proc_store[0] = None
                if cancel_event.is_set():
                    break
                code, st = cbm.drive_status()      # waits until the drive has finished
                if proc.returncode != 0 or code != 1:
                    errors.append(f"{cbm.cbm_display(name)}: {st}")
                else:
                    ok += 1
                    raw = cbm.cbm_dir(cbm.DRIVE)
                    self.after(0, lambda r=raw: self.cbm_pane._apply_dir(r))
            # After a cancel the bus belongs to the cancel sequence, which refreshes itself.
            raw = None if cancel_event.is_set() else cbm.cbm_dir(cbm.DRIVE)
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
            "Reading files…", f"Reading from drive {cbm.DRIVE}…")
        self._set_status(f"Reading {total} file{'s' if total > 1 else ''}…")

        def run():
            errors = []
            ok = 0
            for i, (blk, name, ftype) in enumerate(entries, 1):
                if cancel_event.is_set():
                    break
                set_msg(f"[{i}/{total}]  {cbm.cbm_display(name)}")
                err = cbm.cbm_read_file(cbm.DRIVE, name, dest_dir, proc_store, ftype)
                if cancel_event.is_set():
                    break
                if err:
                    errors.append(f"{cbm.cbm_display(name)}: {err}")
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
            "Writing files…", f"Writing to drive {cbm.DRIVE}…")
        self._set_status(f"Writing {total} file{'s' if total > 1 else ''}…")

        def run():
            errors = []
            ok = 0
            for i, (name, path) in enumerate(files, 1):
                if cancel_event.is_set():
                    break
                cbm_name = os.path.splitext(name)[0].lower()[:16]
                set_msg(f"[{i}/{total}]  {name}")
                err = cbm.cbm_write_file(cbm.DRIVE, path, cbm_name, proc_store)
                if cancel_event.is_set():
                    break
                if err:
                    errors.append(f"{name}: {err}")
                else:
                    ok += 1
                    raw = cbm.cbm_dir(cbm.DRIVE)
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
                    self._set_status(f"Wrote {ok} file(s) to drive {cbm.DRIVE}" +
                                     (f" ({len(errors)} error(s))" if errors else "."))
            self.after(0, done)

        self._start_op('Writing files', run, local=True, fresh=True)
