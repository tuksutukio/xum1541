"""Write image names the disk it overwrites (Antti, 2026-12-01)."""
import unittest
from types import SimpleNamespace

from _common import d


class DiskText(unittest.TestCase):
    def text(self, name, disk_id, entries):
        app = SimpleNamespace(cbm_pane=SimpleNamespace(disk_name=name, disk_id=disk_id, _entries=entries))
        return d.DiskMasher._disk_in_drive_text(app)

    def test_listed_disk(self):
        self.assertEqual(self.text("games", "01", [(1, "a", "prg"), (2, "b", "prg")]), ', "GAMES" 01, 2 files')
        self.assertEqual(self.text("games", "01", [(1, "a", "prg")]), ', "GAMES" 01, 1 file')

    def test_empty_disk(self):
        self.assertEqual(self.text("blank", "xl", []), ', "BLANK" (no files)')

    def test_nothing_listed(self):
        self.assertEqual(self.text("", "", []), "")


if __name__ == "__main__":
    unittest.main()
