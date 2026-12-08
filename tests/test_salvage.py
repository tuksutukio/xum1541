"""Read → Salvage image… (salvage_disk, 2026-12-02): our drive code (drive/salv.s) finds each
sector's header by its sector and track bits only and reads the data block raw; the Mac
decodes it. A damaged header (27) no longer hides its data, nothing goes through the DOS, a
failed sector is retried, checksum-failed captures are kept (voted when there are several)."""
import os
import tempfile
import threading
import unittest

from _common import ROM_STANDIN, _bytes, d, make_d64

SPT = d.SECTORS_PER_TRACK


def payload(t, s):
    return bytes([t, s]) + bytes([((t * 37 + s * 11 + i * 3) & 0xFF) or 0x55 for i in range(2, 256)])


def data_block(data):
    x = 0
    for b in data:
        x ^= b
    return d.gcr_encode(bytes([0x07]) + data + bytes([x, 0, 0])) + b"\x55"     # 326 bytes


class Gcr(unittest.TestCase):
    def test_round_trip_and_header_marker(self):
        raw = data_block(payload(3, 4))
        self.assertEqual(len(raw), 326)
        self.assertEqual(d.decode_data_block(raw)[:2], (0x01, payload(3, 4)))
        self.assertEqual(d.gcr_encode(bytes([0x08, 0x5A, 3, 1]))[0], 0x52)     # the ROM's $52

    def test_want_ignores_the_header_checksum(self):
        for chk in (0x00, 0x5A, 0xFF):
            g = d.gcr_encode(bytes([0x08, chk, 7, 20]))
            self.assertEqual(bytes([g[2] & 0x0F, g[3], g[4]]), d.salvage_want(20, 7))
        self.assertNotEqual(d.salvage_want(20, 7), d.salvage_want(20, 8))
        self.assertNotEqual(d.salvage_want(20, 7), d.salvage_want(21, 7))

    def test_a_slip_shows_where_the_damage_starts(self):
        raw = bytearray(data_block(payload(5, 1)))
        bits = "".join(format(x, "08b") for x in raw)
        bits = bits[:1000] + bits[1001:] + "0"        # one bit lost at byte ~100
        raw = bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))
        code, data, _, bad = d.decode_data_block(raw)
        self.assertEqual(code, 0x05)
        self.assertEqual(data[:98], payload(5, 1)[:98])     # good up to the slip


class Duration(unittest.TestCase):
    def test_minutes_and_seconds(self):
        self.assertEqual(d.duration_text(978.4), "16 min 18 s")
        self.assertEqual(d.duration_text(42), "42 s")
        self.assertEqual(d.duration_text(60), "1 min 0 s")


class SalvDrive:
    """salv.s in-process: an E0 job looks up the wanted sector (WANT bytes, header table)
    in an image and answers as the drive would. errors: {(t, s): code} with 3 (no sync), 2
    (no header), 5 (data damaged from byte ~100 on), 9 (header checksum bad: salv.s reads the
    data anyway); flaky: {(t, s): failures before it reads}."""
    def __init__(self, img, errors, flaky=None):
        self.img, self.errors, self.flaky = img, errors, dict(flaky or {})
        self.mem = bytearray(0x10000)
        for addr, rom in ROM_STANDIN.items():
            self.mem[addr:addr + len(rom)] = rom
        self.jobs = []

    def write(self, addr, data, *a, **k):
        self.mem[addr:addr + len(data)] = data
        return True

    def read(self, addr, count, *a, **k):
        return bytes(self.mem[addr:addr + count])

    def job(self, code, *a, **k):
        t, s = self.mem[d._HDR2], self.mem[d._HDR2 + 1]
        self.jobs.append((code, t, s))
        if code != 0xE0:
            return 1
        assert self.mem[0x0500:0x0500 + len(d.SALV_CODE)] == d.SALV_CODE
        want = bytes(self.mem[d._SALV_WANT:d._SALV_WANT + 3])
        sec = next((x for x in range(SPT[t - 1]) if d.salvage_want(t, x) == want), None) if t <= 35 else None
        if sec is None:
            return 3
        if self.flaky.get((t, sec), 0) > 0:
            self.flaky[(t, sec)] -= 1
            return 2
        e = self.errors.get((t, sec), 1)
        if e in (2, 3):
            return e
        o = d._blk(t, sec) * 256
        raw = bytearray(data_block(self.img[o:o + 256]))
        if e == 5:                  # damaged differently on each read
            raw[130:] = bytes((x * 7 + len(self.jobs)) & 0xFF for x in range(len(raw) - 130))
        if e == 6:                  # damaged the same way on every read
            raw[130:] = bytes((x * 7) & 0xFF for x in range(len(raw) - 130))
        self.mem[0x0600:0x0700] = raw[:256]
        self.mem[0x01BA:0x0200] = raw[256:326]
        return 1


class Salvage(unittest.TestCase):
    def run_on(self, errors, flaky=None, cancel_after=None, foreign_rom=False, moved_at=None,
               speeder=False, confirm_rom=None, on_sector=None):
        raw = {(t, s): payload(t, s) for t in range(1, 36) for s in range(SPT[t - 1])}
        img = make_d64(name="WORK", raw=raw)
        drv = SalvDrive(img, errors, flaky)
        if foreign_rom:
            drv.mem[0xF969] ^= 0xFF
        if speeder:                     # the entry points kept, the job loop changed
            drv.mem[0xF300] ^= 0xFF
        saved = (d._drive_mem_write, d._drive_job, d._drive_mem_read, d.reset_and_settle, d.recover_head,
                 d._run_bounded, d.drive_status)
        d._drive_mem_write, d._drive_job, d._drive_mem_read = drv.write, drv.job, drv.read
        d.reset_and_settle, d.recover_head = lambda: None, lambda bump=True: None
        d._run_bounded = lambda cmd, *a, **k: (0, " 8: 1540 or 1541") if cmd[:2] == ["cbmctrl", "detect"] else (0, "")
        d.drive_status = lambda *a, **k: (0, "00, ok,00,00")
        ev = threading.Event()
        try:
            seen = []
            def on_track(t, c):
                seen.append(t)
                if cancel_after == t:
                    ev.set()
                if moved_at == t:
                    drv.mem[d.WPSW] = 1         # the drive latched a sensor change
            res = d.salvage_disk(on_track, cancel_event=ev, confirm_rom=confirm_rom, on_sector=on_sector)
        finally:
            (d._drive_mem_write, d._drive_job, d._drive_mem_read, d.reset_and_settle, d.recover_head,
             d._run_bounded, d.drive_status) = saved
        return img, res, seen, drv.jobs

    def test_a_healthy_disk_reads_whole(self):
        img, res, seen, jobs = self.run_on({})
        self.assertEqual(seen, list(range(1, 41)))
        self.assertEqual(len(res["image"]), 175531)            # 36–40 hold nothing: 35 tracks
        self.assertEqual(res["image"][:174848], img[:174848])
        self.assertEqual(set(res["image"][174848:]), {1})
        self.assertEqual(d.describe_salvage(res), ("Read 683 of 683 sectors.", []))
        self.assertEqual(jobs[0], (0xC0, 1, 0))                 # a bump first
        self.assertEqual(sum(1 for j in jobs if j[0] == 0xE0), 683 + 5)    # 36–40: one try a track
        self.assertEqual(res["raw"], {})

    def test_damage_kinds(self):
        errors = {(26, s): 9 for s in range(18)}                # all headers bad: data still read
        errors.update({(2, 3): 5, (1, 7): 2})
        img, res, _, jobs = self.run_on(errors, flaky={(20, 2): 2})
        o = d._blk(26, 4) * 256
        self.assertEqual(res["image"][o:o + 256], img[o:o + 256])
        o = d._blk(20, 2) * 256
        self.assertEqual(res["image"][o:o + 256], img[o:o + 256])            # read on the third try
        o = d._blk(2, 3) * 256
        self.assertEqual(res["image"][o:o + 100], img[o:o + 100])            # the good start kept
        table = res["image"][174848:]
        self.assertEqual((table[d._blk(2, 3)], table[d._blk(1, 7)], table[d._blk(26, 0)]), (5, 2, 1))
        self.assertEqual(sum(1 for j in jobs if j[:3] == (0xE0, 2, 3)), d.SALVAGE_TRIES)   # differing reads
        self.assertEqual(sum(1 for j in jobs if j[:3] == (0xE0, 1, 7)), d.SALVAGE_SAME)    # the same failure
        self.assertEqual(len(res["raw"][(2, 3)]), d.SALVAGE_TRIES)           # every capture kept
        summary, lines = d.describe_salvage(res)
        self.assertEqual(summary, "Read 681 of 683 sectors, and kept 1 more whose checksum was wrong "
                                  "(some of their bytes may be wrong).")

    def test_a_garbled_block_matching_its_checksum_isnt_ok(self):
        # 2026-12-02, 35/0: the fifth of five damaged reads matched its checksum by chance.
        raw = bytearray(data_block(bytes(256)))
        raw[120] = 0x00                                       # 00000: no such GCR code
        code, data, chk, bad = d.decode_data_block(bytes(raw))
        x = 0
        for b in data:
            x ^= b
        raw[-30:] = d.gcr_encode(bytes([0x07]))[:1] * 30      # keep it garbled either way
        self.assertEqual(d.decode_data_block(bytes(raw))[0], 0x05)
        self.assertIsNotNone(bad)

    def test_no_sync_skips_the_rest_of_the_track(self):
        _, res, _, jobs = self.run_on({})
        self.assertEqual(res["tracks"][36], [3] * 17)
        self.assertEqual([j for j in jobs if j[0] == 0xE0 and j[1] == 36], [(0xE0, 36, 0)])

    def test_a_foreign_rom_runs_nothing(self):
        _, res, seen, jobs = self.run_on({}, foreign_rom=True)
        self.assertIn("ROM differs", res["error"])
        self.assertEqual((seen, jobs), ([], []))
        self.assertTrue(d.describe_salvage(res)[0].startswith("Not started: drive 8's ROM differs"))

    def test_three_identical_damaged_reads_stop_it(self):
        img, res, _, jobs = self.run_on({(3, 3): 6})              # 6: damaged the same way every time
        self.assertEqual(sum(1 for j in jobs if j[:3] == (0xE0, 3, 3)), d.SALVAGE_SAME)
        self.assertEqual(res["image"][174848 + d._blk(3, 3)], 5)
        o = d._blk(3, 3) * 256
        self.assertEqual(res["image"][o:o + 100], img[o:o + 100])

    def test_a_speeder_rom_asks_first(self):
        # 2026-12-09 (Antti): a ROM that keeps our entry points but isn't stock around them.
        asked = []
        _, res, seen, jobs = self.run_on({}, speeder=True, confirm_rom=lambda: asked.append(1) or False)
        self.assertEqual(asked, [1])
        self.assertIn("ROM is modified", res["error"])
        self.assertEqual((seen, [j for j in jobs if j[0] == 0xE0]), ([], []))
        _, res, seen, _ = self.run_on({}, speeder=True, confirm_rom=lambda: True)
        self.assertIsNone(res["error"])
        self.assertEqual(len(seen), 40)

    def test_every_sector_reported_once_in_order(self):
        # The live map (2026-12-09): each sector as it's settled; a no-sync track's rest at once.
        seen = []
        _, res, _, _ = self.run_on({(2, 3): 2}, on_sector=lambda t, s, c: seen.append((t, s, c)))
        want = [(t, s) for t in range(1, 41) for s in range(SPT[t - 1])]
        self.assertEqual([(t, s) for t, s, _ in seen], want)
        self.assertEqual([c for t, s, c in seen if (t, s) == (2, 3)], [2])
        self.assertEqual({c for t, s, c in seen if t == 36}, {3})

    def test_a_stock_rom_asks_nothing(self):
        asked = []
        _, res, _, _ = self.run_on({}, confirm_rom=lambda: asked.append(1) or True)
        self.assertEqual(asked, [])
        self.assertIsNone(res["error"])

    def test_without_a_confirm_a_speeder_rom_runs_as_before(self):
        _, res, seen, _ = self.run_on({}, speeder=True)
        self.assertIsNone(res["error"])
        self.assertEqual(len(seen), 40)

    def test_disk_taken_out(self):
        # 2026-12-08: the reset at the start set the flag; it's cleared, so a set flag after
        # a track is a change since.
        _, res, seen, _ = self.run_on({(3, s): 3 for s in range(10, 21)}, moved_at=3)
        self.assertEqual(seen, [1, 2, 3])
        self.assertEqual(res["moved"], 3)
        summary, lines = d.describe_salvage(res)
        self.assertTrue(summary.startswith("Stopped at track 3: the disk was taken out"))
        self.assertEqual(lines, ["Track  3: the disk was taken out or moved during this track; 11 sectors not read"])

    def test_cancel(self):
        _, res, _, _ = self.run_on({}, cancel_after=2)
        self.assertTrue(res["cancelled"])
        self.assertEqual(list(res["tracks"]), [1, 2])
        self.assertTrue(d.describe_salvage(res)[0].startswith("Cancelled after 2 tracks. Read 42 of 683"))


class Files(unittest.TestCase):
    """The per-file report after a salvage (Antti, 2026-12-09)."""
    DATA = bytes(range(256)) * 3                    # 768 bytes: 4 blocks

    def image(self, errors):
        return make_d64(name="WORK", errors=errors, files=[
            {"name": "GAME", "sectors": [(1, 0), (1, 10), (2, 0), (2, 10)], "data": self.DATA},
            {"name": "NOTES", "type": 0x81, "sectors": [(3, 0), (3, 10)]},
            {"name": "LEVELS", "sectors": [(4, 0), (4, 10), (5, 0)]},
            {"name": "INTRO", "sectors": [(6, 0)]},
            {"name": "----", "type": 0x80, "sectors": []},          # a DEL separator
        ])

    def test_states(self):
        img = self.image({(3, 10): 5, (4, 10): 3, (6, 0): 2})
        rep = d.salvage_files(img)
        got = {f["name"]: (f["state"], len(f["chain"])) for f in rep["files"]}
        self.assertEqual(got, {"GAME": ("whole", 4), "NOTES": ("doubtful", 2),
                               "LEVELS": ("partial", 1), "INTRO": ("lost", 0)})
        summary, lines = d.describe_files(rep)
        self.assertEqual(summary, "Files: 1 whole, 1 doubtful, 1 partial, 1 lost.")
        # Grouped, problems first, counts aligned, t/s places (Antti, 2026-12-09).
        self.assertEqual(lines, [
            "Lost (the first block didn't read):",
            "  INTRO   PRG    1 block   6/0: no header",
            "",
            "Partial (read up to a block that didn't):",
            "  LEVELS  PRG    1 of 3 blocks   4/10: no sync",
            "",
            "Doubtful (every block there, some with a wrong checksum: some bytes may be wrong):",
            "  NOTES   SEQ    2 blocks   1 block with a wrong checksum",
            "",
            "Whole:",
            "  GAME    PRG    4 blocks"])

    def test_the_whole_files_are_saved_byte_for_byte(self):
        img = self.image({(4, 10): 3})
        rep = d.salvage_files(img)
        with tempfile.TemporaryDirectory() as tmp:
            paths = d.save_whole_files(rep, img, os.path.join(tmp, "out"))
            self.assertEqual(sorted(os.path.basename(p) for p in paths), ["game.prg", "intro.prg", "notes.seq"])
            self.assertEqual(_bytes(os.path.join(tmp, "out", "game.prg")), self.DATA)

    def test_no_directory(self):
        rep = d.salvage_files(self.image({(18, 1): 3}))
        self.assertEqual(rep["directory"], "unread")
        self.assertEqual(d.describe_files(rep)[0], "The directory didn't read, so there's no file list.")

    def test_a_chain_into_nowhere(self):
        img = make_d64(name="WORK", errors={}, files=[{"name": "X", "sectors": [(1, 0)], "link": (99, 0)}])
        f = d.salvage_files(img)["files"][0]
        self.assertEqual((f["state"], f["note"]), ("partial", "the chain goes wrong after block 1"))


if __name__ == "__main__":
    unittest.main()
