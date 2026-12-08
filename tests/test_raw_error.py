"""A click on the status bar shows the raw error behind it (Antti, 2026-12-03): what the drive,
opencbm or the xum1541 said; another click, or any new status, brings the status back."""
import time
import unittest

from _common import d
from test_busy import BusyApp


class Lines(unittest.TestCase):
    def test_picks_the_error(self):
        self.assertEqual(d.raw_error_line(["29, disk id mismatch,18,01"], "exit 0"), "29, disk id mismatch,18,01")
        self.assertEqual(d.raw_error_line(['0 ."x" 01 2a', "664 blocks free.", "00, ok,00,00"], "exit 0"), None)
        self.assertEqual(d.raw_error_line(["USB error: LIBUSB_ERROR_ACCESS", "libusb/xum1541:3/1: No such file"],
                                          "exit 255"), "USB error: LIBUSB_ERROR_ACCESS")
        self.assertEqual(d.raw_error_line(["[Fatal] drive 08 (1541): 21,READ ERROR,18,00"], "exit 0"),
                         "[Fatal] drive 08 (1541): 21,READ ERROR,18,00")
        self.assertEqual(d.raw_error_line([], "HUNG past 5s, stopped"), "HUNG past 5s, stopped")

    def test_log_cmd_remembers_it(self):
        d.log_cmd(["cbmctrl", "dir", "8"], time.monotonic(), "exit 0", "74,drive not ready,00,00\n")
        self.assertEqual(d.LAST_RAW_ERROR["text"], "cbmctrl dir 8: 74,drive not ready,00,00")


class Toggle(BusyApp):
    def setUp(self):
        super().setUp()
        for name in ("_set_status", "_toggle_raw_error"):
            setattr(self.app, name, getattr(d.DiskMasher, name).__get__(self.app))
        self.app._status_text, self.app._raw_showing = "", False

    def test_click_shows_and_hides(self):
        self.app._op_started = time.monotonic()
        d.log_cmd(["cbmctrl", "dir", "8"], time.monotonic(), "exit 0", "29, disk id mismatch,18,01")
        self.app._set_status("Drive 8: the directory can't be read.")
        self.app._toggle_raw_error()
        self.assertEqual(self.app._sv.get(), "cbmctrl dir 8: 29, disk id mismatch,18,01")
        self.app._toggle_raw_error()
        self.assertEqual(self.app._sv.get(), "Drive 8: the directory can't be read.")
        self.app._toggle_raw_error()
        self.app._set_status("Refreshed.")                      # a new status wins at once
        self.assertEqual(self.app._sv.get(), "Refreshed.")
        self.assertFalse(self.app._raw_showing)

    def test_an_old_error_isnt_shown(self):
        d.log_cmd(["cbmctrl", "dir", "8"], time.monotonic(), "exit 0", "29, disk id mismatch,18,01")
        self.app._op_started = time.monotonic() + 1             # a later operation, no error in it
        self.app._set_status("Refreshed.")
        self.app._toggle_raw_error()
        self.assertEqual(self.app._sv.get(), "Refreshed.")


class YellowDot(BusyApp):
    def test_yellow_after_an_error_green_after_a_clean_run(self):
        self.app.ERROR_YELLOW = d.DiskMasher.ERROR_YELLOW
        self.app._start_op("Refreshing", lambda: d.log_cmd(["cbmctrl", "dir", "8"], time.monotonic(),
                                                            "exit 0", "74,drive not ready,00,00"))
        self.pump(lambda: self.app._ops == 0)
        self.assertEqual(self.busy(), "yellow")
        self.app._start_op("Refreshing", lambda: None)
        self.pump(lambda: self.app._ops == 0)
        self.assertEqual(self.busy(), "green")



class Fit(BusyApp):
    """A status too wide for the bar is cut to its first clause (Antti, 2026-12-03)."""
    def setUp(self):
        super().setUp()
        self.app._set_status = d.DiskMasher._set_status.__get__(self.app)
        lbl = d.ttk.Label(self.root, textvariable=self.app._sv, width=1)
        lbl.place(x=0, y=0, width=300)
        self.root.update()
        self.app._status_lbl = lbl

    def test_short_text_kept(self):
        self.app._set_status("Refreshed.")
        self.assertEqual(self.app._sv.get(), "Refreshed.")

    def test_long_text_cut_to_its_gist(self):
        self.app._set_status("Format failed: the formatter reported success, but drive 8 shows no "
                             "readable disk afterwards. Is there a write-enabled disk in the drive?")
        self.assertEqual(self.app._sv.get(), "Format failed.")


if __name__ == "__main__":
    unittest.main()
