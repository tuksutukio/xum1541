"""Small Tk helpers the windows share: messageboxes attached to the window in use,
clipboard copy, grab and focus, the Mac multi-select binding."""
import re
import tkinter as tk
from tkinter import messagebox


def _parented(show):
    """A messagebox function that, given no parent, gets the window in use: the focused
    window's toplevel, else the main window (Antti, 2026-12-02: File menu messages opened in
    the middle of the screen). These are native macOS alerts, not Toplevels, so the
    <Map> centring never sees them; with a parent, Tk shows them attached to it."""
    def wrapper(*args, **kw):
        root = tk._default_root
        if "parent" not in kw and root is not None:
            top = root
            try:
                w = root.focus_get()
                if w is not None and w.winfo_toplevel().winfo_viewable():
                    top = w.winfo_toplevel()
            except (KeyError, tk.TclError):     # focus_get fails on some popup widgets
                pass
            kw["parent"] = top
        return show(*args, **kw)
    wrapper.__wrapped__ = show
    return wrapper


for _name in ("showinfo", "showwarning", "showerror", "askyesno", "askokcancel",
              "askyesnocancel", "askretrycancel", "askquestion"):
    if not hasattr(getattr(messagebox, _name), "__wrapped__"):
        setattr(messagebox, _name, _parented(getattr(messagebox, _name)))


def _copy_to_clipboard(widget, lines, what):
    """Put lines (one per line) on the clipboard and say so in the status bar. ⌘C / ⇧⌘C in
    the panes (Antti, 2026-11-26)."""
    app = widget.winfo_toplevel()
    if not lines:
        if hasattr(app, "_set_status"):
            app._set_status("Nothing selected to copy.")
        return
    app.clipboard_clear()
    app.clipboard_append("\n".join(lines))
    if hasattr(app, "_set_status"):
        app._set_status(f"Copied {lines[0]}" if len(lines) == 1 else f"Copied {len(lines)} {what}.")


def _grab(dlg):
    """grab_set() if Tk allows it now (not while the window isn't viewable)."""
    try:
        dlg.grab_set()
    except tk.TclError:
        pass


def _take_focus(dlg):
    """Make a new dialog the active window. On macOS a Toplevel opened from a menu isn't
    activated by itself, so the first click on it only activates it and does nothing else
    (Antti, 2026-11-26: the FB-ify dialog's C64 radio button took two presses). Once Tk is
    idle, focus goes to the widget that last asked for it inside the dialog (e.g. a name
    field), else the dialog itself."""
    dlg.lift()
    dlg.after_idle(lambda: dlg.winfo_exists() and dlg.focus_lastfor().focus_force())


def _bind_mac_multiselect(lb):
    """Make Command-click toggle items in extended-select Listbox (macOS convention)."""
    def _cmd_click(event):
        idx = lb.nearest(event.y)
        if idx in lb.curselection():
            lb.selection_clear(idx)
        else:
            lb.selection_set(idx)
        lb.event_generate("<<ListboxSelect>>")
        return "break"
    lb.bind("<Command-Button-1>", _cmd_click)


def _fmt_size(n):
    if n < 1024:    return f"{n} B"
    if n < 1024**2: return f"{n//1024} KB"
    return f"{n/1024**2:.1f} MB"

def _deselect_if_empty(lb, click_y, update_fn):
    idx = lb.nearest(click_y)
    if idx < 0:
        lb.selection_clear(0, tk.END)
        update_fn()
        return
    bbox = lb.bbox(idx)
    if bbox and click_y > bbox[1] + bbox[3]:
        lb.selection_clear(0, tk.END)
        update_fn()


def _safe_filename(name):
    """Strip characters unsafe for local filenames."""
    return re.sub(r'[/\\:*?"<>|]', '_', name)
