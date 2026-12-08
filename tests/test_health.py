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
        self.assertEqual(seen, list(range(1, 41)))
        self.assertEqual(res["stalls"], [])
        self.assertEqual(d.extra_tracks(res), "none")
        verdict, lines = d.describe_health(res)
        self.assertEqual(verdict, "Healthy: all 683 sectors read on the first try (a 35-track disk).")
        self.assertEqual(lines, [])
        reads = [c for c in self.calls() if c.startswith("d64copy")]
        self.assertEqual(len(reads), 40)
        self.assertTrue(all(" -r 0 -E always " in c for c in reads))
        self.assertIn("d64copy -s 7 -e 7 -r 0 -E always 8", reads[6])
        # A reset before every track read; beyond 36 also the head to 18 and `I` (the ID
        # the drive learns after a reset comes from the track the head is on).
        calls = self.calls()
        for i, c in enumerate(calls):
            if c.startswith("d64copy"):
                t = int(c.split()[2])
                if t <= 36:
                    self.assertEqual(calls[i - 1], "cbmctrl reset")
                else:
                    before = calls[:i][::-1]
                    self.assertLess(before.index("cbmctrl command 8 I"), before.index("cbmctrl reset"))
        self.assertEqual(res["image"][:174848], _bytes(self.image))
        self.assertEqual(len(res["image"]), 175531)        # 35 tracks: 36–40 hold nothing
        # Reading beyond 35 left the head out there: it ends with the head recovered.
        self.assertEqual(self.commands()[-1], "I")
        self.assertGreater(len(self.calls()) - 1 - self.calls()[::-1].index("cbmctrl command 8 I"),
                           max(i for i, c in enumerate(self.calls()) if c.startswith("d64copy")))

    def test_40_track_disk(self):
        forty = self.write_file("forty.d64", make_d64(tracks=40, name="WORK", ext_bam="speed"))
        self.scenario(disk=forty, dos=True)
        res = d.check_disk_health()
        self.assertEqual(d.extra_tracks(res), "full")
        self.assertEqual(d.describe_health(res)[0],
                         "Healthy: all 768 sectors read on the first try (a 40-track disk).")
        self.assertEqual(res["image"][:196608], _bytes(forty))
        self.assertEqual(len(res["image"]), 197376)

    def test_leftover_40_track_format(self):
        # Tracks 36–40 read, but the BAM is a plain 35-track one: an older 40-track format
        # left under a 35-track format (2026-12-01).
        forty = self.write_file("forty.d64", make_d64(tracks=40, name="WORK"))
        self.scenario(disk=forty, dos=True)
        res = d.check_disk_health()
        self.assertEqual(d.extra_tracks(res), "full")
        self.assertFalse(res["ext_bam"])
        self.assertEqual(d.describe_health(res)[0],
                         "Healthy: all 683 sectors read on the first try (a 35-track disk). Tracks 36–40 "
                         "still hold an older 40-track format that this disk's BAM doesn't use: harmless "
                         "for the standard DOS; Erase removes it.")

    def test_bad_sectors_are_reported_per_track(self):
        self.scenario(disk=self.image, dos=True,
                      d64copy={"19": {"image": self.bad19, "out": "17 blocks copied."}})
        res = d.check_disk_health()
        self.assertEqual(res["tracks"][19][0], 5)
        verdict, lines = d.describe_health(res)
        self.assertEqual(verdict, "2 bad sectors on 1 track (19). Don't trust this disk with data.")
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
        verdict, lines = d.describe_health(res)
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

    def test_nothing_on_tracks_1_and_18_stops(self):
        # An empty 1541 (or an unformatted disk): every read is 21 (no sync). Stop after
        # track 1 and track 18 rather than rattle through 40 (Antti, 2026-12-02).
        blank = self.write_file("blank.d64", make_d64(errors={(t, s): 3 for t in range(1, 36)
                                                               for s in range(d.SECTORS_PER_TRACK[t - 1])}))
        self.scenario(disk=self.image, dos=True, d64copy={str(t): {"image": blank, "out": "0 blocks copied."}
                                                          for t in range(1, 41)})
        seen = []
        res = d.check_disk_health(on_track=lambda t, c, s: seen.append(t))
        self.assertEqual(seen, [1, 18])
        self.assertTrue(res["empty"])
        verdict, lines = d.describe_health(res)
        self.assertTrue(verdict.startswith("Nothing reads on tracks 1 and 18: no disk in drive 8"))
        self.assertEqual(lines, [])

    def test_a_dead_track_1_alone_carries_on(self):
        dead1 = self.write_file("dead1.d64", make_d64(name="WORK", errors={(1, s): 3 for s in range(21)}))
        self.scenario(disk=self.image, dos=True, d64copy={"1": {"image": dead1, "out": "0 blocks copied."}})
        seen = []
        res = d.check_disk_health(on_track=lambda t, c, s: seen.append(t))
        self.assertEqual(seen, [1, 18] + [t for t in range(2, 41) if t != 18])   # 18 read once
        self.assertFalse(res["empty"])
        self.assertIn("21 bad sectors on 1 track (1)", d.describe_health(res)[0])

    def test_cancel_during_the_reset_starts_no_read(self):
        # 2026-12-02: Cancel during the 2 s settle; the read started anyway and held the bus.
        self.scenario(disk=self.image, dos=True)
        ev = threading.Event()
        settle = d.reset_and_settle
        d.reset_and_settle = lambda: ev.set()
        try:
            codes, data, stalled = d.read_track_raw(4, self.state, cancel_event=ev)
        finally:
            d.reset_and_settle = settle
        self.assertEqual((codes, data, stalled), (None, None, False))
        self.assertFalse(any(c.startswith("d64copy") for c in self.calls()))

    def test_cancel_between_tracks(self):
        self.scenario(disk=self.image, dos=True)
        ev = threading.Event()
        res = d.check_disk_health(on_track=lambda t, c, s: t == 3 and ev.set(), cancel_event=ev)
        self.assertTrue(res["cancelled"])
        self.assertEqual(list(res["tracks"]), [1, 2, 3])
        self.assertTrue(d.describe_health(res)[0].startswith("Cancelled after 3 tracks"))


class DiskMoved(FakeTools):
    """2026-12-08: the disk taken out or swapped during a check. The change flag can't show
    it (d64copy's drive code sets it every run), the disk ID d64copy leaves at $12/$13 can."""
    def setUp(self):
        super().setUp()
        self.image = self.write_file("disk.d64", make_d64(name="WORK"))
        self.dead = self.write_file("dead.d64", make_d64(errors={(t, s): 3 for t in range(1, 36)
                                                               for s in range(d.SECTORS_PER_TRACK[t - 1])}))

    def test_taken_out(self):
        self.scenario(disk=self.image, dos=True, disk_ids=["3031"] * 4 + ["0000"],
                      d64copy={str(t): {"image": self.dead, "out": "0 blocks copied."} for t in range(5, 41)})
        seen = []
        res = d.check_disk_health(on_track=lambda t, c, s: seen.append(t))
        self.assertEqual(seen, [1, 2, 3, 4])            # no "no answer" line for track 5
        self.assertEqual(res["moved"], (5, "out"))
        self.assertEqual(list(res["tracks"]), [1, 2, 3, 4])
        verdict = d.describe_health(res)[0]
        self.assertTrue(verdict.startswith("Stopped at track 5: the disk was taken out"), verdict)
        self.assertIn("0 bad sectors on the 4 tracks read", verdict)

    def test_another_disk(self):
        self.scenario(disk=self.image, dos=True, disk_ids=["3031"] * 3 + ["4142"])
        res = d.check_disk_health()
        self.assertEqual(res["moved"], (4, "another disk"))
        self.assertIn("another disk is in the drive", d.describe_health(res)[0])

    def test_damage_without_an_id_change_carries_on(self):
        self.scenario(disk=self.image, dos=True, disk_ids=["3031"],
                      d64copy={"5": {"image": self.dead, "out": "0 blocks copied."}})
        res = d.check_disk_health()
        self.assertIsNone(res["moved"])
        self.assertEqual(len(res["tracks"]), 40)

    def test_a_dead_track_18_never_sets_a_reference(self):
        # The DOS can't read 18: the ID stays 00 00 throughout, and nothing is judged by it.
        self.scenario(disk=self.image, dos=True, disk_ids=["0000"],
                      d64copy={"5": {"image": self.dead, "out": "0 blocks copied."}})
        self.assertIsNone(d.check_disk_health()["moved"])


class Describe(unittest.TestCase):
    def test_unread_sectors_and_ranges(self):
        res = {"tracks": {19: [3] + [0] * 18, 20: [3] + [0] * 18, 22: [1] * 18 + [5]},
               "stalls": [], "lost": None, "cancelled": False}
        verdict, lines = d.describe_health(res)
        self.assertTrue(verdict.startswith("39 bad sectors on 3 tracks (19–20, 22)."), verdict)
        self.assertEqual(lines[0], "Track 19: sector 0: 21, READ ERROR (no sync); sectors "
                                   + ", ".join(str(s) for s in range(1, 19)) + ": not read")
        self.assertEqual(lines[2], "Track 22: sector 18: 23, READ ERROR (checksum)")

    def ok(self, t):
        return [1] * d.SECTORS_PER_TRACK[t - 1]

    def test_decayed_40_track_format(self):
        tracks = {t: self.ok(t) for t in range(1, 37)}
        tracks.update({t: [3] + [0] * 16 for t in range(37, 41)})
        res = {"tracks": tracks, "stalls": [], "lost": None, "cancelled": False}
        self.assertEqual(d.extra_tracks(res), "partial")
        verdict, lines = d.describe_health(res)
        self.assertTrue(verdict.startswith("Tracks 1–35 healthy: all 683 sectors read on the first try. "
                                           "Tracks 36–40 hold a partly unreadable 40-track format "
                                           "(17 of 85 sectors read)"), verdict)
        self.assertEqual(len(lines), 4)                     # tracks 37–40 listed

    def test_unformatted_36_to_40_isnt_a_fault(self):
        tracks = {t: self.ok(t) for t in range(1, 36)}
        tracks[20] = [5] + [1] * 18
        tracks.update({t: [3] + [0] * 16 for t in range(36, 41)})
        res = {"tracks": tracks, "stalls": [], "lost": None, "cancelled": False}
        verdict, lines = d.describe_health(res)
        self.assertEqual(verdict, "1 bad sector on 1 track (20). Don't trust this disk with data.")
        self.assertEqual(lines, ["Track 20: sector 0: 23, READ ERROR (checksum)"])


class App(ArrangeApp):
    """_run_health in its progress window, against the fake drive."""

    def setUp(self):
        super().setUp()
        for name in ("_run_health", "_make_progress_window", "_ask_rom"):
            setattr(self.app, name, getattr(d.DiskMasher, name).__get__(self.app))
        self.text = []
        make = self.app._make_progress_window

        def recording(title):
            prog, pbar, close_btn, append, ps, ev = make(title)
            self.windows.append(prog)
            self.cancel = ev

            def rec(t, raw=False):
                # a track-map row comes as [(text, bad)] pieces (2026-12-09)
                self.text.append("".join(p for p, _ in t) if isinstance(t, list) else t)
                append(t, raw)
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
        self.assertIn("Track  5  ...c.................  20/21", out)
        self.assertIn("Track 37  not formatted", out)
        self.assertIn("1 bad sector on 1 track (5).", out)
        self.assertTrue(self.app._sv.get().startswith("1 bad sector"))
        self.assertEqual(self.windows[-1].title(), "Disk health: problems found")
        self.assertEqual(_bytes(dest)[174848 + d._blk(5, 3)], 5)
        self.assertEqual(self.loaded, [("work_health.d64",)])
        # Nothing written: no format, no erase (execute) or write jobs; only the head
        # recovery's bump and seek.
        self.assertFalse(any(c.startswith("cbmforng") for c in self.calls()))
        self.assertTrue({code for code, _ in self.jobs()} <= {0xC0, 0xB0})

    def test_erase_and_format_first(self):
        self.scenario(disk=self.image, dos=True)
        out = self.go(header=("work", "01", 35))
        calls = self.calls()
        upload = next(i for i, c in enumerate(calls) if c.startswith("cbmctrl upload"))
        fmt = calls.index("cbmforng -r 2 8 work,01")
        first_read = next(i for i, c in enumerate(calls) if c.startswith("d64copy -s 1 "))
        self.assertLess(upload, fmt)
        self.assertLess(fmt, first_read)
        self.assertIn("Healthy: all 683 sectors", out)
        self.assertIn("Erased, formatted and checked", out)
        self.assertEqual(self.windows[-1].title(), "Disk health: healthy")

    def test_cancel_shows_what_was_read(self):
        # 2026-12-01: a cancelled check said only "Cancelled.", dropping the tracks read.
        self.scenario(disk=self.image, dos=True)
        read = d.read_track_raw

        def counting(t, *a, **k):
            if t == 4:
                self.cancel.set()
            return read(t, *a, **k)
        d.read_track_raw = counting
        self.app._cancel_and_recover = lambda ps, ev: None     # the real one resets the bus
        try:
            out = self.go()
        finally:
            d.read_track_raw = read
        self.assertIn("Cancelled after 3 tracks: 0 bad sectors so far.", out)
        self.assertEqual(self.windows[-1].title(), "Health check cancelled")

    def test_erase_and_format_40_tracks(self):
        self.scenario(disk=self.image, dos=True)
        self.go(header=("work", "01", 40))
        self.assertIn("cbmforng -x -r 2 8 work,01", self.calls())


if __name__ == "__main__":
    unittest.main()
