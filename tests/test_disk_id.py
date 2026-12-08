"""The right pane's disk ID is its two characters, also when the listing joins the DOS type
to it (the Lykia disk: `0 ."- lykia - c64   " 2022`). 2026-12-08: Undo found no backup for
that disk, since it looked for ID "2022"."""
from _common import d
from test_busy import BusyApp


class PaneId(BusyApp):
    def setUp(self):
        super().setUp()
        self.pane = d.CbmDirPane(self.root)

    def listed(self, header):
        self.pane._apply_dir(header + '\n1    "a"                prg\n663 blocks free.\n00, ok,00,00')
        self.root.update()
        return self.pane.disk_id

    def test_normal_header(self):
        self.assertEqual(self.listed('0 ."work            " 01 2a'), "01")

    def test_id_joined_to_the_dos_type(self):
        self.assertEqual(self.listed('0 ."- lykia - c64   " 2022'), "20")

    def test_undo_finds_its_backup(self):
        self.listed('0 ."- lykia - c64   " 2022')
        key = d._petscii_key
        self.assertEqual(key(self.pane.disk_id.encode()), key(b"20"))
