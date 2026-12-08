#!/opt/homebrew/bin/python3.13
"""
diskmasher — CBM disk writing tool
Commander-style split view: filesystem navigator | CBM device directory

This file starts the app; the code is in dm/, one module per area (dm/__init__.py).
"""

from dm import gui


if __name__ == "__main__":
    if gui._check_single_instance():
        app = gui.DiskMasher()
        app.mainloop()
