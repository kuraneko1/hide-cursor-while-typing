/*
 * Hide Cursor While Typing
 *
 * GNOME Shell extension: hides the compositor cursor on request from the
 * companion daemon, which detects typing / mouse movement via evdev.
 *
 * SPDX-License-Identifier: MIT
 * Copyright (c) 2026 kuraneko1
 */

import Gio from 'gi://Gio';
import Meta from 'gi://Meta';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

export const BUS_NAME = 'org.gnome.Shell.Extensions.HideCursorWhileTyping';
export const BUS_PATH = '/org/gnome/Shell/Extensions/HideCursorWhileTyping';
export const IFACE_NAME = 'org.gnome.Shell.Extensions.HideCursorWhileTyping';

const IFACE_XML = `<node>
  <interface name="${IFACE_NAME}">
    <method name="Hide">
      <arg type="b" direction="out" name="hidden"/>
    </method>
    <method name="Show">
      <arg type="b" direction="out" name="hidden"/>
    </method>
    <method name="Toggle">
      <arg type="b" direction="out" name="hidden"/>
    </method>
    <method name="GetHidden">
      <arg type="b" direction="out" name="hidden"/>
    </method>
  </interface>
</node>`;

export default class HideCursorWhileTyping extends Extension {
    enable() {
        this._hidden = false;
        this._ownerId = 0;
        this._exported = false;
        this._dbus = null;
        this._cursorTracker = null;
        this._visibilityChangedId = 0;

        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE_XML, this);
        try {
            this._exported = Boolean(this._dbus.export(Gio.DBus.session, BUS_PATH));
            if (!this._exported)
                throw new Error(`Failed to export ${BUS_PATH} on session D-Bus`);

            this._ownerId = Gio.bus_own_name(
                Gio.BusType.SESSION,
                BUS_NAME,
                Gio.BusNameOwnerFlags.NONE,
                null,
                null,
                null
            );

            this._cursorTracker = this._getCursorTracker();
            if (this._cursorTracker) {
                this._visibilityChangedId = this._cursorTracker.connect(
                    'visibility-changed',
                    () => {
                        if (typeof this._cursorTracker?.get_pointer_visible === 'function' &&
                            this._cursorTracker.get_pointer_visible())
                            this._hidden = false;
                    }
                );
            }
        } catch (err) {
            this.disable();
            throw err;
        }
    }

    disable() {
        if (this._visibilityChangedId && this._cursorTracker) {
            this._cursorTracker.disconnect(this._visibilityChangedId);
            this._visibilityChangedId = 0;
        }

        this._showCursor();

        if (this._exported && this._dbus) {
            this._dbus.unexport();
            this._exported = false;
        }
        if (this._ownerId) {
            Gio.bus_unown_name(this._ownerId);
            this._ownerId = 0;
        }
        this._dbus = null;
        this._cursorTracker = null;
    }

    // D-Bus methods (called by the daemon)

    Hide() {
        this._hideCursor();
        return this._hidden;
    }

    Show() {
        this._showCursor(true);
        return this._hidden;
    }

    Toggle() {
        if (this._hidden)
            this._showCursor(true);
        else
            this._hideCursor();
        return this._hidden;
    }

    GetHidden() {
        return this._hidden;
    }

    // Cursor control

    _getCursorTracker() {
        if (typeof global.backend?.get_cursor_tracker === 'function')
            return global.backend.get_cursor_tracker();
        return Meta.CursorTracker.get_for_display(global.display);
    }

    _hideCursor() {
        if (this._hidden)
            return;
        const tracker = this._cursorTracker ?? this._getCursorTracker();
        if (!tracker)
            return;
        if (typeof tracker.set_pointer_visible === 'function')
            tracker.set_pointer_visible(false);
        else if (typeof tracker.inhibit_cursor_visibility === 'function')
            tracker.inhibit_cursor_visibility();
        else
            return;
        this._hidden = true;
    }

    _showCursor(force = false) {
        if (!this._hidden && !force)
            return;
        const wasHidden = this._hidden;
        const tracker = this._cursorTracker ?? this._getCursorTracker();
        if (tracker) {
            if (typeof tracker.set_pointer_visible === 'function')
                tracker.set_pointer_visible(true);
            else if (wasHidden && typeof tracker.uninhibit_cursor_visibility === 'function')
                tracker.uninhibit_cursor_visibility();
        }
        this._hidden = false;
    }
}
