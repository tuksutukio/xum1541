"""Every name the code uses resolves (tools/check_names.py, 2026-12-08): Python finds an
undefined name only when its line runs, and a dialog callback's NameError goes unseen
(the app's stderr goes nowhere). The package split's tool found one that had sat in the
Create image dialog since the first commit."""
import importlib.util
import os
import unittest

from _common import REPO


class Names(unittest.TestCase):
    def test_every_name_resolves(self):
        spec = importlib.util.spec_from_file_location("check_names", os.path.join(REPO, "tools", "check_names.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        problems = []
        bad = mod.check(out=problems.append)
        self.assertEqual(bad, 0, "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
