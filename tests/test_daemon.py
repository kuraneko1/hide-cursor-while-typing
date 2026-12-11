#!/usr/bin/env python3
"""Unit tests for the hide-cursor-while-typing daemon."""

import argparse
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from evdev import ecodes
from gi.repository import GLib

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "daemon"))

import hide_cursor_while_typing as mod  # noqa: E402


def make_key(code, value=1):
    return SimpleNamespace(type=ecodes.EV_KEY, code=code, value=value)


def make_rel(code, value=1):
    return SimpleNamespace(type=ecodes.EV_REL, code=code, value=value)


def make_abs(code, value):
    return SimpleNamespace(type=ecodes.EV_ABS, code=code, value=value)


class FakeClock:
    def __init__(self, start_us=1_000_000):
        self.now_us = start_us

    def __call__(self):
        return self.now_us

    def advance_ms(self, ms):
        self.now_us += int(ms * 1000)


class FakeDevice:
    def __init__(self, path, fd, name, caps, grab_error=None):
        self.path = path
        self.fd = fd
        self.name = name
        self._caps = caps
        self._grab_error = grab_error
        self.closed = False
        self.grabbed = False
        self.ungrabbed = False

    def capabilities(self):
        if isinstance(self._caps, Exception):
            raise self._caps
        return self._caps

    def grab(self):
        if self._grab_error is not None:
            raise self._grab_error
        self.grabbed = True

    def ungrab(self):
        self.ungrabbed = True

    def close(self):
        self.closed = True


class ClassifyDeviceTests(unittest.TestCase):
    def test_keyboard_mouse_both_and_skip(self):
        kb = FakeDevice("/dev/input/event0", 10, "KB", {ecodes.EV_KEY: [ecodes.KEY_A]})
        mouse = FakeDevice("/dev/input/event1", 11, "Mouse", {ecodes.EV_REL: [ecodes.REL_X]})
        both = FakeDevice(
            "/dev/input/event2", 12, "Combo",
            {ecodes.EV_KEY: [ecodes.KEY_A, ecodes.BTN_LEFT], ecodes.EV_REL: [ecodes.REL_X]},
        )
        touch = FakeDevice("/dev/input/event3", 13, "Touch", {ecodes.EV_ABS: [ecodes.ABS_X]})
        broken = FakeDevice("/dev/input/event4", 14, "Broken", OSError("gone"))

        self.assertEqual(mod.classify_device(kb), mod.DeviceKind.KEYBOARD)
        self.assertEqual(mod.classify_device(mouse), mod.DeviceKind.MOUSE)
        self.assertEqual(mod.classify_device(both), mod.DeviceKind.BOTH)
        self.assertIsNone(mod.classify_device(touch))
        self.assertIsNone(mod.classify_device(broken))


class CursorControllerTests(unittest.TestCase):
    def test_combo_device_mouse_button_shows_instead_of_hiding(self):
        calls = []
        ctrl = mod.CursorController(calls.append, log=lambda _m: None)

        ctrl.handle_event(mod.DeviceKind.BOTH, make_key(ecodes.KEY_A, 1))
        self.assertTrue(ctrl.hidden)
        ctrl.handle_event(mod.DeviceKind.BOTH, make_key(ecodes.BTN_LEFT, 1))
        self.assertFalse(ctrl.hidden)
        # Button press while visible must not hide either.
        ctrl.handle_event(mod.DeviceKind.BOTH, make_key(ecodes.BTN_RIGHT, 1))
        self.assertFalse(ctrl.hidden)
        self.assertEqual(calls, ["Hide", "Show"])

    def test_sub_decay_interval_noise_does_not_accumulate(self):
        calls = []
        clock = FakeClock()
        ctrl = mod.CursorController(
            calls.append,
            motion_threshold=3,
            motion_decay_ms=100,
            log=lambda _m: None,
            clock=clock,
        )
        ctrl.handle_event(mod.DeviceKind.KEYBOARD, make_key(ecodes.KEY_A, 1))
        self.assertTrue(ctrl.hidden)

        # Periodic 1-unit noise every 90ms (slightly faster than 100ms decay)
        # must still decay once remainder reaches 100ms, never reaching 3.
        for _ in range(10):
            ctrl.handle_event(mod.DeviceKind.MOUSE, make_rel(ecodes.REL_X, 1))
            clock.advance_ms(90)
        self.assertTrue(ctrl.hidden)
        self.assertEqual(calls, ["Hide"])

        # Rapid real movement crosses threshold immediately.
        ctrl.handle_event(mod.DeviceKind.MOUSE, make_rel(ecodes.REL_X, 1))
        clock.advance_ms(5)
        ctrl.handle_event(mod.DeviceKind.MOUSE, make_rel(ecodes.REL_X, 2))
        self.assertFalse(ctrl.hidden)
        self.assertEqual(calls, ["Hide", "Show"])

    def test_zero_delta_does_not_show_even_at_threshold_one(self):
        calls = []
        ctrl = mod.CursorController(
            calls.append, motion_threshold=1, log=lambda _m: None
        )
        ctrl.handle_event(mod.DeviceKind.KEYBOARD, make_key(ecodes.KEY_A, 1))
        ctrl.handle_event(mod.DeviceKind.MOUSE, make_rel(ecodes.REL_X, 0))
        self.assertTrue(ctrl.hidden)
        self.assertEqual(calls, ["Hide"])

    def test_dbus_failure_keeps_state_in_sync(self):
        calls = []
        fail_next = {"Hide": True, "Show": False}

        def call(method):
            calls.append(method)
            if fail_next.get(method):
                fail_next[method] = False
                raise RuntimeError("extension not loaded")

        ctrl = mod.CursorController(call, motion_threshold=1, log=lambda _m: None)

        # Failed Hide must not mark hidden=True, so next keypress retries Hide.
        ctrl.handle_event(mod.DeviceKind.KEYBOARD, make_key(ecodes.KEY_A, 1))
        self.assertFalse(ctrl.hidden)
        ctrl.handle_event(mod.DeviceKind.KEYBOARD, make_key(ecodes.KEY_B, 1))
        self.assertTrue(ctrl.hidden)

        # Failed Show must keep hidden=True, so next mouse move retries Show.
        fail_next["Show"] = True
        ctrl.handle_event(mod.DeviceKind.MOUSE, make_rel(ecodes.REL_X, 5))
        self.assertTrue(ctrl.hidden)
        ctrl.handle_event(mod.DeviceKind.MOUSE, make_rel(ecodes.REL_X, 5))
        self.assertFalse(ctrl.hidden)
        self.assertEqual(calls, ["Hide", "Hide", "Show", "Show"])

    def test_auto_show_scheduled_on_first_keypress_and_cancelled_on_show(self):
        calls = []
        scheduled = []
        removed = []

        def fake_timeout_add(ms, cb):
            sid = len(scheduled) + 1
            scheduled.append((sid, ms, cb))
            return sid

        with mock.patch.object(GLib, "timeout_add", side_effect=fake_timeout_add), \
                mock.patch.object(GLib, "source_remove", side_effect=removed.append):
            ctrl = mod.CursorController(
                calls.append, auto_show_ms=1500, motion_threshold=1, log=lambda _m: None
            )
            ctrl.handle_event(mod.DeviceKind.KEYBOARD, make_key(ecodes.KEY_A, 1))
            self.assertEqual(len(scheduled), 1)
            self.assertEqual(scheduled[0][1], 1500)

            # Second keypress reschedules by removing previous source.
            ctrl.handle_event(mod.DeviceKind.KEYBOARD, make_key(ecodes.KEY_B, 1))
            self.assertEqual(removed, [1])
            self.assertEqual(len(scheduled), 2)

            # Moving mouse cancels the pending auto-show timer.
            ctrl.handle_event(mod.DeviceKind.MOUSE, make_rel(ecodes.REL_X, 5))
            self.assertEqual(removed, [1, 2])
            self.assertFalse(ctrl.hidden)

    def test_abs_positions_are_isolated_per_device(self):
        calls = []
        ctrl = mod.CursorController(
            calls.append, motion_threshold=5, log=lambda _m: None
        )
        ctrl.handle_event(mod.DeviceKind.KEYBOARD, make_key(ecodes.KEY_A, 1))
        ctrl.handle_event(mod.DeviceKind.MOUSE, make_abs(ecodes.ABS_X, 100), device_id="dev1")
        # Different device's initial coordinate must not diff against dev1.
        ctrl.handle_event(mod.DeviceKind.MOUSE, make_abs(ecodes.ABS_X, 500), device_id="dev2")
        self.assertTrue(ctrl.hidden)
        # Subsequent move on dev2 > threshold shows cursor.
        ctrl.handle_event(mod.DeviceKind.MOUSE, make_abs(ecodes.ABS_X, 510), device_id="dev2")
        self.assertFalse(ctrl.hidden)


class DaemonDeviceWatchTests(unittest.TestCase):
    def _make_args(self, grab=False):
        return argparse.Namespace(
            dry_run=True,
            no_ignore_modifiers=False,
            auto_show_ms=0,
            motion_threshold=3,
            motion_decay_ms=100,
            grab=grab,
        )

    def test_rescan_does_not_reopen_already_watched_paths(self):
        daemon = mod.Daemon(self._make_args())
        logs = []
        daemon._log = logs.append
        created = []
        next_fd = [100]

        def fake_input_device(path):
            next_fd[0] += 1
            dev = FakeDevice(path, next_fd[0], "KB", {ecodes.EV_KEY: [ecodes.KEY_A]})
            created.append(dev)
            return dev

        with mock.patch.object(mod.evdev, "list_devices", return_value=["/dev/input/event0"]), \
                mock.patch.object(mod.evdev, "InputDevice", side_effect=fake_input_device), \
                mock.patch.object(GLib, "io_add_watch", return_value=42) as mock_watch:
            daemon._open_devices()
            daemon._open_devices()
            daemon._open_devices()

        self.assertEqual(len(created), 1)
        self.assertEqual(mock_watch.call_count, 1)
        self.assertIn("/dev/input/event0", daemon._devices)

    def test_permission_error_is_not_spammed_on_rescan(self):
        daemon = mod.Daemon(self._make_args())
        logs = []
        daemon._log = logs.append

        with mock.patch.object(mod.evdev, "list_devices", return_value=["/dev/input/event9"]), \
                mock.patch.object(mod.evdev, "InputDevice", side_effect=PermissionError("denied")):
            daemon._open_devices()
            daemon._open_devices()
            daemon._open_devices()

        perm_warnings = [m for m in logs if "cannot open /dev/input/event9" in m]
        no_dev_warnings = [m for m in logs if "no input devices found" in m]
        self.assertEqual(len(perm_warnings), 1)
        self.assertEqual(len(no_dev_warnings), 1)

    def test_grab_failure_closes_device_and_continues(self):
        daemon = mod.Daemon(self._make_args(grab=True))
        daemon._log = lambda _m: None
        devices = {
            "/dev/input/event0": FakeDevice(
                "/dev/input/event0", 10, "BusyKB",
                {ecodes.EV_KEY: [ecodes.KEY_A]}, grab_error=OSError("EBUSY"),
            ),
            "/dev/input/event1": FakeDevice(
                "/dev/input/event1", 11, "GoodMouse",
                {ecodes.EV_REL: [ecodes.REL_X]},
            ),
        }

        with mock.patch.object(mod.evdev, "list_devices", return_value=list(devices.keys())), \
                mock.patch.object(mod.evdev, "InputDevice", side_effect=devices.__getitem__), \
                mock.patch.object(GLib, "io_add_watch", return_value=77):
            daemon._open_devices()

        self.assertTrue(devices["/dev/input/event0"].closed)
        self.assertNotIn("/dev/input/event0", daemon._devices)
        self.assertIn("/dev/input/event1", daemon._devices)
        self.assertTrue(devices["/dev/input/event1"].grabbed)


if __name__ == "__main__":
    unittest.main()
