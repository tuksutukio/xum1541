# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Diskmasher (repo folder `xum1541`): a Tkinter GUI for writing and reading real CBM floppies through an xum1541 USB
adapter. User docs, features and backlog: README.md. opencbm command-line behaviour, including tested quirks
(40-track rules, `d64copy` options): opencbm-tools.md; check it before changing how a tool is invoked.
The "UI layout" and "lockup" sections moved here on 2026-10-15 from Claude's per-project memory, so they're versioned.

## Running

- **Disk change detection (2026-12-03):** while the bus is idle the app reads WPSW (`$1C`) and LWPT (`$1E`) every
  second (`read_disk_flags`, quiet: not logged) on a 1541/1570; it isn't an operation, it holds `_bus_lock`, which
  `_start_op` waits for. The 1541 ROM's END (`$F99C`) latches every change of the write-protect sensor in `$1C`;
  the DOS clears it when it reads the BAM. Measured on the 1541: every insertion and removal passes through
  "blocked" (bit 4 = 0), write-protected or not; an empty drive and a seated write-enabled disk both read 1; the
  lever isn't sensed. So a change brings a dialog (OK/Enter/Space reads, Escape doesn't), never an automatic read:
  an empty drive makes the DOS retry with head movement. After a listing with no readable disk the app clears `$1C`
  (`clear_disk_flag`); a flag set since the app's last `cbmctrl reset` (`RESET_COUNT`, counted in `_run_bounded`)
  is ignored until the next listing, since a reset makes the DOS report a change. Never cleared: the DOS forgets
  the disk ID at a reset and learns it from the BAM on its next command because of that flag; clearing it gave
  `29 DISK ID MISMATCH` on every listing until a reinsert (2026-12-03). Exception: with the drive known empty
  (`_NO_DISK`) it's cleared, since there's no BAM to read; otherwise an insertion after an operation that ended
  without a listing went unseen (2026-12-08). A failed Write image refreshes the pane, like a successful one. After `DISK_WATCH_FAILS` (3) failed reads in a row (adapter or drive
  gone) the watch pauses, the dot turns grey and the status says so; the next listing that reads resumes it
  (2026-12-04: the xum1541 went away with the app running and the poll logged a failure every second for 11 hours). Tested in `tests/test_disk_watch.py`.
- **The disk taken out during a read (2026-12-08):** `d64copy`'s drive code sets `$1C` on every run (measured: one
  untouched track read, warp or not), so the flag means nothing after it. Check health (and Test for reuse) uses
  the disk ID instead: after a reset the DOS has `00 00` at `$12/$13`, and `d64copy`'s DOS read of track 18 puts
  the disk's ID there. On tracks 1–35 (beyond, a leftover 40-track format can carry another ID): another ID →
  "another disk"; `00 00` with nothing read on the track → "taken out"; either stops, and that track isn't counted.
  Salvage runs no `d64copy` and no DOS: it clears `$1C` after its reset and stops when it's set after a track
  (1541/1570); the closing `I` makes the DOS learn the ID again. Whole-disk `d64copy` (Read / Write image) has no
  such check: one run, and both signals are overwritten. Tested in `tests/test_health.py` (`DiskMoved`) and
  `test_salvage.py`; on the 1541, see HARDWARE-TESTS.md 2026-12-08.
- **Knowing what's in the drive** (2026-12-03, after a night of mixed-up disk sides; Antti: "this is how floppies
  get lost"): Claude names disk sides by their content (`SALVTEST`, `BLANK`) and says each side's new name after
  anything destructive; before a drive step it makes sure it knows what's in the drive (asks in plain words when
  unsure) and checks with a listing that the expected disk is there, stopping on a mismatch. Antti's marking: a
  frowning face in white marker on a bad side; a good side has a checkmark or nothing ("frown means bad").
- **Long drive jobs run in the background** (Antti, 2026-12-02: their live output rarely means much to him, and he
  wants to say what crosses his mind without interrupting anything): formats, image writes and reads, health checks,
  salvages and test runs longer than about 30 s start with `run_in_background`; report when they finish and keep
  the conversation open meanwhile. Never start a second bus job while one runs.
- `./diskmasher.py` (shebang `/opt/homebrew/bin/python3.13`; stdlib only, no venv or requirements file).
- **Restarting it for Antti after a code change** (he asked, 2026-11-25): only when no drive operation runs (the
  log's last line is a finished command); `kill -TERM $(cat ~/.diskmasher.pid)` (that exact PID, never by name), then
  `nohup ./diskmasher.py >/dev/null 2>&1 & disown` from the repo; check the new PID in `~/.diskmasher.pid`.
- Offline tests (stdlib `unittest`, no hardware, ~40 s): `/opt/homebrew/bin/python3.13 -B -m unittest discover -s tests`
  (one file: add `-p test_tools.py`). Run them after every change. `tests/_common.py` builds `.d64` images
  (`make_d64`) and puts fake opencbm tools (`tests/fake_opencbm.py`, with a simulated drive memory and job queue) on
  `PATH`; it also points `LOG_FILE` at a temp file. New opencbm behaviour learnt on hardware goes into the fakes as a
  scenario, with the real output text.
- `tests/test_vice.py` (~30 s of the run) checks Make first on an emulated C64: VICE with true drive emulation,
  `LOAD"*",8`/`,9` must load the moved file. It uses `../c64home/tools/vicetest.py` by relative path and VICE's
  `x64sc`, and is skipped when either is missing.
- The tests can't prove IEC behaviour: a change to a drive operation still needs a run against real hardware
  (xum1541 + a drive), so say what's untested and ask Antti to try it. No build step; the one lint is `tools/check_names.py` (names that resolve to nothing), run by `tests/test_names.py`.
- External tools: opencbm via Homebrew (`cbmctrl`, `cbmwrite`, `cbmread`, `d64copy`, `cbmforng`, `cbmformat`); VICE's
  `c1541` found at `/Applications/VICE*/bin/c1541` (image features are disabled when it's missing).
- **The menu bar says Diskmasher** (2026-12-09): `tkutil.set_app_name` renames Python.app's bundle in memory (CFBundleName
  via the Objective-C runtime, ctypes) before Tk starts. **Diskmasher → Reset Window and Preferences** empties the prefs
  and applies the defaults at once, without a question (a question box hangs on the window, which may be the lost
  thing; Antti: windows lost on a display that's gone). Tested in `tests/test_reset_prefs.py`.
- State outside the repo: prefs (geometry, sash, left-pane folder, drive unit, "Before you start" hidden) in `~/.config/diskmasher/prefs.ini`; single-instance
  PID file `~/.diskmasher.pid`. The left pane starts at `~`.

## Version

`program_version()` (Antti, 2026-12-01; the scheme of `~/src/ivt/ivt_version.py`): `VERSION` (major.minor, set by hand
in `dm/common.py`: the minor up for a new feature, 1.0 when Antti says so), then the minutes since 1970 (UTC) at
the last commit that changed `PROGRAM_FILES` (`diskmasher.py`, `dm/`, `drive/`, `fb/`; docs and tests don't count), then
that commit's short id, `+changes` when those files differ from it. Read from git at start (a commit can't hold its
own id); shown in Help → About and logged at start. **Never rewrite `main`'s history** (no rebase or force-push),
or versions stop sorting. One exception, on Antti's word (2026-12-08): rewritten once with `git filter-repo` for privacy
(OPEN.md out of the history, the author address made the GitHub noreply one, local paths masked). Commit times
were kept, so versions still sort, but every commit id changed: ids recorded before then (logs, notes outside the
repo) name the old commits. The old history is kept locally as a bundle, not on GitHub. Record the version (About, or the log's start line) with hardware test results.
Tested in `tests/test_version.py`.

## Architecture

The code is in the `dm/` package, one module per area; `./diskmasher.py` only starts it (split from one 6,300-line
file on 2026-12-08, moves only). Lowest first: `common` (prefs, paths, log, version) → `d64` (image analysis, no
drive) → `cbm` (the drive layer: opencbm commands, resets, `DRIVE`, disk change, drive memory and jobs, Erase) →
`health` → `salvage`, and `diredit` (Sort, FB-ify, Make first, Rename, Undo) → `tkutil` → `panes` → the `ops_*`
mixins → `gui`. `DiskMasher` (`gui`, ~950 lines: window, menus, status bar, disk watch, `_start_op`, the task and
progress windows, Cancel) inherits the drive operations from mixin classes, one module per menu area: `ops_files`
(Read/Write files, Scratch, Rename/Copy), `ops_image` (Read to image, Write image, Read disk to image), `ops_disk`
(Format, Erase, Check health, Test for reuse, Salvage), `ops_dir` (Sort, FB-ify, Make first, Rename disk, Undo),
`ops_rebuild`. Their methods use the window's state through `self` as before. **A module reaches another's names through the module** (`cbm.DRIVE`,
`cbm._run_bounded(…)`), never `from dm.cbm import X`: a global rebound at run time (`DRIVE`, `RESET_COUNT`,
`STALL_HOOK`) would otherwise be a stale copy, and a test's patch would miss the code. In the tests, `d` is a facade
over all modules (`tests/_common.py`): reading finds the module that defines a name, setting sets it there.
`fb/` holds the File Browser boot binaries that "FB-ify disk" and "Sort disk" write to disk (`FB_PATHS` maps
platform → files); `drive/` our drive code's sources.

- **Classes:** `FilesystemPane` (left: local navigation, image create/browse via `c1541`), `CbmDirPane` (right: parses
  `cbmctrl dir` output), `DiskMasher` (the `tk.Tk` window; menus, and every drive operation as a `_verb_noun` method from its mixin).
- **Threading rule:** all opencbm/`c1541` calls run in `threading.Thread(daemon=True)`; UI updates go back to the Tk
  thread only via `self.after(0, …)`. Keep that pattern; Tk isn't thread-safe.
- **Quitting during an operation (`_on_close`, 2026-12-09, Antti):** the close button and ⌘Q (`tk::mac::Quit`)
  ask while `_ops > 0` (default No); Quit anyway runs Cancel's steps on every registered window
  (`_cancellables`: cancel set, `_stop_proc`, up to 10 s for the workers, `cbmctrl reset`), then saves the prefs
  and closes; during a directory write (`enter_critical`) it refuses. Both progress UIs register themselves.
  Tested in `tests/test_quit.py`; on the 1541, HARDWARE-TESTS.md 2026-12-09.
- **Two progress UIs, one Cancel sequence.** Both return a `proc_store` (`[None]`, the running Popen in slot 0) and
  a `cancel_event`, and both cancel through `_cancel_and_recover`:
  - `_make_task_dialog`: small modal, used for per-file operations (read, write, scratch, sort, FB-ify,
    read-to-image).
  - `_make_progress_window`: resizable log window for streaming tools (format, write image, read disk to image), fed by
    `_pty_run`, which runs the tool under a pty so opencbm prints its progress live.
- **One drive operation at a time:** every worker that touches the bus starts with `self._start_op(label, fn)`
  (from the Tk thread), never a bare `threading.Thread`. It counts running operations; while any runs, the drive
  menus and Write → are disabled, the dot at the right of the status bar flashes red (green when idle, grey when the last detect found no drive), the menu events (wrapped in
  `_when_free`) are refused, and `cbm_pane.refresh()` only sets `_refresh_pending`, run when the count is back to 0.
  Operations started during one (Cancel's recovery, a follow-up reset) count as part of it. Pass `local=True`
  when the operation reads from or writes into the left pane's folder: the left pane is frozen (`set_frozen`: a
  "Frozen" bindtag swallows clicks and keys, the listbox stays enabled so `_load` can refill it). Task dialogs and
  the spinner aren't modal (no grab); the busy flag does that job. Pass `fresh=True` for an operation whose
  worker doesn't already start with a reset (Write/Read files, Read to image, Scratch, Rename/Copy): `_start_op`
  runs `reset_and_settle()` first. `c1541` threads stay
  plain threads. Tested in `tests/test_busy.py`.
- **Drive → Reset and Cancel share `_reset_and_check`:** `cbmctrl reset`, 2 s settle, detect; drives found →
  drive menu updated + refresh (which recovers a 74 head via `cbm_dir`); no answer → replug USB; no drive → power/cable.
- **After a cancel the bus belongs to `_cancel_and_recover`** until it finishes; it refreshes the right pane itself.
  Workers must check `cancel_event` and skip any further `cbmctrl`/`cbm_dir` call, including the final refresh.
- **Stall watchdog (2026-11-26):** `stream_cmd` stops a tool that prints nothing for `STALL_AFTER` (45 s) and
  returns `STALLED`; `stream_retrying` resets and runs it once more, for repeatable commands (full reads, image
  writes, formats, file reads, which first delete the half-read file). Never `cbmwrite`: a stalled write leaves a
  half-written file, so it stops with that message. Every stall is visible: in the tool's output (progress
  windows), via `STALL_HOOK` in the status bar, in the log, and appended to the operation's final status by
  `_end_op`. A crawl that still prints isn't a stall. Tested in `tests/test_stall.py`.
- **Never `subprocess.run(timeout=…)` for opencbm tools:** on timeout it SIGKILLs. Use `_run_bounded` (short
  commands) or `_stop_proc` (SIGTERM, 3 s grace, SIGKILL only if still alive).
- **`reset_and_settle()` before every `d64copy`, and `after_d64copy()` after it** (a `d64copy` right after
  `cbmread`/`cbmwrite` can stall; and `d64copy` can leave a 1571 at 2 MHz under its 1541-mode DOS, after which every
  file write fails with `74,DRIVE NOT READY,18,00` until a reset; see opencbm-tools.md). After a Cancel the cancel
  sequence resets instead. Judge `cbmread`/`cbmwrite` success with `_opencbm_error`, never by exit code alone.
- **Disk checking, no drive access:** `analyze_image()` walks the directory and every file's sector chain in an
  image (files beyond track 35, read errors inside files, unsupported types, data on 36–40 outside files,
  double-sided flag); `describe_image()` turns that into text.
- **Disk checking, on the drive:** `probe_disk()` reads tracks 18 and 36 (about 6 s) to learn the shape of the disk
  before a full read; `read_disk_to_file()` is the full read with progress, judged complete only by `d64copy`'s
  "N blocks copied." (it creates the file at full size up front).
- **Sort, FB-ify and Make first rewrite only the directory** (2026-11-26; until then Sort and FB-ify scratched the
  disk and wrote every file back, ~10 min, and failed on a 1541 with 74 on every write after the scratch).
  `rewrite_directory(listing, choose, …)` is the engine (reads the chain from 18/1 via jobs, checks it against the
  listing, backs it up, writes changed sectors, reads them back); `reorder_directory` (pure, also for images) and
  `directory_sort_order` build the new order. `_arrange_disk` is the Sort/FB-ify worker: optional disk check + full
  image, FB written with `cbmwrite` (an old FB scratched first, then a reset), then `rewrite_directory`. Tested on
  the 1541 2026-11-26: sort 13.5 s, full re-read identical except 18/1 and 18/4, backup restore 9.9 s, `LOAD"*"`
  gave the FB byte-identical.
- **Rename (`rename_disk`, Disk → Rename…, 2026-12-01):** 18/0 `$90–$9F` only, via the same sector jobs
  (`_read_directory`, `_write_sector`), after checking the pane's name; backup of 18/0 (`op: rename`, which
  `last_backup` skips), Cancel off for the write, read-back, then `I`: the DOS keeps the BAM in RAM and writes it
  back with the next save. The ID isn't changed (it's in every sector header). Tested in
  `tests/test_rename_disk.py`; not yet on hardware.
- **Undo (`undo_rearrange`, Disk → Undo, 2026-12-01):** the newest backup for the disk (`last_backup`, by name
  and ID; undo's own backups skipped) and its op. Never writes old bytes back (the old `restore_directory_backup`
  did, which could bring back entries pointing at reused sectors, i.e. cross-links): it compares the disk's
  entries (30-byte bodies: type, start sector, name, size) with the backup's as a multiset; equal → scratch the
  FB files FB-ify added, then `rewrite_directory` into the backup's order; equal to the backup minus the added
  files → just reorder; else refuse and name what differs. Tested in `tests/test_undo.py`,
  `test_directory_sort.py`, `test_first_file.py`; not yet on hardware.
- **Cross-links (`analyze_image`, 2026-12-01):** `cross_links` = sectors claimed by more than one file or by a file
  and the directory; `free_but_used` = sectors in use that the BAM marks free (how they start: the Copy/Rename `71`
  writes). `describe_cross_links` reports both (Read to image's report via `describe_image`). They don't block Sort
  (directory only). Rebuild asks before separating (an `askyesno` on the Tk thread, the worker waits on an Event;
  No → the disk untouched, an info box). `same_file`: entries starting at the same sector with the same type and
  size are one file listed twice (a trick; a different type or size is a cross-link: NOTES SEQ / USERDATA USR at
  2/0 was damage), and `rebuild_image` keeps them as one (a placeholder pointed at the first chain, freed). `hidden`:
  non-blank sectors no file uses that the BAM marks used, or on track 18 outside the directory (loader data, or a
  failed write's leftovers; free non-blank sectors are scratched files' leftovers and don't count): Rebuild asks
  first, default No, since it copies only files and moves them, which breaks track/sector loaders. Rebuild refuses
  disks with `problems` before asking anything. Test image: `tools/make_crosslink_image.py`. Tested in
  `tests/test_crosslinks.py`, and on the 1541 2026-12-01.
- **Track 36 in `probe_disk`:** all 17 sectors OK = present; none = 35-track disk; some = `t36_partial`, a decayed
  40-track disk: reads use 40 tracks, Write image without pre-format refuses.
- **Erase (`erase_tracks`, drive code `drive/erase.s`):** the only code of ours that runs in the drive. Loaded to
  buffer 2 (`$0500`) with `cbmctrl upload` and run as an execute job (`$E0`) per track, after a bump job (`$C0`) so the
  controller knows the head position; the job slot is polled with `cbmctrl download`. A 1571 is put in 1541 mode first
  (`U0>M0`), because the routine exits through the 1541-mode ROM's `$F969`. `ERASE_CODE` holds the assembled bytes:
  change `erase.s` and the bytes together.
  Write protect is honoured (tested 2026-11-25, drive 9), but the 1571's sensor is optical: clear tape over the notch
  lets the light through, so the drive (DOS writes too) sees the disk as unprotected. Use opaque tape. The sense bit
  is `$1C00` bit 4 (0 = protected), readable with `cbmctrl download <unit> 0x1C00 1`.
- **Three features by what they do to the disk (2026-12-02, Antti: "Repair" and "Rescue" in one dialog could
  make someone erase a disk and expect its data back):** Disk → Check health… (reads only, `_health_disk`), Disk →
  Test for reuse… (Erase + format + the same check, `_reuse_test_disk`), ← Read → Salvage image (last resort)…
  (`salvage_disk`). The Disk menu has three headed sections: Reads only / Changes the disk / Erases everything.
- **Salvage (`salvage_disk`, 2026-12-02):** our drive code `drive/salv.s` (`SALV_CODE`, 99 bytes, execute job `$E0`
  in buffer 2 like erase.s): the controller steps to the track without reading a header; the code finds the wanted
  header by the `$52` marker and the GCR bits of sector and track only (`salvage_want`; checksum and ID ignored),
  then reads the data block's 326 GCR bytes undecoded to `$0600` and `$01BA`; the Mac decodes (`decode_data_block`).
  Why not the ROM's jobs: before any job the ROM's SEAK (`$F3B1`) checks the first header that passes, so one bad
  header failed a whole job (27) and SRCH (`$F510`) compares checksum and ID too (c64-inside-commodore-dos
  p.405–409; the ROM read off Antti's 1541 is 325302-01 + 901229-05, identical to VICE's). A job-based first version
  lost all of track 26 that way, and `d64copy` reads track 18 through the DOS before every track read (empty drive:
  `[Fatal] 21,READ ERROR,18,00` whatever track was asked). Up to `SALVAGE_TRIES` (9) per sector, stopping after `SALVAGE_SAME` (3) identical failures (Antti); no sync
  in salv.s's own 0.7 s wait means a blank track, its other sectors skipped;
  several checksum-failed captures are voted per byte; their raw GCR goes to `SALVAGE_RAW_DIR` as JSON. Seen on the
  TROUBLE disk: a checksum-failed sector is right up to some byte and wrong from there on. Tested in
  `tests/test_salvage.py` (an in-process stand-in for salv.s that builds GCR from an image). **Per file
  (2026-12-09, Antti: "per-file results are what's most often needed"):** after a complete run (not after a
  Cancel or a pulled disk, whose unread tracks would look like losses), `salvage_files` follows the directory and
  each chain through what was read: whole, doubtful (a block kept with a wrong checksum), partial (N of M blocks,
  and where it broke) or lost; `save_whole_files` writes the whole PRG/SEQ/USR files to `<image>-files/` next to
  the image, named as `cbmread` names them. **Track map (2026-12-09):** in the Salvage and Check health windows
  each track is a row of one ASCII character per sector (`health.map_row`: `.` read, `h` no header, `s` no sync, `d`
  no data block, `c` checksum, `k` header checksum, `i` disk ID, `x` other), good in the text colour, bad in red
  (the window's `bad` tag; `_append` takes [(text, bad)] pieces); Salvage's row grows sector by sector
  (`on_sector`), Check health's comes per track (one `d64copy` each); the per-track detail lines are gone.
  **On demand (2026-12-09):** the left pane's image window (`_open_image_view`) has Track map for a .d64 with
  an error table (`salvage.image_map`: the map, "blank not read" when some weren't, and the per-file report);
  greyed with a note without one. Tested in `tests/test_track_map.py`.
- **Drive code only on a known ROM (`drive_rom_problem`, 2026-12-02, Antti):** before erase.s or salv.s is
  uploaded, the ROM bytes they jump into (`ROM_ENTRIES`: SYNC `$F556`, the job exit `$F969`) must match; they are
  the same in all six 1540/1541/1541-II/1570/1571 ROMs VICE ships. Anything else is refused, nothing run.
  **Speeder ROMs ask first (2026-12-09, Antti's choice of three: strict, permissive, ask):** JiffyDOS, DolphinDOS,
  SpeedDOS, DD2 and TurboAccess keep those entry bytes but change the code around them (job loop, job exit/END,
  stepper, by 1–69 bytes). `drive_rom_stock` hashes those three regions against every stock variant
  (`STOCK_ROM_REGIONS`, from Antti's ROM collection and VICE); when it isn't stock, Erase, Test for reuse and
  Salvage ask (`_ask_rom`, default No) before running anything; stock ROMs see no question. Checked against the
  collection: all 17 Commodore ROMs pass, all 24 speeder ROMs ask, TurboTrans 3.x is refused. Untested on a real
  speeder ROM. Tested in `tests/test_tools.py` (Erase) and `test_salvage.py`.
- **Disk health check (`check_disk_health`, Disk → Check health…, 2026-11-30):** one `d64copy -s T -e T -r 0 -E
  always` per track (`read_track_raw`), a reset before each and a 30 s watchdog; after a hang a reset and a detect,
  stopping if the drive is gone. Never a whole-disk read for this: on a damaged disk it hung and left a 1541 dead
  until a power cycle, while track reads of the same disk always came back. Error codes are the controller's job
  results (`_job_error`); 0 = not read. Reads tracks 36–40 too; `extra_tracks` sorts them into none (35-track disk,
  no fault), full (40-track) or partial (a decayed 40-track format), and the check ends with `recover_head()`
  (the head is left beyond 35). Before each read beyond 36 it seeks 18 and sends `I` (`home`): after a reset the
  DOS learns the ID from the track under the head, and a leftover 40-track format with another ID then made
  every other read fail with 29 at 18/00. Readable 36–40 without an extended BAM count as such a leftover.
  Optional Erase + `format_disk` (35 or 40 tracks, `-x`) first. Nothing read on track 1 → track 18 next;
  nothing there either → stop (`empty`: no disk, or unformatted; each such track is ~8 s of DOS retries).
  Tested in `tests/test_health.py`.
- **Directory editing (`move_to_first_slot`, Make first):** sector read/write jobs (`$80`/`$90`) in slot 2 via
  `_read_sector`/`_write_sector`, after bump + seek 18 (the seek teaches the drive the disk ID; without it reads give
  29). Checks the directory against the pane listing, saves a JSON backup (`DIR_BACKUP_DIR`, with `op`, and for
  FB-ify `added`/`replaced`; FB-ify keeps one even when the order didn't change), writes only changed sectors,
  reads them back (write protect on the first write: nothing written, the backup is marked `unused` and Undo
  skips it). The writes run inside
  the task dialog's `enter_critical()`, which turns Cancel off without a race: never leave half a directory.
  Tested 2026-11-25 on drive 9 (1571): a file from the middle and one from the second directory sector moved to
  the top, the rest kept their order; after `cbmctrl reset`, `cbmread <unit> '*'` (what `LOAD"*"` asks for)
  delivered the moved file; a SEQ was refused before any drive access.
- **74,DRIVE NOT READY can be the head, not the disk:** after a reset or disk change the DOS checks the drive by reading
  one header on whatever track the head is on (1541 ROM `LC63D` → `LD00E`); on a blank or unreadable track it sets a
  not-ready flag and answers 74 until `I`, even once the head is back on a good track (found 2026-11-25 after a
  cancelled erase). `recover_head()` (bump, seek 18, `I`) fixes it; `cbm_dir()` tries it once on a 74. If it still says 74, the
  drive is taken as empty (`_NO_DISK`) and later 74s get no recovery until a listing reads or a reset (2026-12-02:
  with no disk, every refresh bumped). The right pane then says "no readable disk" (`dir_drive_error`).
- **The selected drive is the module global `DRIVE`**, read at call time everywhere (never bind it as a default
  argument). Only `DiskMasher._select_drive` changes it (Drive menu, after Detect; saved in prefs), and it refuses
  while an operation window is open.

## UI layout

- Right pane has fixed width (weight=0); the left pane absorbs window resize (weight=1). Antti prefers this: the
  right pane's content is fixed-width by nature, and resizing felt unintuitive when both panes moved together.
- The left pane's filename column is dynamic, fitted to the longest name in the current directory (a fixed 42-char
  padding left too much empty space). Keep that approach if columns are added.
- Open: overall window/pane proportions (defaults 1100×660, sash ~halfway); revisit once there's more mileage.

## xum1541 lockup: evidence so far

- **Symptom:** when `d64copy` is killed mid-transfer (e.g. via Cancel), the xum1541's firmware state machine can get
  stuck. The 1541 itself is fine. `cbmctrl reset` doesn't help, because the stuck xum1541 can't process USB
  commands. Recovery needed a physical USB replug.
- **Correlation:** lockups came with cancelling during a *failing* operation (`d64copy` stuck on a bad sector,
  xum1541 mid-IEC-transaction, SIGKILL cutting it dead).
- **Cancel sequence (`_cancel_and_recover`, unified 2026-11-25):** SIGTERM, wait up to 3 s, SIGKILL only if still
  alive; `cbmctrl reset`; 2 s settle (drives re-initialise after a reset); one `cbmctrl detect` with a 5 s limit.
  Three outcomes: drives listed → "bus OK (8: 1571)" and refresh; detect hangs → "replug USB" error; detect
  returns but lists no drive → "check drive power and IEC cable". `cbmctrl status` was tried as the probe first and
  proved insufficient: it succeeded while the bus still wasn't usable.
- **`cbmctrl reset` *before* killing the process is impossible** (tested 2026-11-25, 1571): while `d64copy` holds the
  xum1541, a second opencbm process fails at once with `LIBUSB_ERROR_ACCESS`, and the transfer carries on unaffected.
  `d64copy` exits on SIGTERM (143) within a second, and reset + `detect` worked straight after.
- **Resilience observed 2026-06-30:** survived a drive power cycle and an IEC cable unplug/replug during an active
  read, without a relaunch. No true firmware lockup was reproduced; early incidents may have been timing-specific.

| Scenario | Expected | Tested |
|---|---|---|
| Cancel during normal operation | Bus OK | ✓ |
| Cancel during read on bad-sector disk | Bus OK or stuck | ✓ (Bus OK) |
| Cancel with IEC cable unplugged | Bus OK after IEC replug + settle | ✓ |
| Cancel with drive powered off | Bus OK | ✓ |
| SIGKILL `d64copy` from terminal (no graceful shutdown) | Most likely to trigger stuck state | ✗ |

- **Stuck with no cancel, 2026-11-24 (1571 on device 8):** on first use after weeks idle, `cbmctrl detect` and
  `cbmctrl status 8`–`11` hung (normally `detect` answers in about a second), while the xum1541 enumerated on USB
  and `cbmctrl reset` returned at once and reached the drive (motor spin). A USB replug (through a USB-A to USB-C
  adapter) together with a drive power cycle fixed it; we don't know which one did. Next time, replug USB alone
  first. Probe commands always with a timeout: a hung `cbmctrl` never returns by itself.
- **Stall after a file transfer, 2026-11-25 (1571):** a 40-track `d64copy` read started right after `cbmread`
  stalled at track 31; stopping it (SIGTERM after 120 s) left the drive unresponsive: the xum1541 answered at once,
  `detect` found no drive. A drive power cycle alone (no USB replug) fixed it, so the drive was the stuck part.
  Prevented since by `reset_and_settle()` before every `d64copy`.
- **Not the xum1541, 2026-11-25 ~02:50:** drive 8 (1571) stopped reading any disk: motor spins, activity LED flashes,
  then `74,DRIVE NOT READY` (per `drive-1571-users-guide-1985` p.110: no formatted disk in place). The bus and the
  drive's command channel were fine (`detect`, `status` OK), and the same disks read in a spare 1571 at device 9.
  Suspected overheating (disks covering the vents). Don't read this as an adapter lockup.

- **Writes fail after `d64copy`, 2026-11-25 (drive 8, 1571):** twice, a file write (`cbmwrite`) right after a `d64copy`
  (a read at 15:15, a Write image at 16:13) failed with `74,DRIVE NOT READY,18,00` while directory reads and `V` worked.
  The controller had rejected the BAM jobs with `$0F`; VIA 1 `$1801` bit 5 was still set from `d64copy`: the 1/2 MHz select
  (VIA 1 PA5; drive-1571-service-manual-1986 p.6 memory map, VIA U9 at `$1800`; p.32 schematic, U9 PA5 "1/2 MHZ").
  `cbmctrl reset` fixed it at once. Not a drive fault and not about which drive formatted the disk (first suspected).
- **Next if it recurs:** try the SIGKILL-from-terminal case first. Real fix: a programmatic USB device reset via
  macOS IOKit, or check whether `xum1541cfg` has a reset command. Not yet investigated.
- Why it matters: old CBM hardware never needed power cycling; the xum1541 USB bridge is the weak link.

## Open items

`OPEN.md` is local to the maintainer's machine and not in git (since 2026-12-08); references to it in
the code and docs point there. The public backlog is README.md "Planned and to-do".

@OPEN.md
