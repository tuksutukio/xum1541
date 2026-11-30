"""Disk → Check health: check_disk_health reads one track at a time without retries
(found 2026-11-30: a whole-disk read hung on a damaged disk and took the drive down; track
reads of the same disk always came back), describe_health reports it, and _run_health runs
it, optionally after Erase and a format."""
import os
import threading
import unittest

from _common import FakeTools, _bytes, d, make_d64
from test_arrange import ArrangeApp


class Engine(FakeTools):
    def setUp(self):
        super().setUp()
        self.image = self.write_file("disk.d64", make_d64(name="WORK"))
        self.bad19 = self.write_file("t19.d64", make_d64(name="WORK", errors={(19, 0): 5, (19, 7): 3}))

    def test_healthy_disk(self):
        self.scenario(disk=self.image, dos=True)
        seen = []
        res = d.check_disk_health(on_track=lambda t, c, s: seen.append(t))
        self.assertEqual(seen, list(range(1, 36)))
        self.assertEqual(res["stalls"], [])
        verdict, lines = d.describe_health(res)
        self.assertTrue(verdict.startswith("Healthy: all 683 sectors"), verdict)
        self.assertEqual(lines, [])
        reads = [c for c in self.calls() if c.startswith("d64copy")]
        self.assertEqual(len(reads), 35)
        self.assertTrue(all(" -r 0 -E always " in c for c in reads))
        self.assertIn("d64copy -s 7 -e 7 -r 0 -E always 8", reads[6])
        # A reset before every track read.
        calls = self.calls()
        for i, c in enumerate(calls):
            if c.startswith("d64copy"):
                self.assertEqual(calls[i - 1], "cbmctrl reset")
        self.assertEqual(res["image"][:174848], _bytes(self.image))
        self.assertEqual(len(res["image"]), 175531)

    def test_bad_sectors_are_reported_per_track(self):
        self.scenario(disk=self.image, dos=True,
                      d64copy={"19": {"image": self.bad19, "out": "17 blocks copied."}})
        res = d.check_disk_health()
        self.assertEqual(res["tracks"][19][0], 5)
        verdict, lines = d.describe_health(res)
        self.assertTrue(verdict.startswith("2 bad sectors on 1 track (19)."), verdict)
        self.assertIn("Don't trust", verdict)
        self.assertEqual(lines, ["Track 19: sector 0: 23, READ ERROR (checksum); "
                                 "sector 7: 21, READ ERROR (no sync)"])
        # The image's error table marks them.
        self.assertEqual(res["image"][174848 + d._blk(19, 0)], 5)
        self.assertEqual(res["image"][174848 + d._blk(20, 0)], 1)

    def test_a_hang_resets_and_carries_on(self):
        self.scenario(disk=self.image, dos=True, hang_once={"d64copy": 3})
        old, d.HEALTH_TRACK_STALL = d.HEALTH_TRACK_STALL, 1
        try:
            res = d.check_disk_health(tracks=3)
        finally:
            d.HEALTH_TRACK_STALL = old
        self.assertEqual(res["stalls"], [1])
        self.assertIsNone(res["tracks"][1])
        self.assertEqual(res["tracks"][2], [1] * 21)
        self.assertIsNone(res["lost"])
        verdict, lines = d.describe_health(res, tracks=3)
        self.assertIn("1 unreadable track", verdict)
        self.assertEqual(lines, ["Track  1: no answer (the read hung after this)"])

    def test_drive_gone_after_a_hang_stops(self):
        self.scenario(disk=self.image, dos=True, hang_once={"d64copy": 3}, detect="")
        old, d.HEALTH_TRACK_STALL = d.HEALTH_TRACK_STALL, 1
        try:
            res = d.check_disk_health()
        finally:
            d.HEALTH_TRACK_STALL = old
        self.assertEqual(res["lost"], 1)
        self.assertEqual(list(res["tracks"]), [1])
        self.assertIn("stopped answering after track 1", d.describe_health(res)[0])

    def test_cancel_between_tracks(self):
        self.scenario(disk=self.image, dos=True)
        ev = threading.Event()
        res = d.check_disk_health(on_track=lambda t, c, s: t == 3 and ev.set(), cancel_event=ev)
        self.assertTrue(res["cancelled"])
        self.assertEqual(list(res["tracks"]), [1, 2, 3])
        self.assertTrue(d.describe_health(res)[0].startswith("Cancelled after 3 of 35 tracks"))


class Describe(unittest.TestCase):
    def test_unread_sectors_and_ranges(self):
        res = {"tracks": {19: [3] + [0] * 18, 20: [3] + [0] * 18, 22: [1] * 18 + [5]},
               "stalls": [], "lost": None, "cancelled": False}
        verdict, lines = d.describe_health(res)
        self.assertTrue(verdict.startswith("39 bad sectors on 3 tracks (19–20, 22)."), verdict)
        self.assertEqual(lines[0], "Track 19: sector 0: 21, READ ERROR (no sync); sectors "
                                   + ", ".join(str(s) for s in range(1, 19)) + ": not read")
        self.assertEqual(lines[2], "Track 22: sector 18: 23, READ ERROR (checksum)")


class App(ArrangeApp):
    """_run_health in its progress window, against the fake drive."""

    def setUp(self):
        super().setUp()
        for name in ("_run_health", "_make_progress_window"):
            setattr(self.app, name, getattr(d.DiskMasher, name).__get__(self.app))
        self.text = []
        make = self.app._make_progress_window

        def recording(title):
            prog, pbar, close_btn, append, ps, ev = make(title)
            self.windows.append(prog)

            def rec(t):
                self.text.append(t)
                append(t)
            return prog, pbar, close_btn, rec, ps, ev
        self.windows = []
        self.app._make_progress_window = recording
        self.loaded = []
        self.app.fs_pane._load = lambda *a: self.loaded.append(a)
        self.image = self.write_file("disk.d64", make_d64(name="WORK"))

    def go(self, header=None, path=None):
        self.app._run_health(header, path)
        self.pump(lambda: self.app._ops == 0, timeout=30)
        self.root.update()
        return "".join(self.text)

    def test_check_and_save(self):
        bad = self.write_file("t5.d64", make_d64(name="WORK", errors={(5, 3): 5}))
        self.scenario(disk=self.image, dos=True, d64copy={"5": {"image": bad, "out": ""}})
        dest = os.path.join(self.state, "work_health.d64")
        out = self.go(path=dest)
        self.assertIn("Track  5: 3: 23, READ ERROR (checksum)", out)
        self.assertIn("1 bad sector on 1 track (5).", out)
        self.assertTrue(self.app._sv.get().startswith("1 bad sector"))
        self.assertEqual(self.windows[-1].title(), "Disk health: problems found")
        self.assertEqual(_bytes(dest)[174848 + d._blk(5, 3)], 5)
        self.assertEqual(self.loaded, [("work_health.d64",)])
        self.assertFalse(any(c.startswith(("cbmforng", "cbmctrl upload")) for c in self.calls()))

    def test_erase_and_format_first(self):
        self.scenario(disk=self.image, dos=True)
        out = self.go(header=("work", "01"))
        calls = self.calls()
        upload = next(i for i, c in enumerate(calls) if c.startswith("cbmctrl upload"))
        fmt = calls.index("cbmforng -r 2 8 work,01")
        first_read = next(i for i, c in enumerate(calls) if c.startswith("d64copy -s 1 "))
        self.assertLess(upload, fmt)
        self.assertLess(fmt, first_read)
        self.assertIn("Healthy: all 683 sectors", out)
        self.assertIn("Erased, formatted and checked", out)
        self.assertEqual(self.windows[-1].title(), "Disk health: healthy")


if __name__ == "__main__":
    unittest.main()
