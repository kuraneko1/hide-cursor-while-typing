# Hide Cursor While Typing

[日本語](README.md) | English

Hide the mouse cursor while you type — like Windows — on **GNOME** (Wayland and X11 sessions both supported).
The cursor disappears as soon as you start typing and comes back the moment
you move the mouse or click.

![Demo: cursor visibility while typing, without and with the extension](docs/demo.gif)

## Why does this need two parts?

On Wayland, applications cannot control the compositor's cursor; that is why
the classic X11 tools (`xbanish`, `unclutter -keystroke`) do not work there
and why [elcste/hide-cursor](https://github.com/elcste/hide-cursor) can only
hide the cursor after a period of *inactivity*, not *while typing*.

So this project has two cooperating parts:

1. **GNOME Shell extension** (`extension.js`) — runs inside the compositor,
   exposes a small D-Bus API, and actually hides/shows the pointer via
   `Meta.CursorTracker.set_pointer_visible()`.
2. **Daemon** (`daemon/hide_cursor_while_typing.py`) — a tiny Python program
   that watches `/dev/input` devices with `evdev`, detects typing vs. mouse
   movement, and calls the extension over the session D-Bus.

```
/dev/input/event*  --evdev-->  daemon  --D-Bus-->  GNOME Shell extension
                                                        |
                                                        v
                                        Meta.CursorTracker.set_pointer_visible()
```

## Requirements

- GNOME Shell 45, 46 or 47 (verified on both Wayland and X11 sessions)
- Python 3 with `evdev` and `dbus` (and PyGObject) — on Debian/Ubuntu:
  `sudo apt install python3-evdev python3-dbus python3-gi`
- Permission to read the input devices of your seat. Normally
  [systemd-logind](https://www.freedesktop.org/wiki/Software/systemd/logind/)
  grants this to the active local session automatically. If you get
  permission errors, add your user to the `input` group and re-login:
  `sudo usermod -aG input $USER`

On X11, classic tools also work, but this project runs on X11 sessions
too (the demo GIF above was recorded on X11). See e.g.
[xbanish](https://github.com/jcs/xbanish).

## Installation

```sh
git clone https://github.com/kuraneko1/hide-cursor-while-typing.git
cd hide-cursor-while-typing
./install.sh
```

Then **log out and log back in** (GNOME only discovers new
extensions at login; do *not* use `gnome-shell --replace`) and run:

```sh
gnome-extensions enable hide-cursor-while-typing@kuraneko1
```

The daemon is managed by a systemd *user* service; install.sh already
enables and starts it:

```sh
systemctl --user status hide-cursor-while-typing.service   # check
journalctl --user -u hide-cursor-while-typing.service -f   # logs
```

### Daemon options

```
--auto-show-ms N          show the cursor again N ms after the last key press
                          (0 = stay hidden until the mouse moves; default, Windows-like)
--motion-threshold N      units of REL_X/Y movement required before the cursor is
                          shown (default 3; higher filters noisier sensors;
                          1 = any movement)
--motion-decay-ms N       one accumulated movement unit decays every this many
                          ms of no movement (default 100), so isolated sensor
                          noise can never add up over time
--no-ignore-modifiers     modifier-only presses (Ctrl, Alt, ...) also hide the cursor
--grab                    exclusively grab the watched devices (not recommended;
                          prevents other clients from receiving input)
--dry-run                 print Hide/Show requests instead of calling D-Bus
--selftest                run the built-in synthetic event tests
```

Edit `~/.config/systemd/user/hide-cursor-while-typing.service` to add
options to `ExecStart`, then `systemctl --user daemon-reload` and
`systemctl --user restart hide-cursor-while-typing.service`.

## Uninstallation

```sh
./uninstall.sh
```

## Notes & troubleshooting

- **Cursor themes are *not* included.** This repository does not bundle any
  cursor theme packages (e.g. the Windows-derived FES themes the author
  uses). If you want an animated cursor theme like the one in the
  demo GIF, download it yourself from its original distributor and
  convert/install it separately (for ANI/CUR packages a tool like
  [`xcursorgen`](https://gitlab.freedesktop.org/xorg/app/xcursorgen)
  with [`icotool`](https://www.nongnu.org/icoutils/) can help).
- The extension controls the compositor pointer visibility. On the
  author's setup (GNOME 46, both Wayland and X11) the cursor hides in
  every application, but apps that draw their own client-side cursor may
  not be affected.
- If the cursor never hides: is the extension enabled (`gnome-extensions
  list --enabled`)? Does `systemctl --user status hide-cursor-while-typing`
  show device permission errors?
- If the cursor flickers back while you are still typing and the mouse is
  not moving: your (wireless) mouse is probably emitting sensor noise. The
  movement accumulator decays with time so noise cannot build up, and
  `--motion-threshold N` (default 3) sets how much deliberate movement is
  needed to show the cursor; raise it if your sensor is very noisy.
- If the cursor stays hidden: move the mouse; or use
  `--auto-show-ms 3000` as a safety net.

## License

[MIT](LICENSE)
