"""Cross-linked files: analyze_image finds sectors claimed twice (2026-11-26: NOTES and
USERDATA shared 2/0 after a failed write), and sectors in use that the BAM marks free (how
a cross-link starts); describe_cross_links reports them; Rebuild asks before separating."""
import os
import tempfile
import unittest

from _common import _bytes, d, make_d64
from test_arrange import ArrangeApp


def free_in_bam(img, t, s):
    """img with sector t/s marked free in its BAM (bitmap bit set, count up by one)."""
    img = bytearray(img)
    o = d._blk(18, 0) * 256 + 4 * t
    img[o + 1 + s // 8] |= 1 << (s % 8)
    img[o] += 1
    return bytes(img)


class Detect(unittest.TestCase):
    def test_clean_disk(self):
        info = d.analyze_image(make_d64(files=[dict(name="A", sectors=[(1, 0), (1, 10)]),
                                               dict(name="B", sectors=[(2, 0)])]))
        self.assertEqual(info["cross_links"], [])
        self.assertEqual(info["free_but_used"], [])
        self.assertEqual(d.describe_cross_links(info), [])

    def test_shared_last_sector(self):
        img = make_d64(files=[dict(name="NOTES", sectors=[(1, 0), (2, 0)]),
                              dict(name="USERDATA", sectors=[(3, 0), (2, 0)])])
        info = d.analyze_image(img)
        self.assertEqual(info["cross_links"], [{"sector": (2, 0), "owners": ["NOTES", "USERDATA"]}])
        self.assertEqual(info["problems"], [])           # Sort may still reorder this disk
        self.assertEqual(d.describe_cross_links(info), [
            'Cross-linked: "NOTES" and "USERDATA" share 1 sector (2/0). Changing one changes the '
            'other, and scratching one frees sectors the other still uses. Rebuild gives each its '
            'own copy.'])

    def test_chain_joining_another_file_midway(self):
        img = make_d64(files=[dict(name="DELTA", sectors=[(3, 0), (3, 10), (3, 20), (4, 0)]),
                              dict(name="GAMMA", sectors=[(5, 0), (3, 10), (3, 20), (4, 0)])])
        info = d.analyze_image(img)
        self.assertEqual([c["sector"] for c in info["cross_links"]], [(3, 10), (3, 20), (4, 0)])
        self.assertIn('"DELTA" and "GAMMA" share 3 sectors (3/10, 3/20, 4/0)',
                      d.describe_cross_links(info)[0])

    def test_chain_into_the_directory(self):
        img = make_d64(files=[dict(name="STRAY", sectors=[(5, 0), (18, 1)])])
        info = d.analyze_image(img)
        self.assertEqual(info["cross_links"], [{"sector": (18, 1), "owners": ["(directory)", "STRAY"]}])
        self.assertTrue(d.describe_cross_links(info)[0].startswith(
            'Cross-linked: (directory) and "STRAY" share 1 sector (18/1).'))

    def test_in_use_but_free_in_the_bam(self):
        img = free_in_bam(make_d64(files=[dict(name="FREEBIE", sectors=[(6, 0), (6, 10)])]), 6, 10)
        info = d.analyze_image(img)
        self.assertEqual(info["free_but_used"], [((6, 10), "FREEBIE")])
        self.assertEqual(d.describe_cross_links(info), [
            'In use but marked free in the BAM: 1 sector (6/10, used by "FREEBIE"). The next file '
            "written can take it and cross-link. Rebuild writes a fresh BAM; the drive's Validate "
            "(V) fixes the BAM too."])

    def test_report_includes_it(self):
        img = make_d64(files=[dict(name="A", sectors=[(1, 0), (2, 0)]),
                              dict(name="B", sectors=[(3, 0), (2, 0)])])
        lines = d.describe_image(d.analyze_image(img))
        self.assertIn('• Cross-linked: "A" and "B" share 1 sector (2/0).', lines)
        self.assertIn("", lines)                                  # then the explanation
        self.assertTrue(lines[-1].startswith("Cross-linked files affect each other"))


class SameFileAndHidden(unittest.TestCase):
    def test_one_file_listed_twice_isnt_a_cross_link(self):
        img = make_d64(files=[dict(name="GAME", sectors=[(1, 0), (1, 10)]),
                              dict(name="*", sectors=[(1, 0), (1, 10)])])
        info = d.analyze_image(img)
        self.assertEqual(info["same_file"], [["GAME", "*"]])
        self.assertEqual(info["cross_links"], [])
        self.assertTrue(d.describe_cross_links(info)[0].startswith(
            'Listed more than once: "GAME" and "*" are one file'))

    def test_same_start_but_another_type_is_a_cross_link(self):
        # 2026-11-26: NOTES (SEQ) and USERDATA (USR) both at 2/0 after a failed write.
        img = make_d64(files=[dict(name="NOTES", sectors=[(2, 0)], type=0x81),
                              dict(name="USERDATA", sectors=[(2, 0)], type=0x83)])
        info = d.analyze_image(img)
        self.assertEqual(info["same_file"], [])
        self.assertEqual(info["cross_links"], [{"sector": (2, 0), "owners": ["NOTES", "USERDATA"]}])

    def hidden(self, raw, free=()):
        img = make_d64(files=[dict(name="A", sectors=[(1, 0)])], raw=raw)
        for t, s in free:
            img = free_in_bam(img, t, s)
        return d.analyze_image(img)["hidden"]

    def test_hidden_data(self):
        junk = bytes(range(256))
        self.assertEqual(self.hidden({(5, 3): junk}), [(5, 3)])              # allocated, no file
        self.assertEqual(self.hidden({(5, 3): junk}, free=[(5, 3)]), [])      # free: a scratched file's leftovers
        self.assertEqual(self.hidden({(18, 9): junk}, free=[(18, 9)]), [(18, 9)])   # track 18, outside the directory
        self.assertEqual(self.hidden({(5, 3): bytes(256)}), [])               # blank
        self.assertEqual(self.hidden({(5, 3): bytes([0x4B]) + bytes([1]) * 255}), [])   # DOS format fill
        line = d.describe_hidden({"hidden": [(5, 3)]})[0]
        self.assertTrue(line.startswith("Data outside the files: 1 sector holds data that no file"), line)


@unittest.skipIf(d._C1541 is None, "VICE's c1541 not found")
class RebuildTwins(unittest.TestCase):
    def test_a_file_listed_twice_stays_one_file(self):
        data = bytes(range(256)) * 2
        src = make_d64(name="WORK", files=[dict(name="GAME", sectors=[(3, 0), (3, 10)], data=data[:400]),
                                           dict(name="*", sectors=[(3, 0), (3, 10)], data=data[:400]),
                                           dict(name="OTHER", sectors=[(4, 0)], data=b"\x01\x08hi")])
        out = os.path.join(tempfile.mkdtemp(), "r.d64")
        self.assertIsNone(d.rebuild_image(src, out))
        new = _bytes(out)
        info = d.analyze_image(new)
        self.assertEqual(info["same_file"], [["GAME", "*"]])
        self.assertEqual(info["cross_links"], [])
        self.assertEqual(info["free_but_used"], [])
        self.assertEqual(info["hidden"], [])
        e = [x for _, x in d._listed_entries(new)]
        self.assertEqual(e[0][3:5], e[1][3:5])
        self.assertEqual(e[1][30], 2)
        self.assertEqual(d.image_file_data(new, e[1][3], e[1][4]), data[:400])
        bam = d._blk(18, 0) * 256
        free = sum(new[bam + 4 * t] for t in range(1, 36) if t != 18)
        self.assertEqual(free, 664 - 3)                       # GAME's 2 blocks and OTHER's 1


@unittest.skipIf(d._C1541 is None, "VICE's c1541 not found")
class RebuildAsks(ArrangeApp):
    def setUp(self):
        super().setUp()
        self.asked = []
        self._ask, self._info = d.messagebox.askyesno, d.messagebox.showinfo
        self.infos = []
        d.messagebox.showinfo = lambda *a, **k: self.infos.append(a)

    def tearDown(self):
        d.messagebox.askyesno, d.messagebox.showinfo = self._ask, self._info
        super().tearDown()

    def crosslinked(self):
        a = bytes(range(256)) * 2
        return self.disk([dict(name="NOTES", sectors=[(1, 0), (2, 0)], data=a[:400]),
                          dict(name="USERDATA", sectors=[(3, 0), (2, 0)], data=a[:400])])

    def go(self, listing, yes):
        def ask(title, text, **kw):
            self.asked.append(text)
            self.defaults.append(kw.get("default"))
            return yes
        self.defaults = []
        d.messagebox.askyesno = ask
        self.app._run_rebuild(listing, os.path.join(self.state, "orig.d64"), False, False)
        self.pump(lambda: self.app._ops == 0, timeout=30)

    def test_yes_separates(self):
        self.go(self.crosslinked(), True)
        self.assertEqual(len(self.asked), 1)
        self.assertIn('"NOTES" and "USERDATA" share 1 sector (2/0)', self.asked[0])
        self.assertEqual(self.errors, [])
        self.assertIn("Cross-linked files now have their own copies", self.app._sv.get())
        self.assertEqual(d.analyze_image(_bytes(self.image))["cross_links"], [])

    def test_no_leaves_the_disk_alone(self):
        self.go(self.crosslinked(), False)
        self.assertEqual(_bytes(self.image), self.original)
        self.assertEqual(self.errors, [])                     # a choice, not an error
        self.assertIn("left as they are", self.infos[0][1])
        self.assertIn("The disk was not changed.", self.infos[0][1])

    def hidden_disk(self):
        listing = self.disk([dict(name="ALPHA", sectors=[(1, 0)], data=b"\x01\x08hi")])
        img = bytearray(_bytes(self.image))
        o = d._blk(9, 2) * 256
        img[o:o + 256] = bytes(range(256))                  # loader data, allocated, no file
        with open(self.image, "wb") as f:
            f.write(img)
        self.original = bytes(img)
        return listing

    def test_hidden_data_no_is_the_default(self):
        self.go(self.hidden_disk(), False)
        self.assertEqual(len(self.asked), 1)
        self.assertIn("Data outside the files: 1 sector", self.asked[0])
        self.assertIn("Rebuild anyway", self.asked[0])
        self.assertEqual(self.defaults, ["no"])
        self.assertEqual(_bytes(self.image), self.original)
        self.assertIn("data outside its files", self.infos[0][1])

    def test_hidden_data_yes_rebuilds(self):
        self.go(self.hidden_disk(), True)
        self.assertEqual(self.errors, [])
        self.assertIn("1 sector(s) of data outside the files were left out", self.app._sv.get())
        self.assertEqual(d.analyze_image(_bytes(self.image))["hidden"], [])

    def test_no_question_without_cross_links(self):
        self.go(self.disk([dict(name="ALPHA", sectors=[(1, 0)], data=b"\x01\x08hi")]), False)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
