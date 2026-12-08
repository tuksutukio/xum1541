"""The machine buttons in the FB-ify and Sort dialogs follow FB_PATHS' order (Antti,
2026-12-01: C64 first and preselected, All right-most)."""
import unittest

from _common import d


class MachineOrder(unittest.TestCase):
    def test_order(self):
        self.assertEqual(list(d.FB_PATHS), ["C64", "C128", "C16/Plus4", "VIC-20", "All"])

    def test_c64_preselected(self):
        import inspect
        import sys
        src = "".join(inspect.getsource(sys.modules[c.__module__]) for c in d.DiskMasher.__mro__
                      if c.__module__.startswith("dm."))
        self.assertEqual(src.count('plat_var = tk.StringVar(value="C64")'), 2)


if __name__ == "__main__":
    unittest.main()
