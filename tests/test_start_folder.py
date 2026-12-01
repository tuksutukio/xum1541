"""The left pane starts in the folder it showed last time, or its nearest existing parent
when that's gone (per-project folders get wiped; Antti, 2026-12-01)."""
import os
import shutil
import tempfile
import unittest

from _common import d


class StartFolder(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="dm-start-")

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def test_existing_folder(self):
        self.assertEqual(d.start_dir(self.base), self.base)

    def test_wiped_folder_falls_back_to_its_parent(self):
        gone = os.path.join(self.base, "project-x", "images")
        self.assertEqual(d.start_dir(gone), self.base)

    def test_nothing_saved(self):
        self.assertEqual(d.start_dir(""), d.START_DIR)

    def test_tilde(self):
        self.assertEqual(d.start_dir("~"), os.path.expanduser("~"))

    def test_saved_when_it_changes(self):
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        try:
            pane = d.FilesystemPane(root)
            pane._path = self.base
            pane._load()
            self.assertEqual(d._load_prefs().get("left", "folder"), self.base)
            self.assertNotIn(os.path.expanduser("~/.config"), d.PREFS_FILE)
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
