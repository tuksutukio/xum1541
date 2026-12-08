"""Diskmasher's code; ./diskmasher.py starts it. One module per area, lowest first:
common → d64 → cbm → health → salvage, and diredit → tkutil → panes → ops_* (the window's
operations, mixins) → gui. A module uses another's
names through the module (cbm.DRIVE, never `from dm.cbm import DRIVE`), so a name rebound
at run time or patched by a test has one home. Split from the single diskmasher.py on
2026-12-08."""
