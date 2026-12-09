"""The track map in the Salvage and Check health windows (Antti, 2026-12-09): one row per
track, one ASCII character per sector, bad ones red; the counts line up whatever the zone."""
import unittest

from _common import d, make_d64


def text(pieces):
    return "".join(p for p, _ in pieces)


def red(pieces):
    return "".join(p for p, bad in pieces if bad)


class Rows(unittest.TestCase):
    def test_a_clean_track(self):
        row = d.map_row(1, [1] * 21)
        self.assertEqual(text(row), "Track  1  " + "." * 21 + "  21/21\n")
        self.assertEqual(red(row), "")

    def test_marks_and_red(self):
        codes = [1, 2, 3, 4, 5, 9, 0x0B, 6, 0] + [1] * 12
        row = d.map_row(15, codes)
        self.assertEqual(text(row), "Track 15  .hsdckix " + "." * 12 + "  13/21\n")
        self.assertEqual(red(row), "hsdckix")             # not-read (blank) isn't red

    def test_shorter_zones_keep_the_count_column(self):
        self.assertEqual(len(text(d.map_row(1, [1] * 21))), len(text(d.map_row(31, [1] * 17))))

    def test_no_answer_and_a_note(self):
        self.assertEqual(text(d.map_row(7, None, "(hung; reset)")), "Track  7  no answer  (hung; reset)\n")
        self.assertTrue(text(d.map_row(7, [1] * 21, "(hung; reset)")).endswith("21/21  (hung; reset)\n"))

    def test_the_legend_fits_the_window(self):
        for line in d.MAP_LEGEND.splitlines():           # 680 px holds ~81 chars of Menlo 10
            self.assertLessEqual(len(line), 80)


class OnDemand(unittest.TestCase):
    """The map for an image in the left pane (salvage.image_map), from its error table."""

    def test_no_error_table_no_map(self):
        self.assertIsNone(d.image_map(make_d64()))
        self.assertIsNone(d.image_map(make_d64(tracks=40)))

    def test_rows_and_the_file_report(self):
        img = make_d64(files=[{"name": "GOOD", "sectors": [(1, 0), (1, 1)]},
                              {"name": "BROKEN", "sectors": [(2, 0), (2, 1)]}],
                       errors={(2, 1): 0x03, (15, 3): 0x03})   # BROKEN's second block: no sync
        out = d.image_map(img)
        t = text(out)
        self.assertIn("Track  2  .s" + "." * 19 + "  20/21\n", t)
        self.assertIn("Track 15  ...s" + "." * 17 + "  20/21\n", t)
        self.assertIn("Track 35  " + "." * 17, t)
        self.assertNotIn("Track 36", t)
        self.assertNotIn("blank not read", t)
        self.assertIn("Files: 1 whole, 1 partial.", t)
        self.assertIn("BROKEN", t)
        self.assertEqual(red(out), "ss")

    def test_forty_tracks_and_unread_sectors(self):
        img = make_d64(tracks=40, errors={(39, s): 0x00 for s in range(17)})
        t = text(d.image_map(img))
        self.assertIn("Track 40  ", t)
        self.assertIn("Track 39  " + " " * 21 + "   0/17\n", t)
        self.assertIn("blank not read", t)


if __name__ == "__main__":
    unittest.main()
