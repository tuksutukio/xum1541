"""Disk → Rename (rename_disk, Antti 2026-12-01): only 18/0 $90–$9F changes, the drive is
told to read the BAM again, and a swapped disk or a bad name is refused."""
import glob
import json
import os

from _common import FakeTools, _bytes, d, make_d64

BAM = d._blk(18, 0) * 256


class RenameDisk(FakeTools):
    def setUp(self):
        super().setUp()
        for p in glob.glob(os.path.join(d.DIR_BACKUP_DIR, "*.json")):
            os.remove(p)
        self.image = self.write_file("disk.d64", make_d64(name="WORK", files=[dict(name="A", sectors=[(1, 0)])]))
        self.original = _bytes(self.image)
        self.scenario(disk=self.image)

    def test_only_the_name_changes(self):
        ok, msg = d.rename_disk("new name", "work")
        self.assertTrue(ok, msg)
        self.assertEqual(msg, 'the disk is now called "NEW NAME"')
        new = _bytes(self.image)
        self.assertEqual(new[BAM + 0x90:BAM + 0xA0], b"NEW NAME" + b"\xa0" * 8)
        diff = [i for i in range(len(new)) if new[i] != self.original[i]]
        self.assertTrue(all(BAM + 0x90 <= i < BAM + 0xA0 for i in diff))
        self.assertEqual([(t, s) for c, t, s in self.jobs_ts() if c == 0x90], [(18, 0)])
        self.assertEqual(self.commands()[-1], "I")              # the DOS reads the BAM again
        b = json.load(open(glob.glob(os.path.join(d.DIR_BACKUP_DIR, "*.json"))[0]))
        self.assertEqual(b["op"], "rename")
        self.assertEqual(bytes.fromhex(b["sectors"]["18/0"])[0x90:0x94], b"WORK")
        # A rename isn't a rearrange: Undo doesn't offer it.
        self.assertEqual(d.last_backup(d._petscii_key(b"WORK"), d._petscii_key(b"01")), (None, None))

    def test_a_swapped_disk_is_refused(self):
        ok, msg = d.rename_disk("x", "other")
        self.assertFalse(ok)
        self.assertIn("isn't the one listed", msg)
        self.assertEqual(_bytes(self.image), self.original)

    def test_bad_names(self):
        self.assertIn("at most 16", d.rename_disk("a" * 17, "work")[1])
        self.assertIn("can't contain", d.rename_disk('a"b', "work")[1])
        self.assertIn("empty", d.rename_disk("  ", "work")[1])
        self.assertIsNone(d.disk_name_problem("games, vol 2"))   # a comma is fine in a BAM name
        self.assertEqual(_bytes(self.image), self.original)

    def test_write_protected(self):
        self.scenario(disk=self.image, write_protected=True)
        ok, msg = d.rename_disk("new", "work")
        self.assertFalse(ok)
        self.assertIn("26, WRITE PROTECT ON", msg)
        self.assertEqual(_bytes(self.image), self.original)

    def test_same_name_writes_nothing(self):
        ok, msg = d.rename_disk("WORK", "work")
        self.assertTrue(ok)
        self.assertIn("already has that name", msg)
        self.assertEqual([c for c, t, s in self.jobs_ts() if c == 0x90], [])
