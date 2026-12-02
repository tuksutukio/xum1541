"""No disk in the drive (Antti, 2026-12-02): the right pane's header says so in place of the
name and ID, and the status bar says what to do, instead of an empty "" header."""
import unittest

from _common import FakeTools, d
from test_busy import BusyApp

LISTING = '0 ."checked-ok      " 35 2a\n664 blocks free.\n00, ok,00,00'


class DirDriveError(unittest.TestCase):
    def test_no_disk(self):
        for raw in ("74,drive not ready,00,00", "21,read error,18,00"):
            hdr, status = d.dir_drive_error(raw)
            self.assertEqual(hdr, "no readable disk")
            self.assertEqual(status, f"No disk in drive {d.DRIVE} (or one it can't read).")

    def test_damaged_directory(self):
        hdr, status = d.dir_drive_error("23,read error,18,01")
        self.assertEqual(hdr, "directory unreadable (23)")
        self.assertIn("23,READ ERROR,18,01", status)

    def test_a_listing_is_not_an_error(self):
        self.assertIsNone(d.dir_drive_error(LISTING))
        self.assertIsNone(d.dir_drive_error('0 ."x" 01 2a\n34   "matrix"   prg\n14 blocks free.\n'
                                            '23,read error,18,04'))     # a header: list what reads
        self.assertIsNone(d.dir_drive_error("00, ok,00,00"))
        self.assertIsNone(d.dir_drive_error(""))


class Pane(BusyApp):
    def test_header_and_status(self):
        pane = d.CbmDirPane(self.root)
        pane._apply_dir(LISTING)
        self.assertEqual(pane.disk_name, "checked-ok")
        self.app._set_status("Detected 8: 1540 or 1541. Using drive 8.")
        self.assertTrue(pane._apply_dir("74,drive not ready,00,00"))
        self.assertEqual(pane._hdr.get(), f"{d.DRIVE}:  no readable disk")
        self.assertEqual((pane.disk_name, pane.disk_id, pane._entries), ("", "", []))
        # The bus status and drive model stay; the note is added (Antti, 2026-12-02).
        self.assertEqual(self.app._sv.get(),
                         f"Detected 8: 1540 or 1541. Using drive 8.  No disk in drive {d.DRIVE} "
                         "(or one it can't read).")
        self.app._set_status("Refreshing…")                 # progress text is replaced
        pane._apply_dir("74,drive not ready,00,00")
        self.assertTrue(self.app._sv.get().startswith("No disk in drive"))
        self.assertTrue(pane.no_disk)
        self.assertFalse(pane._apply_dir(LISTING))
        self.assertIn('"CHECKED-OK"', pane._hdr.get())
        self.assertFalse(pane.no_disk)
        pane._apply_dir("23,read error,18,01")             # a disk, its directory unreadable
        self.assertFalse(pane.no_disk)

    def test_whole_disk_operations_ask_on_an_empty_drive(self):
        app = self.app
        app.cbm_pane = d.CbmDirPane(self.root)
        app._disk_seems_there = d.DiskMasher._disk_seems_there.__get__(app)
        asked, ask = [], d.messagebox.askyesno
        d.messagebox.askyesno = lambda *a, **k: asked.append(k.get("default")) or False
        try:
            self.assertTrue(app._disk_seems_there("Erase disk"))      # a disk listed: no question
            app.cbm_pane._apply_dir("74,drive not ready,00,00")
            self.assertFalse(app._disk_seems_there("Erase disk"))     # asked, answered No
            self.assertEqual(asked, ["no"])
        finally:
            d.messagebox.askyesno = ask


class NoDiskRecovery(unittest.TestCase):
    """With no disk, cbm_dir recovers the head once, not on every refresh (2026-12-02)."""
    def setUp(self):
        self.saved = d._cbm_dir_once, d.recover_head
        self.answers, self.recoveries = [], []
        d._cbm_dir_once = lambda drive: self.answers.pop(0)
        d.recover_head = lambda: self.recoveries.append(1)
        d._NO_DISK.clear()

    def tearDown(self):
        d._cbm_dir_once, d.recover_head = self.saved
        d._NO_DISK.clear()

    def test_once_then_plain_reads_until_a_listing(self):
        no = "74,drive not ready,00,00"
        self.answers = [no, no, no, no, LISTING, no, LISTING]
        self.assertEqual(d.cbm_dir(), no)                  # recovered, still 74: empty
        self.assertEqual(len(self.recoveries), 1)
        self.assertEqual(d.cbm_dir(), no)                  # no recovery
        self.assertEqual(d.cbm_dir(), no)
        self.assertEqual(len(self.recoveries), 1)
        self.assertEqual(d.cbm_dir(), LISTING)             # a disk went in
        self.assertEqual(d.cbm_dir(), LISTING)             # 74 again: recovery re-armed
        self.assertEqual(len(self.recoveries), 2)

    def test_head_74_still_recovers(self):
        self.answers = ["74,drive not ready,00,00", LISTING]
        self.assertEqual(d.cbm_dir(), LISTING)
        self.assertEqual(d._NO_DISK, set())


class NeedsAListing(BusyApp):
    """Rename, Sort, FB-ify, Rebuild and Undo say why when there's no disk (2026-12-02)."""
    def test_each_says_so_without_touching_the_drive(self):
        app = self.app
        app.cbm_pane = d.CbmDirPane(self.root)
        app._no_listing = d.DiskMasher._no_listing.__get__(app)
        ops = []
        app._start_op = lambda label, fn: ops.append(label)
        infos, info = [], d.messagebox.showinfo
        d.messagebox.showinfo = lambda *a, **k: infos.append(a)
        try:
            for raw, words in (("74,drive not ready,00,00", "No disk in drive"),
                               ("23,read error,18,01", "can't be read (directory unreadable (23))")):
                app.cbm_pane._apply_dir(raw)
                for name in ("_rename_disk", "_sort_disk", "_fbify_disk", "_rebuild_disk", "_undo_disk"):
                    infos.clear()
                    getattr(d.DiskMasher, name)(app)
                    self.assertEqual(len(infos), 1, name)
                    self.assertIn(words, infos[0][1])
            self.assertEqual(ops, [])
            app.cbm_pane._apply_dir(LISTING)
            self.assertFalse(app._no_listing("Sort disk"))
        finally:
            d.messagebox.showinfo = info


class FBifyNoDisk(BusyApp):
    def test_refreshes_once_only(self):
        refreshes = []
        app = self.app
        app._fbify_disk = d.DiskMasher._fbify_disk.__get__(app)
        app.cbm_pane = d.CbmDirPane(self.root)
        app._no_listing = d.DiskMasher._no_listing.__get__(app)
        app._start_op = lambda label, fn: refreshes.append(label)
        app._fbify_disk()
        self.assertEqual(refreshes, ["Refreshing"])
        app._fbify_disk(refreshed=True)                     # still no listing: stops
        self.assertEqual(refreshes, ["Refreshing"])


class FormatCheck(FakeTools):
    """A format counts only when the disk lists under the new name (2026-12-02: cbmforng
    exited 0 with `00, OK,00,00` on an empty drive)."""
    def test_listed_under_the_new_name(self):
        self.scenario(dir='0 ."work" 01 2a\n664 blocks free.')
        self.assertIsNone(d.format_check("WORK"))

    def test_empty_drive(self):
        self.scenario(dir="74,drive not ready,00,00")
        d._NO_DISK.add(d.DRIVE)                 # no recovery: the plain answer counts
        try:
            msg = d.format_check("work")
        finally:
            d._NO_DISK.clear()
        self.assertIn("reported success, but drive 8 shows no readable disk", msg)
        self.assertIn("write-enabled disk", msg)

    def test_old_disk_still_there(self):
        # A write-protected disk keeps its old name.
        self.scenario(dir='0 ."games" 01 2a\n12 blocks free.')
        self.assertIn('lists the disk as "GAMES"', d.format_check("work"))


class MessageParent(BusyApp):
    """Messages without a parent get the main window (2026-12-02: they opened mid-screen)."""
    def test_parent_filled_in(self):
        seen = []
        show = d._parented(lambda *a, **k: seen.append(k.get("parent")))
        show("Scratch", "Select one or more files in the right pane first.")
        self.assertIs(seen[-1], self.root)
        show("x", "y", parent="given")
        self.assertEqual(seen[-1], "given")


if __name__ == "__main__":
    unittest.main()
