"""Cross-linked files: analyze_image finds sectors claimed twice (2026-11-26: NOTES and
USERDATA shared 2/0 after a failed write), and sectors in use that the BAM marks free (how
a cross-link starts); describe_cross_links reports them; Rebuild asks before separating."""
import os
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
        self.assertTrue(any(l.startswith("Cross-linked:") for l in d.describe_image(d.analyze_image(img))))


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
            return yes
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

    def test_no_question_without_cross_links(self):
        self.go(self.disk([dict(name="ALPHA", sectors=[(1, 0)], data=b"\x01\x08hi")]), False)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
