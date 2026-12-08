"""Shared by every module: prefs, paths (fb/, c1541), image formats, the drive
command log (~/Library/Logs/diskmasher.log) and the program version."""
import configparser
import glob
import os
import re
import subprocess
import threading
import time


START_DIR = os.path.expanduser("~")


def start_dir(saved):
    """The left pane's first folder: the one it showed last time (prefs [left] folder), or
    if that's gone (per-project folders get wiped, Antti 2026-12-01) its nearest parent
    that still exists, else the home folder."""
    p = os.path.abspath(os.path.expanduser(saved)) if saved else ""
    while p and not os.path.isdir(p):
        parent = os.path.dirname(p)
        p = "" if parent == p else parent
    return p or START_DIR
RELEVANT_EXTENSIONS = {".d64", ".d71", ".d81", ".prg", ".seq", ".usr", ".t64", ".tap", ".crt"}
TYPE_EXT = {"PRG": ".prg", "SEQ": ".seq", "USR": ".usr", "REL": ".rel"}

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # the repo: fb/, drive/
def _find_c1541():
    """Find c1541 from an installed VICE app bundle. Returns (path, env) or (None, {})."""
    for vice_app in sorted(glob.glob("/Applications/VICE*"), reverse=True):
        script = os.path.join(vice_app, "bin", "c1541")
        if os.path.exists(script):
            return script, {}
    return None, {}
_C1541, _C1541_ENV = _find_c1541()
FB_PATHS = {     # also the order of the machine buttons, left to right; All stays last (Antti)
    "C64":       [("FB", os.path.join(_HERE, "fb", "fb64"))],
    "C128":      [("FB", os.path.join(_HERE, "fb", "fb128"))],
    "C16/Plus4": [("FB", os.path.join(_HERE, "fb", "fb16"))],
    "VIC-20": [
        ("FB",      os.path.join(_HERE, "fb", "fb")),
        ("FB20",    os.path.join(_HERE, "fb", "fb20")),
        ("FB20-3K", os.path.join(_HERE, "fb", "fb20-3k")),
        ("FB20-8K", os.path.join(_HERE, "fb", "fb20-8k")),
        ("FB20-MC", os.path.join(_HERE, "fb", "fb20-mc")),
    ],
    "All": [
        ("FB",      os.path.join(_HERE, "fb", "fb")),
        ("FB16",    os.path.join(_HERE, "fb", "fb16")),
        ("FB20",    os.path.join(_HERE, "fb", "fb20")),
        ("FB20-3K", os.path.join(_HERE, "fb", "fb20-3k")),
        ("FB20-8K", os.path.join(_HERE, "fb", "fb20-8k")),
        ("FB20-MC", os.path.join(_HERE, "fb", "fb20-mc")),
        ("FB64",    os.path.join(_HERE, "fb", "fb64")),
        ("FB128",   os.path.join(_HERE, "fb", "fb128")),
    ],
}

IMAGE_FORMATS = {
    174848: ("35-track d64",            ".d64", False, False),  # label, ext, is_40track, is_d71
    175531: ("35-track d64 +errorbytes",".d64", False, False),  # 174848 + 683 error bytes
    196608: ("40-track d64",            ".d64", True,  False),
    197376: ("40-track d64 +errorbytes",".d64", True,  False),  # 196608 + 768 error bytes
    349696: ("d71 two-sided",           ".d71", False, True),
    351062: ("d71 +errorbytes",         ".d71", False, True),   # 349696 + 1366 error bytes
    819200: ("d81 (1581)",              ".d81", False, False),
}

# --- Drive command log ---
# Every opencbm command goes into ~/Library/Logs/diskmasher.log with its duration, how it
# ended and its last output lines, to catch intermittent faults (2026-11-25: a track-36
# read that sometimes hung for 30 s and couldn't be reproduced from the command line).

LOG_FILE  = os.path.expanduser("~/Library/Logs/diskmasher.log")
_log_lock = threading.Lock()


def log_event(text):
    """Append one timestamped line; never raises. Rotates to .1 past 1 MB."""
    try:
        with _log_lock:
            os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 1_000_000:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            with open(LOG_FILE, "a") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text.rstrip() + "\n")
    except Exception:
        pass


# The last error a command reported, for the status bar's raw view (Antti, 2026-12-03: a
# click on an error in the status bar shows what the drive, opencbm or the xum1541 said).
LAST_RAW_ERROR = None       # {"time": monotonic, "text": "cbmctrl dir 8: 29, disk id mismatch,18,01"}
_RAW_ERROR_LINE = re.compile(r"^\s*([2-7]\d), ?\w|\[Fatal\]|USB error|LIBUSB_ERROR|\berror\b", re.I)


def raw_error_line(lines, outcome):
    """The line of a command's output that tells what went wrong, or None: a DOS error
    (codes 20–79), an opencbm [Fatal], a USB error; else the last line of a failed run."""
    hits = [l for l in lines if _RAW_ERROR_LINE.search(l) and not l.lower().startswith("00,")]
    if hits:
        return hits[-1]
    failed = not str(outcome).startswith("exit 0")
    return (lines[-1] if lines else str(outcome)) if failed else None


def log_cmd(cmd, started, outcome, output=""):
    """Log a finished command: duration, outcome (exit code, 'HUNG', 'stopped'…), last lines."""
    global LAST_RAW_ERROR
    lines = [l.strip() for l in (output or "").replace("\r", "\n").splitlines() if l.strip()]
    err = raw_error_line(lines, outcome)
    if err:
        name = " ".join(map(str, cmd[:3])) if cmd else "?"
        LAST_RAW_ERROR = {"time": time.monotonic(), "text": f"{name}: {err}"}
    tail  = " | ".join(lines[-3:])
    log_event(f"{' '.join(map(str, cmd))}  [{time.monotonic() - started:.1f}s, {outcome}]"
              + (f"  {tail}" if tail else ""))


# --- Version (the scheme of ivt's ivt_version.py, Antti 2026-10-21; for Diskmasher 2026-12-01) ---

VERSION = "0.1"     # major.minor by hand: the minor up for a new feature, 1.0 when Antti says so
# What the running program is made of: a commit touching any of these changes the version.
PROGRAM_FILES = ["diskmasher.py", "dm", "drive", "fb"]


def _git(root, *args):
    try:
        r = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def program_version(root=_HERE, files=PROGRAM_FILES):
    """{"version", "commit", "changes", "time", "text"}, e.g. text "0.1.29895123 (c9ebac1)":
    VERSION, then the minutes since 1970 (UTC) at the last commit that changed the program
    files (sortable; a commit of docs or tests leaves it alone; read from git at start, as a
    commit can't hold its own id), then that commit's short id, with "+changes" when the
    program files differ from it. Relies on main's history never being rewritten (no rebase
    or force-push). Everything "unknown" outside a git checkout or without git."""
    out = _git(root, "log", "-1", "--first-parent", "--format=%ct %h", "--", *files)
    if not out:
        return {"version": "unknown", "commit": "unknown", "changes": False, "time": None,
                "text": "unknown"}
    ct, commit = out.split()
    changes = bool(_git(root, "status", "--porcelain", "--", *files))
    version = f"{VERSION}.{int(ct) // 60}"
    return {"version": version, "commit": commit, "changes": changes,
            "time": time.strftime("%d.%m.%Y %H:%M", time.localtime(int(ct))),
            "text": f"{version} ({commit}{'+changes' if changes else ''})"}



PREFS_FILE = os.path.expanduser("~/.config/diskmasher/prefs.ini")

def _load_prefs():
    cfg = configparser.ConfigParser()
    cfg.read(PREFS_FILE)
    return cfg

def _save_prefs(cfg):
    os.makedirs(os.path.dirname(PREFS_FILE), exist_ok=True)
    with open(PREFS_FILE, "w") as f:
        cfg.write(f)


def duration_text(seconds):
    """A duration as minutes and seconds, "16 min 18 s" (Antti, 2026-12-03: no decimal
    minutes; in Finland, and Europe generally, only seconds take fractions)."""
    seconds = int(round(seconds))
    m, s = divmod(seconds, 60)
    return f"{m} min {s} s" if m else f"{s} s"


def status_gist(text):
    """The first clause of a message, for the status bar (Antti, 2026-12-03: long texts ran
    under the busy dot; the full text stays in the dialog or progress window)."""
    first = re.split(r"[,.;:]\s", text.strip(), maxsplit=1)[0].rstrip(".")
    return first
