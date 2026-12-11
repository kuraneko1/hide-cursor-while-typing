#!/usr/bin/env python3
"""hide-cursor-while-typing daemon.

Watches keyboard and mouse devices through evdev and asks the GNOME Shell
extension "Hide Cursor While Typing" over the session D-Bus to:

  * hide the pointer while the user is typing, and
  * show the pointer again as soon as the mouse moves or a button is pressed.

This mirrors the Windows behavior. Wayland clients cannot hide the
compositor cursor themselves, hence the extension + daemon split.

SPDX-License-Identifier: MIT
Copyright (c) 2026 kuraneko1
"""

import argparse
import signal
import sys

import dbus
from gi.repository import GLib

try:
    import evdev
    from evdev import ecodes
except ImportError:
    sys.stderr.write(
        "error: the 'evdev' python module is required "
        "(e.g. apt install python3-evdev)\n"
    )
    sys.exit(1)

DBUS_NAME = "org.gnome.Shell.Extensions.HideCursorWhileTyping"
DBUS_PATH = "/org/gnome/Shell/Extensions/HideCursorWhileTyping"
DBUS_IFACE = "org.gnome.Shell.Extensions.HideCursorWhileTyping"

# Keys that never count as "typing" on their own.
MODIFIER_KEYS = {
    ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL,
    ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT,
    ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT,
    ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA,
    ecodes.KEY_CAPSLOCK, ecodes.KEY_NUMLOCK, ecodes.KEY_SCROLLLOCK,
}

# Keys that indicate mouse-like activity when seen on a pointing device.
BUTTON_KEYS = {
    ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE,
    ecodes.BTN_SIDE, ecodes.BTN_EXTRA,
    ecodes.BTN_FORWARD, ecodes.BTN_BACK, ecodes.BTN_TASK,
    ecodes.BTN_TOUCH, ecodes.BTN_TOOL_FINGER,
}

KEYBOARD_KEYS = {
    ecodes.KEY_A, ecodes.KEY_Z, ecodes.KEY_SPACE, ecodes.KEY_ENTER,
    ecodes.KEY_1, ecodes.KEY_0, ecodes.KEY_BACKSPACE,
}

RESCAN_INTERVAL_MS = 5000


class DeviceKind:
    KEYBOARD = "keyboard"
    MOUSE = "mouse"
    BOTH = "both"


def classify_device(device):
    """Return the kind of input a device produces, or None to skip it."""
    try:
        caps = device.capabilities()
    except OSError:
        return None

    has_keys = ecodes.EV_KEY in caps
    has_rel = ecodes.EV_REL in caps
    keys = set(caps.get(ecodes.EV_KEY, []))

    is_keyboard = bool(has_keys and (keys & KEYBOARD_KEYS))
    is_mouse = bool(has_rel or (has_keys and (keys & BUTTON_KEYS)))

    if is_keyboard and is_mouse:
        return DeviceKind.BOTH
    if is_keyboard:
        return DeviceKind.KEYBOARD
    # Absolute axes without keys/buttons are usually touchscreens/tablets;
    # skip them so drawing does not get confused with mouse movement.
    if is_mouse:
        return DeviceKind.MOUSE
    return None


class CursorController:
    """Turns input events into Hide/Show requests for the extension."""

    def __init__(self, call_method, ignore_modifiers=True, auto_show_ms=0,
                 motion_threshold=3, motion_decay_ms=100, log=print,
                 clock=GLib.get_monotonic_time):
        self._call_method = call_method
        self._ignore_modifiers = ignore_modifiers
        self._auto_show_ms = auto_show_ms
        # REL_X/Y units that must accumulate before mouse motion counts as
        # intentional. Wireless mice emit sensor noise events even at rest
        # (observed on a 2.4G wireless mouse: random bursts of small REL_X/Y
        # counts seconds apart), so the accumulator decays over time: noise
        # can never build up, while real movement (which arrives as a rapid
        # stream of counts) crosses the threshold within milliseconds.
        self._motion_threshold = max(1, motion_threshold)
        self._motion_decay_ms = max(1, motion_decay_ms)
        self._last_motion_time = 0
        self._log = log
        self._clock = clock
        self._hidden = False
        self._auto_show_source = 0
        self._last_error = None
        self._last_error_time = 0
        self._motion_accum = 0
        self._abs_last = {}

    @property
    def hidden(self):
        return self._hidden

    def _request(self, method):
        if self._call_method is None:
            return True
        try:
            self._call_method(method)
            self._last_error = None
            return True
        except Exception as err:  # extension not loaded, bus gone, ...
            # Rate-limit identical warnings to avoid journal spam while the
            # extension is not (yet) loaded.
            now = self._clock()
            if (method, str(err)) != self._last_error or \
                    now - self._last_error_time > 10 * 1_000_000:
                self._log("warning: D-Bus call %s failed: %s" % (method, err))
                self._last_error = (method, str(err))
                self._last_error_time = now
            return False

    def cancel_auto_show(self):
        if self._auto_show_source:
            GLib.source_remove(self._auto_show_source)
            self._auto_show_source = 0

    def forget_device(self, device_id):
        stale = [key for key in self._abs_last if key[0] == device_id]
        for key in stale:
            del self._abs_last[key]

    def _schedule_auto_show(self):
        if self._auto_show_ms <= 0:
            return
        self.cancel_auto_show()
        self._auto_show_source = GLib.timeout_add(
            self._auto_show_ms, self._on_auto_show)

    def _on_auto_show(self):
        self._auto_show_source = 0
        self.show(reason="auto-show timeout")
        return GLib.SOURCE_REMOVE

    def hide(self, reason=""):
        self._motion_accum = 0
        self._last_motion_time = 0
        if self._hidden:
            self._schedule_auto_show()
            return
        if not self._request("Hide"):
            return
        self._hidden = True
        self._schedule_auto_show()
        self._log("cursor hidden (%s)" % reason if reason else "cursor hidden")

    def show(self, reason=""):
        self._motion_accum = 0
        self._last_motion_time = 0
        self.cancel_auto_show()
        if not self._hidden:
            return
        if not self._request("Show"):
            return
        self._hidden = False
        self._log("cursor shown (%s)" % reason if reason else "cursor shown")

    def _track_motion(self, delta, reason):
        """Show the cursor once intentional movement exceeds the deadzone.

        The accumulator decays with time so isolated noise events never
        add up; only a sustained stream of movement crosses the threshold.
        """
        if not self._hidden or delta == 0:
            return
        if self._motion_threshold <= 1:
            self.show(reason=reason)
            return
        now = self._clock()
        if self._motion_accum > 0 and self._last_motion_time:
            elapsed_us = max(0, now - self._last_motion_time)
            decay_us = self._motion_decay_ms * 1000
            decay = int(elapsed_us // decay_us)
            if decay:
                self._motion_accum = max(0, self._motion_accum - decay)
                if self._motion_accum == 0:
                    self._last_motion_time = now
                else:
                    self._last_motion_time += decay * decay_us
        else:
            self._last_motion_time = now
        self._motion_accum += abs(delta)
        if self._motion_accum >= self._motion_threshold:
            self.show(reason=reason)

    def handle_event(self, kind, event, device_id=None):
        """Handle one evdev input event from a device of the given kind."""
        if event.type == ecodes.EV_KEY:
            if kind in (DeviceKind.MOUSE, DeviceKind.BOTH) and \
                    event.code in BUTTON_KEYS:
                if event.value == 1:
                    self.show(reason="mouse button")
                return
            if kind in (DeviceKind.KEYBOARD, DeviceKind.BOTH):
                # value: 1 = press, 2 = autorepeat, 0 = release
                if event.value in (1, 2):
                    if self._ignore_modifiers and event.code in MODIFIER_KEYS:
                        return
                    self.hide(reason="typing")
                    return
        elif event.type == ecodes.EV_REL:
            if event.code in (ecodes.REL_WHEEL, ecodes.REL_HWHEEL,
                              ecodes.REL_WHEEL_HI_RES,
                              ecodes.REL_HWHEEL_HI_RES):
                # Scrolling is always intentional.
                self.show(reason="mouse wheel")
                return
            if event.code in (ecodes.REL_X, ecodes.REL_Y):
                self._track_motion(event.value, "mouse motion")
                return
        elif event.type == ecodes.EV_ABS:
            # Absolute movement on a mouse-like device: compare with the
            # last position and apply the same deadzone.
            if kind in (DeviceKind.MOUSE, DeviceKind.BOTH) and event.code in (
                    ecodes.ABS_X, ecodes.ABS_Y):
                key = (device_id, event.code)
                last = self._abs_last.get(key)
                self._abs_last[key] = event.value
                if last is not None:
                    self._track_motion(event.value - last, "mouse motion")


class Daemon:
    def __init__(self, args):
        self._args = args
        self._devices = {}  # path -> (evdev.InputDevice, kind, source_id)
        self._failed_paths = {}  # path -> last error string
        self._warned_no_devices = False
        self._call_method = self._make_call_method(args)
        self._controller = CursorController(
            self._call_method,
            ignore_modifiers=not args.no_ignore_modifiers,
            auto_show_ms=args.auto_show_ms,
            motion_threshold=args.motion_threshold,
            motion_decay_ms=args.motion_decay_ms,
            log=self._log)
        self._loop = GLib.MainLoop()

    def _log(self, message):
        print(message, flush=True)

    def _make_call_method(self, args):
        if args.dry_run:
            return lambda method: self._log("dry-run: %s" % method)

        state = {}

        def call(method):
            # Resolve the extension lazily: it may not be loaded yet (e.g.
            # right after login, or before the first re-login that picks up
            # the extension at all). Failures are handled by the caller.
            if "iface" not in state:
                bus = dbus.SessionBus()
                state["iface"] = dbus.Interface(
                    bus.get_object(DBUS_NAME, DBUS_PATH), DBUS_IFACE)
            try:
                return state["iface"].get_dbus_method(method)()
            except dbus.exceptions.DBusException:
                # Drop the proxy so the next call re-resolves the name.
                state.pop("iface", None)
                raise

        return call

    def _open_devices(self):
        paths = evdev.list_devices()
        path_set = set(paths)
        for stale in list(self._failed_paths):
            if stale not in path_set:
                del self._failed_paths[stale]

        for path in paths:
            if path in self._devices:
                continue
            try:
                device = evdev.InputDevice(path)
            except (OSError, PermissionError) as err:
                err_str = str(err)
                if self._failed_paths.get(path) != err_str:
                    self._log("warning: cannot open %s: %s" % (path, err))
                    self._failed_paths[path] = err_str
                continue
            self._failed_paths.pop(path, None)
            kind = classify_device(device)
            if kind is None:
                device.close()
                continue
            if self._args.grab:
                try:
                    device.grab()
                except OSError as err:
                    self._log("warning: cannot grab %s (%s): %s"
                              % (device.name, path, err))
                    device.close()
                    continue
            self._log("watching %s (%s) as %s"
                      % (device.name, path, kind))
            watch_cond = (
                GLib.IOCondition.IN
                | GLib.IOCondition.HUP
                | GLib.IOCondition.ERR
                | GLib.IOCondition.NVAL
            )
            source_id = GLib.io_add_watch(
                device.fd, watch_cond,
                self._on_device_ready, path, device, kind)
            self._devices[path] = (device, kind, source_id)

        if not self._devices:
            if not self._warned_no_devices:
                self._log("warning: no input devices found; "
                          "check permissions on /dev/input/event*")
                self._warned_no_devices = True
        else:
            self._warned_no_devices = False

    def _on_device_ready(self, fd, condition, path, device, kind):
        if condition & GLib.IOCondition.IN:
            try:
                for event in device.read():
                    self._controller.handle_event(kind, event, device_id=path)
            except BlockingIOError:
                pass
            except OSError as err:
                self._log("warning: %s disappeared: %s" % (device.name, err))
                self._forget_device(path, remove_source=False)
                return GLib.SOURCE_REMOVE
        if condition & (
            GLib.IOCondition.HUP
            | GLib.IOCondition.ERR
            | GLib.IOCondition.NVAL
        ):
            self._log("warning: %s disconnected" % device.name)
            self._forget_device(path, remove_source=False)
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _forget_device(self, path, remove_source=True):
        entry = self._devices.pop(path, None)
        if entry is None:
            return
        device, _kind, source_id = entry
        if remove_source and source_id:
            GLib.source_remove(source_id)
        self._controller.forget_device(path)
        if self._args.grab:
            try:
                device.ungrab()
            except OSError:
                pass
        try:
            device.close()
        except OSError:
            pass

    def _rescan(self):
        try:
            self._open_devices()
        except Exception as err:  # never let the timer kill the daemon
            self._log("warning: device rescan failed: %s" % err)
        return GLib.SOURCE_CONTINUE

    def _on_signal(self, signame):
        self._log("received %s, exiting" % signame)
        self._loop.quit()
        return GLib.SOURCE_REMOVE

    def run(self):
        self._open_devices()
        rescan_id = GLib.timeout_add(RESCAN_INTERVAL_MS, self._rescan)
        sig_ids = [
            GLib.unix_signal_add(
                GLib.PRIORITY_DEFAULT, signal.SIGTERM,
                self._on_signal, "SIGTERM"),
            GLib.unix_signal_add(
                GLib.PRIORITY_DEFAULT, signal.SIGINT,
                self._on_signal, "SIGINT"),
        ]
        try:
            self._loop.run()
        except KeyboardInterrupt:
            pass
        finally:
            ctx = GLib.MainContext.default()
            for sid in [rescan_id, *sig_ids]:
                if sid and ctx.find_source_by_id(sid) is not None:
                    GLib.source_remove(sid)
            self._controller.cancel_auto_show()
            self._controller.show(reason="daemon exit")
            for path in list(self._devices):
                self._forget_device(path, remove_source=True)


def run_selftest():
    """Exercise the CursorController with synthetic events."""
    calls = []
    controller = CursorController(
        lambda method: calls.append(method), auto_show_ms=0, log=lambda m: m)
    Key = lambda code, value: type("E", (), {"type": ecodes.EV_KEY,
                                             "code": code, "value": value})()
    Rel = lambda code, value=1: type("E", (), {"type": ecodes.EV_REL,
                                               "code": code,
                                               "value": value})()

    def assert_state(hidden, msg):
        assert controller.hidden == hidden, \
            "%s (hidden=%s, calls=%s)" % (msg, controller.hidden, calls)

    controller.handle_event(DeviceKind.KEYBOARD, Key(ecodes.KEY_A, 1))
    assert_state(True, "typing hides the cursor")
    controller.handle_event(DeviceKind.KEYBOARD, Key(ecodes.KEY_A, 2))
    assert calls == ["Hide"], "autorepeat must not re-hide: %s" % calls
    controller.handle_event(DeviceKind.MOUSE, Key(ecodes.BTN_LEFT, 1))
    assert_state(False, "mouse button shows the cursor")
    controller.handle_event(DeviceKind.KEYBOARD, Key(ecodes.KEY_LEFTCTRL, 1))
    assert_state(False, "modifier alone must not hide")
    controller.handle_event(DeviceKind.KEYBOARD, Key(ecodes.KEY_C, 1))
    assert_state(True, "ctrl+c hides (typing)")

    # Sensor noise: single-count REL events must not unhide.
    controller.handle_event(DeviceKind.MOUSE, Rel(ecodes.REL_X, 1))
    assert_state(True, "1-count noise must not show the cursor")
    controller.handle_event(DeviceKind.MOUSE, Rel(ecodes.REL_Y, -1))
    assert_state(True, "accumulated noise below threshold stays hidden")
    # Real movement exceeding the threshold shows the cursor.
    controller.handle_event(DeviceKind.MOUSE, Rel(ecodes.REL_X, 2))
    assert_state(False, "intentional movement shows the cursor")
    assert calls == ["Hide", "Show", "Hide", "Show"], \
        "unexpected calls: %s" % calls
    # Scrolling while hidden shows immediately.
    controller.handle_event(DeviceKind.KEYBOARD, Key(ecodes.KEY_D, 1))
    assert_state(True, "typing hides again")
    controller.handle_event(DeviceKind.MOUSE, Rel(ecodes.REL_WHEEL, 1))
    assert_state(False, "wheel shows the cursor immediately")

    calls2 = []
    controller2 = CursorController(lambda m: calls2.append(m),
                                   ignore_modifiers=False, log=lambda m: m)
    controller2.handle_event(DeviceKind.KEYBOARD, Key(ecodes.KEY_LEFTCTRL, 1))
    assert controller2.hidden, "modifiers hide when --no-ignore-modifiers"

    calls3 = []
    controller3 = CursorController(lambda m: calls3.append(m),
                                   motion_threshold=1, log=lambda m: m)
    controller3.handle_event(DeviceKind.KEYBOARD, Key(ecodes.KEY_A, 1))
    controller3.handle_event(DeviceKind.MOUSE, Rel(ecodes.REL_X, 1))
    assert not controller3.hidden, "threshold=1 shows on any motion"

    # Decay: isolated noise events must not accumulate across time gaps.
    calls4 = []
    controller4 = CursorController(lambda m: calls4.append(m),
                                   motion_threshold=3,
                                   motion_decay_ms=100, log=lambda m: m)
    controller4.handle_event(DeviceKind.KEYBOARD, Key(ecodes.KEY_A, 1))
    for _ in range(5):
        controller4.handle_event(DeviceKind.MOUSE, Rel(ecodes.REL_X, 1))
        # pretend 1s passed since the last event: 10 units decay away
        controller4._last_motion_time -= 1_000_000
    assert controller4.hidden, "noise spread over time stays hidden: %s" % calls4
    assert calls4 == ["Hide"], "no Show expected: %s" % calls4
    # ...but a real movement burst still shows immediately.
    controller4.handle_event(DeviceKind.MOUSE, Rel(ecodes.REL_X, 3))
    assert not controller4.hidden, "movement burst shows the cursor"
    print("selftest: OK")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Hide the GNOME mouse cursor while typing (Wayland and X11).")
    parser.add_argument("--dry-run", action="store_true",
                        help="print Hide/Show requests instead of calling D-Bus")
    parser.add_argument("--no-ignore-modifiers", action="store_true",
                        help="treat modifier-only key presses as typing")
    parser.add_argument("--auto-show-ms", type=int, default=0,
                        help="show the cursor again this many ms after the "
                             "last key press (0 = stay hidden until the mouse "
                             "moves, like Windows)")
    parser.add_argument("--motion-threshold", type=int, default=3,
                        help="units of REL_X/Y movement required before the "
                             "cursor is shown (default 3; higher filters "
                             "noisier sensors; 1 = any movement)")
    parser.add_argument("--motion-decay-ms", type=int, default=100,
                        help="one accumulated movement unit decays every "
                             "this many ms of no movement (default 100), so "
                             "isolated sensor noise can never add up")
    parser.add_argument("--grab", action="store_true",
                        help="exclusively grab the watched devices (not "
                             "recommended; prevents other clients from "
                             "receiving input)")
    parser.add_argument("--selftest", action="store_true",
                        help="run synthetic event tests and exit")
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    Daemon(args).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
