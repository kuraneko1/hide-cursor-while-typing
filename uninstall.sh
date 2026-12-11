#!/bin/sh
# Uninstall Hide Cursor While Typing.
set -eu

UUID="hide-cursor-while-typing@kuraneko1"
if [ -z "${HOME:-}" ]; then
    echo "error: HOME is not set" >&2
    exit 1
fi

if command -v gnome-extensions >/dev/null 2>&1; then
    gnome-extensions disable "$UUID" 2>/dev/null || true
fi

if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now hide-cursor-while-typing.service 2>/dev/null || true
fi

rm -f "$HOME/.config/systemd/user/hide-cursor-while-typing.service"
rm -rf "$HOME/.local/share/hide-cursor-while-typing"
rm -rf "$HOME/.local/share/gnome-shell/extensions/$UUID"

if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload 2>/dev/null || true
    systemctl --user reset-failed hide-cursor-while-typing.service 2>/dev/null || true
fi

echo "Uninstalled $UUID. Log out and back in to fully unload the extension."
