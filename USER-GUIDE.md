# Diskmasher user guide

> **This guide follows the `main` branch, the current release.** Help → Diskmasher Help always opens this
> version, so if your copy of Diskmasher is older, some of what's described here may not be in it yet. Help →
> About shows which version you have; `git pull` in your clone brings it up to date.

Diskmasher moves software between your Mac and real Commodore floppy disks, through an xum1541 USB adapter and a
1541, 1570 or 1571 drive. This guide covers every feature: what it does, how to use it, and what its checks and
messages mean. For installation requirements, see [README.md](README.md).

## Contents

- [Before you start](#before-you-start)
- [The window](#the-window)
- [Choosing a drive](#choosing-a-drive)
- [Files: write, read, scratch, rename, copy, make first](#files-write-read-scratch-rename-copy-make-first)
- [Whole disks: images, format, erase, health](#whole-disks-images-format-erase-health)
- [Rearranging a disk: Sort and FB-ify](#rearranging-a-disk-sort-and-fb-ify)
- [Local files and disk images](#local-files-and-disk-images)
- [Cancel, and when something goes wrong](#cancel-and-when-something-goes-wrong)
- [The disk check and 40-track disks](#the-disk-check-and-40-track-disks)
- [Where Diskmasher keeps things](#where-diskmasher-keeps-things)
- [Limits](#limits)

## Before you start

- Connect the xum1541 to the Mac and the drive to the xum1541, and switch the drive on.
- Start Diskmasher: `./diskmasher.py` in the project folder. Only one copy runs at a time.
- At start-up it looks for drives on the bus and lists the disk in the selected drive.
- The left pane opens at your home folder.
- **Use one drive on the bus at a time.** With a second drive connected, even an idle one, transfers took about
  75 % longer, and the only stalls seen in testing happened with two drives on the bus. Switch off and unplug the
  drives you're not using (a switched-off drive can still load the bus); after a change, use Drive → Detect. Diskmasher reminds you in the status bar when
  Detect finds more than one drive.
- **Only one program can use the xum1541 at a time.** While Diskmasher is working on the drive, command-line
  tools (`cbmctrl`, `d64copy`) fail with `LIBUSB_ERROR_ACCESS`, and the other way round.
- **Write protection:** the 1571 senses the write-protect notch with light. Clear tape lets the light through, so
  the drive treats the disk as writable. When you want to protect a disk, cover the notch with something opaque
  (black tape, foil, or a proper write-protect tab).

## The window

The window has two panes side by side.

- **Left: your Mac.** Folders, disk images (`.d64`, `.d71`, `.d81`) and Commodore files (`.prg`, `.seq`, `.usr`,
  `.t64`, `.tap`, `.crt`). Other files are not shown.
  - Above the list: the current folder, the **File** menu, **Refresh**, and **Write →**.
  - Below the list: how many folders and files there are, and what's selected. For a selected image that is the
    format and, with VICE installed, its free blocks; for files, their total size in blocks and kB.
- **Right: the disk in the drive.** The directory as the drive reports it.
  - Above the list: the drive number, the disk name and ID, and the menus **← Read**, **Drive**, **Disk** and
    **File**.
  - Below the list: file count and blocks free, and the size of the selection.

**Copying names:** ⌘C copies the selected names to the clipboard, one per line. In the left pane ⇧⌘C copies their
full paths instead. In the right pane both copy the names as shown.

**Type to select:** in the left pane, typing the start of a name selects the first folder or file that begins with
it, as in Finder; case is ignored, and a pause of a second starts over.

**Finding a file:** in the left pane, ⌘V looks for the file names on the clipboard in the current folder and selects
them; for a full path only its last part counts, and the folder doesn't change. ⇧⌘V follows a path: it opens the
folder of the path on the clipboard (from ⇧⌘C, or Finder's Copy as Pathname) and selects the item there. As with
copying, ⌘ is for names and ⇧⌘ for paths. Case is ignored if there's no exact match. Several lines select several
items. The status bar says what wasn't found, or
that a file is there but not listed because it isn't a Commodore file.
- **Status bar** (bottom): what the last operation did. The dot at its right end is green while the drive is
  idle, flashes red while it's working, and is grey when no drive answered the last scan (Detect, or the bus check
  after a Cancel). While it's red, the drive menus and **Write →** are greyed out: only
  one drive operation runs at a time. They come back when it's finished, including the directory refresh that
  follows. The left pane stays usable for browsing, except during operations that read from or write into its
  folder (writing files or an image, reading files or an image, Read to image, Sort, FB-ify): then it's greyed out
  until they finish.

Selecting: click selects one item, ⌘-click adds or removes items. Click an empty area below the list to clear the
selection. The divider between the panes can be dragged; window size and divider position are remembered.

## Choosing a drive

- **Drive → Detect** looks for drives on the bus (a second or two).
- The Drive menu then lists them, for example "Use drive 9: 1571". Choose one: every operation uses that drive
  until you choose another.
- The choice is remembered. If the remembered drive doesn't answer at start-up, the first drive found is used and
  the status bar says so.
- You can't switch drives while an operation window is open.
- **Drive → Reset** resets the bus and every drive on it, then looks for drives again and refreshes. Use it when
  a drive misbehaves: keeps spinning, answers `74,DRIVE NOT READY`, or seems stuck. If no drive answers
  afterwards, check the drives' power and the cable; if the xum1541 itself doesn't answer, replug its USB cable.
- **Drive → Refresh** reads the directory again. Commodore drives can't tell the computer that a disk was
  changed, so the right pane keeps showing the old disk until you refresh. Refresh after every disk change.
  With no disk in the drive (or the lever open) the header says **no readable disk** in place of the name and
  ID. A 1541 can't sense a disk, so an unformatted or badly damaged one says the same. **directory unreadable**
  means a disk is there but its directory track doesn't read. The status bar adds a note to what it
  already says (the bus and the drive model): "No disk in drive 8", or the drive's error.
- **Disk changes are noticed** on a 1541 or 1570: when a disk goes in or comes out, the header says "disk
  changed" and a dialog asks you to close the lever and press OK (Enter or Space also work) to read the directory.
  Escape reads nothing; Drive → Refresh does it later. Diskmasher never reads by itself after a change: with no disk
  in, the drive would only rattle its head. It can't tell a disk going in from one coming out, or sense the lever,
  so the read shows which it was.

## Files: write, read, scratch, rename, copy, make first

### Write files to the disk

1. Select one or more files in the left pane.
2. Click **Write →**.

Each file is written under its name without the extension, in lower case, up to 16 characters (`Game.prg` becomes
`game`). The right pane updates after every file. If a file can't be written, for example because a file of the
same name already exists (`63, FILE EXISTS`), the others still go, and the errors are listed at the end.

Selecting a disk image instead of files writes the whole image (see [Write an image](#write-an-image-to-a-disk)).
Images and files can't be written in one go.

### Read files from the disk

1. In the left pane, open the folder the files should go to.
2. Select one or more files in the right pane.
3. Open the **← Read** menu and choose **Read file(s)**.

Files arrive with an extension for their type (`.prg`, `.seq`, …). A read counts as successful only when the file
really arrived: the opencbm tools sometimes report success after a failed transfer, and Diskmasher checks for that.

### Scratch (delete) files

Select files in the right pane and choose **File → Scratch…**. You confirm the list first; Diskmasher waits for
the drive to finish each one before the next.

### Rename and copy files

Select one file in the right pane and choose **File → Rename…** or **File → Copy…**, then type the new name. The
drive does the work itself (its `R` and `C` commands), so nothing travels to the Mac.

- **Rename**, for example, to make room for a local file of the same name before writing it.
- **Copy** makes a second, identical file on the same disk: a spare in case the original gets damaged. Only
  closed PRG, SEQ and USR files can be copied, and there must be room for it. The drive copies on its own, so
  there's no Cancel; a long file takes a while.
- The new name: up to 16 characters, not already on the disk, and none of `, " : = * ?`. Letters are stored as
  capitals, as typed on a C64.
- Names with graphics characters (shown in lowercase in the listing) can't be renamed, copied or scratched:
  they can't be typed into a drive command reliably.

### Make a file load with `LOAD"*"`

`LOAD"*",8` (or `,8,1`) loads the first file in the directory, after the drive has been reset or switched on.
**File → Make first (LOAD"*")…** moves the selected program to the top, so it loads that way. The other files keep
their order.

1. Select one PRG file in the right pane.
2. Choose **File → Make first (LOAD"*")…** and confirm.

How it works, and how it keeps the disk safe:

- Only the directory (on track 18) is rewritten. File contents and the block allocation map (BAM) are not touched.
- Before writing, Diskmasher reads the directory from the disk and checks that it matches the list on screen. If
  the disk was swapped, it stops without changing anything.
- The original directory is saved to a backup file first (see
  [Where Diskmasher keeps things](#where-diskmasher-keeps-things)), and what was written is read back and compared.
- Cancel works until the writing starts; then it is switched off, so the directory is never left half rewritten.
- Only a properly closed PRG can be chosen (a locked one, shown as `prg<`, is fine). SEQ, USR, REL and unclosed
  (`*prg`) files are refused, because `LOAD` loads programs.

To have the other files sorted as well, run [Sort](#sort) first, then Make first.

## Whole disks: images, format, erase, health

### Write an image to a disk

1. Select one `.d64`, `.d71` or `.d81` image in the left pane.
2. Click **Write →**.
3. In the dialog, decide on **Pre-format disk** ("Format disk before writing"). Writing an image needs a formatted
   disk; tick this for a new or erased disk. The disk is formatted with the image's own name and ID, as the
   original was (the write replaces the name anyway, but the ID is also in every sector's header, which only a
   format writes). An image whose name or ID has characters the formatter can't reproduce gets `DISK` and `01`.
4. Click **Write**, and confirm. A window shows the progress.

**Writing an image overwrites everything on the disk**, every sector, whatever it held. The dialog names the disk
it will overwrite (as last listed in the right pane: refresh after swapping disks) and asks once more before
starting. A write-protected disk is refused.

Details:

- A `.d71` needs a 1571. A 40-track `.d64` needs a disk formatted for 40 tracks: pre-format is ticked for it by
  default. If you untick it, Diskmasher first checks that the disk in the drive has a sound track 36, and refuses
  if it doesn't (see [The disk check](#the-disk-check-and-40-track-disks)).
- The write counts as successful only if every block was written. If the disk turns out to be unformatted, the
  message suggests writing again with Pre-format ticked.

### Read a disk to an image

1. In the left pane, open the folder the image should go to.
2. Open the **← Read** menu and choose **Read image**.
3. Diskmasher first checks the disk (a few seconds; a spinner and a seconds counter show it's working). The
   result decides between 35 and 40 tracks and is explained in the dialog.
4. Check the file name, the 40-track box and **Retries** (how often a bad sector is tried again), then click
   **Read image**.

A full read takes about a minute. Afterwards the window lists what's in the image: its files, sectors that couldn't
be read (they are marked inside the image, in its error table), any data on tracks 36–40 that belongs to no
file, cross-linked files, files listed twice, sectors in use that the BAM marks free, and data outside the files
(see [Rebuild](#rebuild)). If fewer blocks were read than the disk holds, it says how many are missing.

If the read is cancelled or fails, what was read is kept under a name ending in `-incomplete.d64`, never under the
name you chose, so a partial image is never mistaken for a good one. A failing disk may not read a second time, so
even a partial copy can be worth keeping.

A double-sided disk (1571) is refused: reading `.d71` images isn't supported yet.

### Salvage a failing disk

**← Read → Salvage image (last resort)…** is for a disk that won't read normally, for example when Read image
gives up or the directory track is dead. It uses drive-side code, a small routine of Diskmasher's own: for each sector it
looks for the sector's header by its track and sector number only, and reads the data block that follows without
the drive's checks. So a damaged header no longer hides an intact sector behind it, a dead directory track doesn't
stop anything, and the Mac sees exactly what the drive read. Nothing is written to the disk. About 15 minutes.

- **While it runs** the window draws a map, one row per track and one character per sector as each is read: `.`
  for a sector that read, and in red what went wrong: `h` no header, `s` no sync, `d` no data block, `c` wrong
  checksum, `k` wrong header checksum, `i` wrong disk ID, `x` anything else. The legend is at the top.
- It saves `<name>_salvage.d64` in the left pane's folder, with an error table marking what didn't read. The
  map can be seen again later: double-click the image in the left pane and click **Track map**.
- **Which files survived:** after a complete run, the report follows the directory and every file's chain
  through what was read, and lists the files grouped as **lost** (the first block didn't read), **partial** (read
  up to a block that didn't, with where it broke, e.g. `15/0: no sync`), **doubtful** (every block there, some
  kept with a wrong checksum) and **whole**. The whole PRG, SEQ and USR files are saved as ordinary files in
  `<name>_salvage-files/` next to the image, ready to use. After a Cancel there's no file report: the tracks not
  yet read would look like losses.
- **If the disk is taken out** during the salvage (1541 and 1570), it stops at that track and says so; that
  track's sectors are counted as not read.
- A sector that doesn't read is tried again, up to nine times. When three reads in a row fail in exactly the
  same way, the damage is fixed and further tries stop.
- A sector that was found but failed its checksum on every try is **kept** and marked (code 5,
  `23, READ ERROR`). Such a sector is usually right up to some point and wrong from there on. With several
  tries, the bytes most of them agree on are kept. The report counts these sectors apart.
- The raw reads of every sector that didn't read cleanly are saved for later analysis, in
  `~/Library/Application Support/Diskmasher/salvage-raw/`.
- **Drive ROM:** works with 1541, 1570 and 1571 drives. Before running its routine, Diskmasher checks the drive's
  ROM. A stock Commodore ROM runs without a question. A speeder ROM (JiffyDOS, DolphinDOS, SpeedDOS and the like)
  changes code the routine works with, so Diskmasher asks first (**No** is the default): it hasn't been tested
  with one. A ROM it doesn't recognise at all is refused.
- Don't expect files to load from the image if the directory or a file's chain was lost: what you get is the
  sectors, for whatever can be pieced together from them.

### Format a disk

**Disk → Format…** formats the disk in the drive. Everything on it is lost.

- **Tool:** `cbmforng` (default) or `cbmformat`.
- **Name and ID:** the disk name (up to 16 characters) and the disk ID: any two characters, letters or digits, not
  a comma. The ID is shown next to the name in the directory and is useful for telling disks apart; giving each
  disk its own ID is a good habit. Format checks both before it starts: no comma or `"`, and only characters
  the drive can store as typed.
- **Options:**
  - **40-track extended (-x):** format tracks 36–40 too.
  - **Demagnetize first (-c):** clear each track before formatting. Recommended for disks used elsewhere before.
    This works on the tracks being formatted only, so it doesn't remove an old 40-track format; use Erase for that.
  - **Verify after write (-v):** read back each track.
  - **Original fill pattern (-o):** fill sectors the way Commodore's own format does, instead of with zeroes.
  - **Show drive status (-s)**, and **Progress indicator (-p)** for `cbmformat`.
  - **Retries (-r):** for `cbmforng`.

A cancelled format leaves the disk unusable until it is formatted again.

### Rename a disk

**Disk → Rename…** gives the disk a new name in about 5 seconds, without rewriting any files: the name is 16 bytes
in one sector (the BAM, track 18 sector 0). The old sector is saved first, what was written is read back, and
the drive is then told to read the BAM again (otherwise the next file saved could bring the old name back).

- Up to 16 characters; letters in either case become the usual capitals. A comma is fine, a `"` isn't.
- The disk ID stays: it's also written in the header of every sector, and only Format writes those.
- Undo finds a disk's Sort, FB-ify and Make first by its name, so after a rename it won't offer the earlier
  ones.

### Erase a disk

**Disk → Erase…** overwrites tracks so that nothing on them can be read back. Two choices:

- **Whole disk (tracks 1–40)** (default): the disk reads as never formatted. **It must be formatted before
  anything can be written to it:** use **Disk → Format…**, or write an image with **Pre-format disk** ticked, which
  formats and writes in one go. Writing files or an image without formatting fails with an error.
- **Tracks 36–40 only:** turns a 40-track disk into a 35-track one. Tracks 1–35 are left untouched: files on
  them stay; anything reaching into tracks 36–40 is lost.

Erasing a disk that was once formatted for 40 tracks is the way to get a true 35-track disk: a 35-track format
alone leaves the old tracks 36–40 in place, and the drive still finds them.

- A write-protected disk is refused before anything is written.
- Afterwards the disk is checked: for "Tracks 36–40 only" the result should say the disk now checks as 35-track.
- Erase uses a small routine of Diskmasher's own that runs in the drive's memory.
- **Drive ROM:** works with 1541, 1570 and 1571 drives. Before running its routine, Diskmasher checks the drive's
  ROM. A stock Commodore ROM runs without a question. A speeder ROM (JiffyDOS, DolphinDOS, SpeedDOS and the like)
  changes code the routine works with, so Diskmasher asks first (**No** is the default): it hasn't been tested
  with one. A ROM it doesn't recognise at all is refused.
- Cancel stops after the current track; that track may be partly erased. Erase again to finish.

### Check a disk's health

Three features, kept apart on purpose, so that none is mistaken for another (2026-12-02):

| Menu | What it does to the disk | What it tells you |
|---|---|---|
| **Disk → Check health…** | Reads only. | Whether the disk can be trusted with data. |
| **Disk → Test for reuse…** | **Erases everything**, formats, then checks. | Whether the disk is still good blank media. |
| **← Read → Salvage image (last resort)…** | Reads only. | Keeps whatever still reads, as an image. |

None of them makes a damaged disk work again, or brings back what a bad sector held.

**Disk → Check health…** reads every sector of the disk once, one track at a time, with the drive's retries
turned off, so weak sectors show up as errors instead of being read on a later try. Nothing is written. It
takes about 5 minutes; a damaged disk takes longer. The window draws the same map as Salvage, one row per track
as it's read, bad sectors in red with a letter for what went wrong (`c` checksum, `s` no sync for a sector or
track that has lost its format, and so on; the legend is at the top). A disk with any bad sector shouldn't be
trusted with data.

**A check is itself a full pass over the disk,** and on a fragile disk any pass can be the last. If its contents
matter, read it to an image first ([Read image](#read-a-disk-to-an-image), or
[Salvage image](#salvage-a-failing-disk) for a disk that won't read).

- **No disk, or an unformatted one:** if nothing reads on track 1 or on track 18, the check stops there rather
  than spend minutes of head movement on 38 more tracks.
- One track at a time is on purpose: a whole-disk read can hang on a badly damaged disk and leave the drive not
  answering until it's switched off and on. A track that hangs is stopped after 30 s, the drive is reset, and the
  check goes on. If the drive stops answering altogether, the check stops and says so: switch the drive off
  and on.
- A pass means the disk reads well in this drive today. Another drive, with a slightly different head alignment,
  can disagree.
- **Tracks 36–40** are read too (about 30 s more), to tell what kind of disk it is. On a 35-track disk they hold
  nothing, and that's no fault ("a 35-track disk"). On a 40-track disk they count like the rest ("a 40-track
  disk", 768 sectors). If only some of their sectors read, they hold an old or decayed 40-track format: harmless
  for the standard DOS, which never uses those tracks; Erase removes it, and a 40-track format renews it. If
  they read fine but the disk's BAM is a plain 35-track one, they're **left over from an earlier 40-track
  format** (a 35-track format, even with Demagnetize, doesn't touch them): the check says so and judges the
  disk as 35-track.
- **If the disk is taken out or swapped** during the check, it stops at that track and says which happened; that
  track isn't counted.
- Cancel stops after the current track.

**Disk → Test for reuse…** erases every track, formats the disk with the name and ID you give (35 or 40 tracks,
`cbmforng -x`), then runs the same check. **Everything on the disk is lost, and nothing can be salvaged
afterwards.** It answers one question: will this disk hold new data? A disk whose format was damaged (for
example by an interrupted write) often passes; if bad sectors remain, the surface itself is the problem: dirt, a
mark or wear. About 8 minutes. On a drive with a speeder ROM it asks first, as Erase does.

- **A disk rejected after an earlier failed format deserves a second chance:** test it here before throwing it
  away. Of four old flippy sides once marked "bad", three were sound (2026-12-02); a format that skips the head
  bump (`cbmforng -n`, which Diskmasher never uses) can fail on a perfectly good disk.

## Rearranging a disk: Sort and FB-ify

Both change only the **directory**, the list of files on track 18. The order of a listing is just the order of
the entries there, so neither moves or rewrites any file: a sort takes about 15 seconds. The original directory is
saved before anything is written (see [Where Diskmasher keeps things](#where-diskmasher-keeps-things)), what was
written is read back and compared, and Cancel is off during the second or two of writing, so a directory is never
left half done. Nothing is written if the directory on the disk doesn't match the listing on screen (refresh after
changing disks).

**Safety copy:** tick "Save a full disk image first" (with its path) to read the whole disk to an image before
anything changes (1–2 minutes). The directory backup is enough to undo the rearranging itself; the image is for
the day the disk fails, so you can write it to another one. If the image can't be read completely, nothing is
changed.

### Sort

**Disk → Sort…** orders the files: PRG files A–Z first, then all other types A–Z. A–Z follows the Commodore
character order, so names starting with a space or a digit come before letters. If the disk has DEL entries, often
separator lines or directory art, Sort asks first: they'd be sorted with the other non-PRG files.

Optionally the File Browser goes first ("Add FB as first file"); choose which machines it's for, as in FB-ify
below.

### FB-ify

**Disk → FB-ify…** adds CBM FileBrowser as the first file, so `LOAD"*",8` followed by `RUN` starts a menu of the
disk's files. The browser is a machine-language program, and each Commodore machine needs its own version, so you
choose which machine (or machines) the disk is for:

- **C64**, **C128** or **C16/Plus4:** one file, `FB`, the version for that machine.
- **VIC-20:** a small BASIC starter `FB` plus the four VIC-20 versions (unexpanded, +3K, +8K or more, Mega-Cart).
  The starter detects the machine and loads the matching version.
- **All:** the BASIC starter plus the versions for every machine above, so the same disk starts the browser on a
  C64, C128, C16/Plus4 or any VIC-20.

Room on the disk: 9–10 blocks for one machine, 41 for VIC-20, 69 for All. The extra files show up in the directory
right after `FB`. The C64DTV version isn't offered.

FB is the one thing these write as a file. An FB already on the disk is replaced. The other files keep their order
behind it (Sort sorts them). FB isn't added to a double-sided (1571) disk; Sort without FB works there.

### Rebuild

**Disk → Rebuild…** rewrites the whole disk: it reads it, builds a fresh image with the same files in the same
order (each file in one piece, a new BAM), optionally formats the disk (**Format first**, on by default), writes the
new image and reads it back to compare. It takes about 5 minutes. Every file's data is checked against the
original before anything is written, and the disk isn't touched until then. Tick the image option to keep an image
of the disk as it was.

Rebuilding renews every sector's signal, packs the files together, and fixes the two kinds of damage below. It
handles 35-track, single-sided disks.

**Cross-linked files** are two files whose chains of sectors meet, so they share one or more sectors: changing one
changes the other, and scratching one frees sectors the other still uses. They come from a write that failed
half-way, or from a BAM that marked a used sector free. Rebuild stops after reading the disk and asks before it
separates them; each file then gets its own copy of the shared sectors. The shared data most likely belonged to only
one of the files, so check both afterwards. Answering No leaves the disk as it was.

**Sectors in use but marked free in the BAM** are how a cross-link starts: the next file written can take such a
sector. Rebuild writes a fresh BAM; the drive's Validate (`V`) fixes the BAM too.

**One file listed twice:** two directory entries that start at the same sector, with the same type and size, are
one file under two names, a common trick (for example a `*` entry for a game). That isn't damage, and Rebuild keeps
them as one file. If the type or size differs, it's treated as a cross-link.

**Not for games and demos with their own loader.** Many games and demos load their parts by track and sector, not
through the directory, and keep data in sectors no file owns. Rebuild copies only the files in the directory and
puts them in new places, so such a disk wouldn't work afterwards. If a disk holds data outside its files (sectors
marked used that no file uses, or data on track 18 outside the directory), Rebuild says so and asks, with **No** as
the default; the data may also be left over from a failed write. To copy such a disk, use Read to image and Write
image, which copy every sector as it is. Copy protection that a `.d64` can't hold at all (deliberate errors,
non-standard tracks) is lost either way.

### Undo Sort, FB-ify or Make first

**Disk → Undo Sort / FB-ify / Make first…** puts the files back in their order from before the last of these on
the disk in the drive, and removes the FB files that FB-ify added. It first says what the last change was and
asks.

Undo only works while the disk holds exactly the files that change left behind, at the same places. If a file
has been saved, scratched or replaced since, Undo does nothing and says what differs: an old directory would
point at sectors that other files now use. It never writes the old directory back as it was; it only reorders
the entries that are on the disk now (and scratches the added FB files), with the same checks as Sort.

- If FB-ify replaced an FB that was already there, the old one can't be brought back: Undo removes the new one,
  and you can FB-ify again.
- Undo goes back one step. Undoing twice does nothing the second time.

## Local files and disk images

- **Navigating:** double-click a folder (or press Return) to open it. `..` at the top of the list goes up one
  folder, and so does ⌘↑; the folder you came from is then selected.
- **File → New directory…:** a new folder in the current one.
- **File → New image…:** a blank 35-track `.d64` in the current folder (needs VICE). The disk name and file name
  follow each other while you type.
- **File → Move to Trash… (⌘⌫):** moves the selected files and folders to the macOS Trash, after a confirmation
  that lists them (with how many items each folder holds). **OK** is the default. Use the Finder's Put Back to undo.
  Copying, moving and renaming are left to the Finder.
- **Look inside an image:** double-click a `.d64`, `.d71` or `.d81` to see its directory (needs VICE). For a `.d64`
  that keeps each sector's read result (an error table: a Salvage, or a read that kept its errors), **Track map**
  shows them as the map Salvage draws, one row per track, problems in red, followed by which files are whole,
  partial or lost. **Directory** goes back. Without an error table the button is greyed out.
- **Read to image…** (in the **← Read** menu): reads the selected files from the drive straight into the image
  selected in the left pane (needs VICE). It checks first that the image is writable and has room.

## Cancel, and when something goes wrong

### Cancel

Every operation that uses the drive has a Cancel button. Cancel stops the running tool gently (it gets three
seconds to let go of the bus before it is stopped hard), resets the bus, waits two seconds for the drive, and checks
that the drive answers. The status bar then shows one of three results:

- **"Cancelled — bus OK (9: 1571)":** all good; the directory is read again.
- **"no drive answers":** check the drive's power and the cable between drive and xum1541.
- **"xum1541 unresponsive — replug USB cable":** unplug the xum1541's USB cable and plug it in again. If that isn't
  enough, also switch the drive off and on.

**Quitting while an operation runs** (the window's close button or ⌘Q) asks first; **No** is the default. Quit
anyway stops the operation the way Cancel does, resets the bus, and then closes, so nothing is left holding the
xum1541. A disk being written is left half-written. While a directory is being written (Sort, FB-ify, Make first,
Rename, Undo), Diskmasher won't quit until it's done, just as Cancel is off then.

### What the drive actually said

When the status bar reports a problem, **click it** to see the raw error behind it: what the drive, opencbm or
the xum1541 said, for example `cbmctrl dir 8: 29, disk id mismatch,18,01`. Click again to get the status back.
Nothing happens when there's no error since the last operation started.

### `74, DRIVE NOT READY`

The drive says this when it can't find a readable track under its head, or after a few other mishaps.

- **The directory shows 74:** Diskmasher moves the head to track 1 and then to track 18, reinitialises the drive,
  and reads again. This fixes the case where the head was left on a blank track, for example after a cancelled
  erase.
- **The disk is blank or erased:** 74 is the correct answer. Format it.

### The drive log

**When a drive stops responding:** if a transfer makes no progress for 45 seconds, Diskmasher stops it, resets
the drive and tries once more (reads, image writes and formats; a single-file write is not repeated, because it
may have left a half-written file). This is never hidden: the progress window and the status bar say so as it
happens, and the final status line mentions it, even when the second try worked. If it happens often with one
drive, that drive may need attention.

Every command sent to a drive goes into `~/Library/Logs/diskmasher.log`, with how long it took, how it ended and
its last lines of output. When a drive misbehaves, the log usually shows where.

### Which version you're running

**Help → About Diskmasher** (or **About** in the app menu) shows the version, for example `0.1.29934763 (c9ebac1)`:
the version number, then a number that grows with every change to the program, and the change's short id.
`+changes` after the id means the program files have been edited since. The log records the version each time
Diskmasher starts, so a log excerpt always says which version it came from. Mention the version when you report a
problem.

**Help → Diskmasher Help** (⌘?) opens this guide in your browser.

### When the window is lost

**Diskmasher → Reset Window and Preferences** puts the window back at its first size and place, in front, and
forgets the other settings: the divider goes back, the left pane goes to your home folder, and the start-up warning
shows again at the next start. It asks nothing first, because the menu bar is what you can still reach when the
window is off on a display that's no longer there.

## The disk check and 40-track disks

Some disks were formatted for 40 tracks instead of the standard 35. You can't tell by looking, and a 35-track copy
of such a disk silently loses tracks 36–40. So before reading a disk to an image (including Sort's and FB-ify's
safety copy), Diskmasher checks it. It reads track 18 (the directory) and track 36, which takes a few seconds.

What the check can find:

- **Standard 35-track disk:** track 36 isn't there.
- **40-track disk:** all 17 sectors of track 36 read. Reads then cover 40 tracks.
- **Damaged 40-track disk:** only some sectors of track 36 read. This is a 40-track disk that has decayed; reads
  cover 40 tracks so nothing is lost, and Write image without pre-format refuses it.
- **Couldn't check:** the track-36 read took too long, so it's unknown whether the disk has 40 tracks. Read
  image suggests ticking 40-track to be safe (on a 35-track disk the extra tracks just read as errors).
- **Double-sided (1571) disk:** reading refuses it, since only one side would be read, and so does adding FB.
- **Extended BAM:** a hint that the disk was formatted by a 40-track DOS (SpeedDOS or DolphinDOS style).

## Where Diskmasher keeps things

- **Settings** (window size, divider position, drive, the left pane's folder, whether the start-up warning about
  old disks is shown; **Reset Window and Preferences** clears them):
  `~/.config/diskmasher/prefs.ini`
- **Drive command log:** `~/Library/Logs/diskmasher.log`; the previous one is `diskmasher.log.1`.
- **Directory backups from Make first, Sort and FB-ify:**
  `~/Library/Application Support/Diskmasher/directory-backups/`
- **Safety copies from Sort and FB-ify:** where you chose in the dialog. By default that's the current left-pane
  folder, as `<disk name>_backup.d64`.
- **"Only one copy running" marker:** `~/.diskmasher.pid`

The directory backups are what **Disk → Undo** uses (see [Undo](#undo-sort-fb-ify-or-make-first)).

## Limits

- `.d71` (double-sided) disks can be written but not read; `.d81` images can be written with a 1581 (`imgcopy`).
- New images are 35-track `.d64` only. A blank 40-track image would be easy to make, but nothing here could use
  the extra tracks: VICE's `c1541` stops at track 35 when adding files, and so does a stock
  1541/1571 DOS. 40-track images come from reading 40-track disks.
- Erase and Make first work with 1541, 1570 and 1571 drives.
- Write files only offers what the left pane shows (see [The window](#the-window)).
- REL (relative) files can't be read or written one by one; reading or writing the whole disk as an image
  carries them along.
- If the xum1541 itself locks up, only replugging its USB cable helps.
