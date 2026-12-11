#!/bin/sh
# Install Hide Cursor While Typing (GNOME Shell extension + evdev daemon).
set -eu

UUID="hide-cursor-while-typing@kuraneko1"
if [ -z "${HOME:-}" ]; then
    echo "error: HOME is not set" >&2
    exit 1
fi
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
EXT_DIR="$HOME/.local/share/gnome-shell/extensions/$UUID"
APP_DIR="$HOME/.local/share/hide-cursor-while-typing"
UNIT_DIR="$HOME/.config/systemd/user"

echo "==> Installing GNOME Shell extension to $EXT_DIR"
mkdir -p "$EXT_DIR"
cp "$SRC_DIR/extension.js" "$SRC_DIR/metadata.json" "$EXT_DIR/"

echo "==> Installing daemon to $APP_DIR"
mkdir -p "$APP_DIR"
cp "$SRC_DIR/daemon/hide_cursor_while_typing.py" "$APP_DIR/"
chmod +x "$APP_DIR/hide_cursor_while_typing.py"

echo "==> Installing systemd user unit to $UNIT_DIR"
mkdir -p "$UNIT_DIR"
ESCAPED_APP_DIR="$(printf '%s\n' "$APP_DIR" | sed 's/[\\|&]/\\&/g')"
sed "s|@APP_DIR@|$ESCAPED_APP_DIR|g" "$SRC_DIR/daemon/hide-cursor-while-typing.service" \
    > "$UNIT_DIR/hide-cursor-while-typing.service"

if command -v systemctl >/dev/null 2>&1; then
    if systemctl --user daemon-reload 2>/dev/null; then
        if systemctl --user enable hide-cursor-while-typing.service \
            && systemctl --user restart hide-cursor-while-typing.service; then
            echo "==> daemon started"
        else
            echo "!!  daemon could not be started; run: systemctl --user restart hide-cursor-while-typing.service"
        fi
        systemctl --user status hide-cursor-while-typing.service --no-pager -l || true
    else
        echo "!!  systemd user session unavailable; enable later with: systemctl --user enable --now hide-cursor-while-typing.service"
    fi
fi

cat <<'EOF'

Done. The daemon is running, but the Shell extension is only picked up
when the session starts:

  ** Log out and log back in, then enable the extension: **

    gnome-extensions enable hide-cursor-while-typing@kuraneko1

(GNOME on Wayland cannot load new extensions without re-login.
Do NOT use "gnome-shell --replace" for this.)

Check that everything works:

    systemctl --user status hide-cursor-while-typing.service
    gdbus call --session \
        --dest org.gnome.Shell.Extensions.HideCursorWhileTyping \
        --object-path /org/gnome/Shell/Extensions/HideCursorWhileTyping \
        --method org.gnome.Shell.Extensions.HideCursorWhileTyping.GetHidden
EOF
