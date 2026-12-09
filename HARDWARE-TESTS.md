# Hardware test coverage

What has been run against real drives, on which drive, when and with what result. The offline suite (`tests/`)
covers logic; only these runs prove IEC behaviour. Update a cell whenever a hardware test runs, and mark cells
**stale** when the code behind an operation changes substantially (the result then says nothing about the current
code).

Cells: date (day-first is for chat; ISO here), ✓ worked, ✗ failed, ◐ worked with a caveat, — not run. Details and
timings below the table; tool quirks live in `opencbm-tools.md`, drive incidents in `CLAUDE.md`.

## Strategy (draft, 2026-11-26)

- **One drive on the bus, always** (Antti, 2026-11-26: "we should not test on a throttled bus"). A second device
  makes `d64copy` ~75 % slower (opencbm-tools.md) and may cause stalls; Diskmasher advises users the same way.
  Pinning down the bottleneck (xum1541 firmware, opencbm's macOS port, `auto` transfer choice) isn't ours to fix;
  report it upstream some day.
- **Give Antti feedback while tests run:** say what a run will do and in what order before starting it (he only hears
  the drive), and suggest `tail -f ~/Library/Logs/diskmasher.log` in another tab for a live view of every command.
- **Before any test that writes, list the disk on its own** and confirm it's the agreed test disk.
- **Worn, reused disks first** (what users have); a mint disk as the reference when a result might be the disk.
- **Default test disk image:** `~/tmp/diskname_backup.d64` (Antti, 2026-11-26): DISKNAME, ID 01, 13 files
  (PRG, SEQ, USR, 14 blocks free), read from the test disk on 2026-11-26. Write it to a test disk to start from a
  known state. It also holds a cross-link (NOTES and USERDATA share 2/0), useful for testing cross-link detection.
  Local only: the files aren't ours to publish.
- **Unattended long runs** while Antti is away (his offer): one drive, one test disk, a script that loops read-only
  full reads (and, on a sacrificial disk, write/read-back cycles), each with a no-progress watchdog, logging
  drive, uptime, duration, stalls and retries; a summary table at the end. Read-only loops can run on any disk.
- **Minimise cable changes** (Antti, 2026-11-26: new-stock 6-pin DIN cables have flimsy connectors): batch all the
  tests planned for a drive into one session on the bus, swap disks rather than drives where that answers the
  question, and plan the order of drives ahead.
- **Swap one thing at a time** when hunting a fault: the disk between drives, the drive on a unit (DIP switches),
  the devices on the bus. Two of each kind make the comparison.
- **Update the matrix** after every hardware test, and mark cells stale when the code behind them changes.
- **Name the version** a run used (Help → About, or the log's `--- Diskmasher … started` line), from 2026-12-01 on.
- **Next candidates:** drive 9 alone over a long run (does it still stall?); Erase and Make first on the
  1541; the VIC-1541 (ROM via a dump compared with VICE's ROM files); the 1570s and 1541-IIs; SD2IEC.

## Drives

| Short | Drive | Unit | Notes |
|---|---|---|---|
| 1541 | plain 1541, light beige | 8 | opencbm detects "1540 or 1541"; head knocks (no track-0 sensor) |
| 1571a | 1571 | 8 | 74 episode and writes failing after `d64copy` (2026-11-25); runs hot |
| 1571b | 1571 | 9 | power LED went dark during a read (2026-11-26) |
| 1570 | 1570 (×2) | 8 (hard-wired) | not yet tested |
| 1541-II | 1541-II (×2) | 8 | not yet tested |
| VIC-1541 | VIC-1541 (black front, no lever) | 8 | detects as "1540 or 1541", `73,CBM DOS V2.6 1541`; ROM: lower chip = `325302-01`, upper = a `901229` revision 2 bytes off VICE's `-05` (`$FEE6` `$00`/`$3E`, `$FFE0` `$E8`/`$AA`; two identical downloads; dump kept locally only) |
| SD2IEC | several forms | — | not yet tested |

## Matrix

| Operation | 1541 | 1571a | 1571b | VIC-1541 |
|---|---|---|---|---|
| Detect | ✓ 2026-11-26 | ✓ | ✓ | ✓ 2026-11-26 |
| Directory read | ✓ 2026-11-26 | ✓ 2026-11-25 | ✓ 2026-11-25 | — |
| 74 head recovery (bump, seek 18, `I`) | ◐ 2026-11-26 (ran with no disk in: knocked, 21) | — | ✓ 2026-11-25 | — |
| Disk check (tracks 18 + 36) | ✓ 2026-11-26 | — | ◐ 2026-11-25 (intermittent 30 s hang) | ◐ 2026-11-26 (track 36 hung 30 s once, alone on the bus) |
| Read disk to image (35 tracks) | ◐ 2026-11-26 (one misread, 13/5) | ✓ 2026-11-25 | ◐ 2026-11-26 (2 of 5 reads stalled early, at tracks 5 and 2) | ✓ 2026-11-26 (83 s, identical) |
| Write image, no format | ✓ 2026-11-26 | ✓ 2026-11-25 | ✓ 2026-11-26 (189 s) | ◐ 2026-11-26 (102 s clean; later one slowed to ~6× and was stopped) |
| Write image with pre-format | — | — | ✓ 2026-11-26 (format 17 s) | — |
| Read files (`cbmread`, PRG/SEQ/USR) | ✓ 2026-11-26 | — | ✓ 2026-11-25 | — |
| Write files (`cbmwrite`) | ✓ 2026-12-01 (`tools/hw_smoke.py`: PRG/SEQ/USR, a 17-char local name kept USR via `-f`); ✗ 2026-11-26 after a scratch without reset (74) | ✗ 2026-11-25 after `d64copy` without reset (74) | ✓ 2026-11-25 | — |
| Scratch, full disk (`S:*`) | ✓ 2026-11-26 (count right, 189 s) | — | ◐ 2026-11-26 (count unreliable) | — |
| Rename / Copy (drive's R and C) | ✓ 2026-12-01 (with the app's reset after each, the next write worked; `hw_smoke.py`); ◐ 2026-11-26 (next writes 71 until a reset, as on the 1571) | — | ◐ 2026-11-26 (next writes 71 until a reset) | — |
| Make first | ✓ 2026-11-26 (11.4 s, `LOAD"*"` checked) | — | ✓ 2026-11-26 (shared engine, 12 s) | ✓ 2026-11-26 (13 s) |
| Sort (directory only) | ✓ 2026-11-26 | — | ✓ 2026-11-26 (12 s) | ✓ 2026-11-26 (13.4 s) |
| Restore a directory backup | ✓ 2026-11-26 | — | ✓ 2026-11-26 (8.1 s) | — |
| FB-ify (incl. replacing an FB) | ✓ 2026-11-26 | — | ✓ 2026-11-26 after a fix (replace got 74: head left on track 36) | ✓ 2026-11-26 (`LOAD"*"` checked) |
| Sort + FB + full image | ✓ 2026-11-26 | — | — | — |
| Rebuild (with format) | ✓ 2026-11-26 | — | ◐ 2026-11-26 (disk rebuilt right; the read-back stalled at track 2) | ✗ 2026-11-26 (write after the format: header not found on track 1, head banging) |
| Erase | ✓ 2026-11-26 (whole disk, 29 s; native 1541 ROM) | — | ✓ 2026-11-25 (write protect honoured) | — |
| Format (Disk → Format) | ✓ 2026-11-26 (`cbmforng`, 18 s, after Erase) | — | ✓ 2026-11-25 | — |
| Check health (read only, 40 tracks) | ✓ 2026-12-01 (Antti; ~6 min) | — | — | — |
| Check health with erase + format (35 / 40 tracks) | ✓ 2026-12-01 (Antti) | — | — | — |
| Check health on a leftover 40-track format (home before 37–40) | ✓ 2026-12-01 (Antti; IDs `40` under `35`, 37–40 read 17/17 each) | — | — | — |
| Cross-link report (Read to image) and Rebuild separating them | ✓ 2026-12-01 (Antti, 0.1.29935838; `crosslink_test.d64`: report right, No left the disk alone, Yes separated, files identical) | — | — | — |
| Rebuild: data outside the files (asks, default No), a file listed twice kept as one | ✓ 2026-12-01 (Antti, 0.1.29935894; `crosslink_test2.d64`: No left the disk alone, Yes rebuilt; every file's data identical, CLEAN and SAME still one chain, 18/10 blank) | — | — | — |
| Undo Sort / FB-ify (and refusals) | ✓ 2026-12-01 (Antti, 0.1.29935954–29935965: FB-ify undone, second undo refused, Sort undo refused after a new file, done after scratching it) | — | — | — |
| Rename disk | ✓ 2026-12-01 (Antti, 0.1.29935971) | — | — | — |
| Cancel during a health check | ✓ 2026-12-01 (at track 11; "Cancelled after N tracks" added afterwards, 48a3ab5) | — | — | — |
| Check health, save what was read | ✓ 2026-12-01 (0.1.29936008: 175531-byte image, error table all OK, 6 files) | — | — | — |
| Cancel during a disk check | ✓ 2026-11-26 | — | — | — |
| Cancel during an image read | ✓ 2026-12-01 (at track 10: SIGTERM → bus OK in 4 s, partial kept as `-incomplete.d64`) | ✓ 2026-11-25 (a 1571; unit not recorded) | | — |
| UI walk-through, Sort and FB-ify dialogs | ✓ 2026-11-26 (Antti) | — | — | — |

## Details

- **2026-11-26, 1541:** directory-only Sort 13.5 s; a full re-read afterwards was identical to the image from before
  except 18/1 and 18/4 (one checksum misread of 13/5, clean on two re-reads; MANNERHEIM read back
  byte-identical). Directory backup restore 9.9 s. FB-ify (C64) 27 s, `LOAD"*"` (`cbmread 8 '*'`) gave `fb64`
  byte-identical. Sort + C16/Plus4 FB replacing the old FB + full image 136 s (image 77 s), `LOAD"*"` gave
  `fb16`. Rebuild with format 301 s, every sector read back identical; it separated a cross-linked pair (NOTES
  and USERDATA shared 2/0). Write image without format 95 s.
- **2026-11-26, 1571b:** pre-format (`cbmforng`) 17 s, then Write image 189 s, about twice the 1541's time.
- **2026-11-25, 1571b:** Make first moved a file from the middle and one from the second directory sector to the
  top; `LOAD"*"` delivered it. Erase honoured write protect (opaque tape; clear tape doesn't block the optical
  sensor).
- **2026-11-26, 1571b (evening):** the disk check leaves the head on track 36; on a 35-track disk the DOS then
  answers 74 to plain DOS commands after a reset, so FB-ify's scratch of an old FB failed until it recovered the
  head first (fixed; the 1541 run had passed only because a full image read came between). Two `d64copy` reads
  stalled early (track 5 at 19:56, with the power LED dark for a while; track 2 at 20:13, the motor running and no
  stepping); a full read in between and one after both ran clean in 86–92 s. Rebuild's write was verified by a
  separate full read afterwards: all 13 files identical in type, name, data and order. Make first 12 s, Sort 12 s,
  FB-ify (C16/Plus4) 44 s, FB-ify (C64, replacing) 48 s, `LOAD"*"` gave `fb64`, restore 8.1 s.
- **2026-11-26, round 1 (bus):** same two disks, swapped between the 1541 and drive 9: full reads 158 s (1541) and
  92 s (1571) with both drives on the bus, 87 s and 52 s with the drive alone; no stalls in 9 reads. Timings
  above from before ~19:54 were with the 1541 alone; from then until 20:50 with both drives on the bus.
- **2026-11-26, 1541 alone on the bus (late evening):** Make first 11.4 s, `LOAD"*"` gave RELOADED byte-identical.
  Copy and Rename each worked, but the next `cbmwrite` ended with `71,DIR ERROR` and left an entry the BAM didn't
  count; after a reset writes worked (opencbm-tools.md). Erase of tracks 1–40: 29 s; afterwards track 18 was
  unreadable and the directory answered 74, as for a never-formatted disk; `cbmforng` then formatted it in 18 s
  (DISKNAME, 01, 664 blocks free).
- **2026-11-26, VIC-1541 alone on the bus (21:40–22:08):** ROM: see Drives. Write image 102 s and read 83 s,
  byte-identical; Make first 13 s, Sort 13.4 s, FB-ify 73 s (30 s of it a track-36 hang in the disk check, so
  that hang isn't a two-device effect), `LOAD"*"` gave `fb64`. Rebuild: read and `cbmforng` (14.9 s) fine, then
  the image write found no header on track 1 (write errors code 2 on every sector, constant head banging) and was
  stopped after 7 min; minutes later the disk read cleanly (tracks 1, 10, 18, 30 in full, 664 blocks free). A
  plain write after that crawled (622/683 blocks in 10 min, ~6× slower than at 21:42); Claude stopped it, taking
  it for a hang (it was progressing). The drive got worse the longer it worked: suspect heat or a dirty head,
  unproven. Next: cool down, maybe clean the head, then a read-only full read.
- **2026-11-26, VIC-1541 after reseating a loose IEC cable (22:20–22:43):** a full read ran at normal speed with
  12 checksum errors on track 1 (where the failing writes had worked); a write onto its own `cbmforng` format
  failed again on track 1 (header not found, banging); after a DOS `N:` format (79 s) a write ran without errors
  but at ~4× slower until stopped at track 20. `cbmforng` had measured 297.3 RPM. Parked (OPEN.md).
- **2026-11-26/27, 1541 alone on the bus, long run (23:39–00:21):** 30 read-only full reads of a healthy disk in a
  row, each with a 45 s no-progress watchdog: 30 × OK, 683/683, 82–83 s each, no stall, all 30 images
  byte-identical (one SHA-1). The first unattended-style run; supports "two drives on the bus" as the cause of the
  stalls seen earlier (drive 9 alone remains to be run).
- **2026-11-30, 1541 alone, first disk health check prototype (22:16–22:40):** a scratch script (not in the app)
  on a sacrificial disk (`36TRACKOK`): a baseline read, then five patterns (`$00`, `$FF`, `$55`, `$AA`, seeded
  random) each written to all 683 sectors with `d64copy` and read back twice with `d64copy -r 0 -E always`
  (no retries, per-sector error map), every byte compared; a final `cbmforng`. All 11 reads: 683/683, error code 1
  on every sector, data identical; writes 103 s, reads 81–83 s, 24 min in all. A healthy disk gives a clean
  sheet, as it should; a worn disk is the real test. The final format gave ID `2A` (the old ID was `36`: Claude
  read the listing's DOS type `2A` as the ID).
- **2026-11-30, 1541 alone, a troubled disk (22:42–23:06):** one of ten new-old-stock disks (the other nine fine),
  perhaps damaged by Antti's earlier opencbm scripting. As found: listing garbage ("20300 blocks free"); tracks
  1–18 readable but all `$00` (only a SpeedDOS-style 40-track BAM at 18/0 `$C0–$D3`), 18/17 a checksum error,
  tracks 19–35 no sync at all. A full `d64copy -r 0` read hung after track 17 and left the drive answering
  nothing (`status` 170) until a power cycle; read one track at a time (`tools/trackread.py`, 30 s watchdog,
  reset per track) the same disk gave no hang: no-sync tracks give up in 5–7 s. Two sectors on track 17 failed in
  the full read and read fine track by track (marginal). After Erase 1–40 (29 s) and `cbmforng` (21 s; 15–18 s
  on healthy disks): tracks 1–18 all OK, and every track 19–35 has 1–2 bad sectors (21 in all: mostly code 5,
  data checksum, some code 3, no sync); the sector numbers differ per track. Tracks with a no-sync sector took
  ~29 s; tracks 25 and 26 hung after their errors, the drive recovered with a reset. Suspected: a defect running
  across the inner half of the surface (one hit per track), not wear and not the drive (the disk before passed
  every pattern on the same drive); unproven.
  After Antti cleaned a fingerprint-like mark on the inner half with isopropanol (couldn't remove it fully): the
  old format read back with the very same 21 bad sectors (repeatable); then Erase, `cbmforng` (18 s) and a track
  read gave 6 bad sectors (22/14 no sync; 23/10, 27/13, 34/4, 35/0 checksum; 33/8 code 4, data block not
  found), none at the earlier sector numbers (a new format places sectors anew, so that says little), track 27
  hung once. Better, not usable: still only tracks 19–35, so the mark is the likely cause.
- **2026-11-30/12-01, 1541 alone, a flippy's side marked bad by Antti (`CORRUPT-DONTUSE`, nothing visible on it,
  23:32–00:08):** a track read as found: 683/683 OK; Erase 1–40 (29 s), `cbmforng` (18 s), track read: 683/683
  OK; then `tools/health.py`: baseline and all five patterns, each read back twice, every sector OK and
  identical (writes 102 s, reads 82–84 s); final format 15 s. Whatever made it "bad" doesn't show in this drive
  today: maybe another drive's alignment, a fault since fixed, or a weakness these tests can't see.
- **2026-12-01, 1541, Antti with the app's Check health (00:16–01:06):** on the flippy's side, checks with and
  without erase + format, and with a 40-track format: all OK. Then Disk → Format with no head bump (`-n`), right
  after a check had left the head on track 18: rattling and metal dinging, 24 s; the next check found 5 bad
  sectors (last sector of tracks 24–30, three tracks hung) and the old 40-track format still on track 18
  (opencbm-tools.md, cbmforng `-n`). Not the disk: `-n` removed from the Format dialog.
- **2026-12-01, 1541, Antti with the fixed build (01:12–01:27):** Check health with erase + 40-track format:
  restored and healthy, no rattling. Then Format (35 tracks, Demagnetize, ID `36`) and a check: tracks 1–35 OK,
  36/38/40 OK, 37/39 `29, DISK ID MISMATCH,18,00`: the old 40-track format (ID `40`) left on 36–40 and the ID the
  drive learns after a reset (opencbm-tools.md); reproduced by hand, and track 37 read 17/17 on its own. The
  check now homes the head before each read beyond 36 and reports such tracks as a leftover format.
  With that build (01:36–): erase + 40-track format + check, all OK; erase + 35-track format + check, all OK.
  Then (02:04–02:19) erase + 40-track format (ID `40`) + check, a plain 35-track Format (ID `35`) over it, and a
  check: tracks 1–40 all read, `I` before each of 37–40, no ID errors.
- **2026-12-01, 1541, `tools/hw_smoke.py` (0.1.29935975, 23:13–23:17, 273 s):** format, writes of PRG/SEQ/USR
  (one from a 17-character local name: USR, so the `-f` fix holds), read-backs identical, the drive's C and R each
  followed by a write after a reset (no 71), scratch (count 01), Sort and Undo, FB-ify and Undo (FB scratched,
  order back), Rename disk, a full read: 683/683, analysis clean (no cross-links, BAM consistent, no data
  outside the files), every file's data intact, BAM free count = listing (646). 23 of 23 passed.
- **2026-12-01/02, 1541 alone, write/read-back long run (23:58–00:29, 0.1.29936033):** 10 rounds on a
  sacrificial disk, alternating two images (`diskname_backup.d64`, `crosslink_test2.d64`) so every round changes
  the disk: `write_image_to_disk` then `read_disk_to_file`, all 683 sectors compared. 10 × OK, writes 102 s, reads
  82–84 s, 0 differing sectors, no stalls. With the 30 reads of 2026-11-26/27, the 1541 alone has shown no stall in
  40 full transfers.
- **2026-12-02, 1541 alone, four of Antti's old flippies, the sides marked "bad" (00:46–01:39, 0.1.29936033):**
  each side erased (1–40, 29 s), formatted for 40 tracks (`cbmforng -x`, 21 s) and health-checked (40 tracks,
  ~6 min). Disk 1 (good side: a Lykia game disk; bad side: garbage directory, chain to track 75): all 768 sectors
  OK. Disk 2 (good side `36TRACKOK`; bad side `CORRUPT-DONTUSE`): all 768 OK. Disk 3 (good side `36TRACKOK`; bad
  side `FE`): track 1 sector 7 no sync, track 2 sector 3 checksum (read hung, reset recovered); Antti found a
  sub-millimetre scratch with dirt near the rim and cleaned it (isopropanol); a second round: track 1 sectors
  9 + 10, track 2 sector 6, the rest OK. So a fixed defect on the outermost tracks, which cleaning didn't
  help (a scratch, not dirt). Disk 4 (good side: Lykia again; bad side `36TRACKOK`): all 768 OK. Three of four
  "bad" sides were sound; Antti suspects old `cbmforng -n` formats
  (opencbm-tools.md) behind some of the marks.
- **2026-12-02 evening, 1541 alone, empty drive and the TROUBLE disk (fingerprint mark), Salvage (0.1.29936033+changes):**
  - Empty drive: `cbmctrl dir` gives `74,DRIVE NOT READY`; after `I`, status `21,READ ERROR,18,00`. Every
    one-track `d64copy` read ended after 4.4 s with `[Fatal] 21,READ ERROR,18,00`, whatever track was asked.
    `cbmforng` exited 0 with `00, OK,00,00` (no format). Erase reported write protect twice, once ran through.
  - Disk prepared by Claude: `cbmforng` (24 s, `SALVTEST,ST`), then a known-content image (every sector its
    own track/sector and a pattern): the write crawled and was stopped after 400 s at 655/683 (track 34).
  - Job-based Salvage (first version, seek `$B0` + read `$80` per sector, once): 613 sectors right, but every
    header with a bad checksum cost its job (27): all of track 26 and four more lost. An earlier run on the
    same disk (all-zero content then) failed every job from 14/1 on, instantly; cause not found.
  - `d64copy` with retries (109 s, 664 blocks copied): 629 right; read all of track 26.
  - Salvage with drive-side code (`drive/salv.s`, headers found by track/sector only, data block read raw,
    up to 5 tries; ~1 s a sector, 13 min): 631 right, all header-damaged sectors back; 29/4 right where
    `d64copy` had a checksum error. Two bugs, both fixed and re-tested on tracks 34–35 (57 s): a 20 ms sync
    wait (the ROM's `$F556`) failed every sector after a long sync-free stretch on track 34 (now our own 0.7 s
    wait), and a garbled block matched its checksum by chance on the fifth try (35/0; OK now also needs valid
    GCR). After the fixes: equal to `d64copy` on every sector, plus 29/4.
  - Checksum-failed sectors (16): each is right up to some byte and wrong from there to the end, at the same
    byte in all three methods and every try (18/9 at 186, 29/5 at 9): a fixed defect, which retries and
    voting can't help. One per track on 18–33, as found on 2026-11-30. Raw captures kept in
    `~/Library/Application Support/Diskmasher/salvage-raw/`.
  - The drive's ROM read off it (35 s): identical to VICE's `dos1541-325302-01+901229-05`.
  - Full run after the fixes (1541, 14 min): 635 right, 17 kept, 1 lost (34/4); equal to `d64copy` except 29/4
    (better) and two kept sectors whose good start differs by two bytes.
  - The same disk on drive 8 = a 1571 (1541 mode via `U0>M0`, ROM check passed; 16 min 18 s): 634 right, 18 kept,
    4 lost; 17 sectors differ from the 1541's run: 18/9 read right on the 1571 (three identical failures on the
    1541), 29/4 and 33/8 right only on the 1541, and most kept sectors break at another byte (30/1 at 52 vs 73).
    So a "fixed" defect reads differently in another drive: merging passes from several drives pays.
  - The flippy's good side (formatted REUSE by the 1541, Test for reuse healthy, 2026-12-02 23:45) in the first
    1571 (device 8): after three of four insertions neither the DOS (`74`, then `21,READ ERROR,18,00`) nor
    salv.s (no sync in 0.7 s on track 18) found anything; once it came right by itself and a full salvage read
    683/683 (11 min 42 s). The SALVTEST side read fine in the same drive in between. The second 1571 (device 9)
    read the good side at once after three of three insertions. Looks like the first 1571 not turning or gripping
    this side properly (a guess; not heard).
  - Erase 1–40 on the second 1571 from the shell (1541 mode, ROM check by sums passed): 22 s. The DOS then
    answered `21,READ ERROR,82,01` (track 82 on a 1541-format disk: not understood).
- **2026-12-03, 1541, the write-protect sensor and the disk-change flag (01:00–02:15):** `$1C00` bit 4 read with
  `cbmctrl download`, disk moved by hand step by step. Write-enabled disk: out 1, barely in 1, half-way 0, at the
  spring 0, in unlatched 1, latched 1 (removal the same in reverse). Write-protected disk (opaque construction tape and
  black marker; its old tab let light through): out 1, barely in 0, half-way 0, at the spring 0, in 0. So every
  insertion and removal passes 0; empty and a seated write-enabled disk both read 1 (the SAMS CD4 folder p.17 agrees);
  the lever makes no difference. `$1C` latched every change and a directory listing cleared it. After a reset the
  DOS reports a change by itself (the first dialog after Write image's closing reset). Disk change detection built on
  this and tested by Antti: out → dialog, Escape reads nothing, Space/Enter list, no dialog after Write image.
- **2026-12-03, 1541, hand tests of disk change detection (02:20–02:50):** a write-protected disk (opaque tape):
  dialog on removal, Space listed it; Make first refused (`26`), directory unchanged, but a directory backup was
  saved first (OPEN.md); Erase refused. A quick swap: one dialog, the right disk listed. Escape, then a swap: no
  second dialog, Refresh listed. Power cycle: dialog, listed. The disk pulled out twice during Read image:
  `d64copy`'s retries rode it out (682/683, only 11/20 lost), the app didn't notice (OPEN.md).
- **2026-12-03 evening, 1541, the flippy's good side (DISKNAME):** two bad sectors per check on tracks 10–11, one per
  track, moving to other sector numbers after each Write image with pre-format (a format lays the headers anew, so a
  fixed spot falls under another sector). Dirt on the surface; after cleaning, all 683 read on the first try. Write
  image ended twice with `29 DISK ID MISMATCH` on every listing until a reinsert; the same format + write from the
  shell, without the app, listed fine. The drive's RAM showed why: after a reset the DOS's ID (`$12/$13`) is `00 00`,
  learnt from the BAM at the next command because the reset sets WPSW; the app's disk-change poll cleared WPSW after
  its own resets, so the DOS never re-read the BAM. Fixed: the poll now ignores that flag instead. Seen fixed in
  the app (ae90442, 20:41): Write image, then the directory listed at once, no dialog.
- **2026-12-08, 1541, the xum1541 unplugged with the app idle (65aa7db):** three failed reads in 3 s, one "watch
  paused" line, then nothing; the dot grey. Plugged back, Drive → Reset listed DISKNAME, dot green.
- **2026-12-08, 1541, the flippy's good side, hand tests of the format texts and checks (65aa7db):** Write image
  with Pre-format (`diskname_backup.d64`): "…with 35 tracks…", the after-format check listed the empty DISKNAME,
  683/683, listed at once. Rebuild with format: asked about the image's NOTES/USERDATA cross-link at 2/0 (the
  dialog said the same thing twice; fixed after), format, check, write 683/683, read-back 683/683, 13 blocks free (one
  block more for the separate copy). Disk → Format… HANDTEST,01: title and status say 35 tracks. Test for reuse
  HANDTEST,01: erase 1–40 in 25 s, the new texts, healthy, 36–40 unformatted. The side is now HANDTEST, empty. Write
  image with Pre-format on an empty drive (lever open, dad2161): `cbmforng` stopped after track 1 and still exited 0
  (6.9 s); the after-format check got 74, one head recovery, 74 again: "Not formatted", nothing written.
  But HANDTEST put back brought no dialog: the reset's flag was ignored until a listing that never came. Fixed
  (c100237) and re-tested: refused write, the pane refreshed (plain 74, no head recovery), insertion → dialog → listed.
- **2026-12-08, 1541, Make first, Undo, the FB-ify buttons, long statuses (44e671e, e3c1e7c):** FB-ify/Sort
  buttons in the new order with C64 preselected; a long status cut to its first clause. Make first on a LYKIA
  test disk meant to be write-protected went through (its tab lets light through); Undo then said there was
  nothing to undo, because the pane took the listing's joined ID+DOS-type field (`2022`) as the ID: fixed in
  e3c1e7c, after which Undo restored the order. Make first on a LYKIA copy with opaque tape: refused, backup
  marked unused; Undo didn't offer it (it named the other copy's Undo instead: same name and ID, see OPEN.md).
- **2026-12-08, 1541, DISKNAME, the disk taken out during reads (uncommitted, then committed with these notes):**
  measured first in the shell: a reset sets the change flag `$1C`, `I` clears it (1.4 s), and every one-track
  `d64copy` (warp or `--no-warp`) sets it again with the disk untouched and the ID kept, so the flag is useless
  around `d64copy`; but after a reset, `d64copy` leaves the disk ID in `$12/$13` (its DOS read of track 18).
  Check health, disk pulled at track 10 and left out: track 11's read failed at once (`21,READ ERROR,18,00`,
  4.4 s), stopped with "the disk was taken out", 0 bad sectors on 10 tracks. Salvage, pulled at track 5 and left
  out: stopped after track 6 (20/21 read). Again, put straight back in: stopped after track 6 too (10/21 read, the
  latch caught it). Afterwards the stopped track's wording was changed (no "no answer" line in the health check;
  Salvage names the track as taken out), not yet seen on screen.
- **2026-12-08, 1541, DISKNAME, the package split seen running (edacfdb):** start (detect, listing), Help → About
  (0.1.29946103), the left pane (folders, a .d64 selected), Check health's dialog opened and cancelled, Drive → Reset:
  all as before.
- **2026-12-09, 1541, DISKNAME, the operations as mixins (7b51f4a):** a file read into a folder on the left, Check
  health started and cancelled, Sort and FB-ify dialogs opened and cancelled, Write image and Rebuild dialogs opened
  and cancelled: all as before. File → New image…: Filename `test.xyz`, a click on d64 made it `test.d64` (the
  NameError fixed in 10895e1 had stopped that).
- **2026-12-09, 1541, the raw error view (fbebfa4, seen on 7b51f4a):** DISKNAME taken out, the dialog's OK: "no
  readable disk", the dot yellow; a click on the status bar showed the raw `cbmctrl dir 8` 74 line, another click
  the status again. DISKNAME back in: listed, dot green, a click did nothing.
- **2026-12-09, 1541 (stock ROM), Salvage after the speeder-ROM question was added (66a580c):** started with no
  question and read; cancelled. The question itself not yet seen (needs a speeder ROM: OPEN.md). A flag read hung
  5 s at 00:21:20 and recovered at once, about when Antti plugged in a USB drive (RetroStash); unconfirmed.
- **2026-12-09, 1541, Salvage's per-file report on a disk with known damage (d37cd52):** SALVFILES, a test image
  built with c1541 (7 files: TINY, SMALL, MEDIUM on track 17; LARGE 17→16→15; HUGE 19–22; LAST on 15; NOTES SEQ
  15→14), written over DISKNAME's side with Write image (94.6 s), then track 15 alone erased with `erase_tracks([15])`
  from the shell (tracks 14 and 16 still read 21/21, 15 none). Salvage, 11 min 33 s: 662 of 683 sectors; files 4
  whole, LARGE partial 25 of 40, LAST and NOTES lost, exactly as predicted; the 4 whole files saved, byte-identical
  to the originals. The list's layout then reworked (grouped, problems first, `15/5` places; Antti), checked on
  this salvage's image, not yet in the app. The side is now SALVFILES with track 15 erased: tests only until formatted.
- **2026-12-09, 1541, SALVFILES, the track map in Salvage (1747be6, then 0d02cf8+b3a5f58):** one row per track, red
  `s` across track 15, counts aligned; the grouped file list and the new ending ("Saved the image … and the 4 whole
  files …" once, at the end). The second run with the row growing sector by sector: "looking good" (Antti).
- **2026-12-09, 1541, SALVFILES, quitting during an operation (073ca34):** idle, ⌘Q and the red button quit at
  once; during Check health both asked, No carried on; Quit anyway: once SIGTERM to the running `d64copy` (track
  9), reset, gone in 1 s; once between tracks, reset, gone in 2 s; SALVFILES listed after a restart, no replug.
  The "Quitting…" status was too brief to see. While Check health's options dialog is open (modal), macOS greys
  the red button and ⌘Q does nothing.
- **2026-12-09, no drive needed, the track map on demand and the app menu (faebccb, 02b836f, 2d80faf):** Track map
  for `salvfiles_salvage-3.d64` (track 15 all red `s`; 4 whole, 1 partial, 2 lost), `salvtest_salvage-5.d64`, and
  greyed with the note for `diskname_original.d64`; the window grows around its centre. The menu bar says
  Diskmasher, About and Quit too; Reset Window and Preferences, quitting, restarting and "Don't show again" all
  as expected (Antti: "this is fantastic").

## Hand tests waiting (changed, not yet seen on screen)

Tick each with the date and version when seen; delete the line once it's in a dated entry above.

