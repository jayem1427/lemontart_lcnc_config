#!/usr/bin/env python3
"""
Change the password of the GNOME "login" keyring without a dialog
(scripts/install-fast-boot.sh, docs/SETUP.md#fast-boot-pin-login-autostart).

The login keyring holds the saved logins of Claude desktop, Cursor and Antigravity.
At login pam_gnome_keyring unlocks it with whatever was typed on the login screen,
so once the login screen takes a PIN the keyring has to be locked with the PIN too,
or every login ends in an "unlock your keyring" popup.

Run it as the desktop user, inside the session (it talks to the keyring over D-Bus).
Passwords come on stdin, one per line, never on the command line:

    printf '%s\\n%s\\n' OLD NEW | python3 keyring_rekey.py        # change OLD -> NEW
    printf '%s\\n' OLD | python3 keyring_rekey.py --verify        # check OLD, change nothing
    python3 keyring_rekey.py --exists                             # is there a login keyring?

Exit codes: 0 done, 1 wrong password, 2 no login keyring or no session bus, 3 other error.
"""

import os
import sys

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

BUS_NAME = "org.freedesktop.secrets"
SERVICE = "/org/freedesktop/secrets"
INTERNAL = "org.gnome.keyring.InternalUnsupportedGuiltRiddenInterface"
LOGIN = "/org/freedesktop/secrets/collection/login"
TIMEOUT_MS = 15000


def session_bus():
    """The session bus; falls back to the systemd user bus (e.g. over ssh)."""
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        path = "/run/user/%d/bus" % os.getuid()
        if os.path.exists(path):
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + path
    return Gio.bus_get_sync(Gio.BusType.SESSION, None)


def collections(bus):
    reply = bus.call_sync(BUS_NAME, SERVICE, "org.freedesktop.DBus.Properties", "Get",
                          GLib.Variant("(ss)", ("org.freedesktop.Secret.Service", "Collections")),
                          GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, TIMEOUT_MS, None)
    return list(reply.unpack()[0])


def open_session(bus):
    reply = bus.call_sync(BUS_NAME, SERVICE, "org.freedesktop.Secret.Service", "OpenSession",
                          GLib.Variant("(sv)", ("plain", GLib.Variant("s", ""))),
                          GLib.VariantType("(vo)"), Gio.DBusCallFlags.NONE, TIMEOUT_MS, None)
    return reply.unpack()[1]


def change(bus, old, new, collection=LOGIN):
    """Re-encrypt `collection` from password `old` to `new` (no prompt)."""
    session = open_session(bus)

    def secret(text):
        return (session, b"", text.encode("utf-8"), "text/plain")

    bus.call_sync(BUS_NAME, SERVICE, INTERNAL, "ChangeWithMasterPassword",
                  GLib.Variant("(o(oayays)(oayays))", (collection, secret(old), secret(new))),
                  None, Gio.DBusCallFlags.NONE, TIMEOUT_MS, None)


def read_lines(count):
    lines = sys.stdin.read().split("\n")
    if len(lines) < count:
        return None
    return lines[:count]


def main(argv):
    mode = argv[1] if len(argv) > 1 else "change"
    try:
        bus = session_bus()
        if LOGIN not in collections(bus):
            print("No login keyring.", file=sys.stderr)
            return 2
    except GLib.Error as exc:
        print("No keyring service on the session bus: %s" % exc.message, file=sys.stderr)
        return 2
    if mode == "--exists":
        return 0

    lines = read_lines(1 if mode == "--verify" else 2)
    if lines is None:
        print("Expected the password(s) on stdin.", file=sys.stderr)
        return 3
    old = lines[0]
    new = old if mode == "--verify" else lines[1]
    try:
        change(bus, old, new)
    except GLib.Error as exc:
        text = (exc.message or "").lower()
        if "password" in text or "invalid" in text or "denied" in text:
            return 1
        print("Keyring change failed: %s" % exc.message, file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
