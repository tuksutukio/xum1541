"""Disk change detection (2026-12-03): the 1541 DOS latches every change of the write-protect
sensor in WPSW ($1C); the app polls it while idle and, on a change, asks with a dialog before
reading (an empty drive makes the DOS retry with head movement). OK, Enter or Space reads."""
import os

from _common import FakeTools, d
from test_busy import BusyApp


class Gist(__import__("unittest").TestCase):
    def test_first_clause(self):
        self.assertEqual(d.status_gist("drive 8 reports write protect, so nothing was erased. Are you sure"),
                         "drive 8 reports write protect")
        self.assertEqual(d.status_gist("cancelled"), "cancelled")


class Flags(FakeTools):
    def test_read_and_clear(self):
        self.scenario()
        p = self.write_file("m.bin", bytes([1, 0, 0x10]))
        self.assertIsNotNone(d._run_bounded(["cbmctrl", "upload", "8", "0x1c", p], 5))
        self.assertEqual(d.read_disk_flags("8"), (1, 0x10))
        d.clear_disk_flag("8")
        self.assertEqual(d.read_disk_flags("8"), (0, 0x10))
        log = open(d.LOG_FILE).read() if os.path.exists(d.LOG_FILE) else ""
        self.assertNotIn("download 8 0x1c", log)            # the poll isn't logged


class Watch(FakeTools, BusyApp):
    def setUp(self):
        FakeTools.setUp(self)
        BusyApp.setUp(self)
        app = self.app
        app.cbm_pane = d.CbmDirPane(self.root)
        app.cbm_pane.models = {"8": "1540 or 1541"}
        for name in ("_watch_result", "_watch_listed", "_watch_refresh", "_disk_change_dialog"):
            setattr(app, name, getattr(d.DiskMasher, name).__get__(app))
        app._watch_busy, app._watch_quiet, app._watch_resets = False, False, d.RESET_COUNT
        app._watch_fails, app._watch_paused = 0, False
        self.dialogs = []

    def tearDown(self):
        BusyApp.tearDown(self)
        FakeTools.tearDown(self)

    def test_a_change_asks_once(self):
        self.app._disk_change_dialog = lambda: self.dialogs.append(1)
        self.app._watch_result("8", (0, 0x10))
        self.assertEqual(self.dialogs, [])
        self.app._watch_result("8", (1, 0x10))
        self.app._watch_result("8", (1, 0x00))               # still being handled: no second one
        self.assertEqual(self.dialogs, [1])
        self.assertEqual(self.app.cbm_pane._hdr.get(), "8:  disk changed")

    def test_space_reads_and_an_empty_drive_clears_the_flag(self):
        self.scenario(dir="74,drive not ready,00,00")
        d._NO_DISK.add(d.DRIVE)                            # no head recovery in this test
        p = self.write_file("m.bin", bytes([1, 0, 0x10]))
        d._run_bounded(["cbmctrl", "upload", "8", "0x1c", p], 5)
        try:
            self.app._watch_result("8", (1, 0x10))
            dlg = [w for w in self.root.winfo_children() if isinstance(w, d.tk.Toplevel)][-1]
            for key in ("<Return>", "<space>", "<Escape>"):
                self.assertTrue(dlg.bind(key), key)
            dlg.read()
            self.pump(lambda: self.app._ops == 0 and not self.app._watch_quiet)
            self.pump(lambda: self.app._ops == 0)
        finally:
            d._NO_DISK.clear()
        self.assertEqual(self.app.cbm_pane._hdr.get(), "8:  no readable disk")
        self.assertEqual(d.read_disk_flags("8"), (0, 0x10))
        self.assertEqual(self.app._sv.get(), "No disk in drive 8 (or one it can't read).")
        self.assertFalse(self.app._watch_quiet)

    def test_escape_reads_nothing(self):
        self.app._watch_result("8", (1, 0x10))
        dlg = [w for w in self.root.winfo_children() if isinstance(w, d.tk.Toplevel)][-1]
        dlg.later()
        self.root.update()
        self.assertEqual(self.app._ops, 0)
        self.assertFalse(any(c.startswith("cbmctrl dir") for c in self.calls()))
        self.assertTrue(self.app._watch_quiet)
        self.assertIn("Refresh when it's in", self.app._sv.get())


class AfterReset(FakeTools, BusyApp):
    """2026-12-03: after Write image's closing reset the dialog fired for no disk change."""
    def setUp(self):
        FakeTools.setUp(self)
        BusyApp.setUp(self)
        app = self.app
        app.cbm_pane = d.CbmDirPane(self.root)
        app.cbm_pane.models = {"8": "1540 or 1541"}
        app._have_drives = True
        for name in ("_watch_disk", "_watch_result", "_watch_listed"):
            setattr(app, name, getattr(d.DiskMasher, name).__get__(app))
        app._watch_busy, app._watch_quiet, app._watch_resets = False, False, d.RESET_COUNT
        app._watch_fails, app._watch_paused = 0, False
        self.dialogs = []
        app._disk_change_dialog = lambda: self.dialogs.append(1)

    def tearDown(self):
        BusyApp.tearDown(self)
        FakeTools.tearDown(self)

    def test_a_flag_set_after_a_reset_is_left_for_the_dos(self):
        """Not cleared: the DOS needs it to re-read the BAM and learn the disk ID after a
        reset; clearing it gave 29 DISK ID MISMATCH on every listing (2026-12-03)."""
        self.scenario()
        d._run_bounded(["cbmctrl", "reset"], 5)
        one = self.write_file("m.bin", bytes([1, 0, 0x10]))
        zero = self.write_file("z.bin", bytes([0]))
        d._run_bounded(["cbmctrl", "upload", "8", "0x1c", one], 5)
        for _ in range(2):                          # polled more than once before the listing
            self.app._watch_disk()
            self.pump(lambda: not self.app._watch_busy)
            self.root.update()
        self.assertEqual(self.dialogs, [])
        self.assertEqual(d.read_disk_flags("8"), (1, 0x10))
        d._run_bounded(["cbmctrl", "upload", "8", "0x1c", zero], 5)   # the listing: DOS reads the BAM
        self.app._watch_listed('0 "diskname        " 01 2a\n664 blocks free.\n')
        d._run_bounded(["cbmctrl", "upload", "8", "0x1c", one], 5)    # a real change later
        self.app._watch_disk()
        self.pump(lambda: not self.app._watch_busy)
        self.assertEqual(self.dialogs, [1])



    def test_a_flag_after_a_reset_with_the_drive_empty_is_cleared(self):
        """2026-12-08: Write image's format refused on an empty drive ended without a
        listing; the disk put in afterwards brought no dialog."""
        self.scenario()
        d._run_bounded(["cbmctrl", "reset"], 5)
        one = self.write_file("m.bin", bytes([1, 0, 0x10]))
        d._run_bounded(["cbmctrl", "upload", "8", "0x1c", one], 5)
        d._NO_DISK.add("8")
        try:
            self.app._watch_disk()
            self.pump(lambda: not self.app._watch_busy)
            self.root.update()
            self.assertEqual(self.dialogs, [])
            self.assertEqual(d.read_disk_flags("8"), (0, 0x10))
            d._run_bounded(["cbmctrl", "upload", "8", "0x1c", one], 5)    # the disk goes in
            self.app._watch_disk()
            self.pump(lambda: not self.app._watch_busy)
            self.assertEqual(self.dialogs, [1])
        finally:
            d._NO_DISK.clear()

class AdapterGone(AfterReset):
    """2026-12-04: the xum1541 went away with the app running; the poll logged a failure
    every second for 11 hours. Now it pauses after DISK_WATCH_FAILS failures in a row."""
    test_a_flag_set_after_a_reset_is_left_for_the_dos = None     # AfterReset's own tests
    test_a_flag_after_a_reset_with_the_drive_empty_is_cleared = None
    def setUp(self):
        AfterReset.setUp(self)
        for name in ("_show_busy",):
            setattr(self.app, name, lambda *a: None)
        self.reads = 0
        self._orig = d.read_disk_flags
        def gone(drive=None):
            self.reads += 1
            return None
        d.read_disk_flags = gone

    def tearDown(self):
        d.read_disk_flags = self._orig
        AfterReset.tearDown(self)

    def poll(self):
        self.app._watch_disk()
        self.pump(lambda: not self.app._watch_busy)
        self.root.update()

    def test_pauses_after_three_failures_and_resumes_after_a_listing(self):
        self.scenario()
        for _ in range(d.DISK_WATCH_FAILS + 3):
            self.poll()
        self.assertEqual(self.reads, d.DISK_WATCH_FAILS)
        self.assertTrue(self.app._watch_paused)
        self.assertFalse(self.app._have_drives)
        self.assertIn("stopped answering", self.app._sv.get())
        self.assertEqual(self.dialogs, [])
        self.app._watch_listed("Error: no xum1541")          # still gone: stays paused
        self.assertTrue(self.app._watch_paused)
        self.app._watch_listed('0 "diskname        " 01 2a\n664 blocks free.\n')
        self.assertFalse(self.app._watch_paused)
        self.assertTrue(self.app._have_drives)
        d.read_disk_flags = self._orig
        self.poll()
        self.assertEqual(self.dialogs, [])

    def test_one_failure_doesnt_pause(self):
        self.scenario()
        self.poll()
        d.read_disk_flags = self._orig
        self.poll()
        self.assertFalse(self.app._watch_paused)
        self.assertEqual(self.app._watch_fails, 0)


if __name__ == "__main__":
    import unittest
    unittest.main()
