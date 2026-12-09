"""Quitting while a drive operation runs (Antti, 2026-12-09): the close button and ⌘Q ask
first, default Keep running; Quit anyway stops the operation as Cancel does (cancel set,
the tool stopped, a reset) before the window goes; a directory write can't be cut."""
import threading
import time
import unittest
from unittest import mock

from _common import d
from test_busy import BusyApp


class FakeProc:
    def __init__(self):
        self.terminated = False
        self.args = ["d64copy"]
        self.pid = 1

    def poll(self):
        return 0 if self.terminated else None

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True


class Quit(BusyApp):
    def setUp(self):
        super().setUp()
        app = self.app
        for name in ("_on_close", "_quit_after_stopping"):
            setattr(app, name, getattr(d.DiskMasher, name).__get__(app))
        app._cancellables, app._quitting = [], False
        self.events = []
        app._save_window_prefs = lambda: self.events.append("prefs")
        app.destroy = lambda: self.events.append("destroy")
        self.commands = []

        def run_bounded(cmd, timeout):
            self.commands.append(cmd)
            return (0, "", "")
        p = mock.patch.object(d.cbm, "_run_bounded", run_bounded)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        del self.app.__dict__["destroy"]        # the real one, for BusyApp's tearDown
        super().tearDown()

    def running(self, critical=False):
        """An operation window as the dialogs register it, with a worker that ends when
        cancelled, as the real workers do."""
        proc, cancel = FakeProc(), threading.Event()
        self.app._cancellables.append(dict(running=lambda: True,
                                           proc_store=[proc], cancel_event=cancel,
                                           critical=lambda: critical))
        self.app._start_op("Writing image", lambda: cancel.wait(5))
        return proc, cancel

    def test_idle_quits_at_once(self):
        with mock.patch("tkinter.messagebox.askyesno") as ask:
            self.app._on_close()
        ask.assert_not_called()
        self.assertEqual(self.events, ["prefs", "destroy"])

    def test_keep_running(self):
        proc, cancel = self.running()
        with mock.patch("tkinter.messagebox.askyesno", return_value=False) as ask:
            self.app._on_close()
        self.assertIn("Writing image", ask.call_args[0][1])
        self.assertEqual(ask.call_args[1]["default"], "no")
        self.assertFalse(cancel.is_set() or proc.terminated)
        self.assertEqual(self.events, [])
        cancel.set()
        self.pump(lambda: self.app._ops == 0)

    def test_quit_anyway_stops_it_first(self):
        proc, cancel = self.running()
        with mock.patch("tkinter.messagebox.askyesno", return_value=True):
            self.app._on_close()
        self.assertTrue(cancel.is_set())
        self.pump(lambda: "destroy" in self.events)
        self.assertTrue(proc.terminated)
        self.assertEqual(self.commands, [["cbmctrl", "reset"]])
        self.assertEqual(self.events, ["prefs", "destroy"])
        with mock.patch("tkinter.messagebox.askyesno") as ask:
            self.app._on_close()                # a second press while quitting: nothing
        ask.assert_not_called()

    def test_not_during_a_directory_write(self):
        proc, cancel = self.running(critical=True)
        with mock.patch("tkinter.messagebox.askyesno") as ask, \
             mock.patch("tkinter.messagebox.showinfo") as info:
            self.app._on_close()
        ask.assert_not_called()
        self.assertIn("directory", info.call_args[0][1])
        self.assertFalse(cancel.is_set() or proc.terminated)
        cancel.set()
        self.pump(lambda: self.app._ops == 0)


class Registered(unittest.TestCase):
    def test_both_progress_uis_register(self):
        import inspect
        for name in ("_make_task_dialog", "_make_progress_window"):
            self.assertIn("self._cancellables", inspect.getsource(getattr(d.DiskMasher, name)))

    def test_cmd_q_is_hooked(self):
        import inspect
        self.assertIn('"tk::mac::Quit", self._on_close', inspect.getsource(d.DiskMasher._build_menubar))


if __name__ == "__main__":
    unittest.main()
