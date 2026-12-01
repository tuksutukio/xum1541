"""Disk → Undo after FB-ify (undo_rearrange, Antti 2026-12-01): the added FB files are
scratched and the old order comes back, but only while the disk holds exactly the files
the backup knew; anything else would bring back an old directory over reused sectors."""
import json
import os
import unittest

from _common import _bytes, d, make_d64
from test_arrange import ArrangeApp, FB16, f


class UndoFBify(ArrangeApp):
    def listing_now(self):
        return [(x["blocks"], x["name"].lower(), x["type"].lower())
                for x in d.analyze_image(_bytes(self.image))["files"]]

    def fbify(self, listing):
        self.run_it("FB-ify", listing, False, [("FB", FB16)], None)
        self.assertEqual(self.errors, [])

    def test_undo_removes_fb_and_restores_the_order(self):
        listing = self.disk([f("ZED", 3), f("ALPHA", 1)])
        self.fbify(listing)
        self.assertEqual(self.names()[0], "FB")
        backup = sorted(os.listdir(d.DIR_BACKUP_DIR))[-1]
        b = json.load(open(os.path.join(d.DIR_BACKUP_DIR, backup)))
        self.assertEqual((b["op"], b["added"], b["replaced"]), ("fb-ify", ["FB"], False))
        self.assertIn("removes \"FB\"", d.describe_backup(b))
        ok, msg = d.undo_rearrange(self.listing_now())
        self.assertTrue(ok, msg)
        self.assertEqual(self.names(), ["ZED", "ALPHA"])
        self.assertIn("removed FB", msg)
        self.assertIn("S0:FB", self.commands())
        ok, msg = d.undo_rearrange(self.listing_now())
        self.assertFalse(ok)
        self.assertIn("already undone", msg)
        # The menu item says so before asking anything (2026-12-01: it offered the FB-ify again).
        self.app._undo_disk = d.DiskMasher._undo_disk.__get__(self.app)
        self.app.cbm_pane.disk_name, self.app.cbm_pane.disk_id = "work", "01"
        infos, info = [], d.messagebox.showinfo
        d.messagebox.showinfo = lambda *a, **k: infos.append(a)
        try:
            self.app._undo_disk()
        finally:
            d.messagebox.showinfo = info
        self.assertEqual(self.questions, [])
        self.assertIn("already undone", infos[0][1])

    def test_a_replaced_fb_cant_come_back(self):
        listing = self.disk([f("ZED", 3), f("FB", 5), f("ALPHA", 1)])
        self.fbify(listing)
        ok, msg = d.undo_rearrange(self.listing_now())
        self.assertTrue(ok, msg)
        self.assertEqual(self.names(), ["ZED", "ALPHA"])
        self.assertIn("can't be brought back", msg)

    def test_fb_landing_first_anyway_still_undoes(self):
        listing = self.disk([])
        self.fbify(listing)
        self.assertEqual(self.names(), ["FB"])
        ok, msg = d.undo_rearrange(self.listing_now())
        self.assertTrue(ok, msg)
        self.assertEqual(self.names(), [])

    def test_a_file_saved_since_stops_it(self):
        listing = self.disk([f("ZED", 3), f("ALPHA", 1)])
        self.fbify(listing)
        path = self.write_file("new.prg", b"\x01\x08new")
        self.assertIsNone(d.cbm_write_file(d.DRIVE, path, "new"))
        before = _bytes(self.image)
        ok, msg = d.undo_rearrange(self.listing_now())
        self.assertFalse(ok)
        self.assertIn("new on the disk: NEW", msg)
        self.assertEqual(_bytes(self.image), before)
        self.assertNotIn("S0:FB", self.commands())

    def test_the_menu_says_so_before_asking(self):
        listing = self.disk([f("ZED", 3), f("ALPHA", 1)])
        self.fbify(listing)
        path = self.write_file("new.prg", b"\x01\x08new")
        self.assertIsNone(d.cbm_write_file(d.DRIVE, path, "new"))
        self.app._undo_disk = d.DiskMasher._undo_disk.__get__(self.app)
        pane = self.app.cbm_pane
        pane.disk_name, pane.disk_id, pane._entries = "work", "01", self.listing_now()
        infos, info = [], d.messagebox.showinfo
        d.messagebox.showinfo = lambda *a, **k: infos.append(a)
        try:
            self.app._undo_disk()
        finally:
            d.messagebox.showinfo = info
        self.assertEqual(self.questions, [])                  # no question, no drive access
        self.assertIn("has changed since its last FB-ify", infos[0][1])
        self.assertIn("new on the disk: NEW", infos[0][1])


class ListingDifferences(unittest.TestCase):
    def backup(self, names, added=()):
        disk = make_d64(files=[dict(name=n, sectors=[(i + 1, 0)]) for i, n in enumerate(names)])
        o = d._blk(18, 1) * 256
        return {"sectors": {"18/1": disk[o:o + 256].hex()}, "added": list(added)}

    def test_same_files(self):
        b = self.backup(["FB", "ZED", "ALPHA"], added=["FB"])
        self.assertEqual(d.listing_differences([(1, "fb", "prg"), (1, "zed", "prg"), (1, "alpha", "prg")], b), "")
        self.assertEqual(d.listing_differences([(1, "zed", "prg<"), (1, "alpha", "prg")], b), "")   # FB gone: fine

    def test_new_and_gone(self):
        b = self.backup(["ZED", "ALPHA"])
        self.assertEqual(d.listing_differences([(1, "zed", "prg"), (1, "new", "prg")], b),
                         "new on the disk: NEW; not on the disk any more: ALPHA")
        self.assertEqual(d.listing_differences([(1, "zed", "prg"), (2, "alpha", "prg")], b),
                         "files were rewritten")


if __name__ == "__main__":
    unittest.main()
