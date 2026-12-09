"""App menu → Reset Window and Preferences (Antti, 2026-12-09): the prefs emptied and the
defaults applied at once, without a question (it hangs on the window, which may be lost)."""
import os
import tempfile
import unittest
from unittest import mock

from _common import d
from test_busy import BusyApp


class Reset(BusyApp):
    def setUp(self):
        super().setUp()
        tmp = tempfile.mkdtemp()
        self.prefs = os.path.join(tmp, "prefs.ini")
        p = mock.patch.object(d.common, "PREFS_FILE", self.prefs)
        p.start()
        self.addCleanup(p.stop)
        with open(self.prefs, "w") as f:
            f.write("[window]\ngeometry = 750x840+3000+55\n[panes]\nsash = 369\n[drive]\nunit = 9\n"
                    "[left]\nfolder = /tmp\n[startup]\nhide_warning = yes\n")
        app = self.app
        app._reset_prefs = d.DiskMasher._reset_prefs.__get__(app)
        app.DEFAULT_GEOMETRY = d.DiskMasher.DEFAULT_GEOMETRY
        self.loads = []
        app.fs_pane._path = "/tmp"
        app.fs_pane._load = lambda: self.loads.append(app.fs_pane._path)
        app._paned = mock.Mock()
        self.geos = []
        app.geometry = self.geos.append             # the test's root stays hidden
        app.deiconify = app.lift = app.focus_force = lambda: None

    def test_everything_back_to_the_defaults(self):
        self.app._reset_prefs()
        cfg = d.common._load_prefs()
        self.assertEqual(cfg.sections(), [])
        self.assertFalse(cfg.getboolean("startup", "hide_warning", fallback=False))
        self.assertEqual(self.geos, ["1100x660+120+80"])
        self.assertEqual(self.loads, [d.common.START_DIR])
        self.assertIn("reset", self.app._sv.get())

    def test_the_left_pane_waits_for_an_operation_using_it(self):
        self.app._local_ops = 1
        self.app._reset_prefs()
        self.assertEqual(self.loads, [])
        self.assertIn("left pane stays", self.app._sv.get())
        self.app._local_ops = 0


class InTheAppMenu(unittest.TestCase):
    def test_menu_item(self):
        import inspect
        src = inspect.getsource(d.DiskMasher._build_menubar)
        self.assertIn('name="apple"', src)
        self.assertIn("self._reset_prefs", src)

    def test_help_opens_the_user_guide(self):
        import inspect
        self.assertIn('"tk::mac::ShowHelp", self._show_help', inspect.getsource(d.DiskMasher._build_menubar))
        url = d.DiskMasher.USER_GUIDE_URL
        self.assertTrue(url.endswith("/blob/main/USER-GUIDE.md"))
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.assertTrue(os.path.exists(os.path.join(here, "USER-GUIDE.md")))
        with mock.patch("webbrowser.open") as op:
            d.DiskMasher._show_help(d.DiskMasher)
        op.assert_called_once_with(url)


if __name__ == "__main__":
    unittest.main()
