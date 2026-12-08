"""The routines that run inside the drive: ERASE_CODE and SALV_CODE must be what
drive/erase.s and drive/salv.s assemble to (they are kept in step by hand; salv.s was
unchecked until 2026-12-08)."""
import os
import shutil
import subprocess
import tempfile
import unittest

from _common import REPO, _bytes, d


def assemble(name):
    """drive/<name>.s assembled for buffer 2 ($0500). ca65 + ld65 separately: cl65 leaves
    the .o next to the source, in the repo."""
    with tempfile.TemporaryDirectory() as tmp:
        obj, out = os.path.join(tmp, name + ".o"), os.path.join(tmp, name + ".bin")
        subprocess.run(["ca65", "-o", obj, os.path.join(REPO, "drive", name + ".s")],
                       check=True, capture_output=True)
        subprocess.run(["ld65", "-t", "none", "-S", "0x500", "-o", out, obj],
                       check=True, capture_output=True)
        return _bytes(out)


CC65 = shutil.which("ca65") and shutil.which("ld65")


class EraseCode(unittest.TestCase):
    @unittest.skipUnless(CC65, "cc65 not installed")
    def test_matches_source(self):
        self.assertEqual(assemble("erase"), d.ERASE_CODE)

    def test_shape(self):
        code = d.ERASE_CODE
        self.assertLessEqual(len(code), 256)                       # fits buffer 2
        self.assertEqual(code[:5], bytes.fromhex("ad001c2910"))    # write protect check first
        self.assertEqual(code[-3:], bytes.fromhex("4c69f9"))       # ends JMP $F969
        self.assertEqual(code.count(bytes.fromhex("4c69f9")), 2)   # both exits go there


class SalvCode(unittest.TestCase):
    @unittest.skipUnless(CC65, "cc65 not installed")
    def test_matches_source(self):
        self.assertEqual(assemble("salv"), d.SALV_CODE)


if __name__ == "__main__":
    unittest.main()
