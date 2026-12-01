"""Disk → Undo after FB-ify (undo_rearrange, Antti 2026-12-01): the added FB files are
scratched and the old order comes back, but only while the disk holds exactly the files
the backup knew; anything else would bring back an old directory over reused sectors."""
import json
import os
import unittest

from _common import _bytes, d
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


if __name__ == "__main__":
    unittest.main()
