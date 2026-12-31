#!/usr/bin/env python3
"""Tests for the fast-boot helpers. Nothing here touches the real system:

- the PIN check runs against a temp PIN file;
- the keyring tests start their own gnome-keyring-daemon on a private D-Bus
  session (dbus-run-session) with a temp HOME and no DISPLAY, so the real
  login keyring is never opened and no dialog can appear;
- the installer dry-run tests run `install-fast-boot.sh dry-run DIR [mode]` into temp folders,
  with stand-ins for xfconf-query and xrandr (a small test wallpaper; no desktop session needed);
- the stubbed installer tests run a copy of the installer for real with every system path under a
  temp folder and stand-ins for sudo, update-initramfs, update-grub, systemctl, pamtester, apt-get
  and the keyring. The stand-in sudo refuses any command or path outside the temp folder;
- every shell script gets a syntax check (bash -n, sh -n).

    python3 scripts/fast_boot/test_fast_boot.py
"""

import filecmp
import glob
import importlib.machinery
import importlib.util
import os
import pty
import pwd
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib

HERE = os.path.abspath(os.path.dirname(__file__))
REPO = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir))
CHECKER = os.path.join(HERE, "lemontart-pin-check")
REKEY = os.path.join(HERE, "keyring_rekey.py")
INSTALLER = os.path.join(REPO, "scripts", "install-fast-boot.sh")


def load_checker():
    loader = importlib.machinery.SourceFileLoader("lemontart_pin_check", CHECKER)
    spec = importlib.util.spec_from_loader("lemontart_pin_check", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


pin = load_checker()


class PinRules(unittest.TestCase):
    def test_valid(self):
        for good in ("1234", "000000", "123456789012"):
            self.assertTrue(pin.valid_pin(good), good)
        for bad in ("", "123", "1234567890123", "12a4", "12 34", "١٢٣٤", "password", "1234\n"):
            self.assertFalse(pin.valid_pin(bad), repr(bad))

    def test_authtok_parsing(self):
        self.assertEqual(pin.parse_authtok(b"4821\0"), "4821")
        self.assertEqual(pin.parse_authtok(b"4821\n"), "4821")
        self.assertEqual(pin.parse_authtok(b"4821\0junk"), "4821")
        self.assertEqual(pin.parse_authtok(b"my pass word\0"), "my pass word")


class PinCheck(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.file = os.path.join(self.dir, "login-pin")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_checker(self, typed, user="jon", *args, pam_type="auth"):
        env = {"PATH": "/usr/bin:/bin", "PAM_USER": user, "PAM_TYPE": pam_type}
        return subprocess.run([CHECKER, "--pin-file", self.file] + list(args), input=typed,
                              env=env, capture_output=True).returncode

    def set_pin(self, user, value):
        return subprocess.run([CHECKER, "--pin-file", self.file, "--set", user],
                              input=value.encode(), capture_output=True).returncode

    def test_record_round_trip(self):
        rec = pin.make_record("jon", "4821")
        self.assertTrue(pin.check(rec, "jon", "4821"))
        self.assertFalse(pin.check(rec, "jon", "4822"))
        self.assertFalse(pin.check(rec, "root", "4821"))
        self.assertFalse(pin.check("garbage line\n", "jon", "4821"))
        self.assertFalse(pin.check("jon pbkdf2_sha256 10 00 00\n", "jon", "4821"))   # too few rounds

    def test_pam_mode(self):
        self.assertEqual(self.set_pin("jon", "4821"), 0)
        self.assertEqual(os.stat(self.file).st_mode & 0o777, 0o600)
        self.assertEqual(self.run_checker(b"4821\0"), 0)
        self.assertEqual(self.run_checker(b"4821"), 0)
        self.assertEqual(self.run_checker(b"1234\0"), 1)
        self.assertEqual(self.run_checker(b"4821\0", "someoneelse"), 1)
        self.assertEqual(self.run_checker(b"the real password\0"), 1)        # falls through to pam_unix
        self.assertEqual(self.run_checker(b"4821\0", pam_type="password"), 1)
        self.assertEqual(self.run_checker(b""), 1)

    def test_no_pin_file_means_no_pin_login(self):
        self.assertEqual(self.run_checker(b"4821\0"), 1)

    def test_set_rejects_bad_pins_and_keeps_other_users(self):
        self.assertEqual(self.set_pin("jon", "12"), 2)
        self.assertFalse(os.path.exists(self.file))
        self.assertEqual(self.set_pin("jon", "4821"), 0)
        self.assertEqual(self.set_pin("ann", "5555"), 0)
        self.assertEqual(self.set_pin("jon", "9999"), 0)                 # change jon's PIN
        self.assertEqual(self.run_checker(b"9999\0", "jon"), 0)
        self.assertEqual(self.run_checker(b"4821\0", "jon"), 1)
        self.assertEqual(self.run_checker(b"5555\0", "ann"), 0)


KEYRING_INNER = r'''
import os, shutil, subprocess, sys, tempfile, time
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

REKEY, REAL_KEYRING = sys.argv[1], sys.argv[2]
tmp = tempfile.mkdtemp(prefix="lemontart_keyring_test_")
env = dict(os.environ, HOME=tmp, XDG_DATA_HOME=tmp + "/share", XDG_CONFIG_HOME=tmp + "/config",
           XDG_CACHE_HOME=tmp + "/cache", XDG_RUNTIME_DIR=tmp + "/run")
for k in ("DISPLAY", "WAYLAND_DISPLAY", "GNOME_KEYRING_CONTROL", "SSH_AUTH_SOCK"):
    env.pop(k, None)
os.makedirs(env["XDG_RUNTIME_DIR"], mode=0o700)
daemon = subprocess.Popen(["gnome-keyring-daemon", "--foreground", "--components=secrets"], env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
S, SVC, INT = "org.freedesktop.secrets", "/org/freedesktop/secrets", "org.gnome.keyring.InternalUnsupportedGuiltRiddenInterface"
def call(path, iface, method, args, reply=None):
    return bus.call_sync(S, path, iface, method, args, GLib.VariantType(reply) if reply else None,
                         Gio.DBusCallFlags.NONE, 10000, None)
def owner():
    r = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                      GLib.Variant("(s)", (S,)), GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, 2000, None)
    return r.unpack()[0]
failures = []
def expect(name, got, want):
    print("%-44s %s" % (name, "ok" if got == want else "FAIL (got %r, want %r)" % (got, want)))
    if got != want:
        failures.append(name)
def rekey(stdin, *args):
    return subprocess.run([sys.executable, "-I", REKEY] + list(args), input=stdin.encode(),
                          capture_output=True).returncode
try:
    for _ in range(100):
        if owner():
            break
        time.sleep(0.05)
    else:
        print("private gnome-keyring-daemon did not start"); sys.exit(3)
    expect("no login keyring yet -> --exists = 2", rekey("", "--exists"), 2)
    session = call(SVC, "org.freedesktop.Secret.Service", "OpenSession",
                   GLib.Variant("(sv)", ("plain", GLib.Variant("s", ""))), "(vo)").unpack()[1]
    sec = lambda text: (session, b"", text.encode(), "text/plain")
    props = {"org.freedesktop.Secret.Collection.Label": GLib.Variant("s", "login")}
    coll = call(SVC, INT, "CreateWithMasterPassword", GLib.Variant("(a{sv}(oayays))", (props, sec("old pass word"))),
                "(o)").unpack()[0]
    expect("collection path", coll, "/org/freedesktop/secrets/collection/login")
    item_props = {"org.freedesktop.Secret.Item.Label": GLib.Variant("s", "Claude Safe Storage"),
                  "org.freedesktop.Secret.Item.Attributes": GLib.Variant("a{ss}", {"application": "test"})}
    item = call(coll, "org.freedesktop.Secret.Collection", "CreateItem",
                GLib.Variant("(a{sv}(oayays)b)", (item_props, sec("s3cret-value"), True)), "(oo)").unpack()[0]
    expect("--exists = 0", rekey("", "--exists"), 0)
    expect("--verify right password = 0", rekey("old pass word\n", "--verify"), 0)
    expect("--verify wrong password = 1", rekey("nope\n", "--verify"), 1)
    expect("change with wrong old password = 1", rekey("nope\n4821\n"), 1)
    expect("change old -> 4821 = 0", rekey("old pass word\n4821\n"), 0)
    expect("--verify old password now = 1", rekey("old pass word\n", "--verify"), 1)
    expect("--verify 4821 = 0", rekey("4821\n", "--verify"), 0)
    call(SVC, "org.freedesktop.Secret.Service", "Lock", GLib.Variant("(ao)", ([coll],)), "(aoo)")
    call(SVC, INT, "UnlockWithMasterPassword", GLib.Variant("(o(oayays))", (coll, sec("4821"))))
    got = call(item, "org.freedesktop.Secret.Item", "GetSecret", GLib.Variant("(o)", (session,)),
               "((oayays))").unpack()[0][2]
    expect("item survives the re-key", bytes(got), b"s3cret-value")
    expect("change back 4821 -> old = 0", rekey("4821\nold pass word\n"), 0)
finally:
    daemon.terminate()
    daemon.wait(5)
    shutil.rmtree(tmp, ignore_errors=True)
print("REAL_KEYRING_MTIME", os.stat(REAL_KEYRING).st_mtime if os.path.exists(REAL_KEYRING) else "none")
sys.exit(1 if failures else 0)
'''


@unittest.skipUnless(shutil.which("dbus-run-session") and shutil.which("gnome-keyring-daemon"),
                     "needs dbus-run-session and gnome-keyring-daemon")
class KeyringRekey(unittest.TestCase):
    def test_private_keyring(self):
        real = os.path.expanduser("~/.local/share/keyrings/login.keyring")
        before = os.stat(real).st_mtime if os.path.exists(real) else "none"
        env = dict(os.environ)
        for k in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
            env.pop(k, None)
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
            fh.write(KEYRING_INNER)
            inner = fh.name
        try:
            out = subprocess.run(["dbus-run-session", "--", sys.executable, "-I", inner, REKEY, real],
                                 env=env, capture_output=True, text=True, timeout=120)
        finally:
            os.unlink(inner)
        print(out.stdout, out.stderr[-2000:] if out.returncode else "", sep="")
        self.assertEqual(out.returncode, 0, "keyring checks failed")
        after = os.stat(real).st_mtime if os.path.exists(real) else "none"
        self.assertEqual(before, after, "the REAL login keyring changed")


KVER = os.uname().release
ME = pwd.getpwuid(os.getuid()).pw_name
FALLBACK_TITLE = "LemonTart: boot image from before fast boot"
# The real system files a dry run copies and edits (the ones this PC has).
SEEDED = tuple(f for f in ("/etc/pam.d/lightdm", "/etc/initramfs-tools/modules", "/etc/lightdm/lightdm-gtk-greeter.conf",
                           "/etc/plymouth/plymouthd.conf", "/etc/default/grub") if os.path.exists(f))
BACKED_UP = ("/etc/pam.d/lightdm", "/etc/initramfs-tools/modules", "/etc/lightdm/lightdm-gtk-greeter.conf",
             "/etc/plymouth/plymouthd.conf")


def original(f):
    """A system file as it was before any real install: the installer's saved original if this PC
    has fast boot installed (the dry runs seed from the same place), else the file itself."""
    saved = "/var/backups/lemontart-fast-boot" + f
    return saved if os.path.exists(saved) else f
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def tiny_png(path, w=64, h=36):
    """An RGB test picture (a colour gradient), written without an image library."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + bytes(v for x in range(w) for v in (x * 4 % 256, y * 7 % 256, 128)) for y in range(h))
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def png_size(path):
    """(width, height) of a PNG file, or None if it isn't one."""
    with open(path, "rb") as fh:
        head = fh.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", head[16:24])


def files_under(root):
    """Every file under root, relative to it."""
    return sorted(os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(root) for f in fs)


def write_fakes(bindir, fakes):
    os.makedirs(bindir, exist_ok=True)
    for name, text in fakes.items():
        path = os.path.join(bindir, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o755)


def check_pin(pin_file, typed):
    return subprocess.run([CHECKER, "--pin-file", pin_file], input=typed, capture_output=True,
                          env={"PATH": "/usr/bin:/bin", "PAM_USER": ME, "PAM_TYPE": "auth"}).returncode


def checked_module():
    """A driver the boot-image check looks for that is a module here (not built in), or None."""
    for m in ("i915", "e1000e", "ext4", "sd_mod", "ahci"):
        out = subprocess.run(["/usr/sbin/modinfo", "-k", KVER, "-F", "filename", m], capture_output=True, text=True)
        if out.stdout.startswith("/"):
            return m
    return None


# Stand-ins for the desktop: the wallpaper is $LEMONTART_TEST_WALLPAPER, the screen 320x200.
DESKTOP_FAKES = {
    "xfconf-query": r'''#!/bin/sh
[ -n "$LEMONTART_TEST_WALLPAPER" ] || exit 1
case " $* " in
  *" -l "*) echo "/backdrop/screen0/monitorTEST-1/workspace0/last-image  $LEMONTART_TEST_WALLPAPER" ;;
  *) echo "$LEMONTART_TEST_WALLPAPER" ;;
esac
''',
    "xrandr": r'''#!/bin/sh
case "$1" in
  --listmonitors) printf 'Monitors: 1\n 0: +*TEST-1 320/100x200/60+0+0  TEST-1\n' ;;
  *) printf 'Screen 0: minimum 8 x 8, current 320 x 200\nTEST-1 connected primary 320x200+0+0\n   320x200       60.00*+\n' ;;
esac
''',
}


@unittest.skipUnless(os.path.exists(INSTALLER), "installer not written yet")
class InstallerDryRun(unittest.TestCase):
    """install-fast-boot.sh dry-run DIR [mode] writes every file under DIR and changes nothing else.
    Tests that change a dry run's files work on their own copy of it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="lemontart_dryrun_")
        cls.bin = os.path.join(cls.tmp, "bin")
        write_fakes(cls.bin, DESKTOP_FAKES)
        cls.wallpaper = os.path.join(cls.tmp, "wallpaper.png")
        tiny_png(cls.wallpaper)
        cls.root = cls.new_root()
        cls.out = cls.dry(cls.root)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def new_root(cls):
        return tempfile.mkdtemp(prefix="root_", dir=cls.tmp)

    @classmethod
    def run_installer(cls, args, wallpaper=None):
        env = {k: v for k, v in os.environ.items()       # no desktop session: the stand-ins answer instead
               if k not in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")}
        env["PATH"] = cls.bin + os.pathsep + env.get("PATH", "/usr/bin:/bin")
        env["LEMONTART_TEST_WALLPAPER"] = cls.wallpaper if wallpaper is None else wallpaper
        return subprocess.run(["bash", INSTALLER] + list(args), env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)

    @classmethod
    def dry(cls, root, *mode, wallpaper=None):
        return cls.run_installer(["dry-run", root] + list(mode), wallpaper)

    def copy(self):
        dest = os.path.join(self.new_root(), "r")
        shutil.copytree(self.root, dest, symlinks=True)
        return dest

    def read(self, path, root=None):
        with open(os.path.join(root or self.root, path.lstrip("/")), encoding="utf-8") as fh:
            return fh.read()

    def ok(self, out):
        self.assertEqual(out.returncode, 0, out.stdout[-3000:] + out.stderr[-3000:])

    def assert_originals(self, root, extra_allowed=()):
        """Every edited system file is byte-identical to the real one again, and nothing else is left."""
        for f in SEEDED:
            self.assertTrue(filecmp.cmp(original(f), os.path.join(root, f.lstrip("/")), shallow=False), f + " differs")
        allowed = {f.lstrip("/") for f in SEEDED} | {"boot/initrd.img-" + KVER} | set(extra_allowed)
        self.assertEqual([f for f in files_under(root) if f not in allowed], [])

    def test_ran_clean(self):
        self.ok(self.out)
        self.assertIn("Dry run done", self.out.stdout)
        self.assertIn("[dry run] skipped: update-initramfs", self.out.stdout)

    def test_pam(self):
        text = self.read("/etc/pam.d/lightdm")
        self.assertNotIn("\n@include common-auth", text)
        self.assertIn("pam_exec.so quiet expose_authtok /usr/local/libexec/lemontart-pin-check", text)
        self.assertIn("pam_unix.so nullok try_first_pass", text)
        self.assertLess(text.index("lemontart-pin-check"), text.index("pam_gnome_keyring.so"))
        self.assertIn("@include common-account", text)
        self.assertIn("pam_gnome_keyring.so auto_start", text)

    def test_grub(self):
        text = self.read("/etc/default/grub.d/90-lemontart-fast-boot.cfg")
        self.assertIn("GRUB_TIMEOUT_STYLE=hidden", text)
        self.assertIn('GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT loglevel=3 noresume"', text)
        self.assertIn('GRUB_BACKGROUND=""', text)
        self.assertIn("GRUB_TIMEOUT=0", text)
        fallback = self.read("/etc/grub.d/42_lemontart_fallback")
        self.assertIn("INITRD=/boot/initrd.img-%s.pre-fast-boot" % KVER, fallback)
        self.assertIn("$GRUB_CMDLINE_LINUX $GRUB_CMDLINE_LINUX_DEFAULT", fallback)     # the live kernel options
        self.assertIn("save_env recordfail", fallback)
        self.assertTrue(os.access(os.path.join(self.root, "etc/grub.d/42_lemontart_fallback"), os.X_OK))

    def test_grub_generator(self):
        """The /etc/grub.d script, run the way grub-mkconfig runs it, writes a valid boot menu entry
        with the normal entry's kernel options (isolcpus=3 ...) plus loglevel=3."""
        d = tempfile.mkdtemp(dir=self.tmp)
        with open(os.path.join(d, "grub-mkconfig_lib"), "w") as fh:
            fh.write('prepare_grub_to_access_device() { echo "insmod ext2"; echo "search --fs-uuid --set=root 1234-abcd"; }\n'
                     'make_system_path_relative_to_its_root() { echo "$1"; }\n')
        kernel = os.path.join(d, "vmlinuz")
        open(kernel, "w").close()
        gen = self.read("/etc/grub.d/42_lemontart_fallback")
        gen = re.sub(r"^KERNEL=.*$", lambda m: "KERNEL=" + kernel, gen, count=1, flags=re.M)
        gen = re.sub(r"^INITRD=/", lambda m: "INITRD=" + self.root + "/", gen, count=1, flags=re.M)
        script = os.path.join(d, "42_lemontart_fallback")
        with open(script, "w") as fh:
            fh.write(gen)
        self.assertEqual(subprocess.run(["sh", "-n", script]).returncode, 0)
        cmdline = subprocess.run(["sh", "-c", '. "$1"; . "$2"; printf %s "$GRUB_CMDLINE_LINUX_DEFAULT"', "sh",
                                  os.path.join(self.root, "etc/default/grub"),
                                  os.path.join(self.root, "etc/default/grub.d/90-lemontart-fast-boot.cfg")],
                                 capture_output=True, text=True).stdout
        env = {"PATH": "/usr/bin:/bin", "pkgdatadir": d, "GRUB_DEVICE": "/dev/sdz2", "GRUB_DEVICE_UUID": "1234-abcd",
               "GRUB_DEVICE_BOOT": "/dev/sdz2", "GRUB_CMDLINE_LINUX": "", "GRUB_CMDLINE_LINUX_DEFAULT": cmdline}
        out = subprocess.run(["sh", script], env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("menuentry '%s'" % FALLBACK_TITLE, out.stdout)
        lines = [l.strip() for l in out.stdout.splitlines()]
        linux = next(l for l in lines if l.startswith("linux "))
        self.assertIn("root=UUID=1234-abcd ro", linux)
        for word in cmdline.split():
            self.assertIn(word, linux.split())
        self.assertIn("loglevel=3", linux.split())
        self.assertTrue(next(l for l in lines if l.startswith("initrd ")).endswith(".pre-fast-boot"))
        self.assertIn("save_env recordfail", out.stdout)
        if shutil.which("grub-script-check"):
            cfg = os.path.join(d, "grub.cfg")
            with open(cfg, "w") as fh:
                fh.write(out.stdout)
            check = subprocess.run(["grub-script-check", cfg], capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        out = subprocess.run(["sh", script], env=dict(env, GRUB_DISABLE_LINUX_UUID="true"), capture_output=True, text=True)
        self.assertIn("root=/dev/sdz2 ro", out.stdout)
        os.remove(kernel)                                # no kernel: no entry, and update-grub still works
        out = subprocess.run(["sh", script], env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("menuentry", out.stdout)

    def test_initramfs(self):
        self.assertIn("MODULES=dep", self.read("/etc/initramfs-tools/conf.d/lemontart-fast-boot"))
        modules = self.read("/etc/initramfs-tools/modules")
        self.assertIn("\ne1000e\n", modules)
        self.assertIn("\ni915\n", modules)

    def test_login_screen(self):
        seat = self.read("/etc/lightdm/lightdm.conf.d/50-lemontart.conf")
        self.assertIn("greeter-hide-users=false", seat)
        self.assertIn("greeter-setup-script=/usr/local/libexec/lemontart-greeter-setup", seat)
        self.assertTrue(os.access(os.path.join(self.root, "usr/local/libexec/lemontart-greeter-setup"), os.X_OK))
        greeter = self.read("/etc/lightdm/lightdm-gtk-greeter.conf")
        self.assertIn("background=/var/lib/lemontart-boot/login-wallpaper", greeter)
        if os.path.isdir(os.path.join(HERE, "greeter", "theme")):
            self.assertEqual(files_under(os.path.join(self.root, "usr/share/themes/LemonTart-Login")),
                             files_under(os.path.join(HERE, "greeter", "theme")))

    def test_splash_theme(self):
        theme = os.path.join(self.root, "usr/share/plymouth/themes/lemontart")
        repo = {os.path.basename(f) for pattern in ("*.plymouth", "*.script", "*.png")
                for f in glob.glob(os.path.join(HERE, "plymouth", pattern))}
        self.assertEqual(set(os.listdir(theme)), repo | {"wallpaper.png"})
        self.assertEqual(png_size(os.path.join(theme, "wallpaper.png")), (320, 200))   # cut to the screen
        self.assertIn("Theme=lemontart", self.read("/etc/plymouth/plymouthd.conf"))

    def test_pin_file(self):
        self.assertEqual(check_pin(os.path.join(self.root, "etc/lemontart/login-pin"), b"1234\0"), 0)

    def test_autostart(self):
        mill = self.read("/home/.config/autostart/lemontart-mill.desktop")
        self.assertIn("autostart_mill.sh", mill)
        self.assertIn("X-GNOME-Autostart-enabled=true", mill)
        self.assertIn("sync_login_wallpaper.sh", self.read("/home/.config/autostart/lemontart-login-wallpaper.desktop"))

    def test_revert_round_trip(self):
        root = self.copy()
        self.ok(self.run_installer(["dry-run-revert", root]))
        self.assert_originals(root)
        out = self.dry(root, "revert")                   # twice: nothing to undo, nothing touched
        self.ok(out)
        self.assertIn("nothing to undo", out.stdout)
        self.assert_originals(root)

    def test_install_twice(self):
        root = self.copy()
        theme = os.path.join(root, "usr/share/plymouth/themes/lemontart")
        for stale in ("track.png", "fill.png"):          # images of an older theme
            open(os.path.join(theme, stale), "w").close()
        self.ok(self.dry(root))
        self.assertFalse({"track.png", "fill.png"} & set(os.listdir(theme)))
        pam = self.read("/etc/pam.d/lightdm", root)
        self.assertEqual((pam.count("# START LEMONTART PIN LOGIN"), pam.count("# END LEMONTART PIN LOGIN")), (1, 1))
        modules = self.read("/etc/initramfs-tools/modules", root)
        self.assertEqual((modules.count("# START LEMONTART FAST BOOT"), modules.count("# END LEMONTART FAST BOOT")), (1, 1))
        for f in BACKED_UP:                              # the backups are still the files from before the first install
            backup = os.path.join(root, "var/backups/lemontart-fast-boot", f.lstrip("/"))
            if os.path.exists(f):
                self.assertTrue(filecmp.cmp(original(f), backup, shallow=False), f)
            else:
                self.assertTrue(os.path.exists(backup + ".absent"), f)
        self.ok(self.dry(root, "revert"))
        self.assert_originals(root)

    def test_revert_without_install(self):
        root = self.new_root()
        for f in SEEDED:
            dest = os.path.join(root, f.lstrip("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy(original(f), dest)
        out = self.dry(root, "revert")
        self.ok(out)
        self.assertIn("nothing to undo", out.stdout)
        self.assertEqual(files_under(root), sorted(f.lstrip("/") for f in SEEDED))
        for f in SEEDED:
            self.assertTrue(filecmp.cmp(original(f), os.path.join(root, f.lstrip("/")), shallow=False), f)

    def test_stopped_install(self):
        """An install that stops half way says where and what next; revert, or running it again, finishes."""
        root = self.new_root()
        blocker = os.path.join(root, "etc/default/grub.d")
        os.makedirs(os.path.dirname(blocker))
        open(blocker, "w").close()                       # a file where GRUB's folder goes: step 4 fails
        out = self.dry(root)
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn('Stopped: something went wrong in "Boot menu"', out.stderr)
        self.assertEqual(out.stderr.count("Stopped:"), 1)
        self.assertIn("Your password still works", out.stderr)
        self.assertIn("revert", out.stderr)
        other = os.path.join(self.new_root(), "r")
        shutil.copytree(root, other, symlinks=True)
        self.ok(self.dry(root, "revert"))                # undo the half install
        self.assert_originals(root, extra_allowed={"etc/default/grub.d"})
        os.remove(os.path.join(other, "etc/default/grub.d"))     # or fix the cause and run it again
        self.ok(self.dry(other))
        self.assertEqual(self.read("/etc/pam.d/lightdm", other).count("# START LEMONTART PIN LOGIN"), 1)
        self.assertEqual(self.read("/etc/initramfs-tools/modules", other).count("# START LEMONTART FAST BOOT"), 1)
        self.ok(self.dry(other, "revert"))
        self.assert_originals(other)

    def test_pin_mode(self):
        root = self.copy()
        self.ok(self.dry(root, "pin"))                   # a dry run sets 5678
        pin_file = os.path.join(root, "etc/lemontart/login-pin")
        self.assertEqual(check_pin(pin_file, b"5678\0"), 0)
        self.assertEqual(check_pin(pin_file, b"1234\0"), 1)
        self.assertEqual(self.read("/etc/pam.d/lightdm", root).count("# START LEMONTART PIN LOGIN"), 1)

    def test_wallpaper_mode(self):
        root = self.copy()
        wall = os.path.join(root, "usr/share/plymouth/themes/lemontart/wallpaper.png")
        with open(wall, "wb") as fh:
            fh.write(b"the old one")
        new = os.path.join(self.tmp, "new-wallpaper.png")
        tiny_png(new, 80, 60)
        out = self.dry(root, "wallpaper", wallpaper=new)
        self.ok(out)
        self.assertEqual(png_size(wall), (320, 200))
        self.assertIn("new-wallpaper.png", out.stdout)
        self.assertIn("[dry run] skipped: update-initramfs", out.stdout)
        self.assertFalse(os.path.exists(os.path.join(root, "var/lib/lemontart-boot/login-wallpaper")))

    def test_wallpaper_mode_without_a_wallpaper(self):
        root = self.copy()
        wall = os.path.join(root, "usr/share/plymouth/themes/lemontart/wallpaper.png")
        with open(wall, "rb") as fh:
            before = fh.read()
        out = self.dry(root, "wallpaper", wallpaper=os.path.join(self.tmp, "no-such-picture.jpg"))
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("No desktop wallpaper found", out.stderr)
        self.assertIn("Nothing was changed", out.stderr)
        with open(wall, "rb") as fh:
            self.assertEqual(fh.read(), before)

    def test_pin_and_wallpaper_need_an_install(self):
        root = self.new_root()
        for mode in ("pin", "wallpaper"):
            out = self.dry(root, mode)
            self.assertEqual(out.returncode, 1, mode)
            self.assertIn("isn't installed", out.stderr)
        self.assertEqual(os.listdir(root), [])

    def test_damaged_blocks(self):
        """A block missing its END line is never used to cut a file: revert takes the backup, install rebuilds it."""
        for mode in ("revert", "install"):
            root = self.copy()
            for path, name in (("etc/pam.d/lightdm", "PIN LOGIN"), ("etc/initramfs-tools/modules", "FAST BOOT")):
                with open(os.path.join(root, path), encoding="utf-8") as fh:
                    lines = [l for l in fh if not l.startswith("# END LEMONTART " + name)]
                with open(os.path.join(root, path), "w", encoding="utf-8") as fh:
                    fh.writelines(lines)
            self.ok(self.dry(root, mode))
            pam = self.read("/etc/pam.d/lightdm", root)
            if mode == "revert":
                self.assert_originals(root)
            else:
                self.assertEqual((pam.count("# START LEMONTART PIN LOGIN"), pam.count("# END LEMONTART PIN LOGIN")), (1, 1))
                self.assertEqual(pam.count("pam_exec.so"), 1)
                self.assertNotIn("\n@include common-auth", pam)

    def test_help_and_arguments(self):
        out = self.run_installer(["--help"])
        self.assertEqual(out.returncode, 0)
        for word in ("wallpaper", "revert", "dry-run DIR"):
            self.assertIn(word, out.stdout)
        for code in ("set -Eeuo", "PATH=", "#!"):        # only the comment block, no code
            self.assertNotIn(code, out.stdout)
        for args in (["dry-run", "/"], ["dry-run", self.tmp, "status"], ["dry-run"], ["bogus"]):
            self.assertEqual(self.run_installer(args).returncode, 2, args)


STUB_FAKES = dict(DESKTOP_FAKES, **{
    "sudo": r'''#!/bin/bash
# Stand-in for sudo: runs the command as you, and only commands the installer is known to use, on
# paths inside the test folder. Anything else is refused (and the test fails).
refuse() { echo "stand-in sudo refused ($1): $CMD" | tee -a "$LEMONTART_TEST/refused" >&2; exit 99; }
CMD="$*"
case "$1" in -v|-k) exit 0 ;; esac
case "${1##*/}" in
  install|mv|cp|rm|mkdir|rmdir|touch|sync|find|chmod|chown|test|cat|grep|env|lsinitramfs|pamtester|\
  update-initramfs|update-grub|plymouth-set-default-theme|systemctl|apt-get|lemontart-pin-check) ;;
  *) refuse command ;;
esac
for a in "$@"; do
  case "$a" in /*) case "$a" in "$LEMONTART_TEST"/*) ;; *) refuse "path $a" ;; esac ;; esac
done
exec "$@"
''',
    "pgrep": "#!/bin/sh\nexit 1\n",                     # LinuxCNC isn't running (as far as the copy knows)
    "update-initramfs": r'''#!/bin/bash
# Stand-in: the "boot image" is the list of files it holds (lsinitramfs is cat).
[ "${FAIL_INITRAMFS:-0}" = 1 ] && { echo "stand-in update-initramfs: failing on purpose" >&2; exit 1; }
k=""; while [ $# -gt 0 ]; do [ "$1" = -k ] && k="$2"; shift; done
R="$LEMONTART_TEST/root"; out="$R/boot/initrd.img-$k"
{
  if [ -f "$R/etc/initramfs-tools/conf.d/lemontart-fast-boot" ]; then echo "# MODULES=dep"; else echo "# MODULES=most"; fi
  for m in drivers/ata/ahci drivers/scsi/sd_mod fs/ext4/ext4 drivers/net/ethernet/intel/e1000e/e1000e drivers/gpu/drm/i915/i915; do
    case " ${IMAGE_MISSING:-} " in *" ${m##*/} "*) continue ;; esac
    echo "usr/lib/modules/$k/kernel/$m.ko.xz"
  done
  theme=$(sed -n 's/^Theme=//p' "$R/etc/plymouth/plymouthd.conf" 2>/dev/null)
  if [ -n "$theme" ] && [ -d "$R/usr/share/plymouth/themes/$theme" ]; then
    (cd "$R" && find "usr/share/plymouth/themes/$theme" -type f | sort)
  fi
} >"$out.new"
mv -f "$out.new" "$out"
''',
    "lsinitramfs": "#!/bin/sh\ncat \"$1\"\n",
    "update-grub": r'''#!/bin/bash
# Stand-in: a grub.cfg with the settings the installer looks for.
[ "${FAIL_GRUB:-0}" = 1 ] && { echo "stand-in update-grub: failing on purpose" >&2; exit 1; }
R="$LEMONTART_TEST/root"; mkdir -p "$R/boot/grub"
(
  . "$R/etc/default/grub"
  for x in "$R"/etc/default/grub.d/*.cfg; do if [ -e "$x" ]; then . "$x"; fi; done
  echo "set timeout_style=${GRUB_TIMEOUT_STYLE:-menu}"
  echo "set timeout=$GRUB_TIMEOUT"
  echo "linux /boot/vmlinuz root=UUID=x ro $GRUB_CMDLINE_LINUX $GRUB_CMDLINE_LINUX_DEFAULT"
  if [ -x "$R/etc/grub.d/42_lemontart_fallback" ]; then echo "menuentry 'LemonTart: boot image from before fast boot' {"; fi
) >"$R/boot/grub/grub.cfg"
''',
    "plymouth-set-default-theme": r'''#!/bin/sh
f="$LEMONTART_TEST/root/etc/plymouth/plymouthd.conf"
if [ -n "$1" ]; then printf '[Daemon]\nTheme=%s\n' "$1" >"$f"; else sed -n 's/^Theme=//p' "$f"; fi
''',
    "systemctl": r'''#!/bin/bash
# Stand-in: a unit is enabled unless $LEMONTART_TEST/services/UNIT says otherwise.
S="$LEMONTART_TEST/services"; mkdir -p "$S"; cmd="$1"; shift
quiet=0; units=()
for a in "$@"; do if [ "$a" = --quiet ]; then quiet=1; else units+=("$a"); fi; done
case "$cmd" in
  is-enabled) st=$(cat "$S/${units[0]}" 2>/dev/null || echo enabled); [ $quiet = 1 ] || echo "$st"; [ "$st" = enabled ] ;;
  disable) for u in "${units[@]}"; do echo disabled >"$S/$u"; done ;;
  enable) for u in "${units[@]}"; do echo enabled >"$S/$u"; done ;;
  *) echo "stand-in systemctl refused: $cmd $*" | tee -a "$LEMONTART_TEST/refused" >&2; exit 99 ;;
esac
''',
    "pamtester": r'''#!/bin/bash
# Stand-in: "lightdm" tries the PIN block (the real checker) and then the password; "sudo" only the password.
[ "${FAIL_PAM:-0}" = 1 ] && exit 1
svc="$1" user="$2"; IFS= read -r tok
if [ "$svc" = lightdm ] && grep -q 'LEMONTART PIN LOGIN' "$LEMONTART_TEST/root/etc/pam.d/lightdm"; then
  if printf '%s\0' "$tok" | PAM_USER="$user" PAM_TYPE=auth python3 -I "$LEMONTART_TEST/root/usr/local/libexec/lemontart-pin-check" \
       --pin-file "$LEMONTART_TEST/root/etc/lemontart/login-pin"; then exit 0; fi
fi
[ "$tok" = "$(cat "$LEMONTART_TEST/login-password")" ]
''',
    "apt-get": "#!/bin/sh\nexit 0\n",
    "lightdm": r'''#!/bin/sh
if [ -f "$LEMONTART_TEST/root/etc/lightdm/lightdm.conf.d/50-lemontart.conf" ]; then echo "greeter-hide-users=false"; fi
''',
    "systemd-analyze": "#!/bin/sh\necho 'Startup finished in 4.000s (firmware) + 2.000s (kernel) + 9.000s (userspace) = 15.000s'\n",
})

FAKE_KEYRING = r'''#!/usr/bin/env python3
"""Stand-in for keyring_rekey.py: the keyring's password is the file $LEMONTART_TEST/keyring-password."""
import os, sys
path = os.path.join(os.environ["LEMONTART_TEST"], "keyring-password")
mode = sys.argv[1] if len(sys.argv) > 1 else "change"
if not os.path.exists(path):
    sys.exit(2)
if mode == "--exists":
    sys.exit(0)
lines = sys.stdin.read().split("\n")
with open(path) as fh:
    if lines[0] != fh.read():
        sys.exit(1)
if mode != "--verify":
    with open(path, "w") as fh:
        fh.write(lines[1])
'''


@unittest.skipUnless(os.path.exists(INSTALLER), "installer not written yet")
@unittest.skipIf(os.geteuid() == 0, "run the tests as yourself")
class InstallerStubbed(unittest.TestCase):
    """What a dry run skips: the PIN login test, the keyring, and building and checking the boot image.
    A copy of the installer runs for real (on a terminal, answering its questions) with every system
    path under a temp folder and stand-ins for sudo, update-initramfs, update-grub, systemctl,
    pamtester, apt-get and the keyring (STUB_FAKES, FAKE_KEYRING)."""

    INSTALL = [("New PIN for the login screen", "4821"), ("Same PIN again", "4821"), ("Login password", "pw login")]

    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="lemontart_stubbed_")
        self.root = os.path.join(self.t, "root")
        write_fakes(os.path.join(self.t, "bin"), STUB_FAKES)
        tree = os.path.join(self.t, "config")
        shutil.copytree(HERE, os.path.join(tree, "scripts", "fast_boot"), ignore=shutil.ignore_patterns("__pycache__"))
        self.installer = os.path.join(tree, "scripts", "install-fast-boot.sh")
        self.patch(INSTALLER, self.installer, [(r'^ROOT=""', 'ROOT="$LEMONTART_TEST/root"'),
                                               (r'^USER_HOME="\$HOME"$', 'USER_HOME="$LEMONTART_TEST/root/home"')])
        sync = os.path.join(tree, "scripts", "fast_boot", "sync_login_wallpaper.sh")
        self.patch(sync, sync, [(r"^DEST_DIR=/var/lib/lemontart-boot$", 'DEST_DIR="$LEMONTART_TEST/root/var/lib/lemontart-boot"')])
        with open(os.path.join(tree, "scripts", "fast_boot", "keyring_rekey.py"), "w") as fh:
            fh.write(FAKE_KEYRING)
        with open(os.path.join(tree, "launch-tpnext.sh"), "w") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(os.path.join(tree, "launch-tpnext.sh"), 0o755)
        for f in SEEDED:
            dest = os.path.join(self.root, f.lstrip("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy(original(f), dest)
        os.makedirs(os.path.join(self.root, "boot"))
        self.original_image = "# the boot image from before\n" + "".join(
            "usr/lib/modules/%s/kernel/%s.ko.xz\n" % (KVER, m) for m in (
                "drivers/ata/ahci", "drivers/scsi/sd_mod", "fs/ext4/ext4",
                "drivers/net/ethernet/intel/e1000e/e1000e", "drivers/gpu/drm/i915/i915"))
        with open(self.path("boot/initrd.img-" + KVER), "w") as fh:
            fh.write(self.original_image)
        for name in ("login-password", "keyring-password"):
            with open(os.path.join(self.t, name), "w") as fh:
                fh.write("pw login")
        self.wallpaper = os.path.join(self.t, "wallpaper.png")
        tiny_png(self.wallpaper)
        for d in ("home", "tmp", "cache"):
            os.makedirs(os.path.join(self.t, d))
        self.env = {"PATH": os.path.join(self.t, "bin") + ":/usr/bin:/bin:/usr/sbin:/sbin",
                    "HOME": os.path.join(self.t, "home"), "TMPDIR": os.path.join(self.t, "tmp"),
                    "XDG_CACHE_HOME": os.path.join(self.t, "cache"), "LEMONTART_TEST": self.t,
                    "LEMONTART_TEST_WALLPAPER": self.wallpaper, "DISPLAY": ":lemontart-test",
                    "TERM": "dumb", "LANG": "C.UTF-8", "USER": ME, "LOGNAME": ME}

    def tearDown(self):
        refused = os.path.join(self.t, "refused")
        text = open(refused).read() if os.path.exists(refused) else ""
        shutil.rmtree(self.t, ignore_errors=True)
        self.assertEqual(text, "", "the installer tried something outside the test folder")

    def patch(self, src, dest, subs):
        with open(src, encoding="utf-8") as fh:
            text = fh.read()
        for pattern, repl in subs:
            text, n = re.subn(pattern, lambda m: repl, text, count=1, flags=re.M)
            if n != 1:
                self.fail("can't point %s at the test folder (%r not found), so it isn't run" % (src, pattern))
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(dest, 0o755)

    def path(self, rel):
        return os.path.join(self.root, rel)

    def read(self, rel):
        with open(self.path(rel)) as fh:
            return fh.read()

    def image(self):
        return self.read("boot/initrd.img-" + KVER)

    def secret(self, name):
        with open(os.path.join(self.t, name)) as fh:
            return fh.read()

    def service(self, unit):
        try:
            with open(os.path.join(self.t, "services", unit)) as fh:
                return fh.read().strip()
        except FileNotFoundError:
            return "enabled"

    def run_installer(self, mode, answers=(), timeout=90, **env):
        """Run the copy on a terminal (its questions read /dev/tty), answering prompts in order.
        answers: (text in the prompt, reply). Returns (exit code, output without colours)."""
        pending, out, mark = list(answers), "", 0
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.execve("/bin/bash", ["bash", self.installer, mode], dict(self.env, **env))
            finally:
                os._exit(127)
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                if select.select([fd], [], [], 0.1)[0]:
                    try:
                        data = os.read(fd, 4096)
                    except OSError:                      # the installer has exited
                        break
                    if not data:
                        break
                    out += data.decode("utf-8", "replace")
                if pending:
                    tail = ANSI.sub("", out[mark:]).replace("\r", "").rsplit("\n", 1)[-1]
                    if pending[0][0] in tail:
                        time.sleep(0.05)
                        os.write(fd, (pending.pop(0)[1] + "\n").encode())
                        mark = len(out)
            else:
                os.kill(pid, signal.SIGKILL)
                out += "\n[test: stopped after %d s]" % timeout
        finally:
            _, status = os.waitpid(pid, 0)
            os.close(fd)
        text = ANSI.sub("", out).replace("\r", "")
        self.assertEqual(pending, [], "these prompts never came:\n" + text)
        return os.waitstatus_to_exitcode(status), text

    def assert_clean(self):
        """Back to how it was: the system files byte-identical, nothing of ours left, services on."""
        for f in SEEDED:
            self.assertTrue(filecmp.cmp(original(f), self.path(f.lstrip("/")), shallow=False), f + " differs")
        allowed = {f.lstrip("/") for f in SEEDED} | {"boot/initrd.img-" + KVER, "boot/grub/grub.cfg"}
        self.assertEqual([f for f in files_under(self.root) if f not in allowed], [])
        for unit in ("NetworkManager-wait-online.service", "ModemManager.service"):
            self.assertEqual(self.service(unit), "enabled", unit)

    def test_install_pin_wallpaper_revert(self):
        prev = self.path("boot/initrd.img-%s.lemontart-prev" % KVER)
        backup = self.path("boot/initrd.img-%s.pre-fast-boot" % KVER)
        code, out = self.run_installer("install", self.INSTALL)
        self.assertEqual(code, 0, out)
        self.assertIn("tested: the PIN opens it, a wrong PIN doesn't", out)
        self.assertIn("Done. Restart to try it", out)
        self.assertEqual(self.secret("keyring-password"), "4821")          # the keyring follows the PIN
        self.assertEqual(self.read("boot/initrd.img-%s.pre-fast-boot" % KVER), self.original_image)
        self.assertTrue(self.image().startswith("# MODULES=dep"))
        self.assertIn("usr/share/plymouth/themes/lemontart/wallpaper.png", self.image())
        self.assertFalse(os.path.exists(prev))
        grub = self.read("boot/grub/grub.cfg")
        for bit in ("timeout_style=hidden", "loglevel=3", FALLBACK_TITLE):
            self.assertIn(bit, grub)
        self.assertEqual(self.service("ModemManager.service"), "disabled")
        with open(self.wallpaper, "rb") as a, open(self.path("var/lib/lemontart-boot/login-wallpaper"), "rb") as b:
            self.assertEqual(a.read(), b.read())

        code, out = self.run_installer("pin", [("Current PIN", "1111"), ("Current PIN", "4821"), ("New PIN", "12"),
                                               ("New PIN", "2468"), ("Same PIN again", "2468")])
        self.assertEqual(code, 0, out)
        self.assertIn("That doesn't open the keyring", out)
        self.assertEqual(self.secret("keyring-password"), "2468")
        self.assertEqual(check_pin(self.path("etc/lemontart/login-pin"), b"2468\0"), 0)
        self.assertEqual(check_pin(self.path("etc/lemontart/login-pin"), b"4821\0"), 1)

        theme = self.path("usr/share/plymouth/themes/lemontart")       # a half-copied theme: wallpaper copies
        os.remove(os.path.join(theme, "bar-fill-m.png"))                  # the whole theme again, so it heals
        tiny_png(self.wallpaper, 90, 50)                                  # a new desktop wallpaper
        code, out = self.run_installer("wallpaper")
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.exists(os.path.join(theme, "bar-fill-m.png")))
        self.assertTrue(os.path.exists(os.path.join(theme, "quip-0.png")))
        self.assertFalse(os.path.exists(prev))
        self.assertEqual(png_size(os.path.join(theme, "wallpaper.png")), (320, 200))
        with open(self.wallpaper, "rb") as a, open(self.path("var/lib/lemontart-boot/login-wallpaper"), "rb") as b:
            self.assertEqual(a.read(), b.read())

        # revert: a wrong PIN and a mistyped password first; update-grub fails the first time
        code, out = self.run_installer("revert", [("PIN (Enter to skip)", "1111"), ("PIN (Enter to skip)", "2468"),
                                                  ("Login password", "pw logn"), ("Login password", "pw login")],
                                       FAIL_GRUB="1")
        self.assertEqual(code, 1, out)
        self.assertIn("That's not your login password", out)
        self.assertIn("Run it again to finish", out)
        self.assertEqual(self.secret("keyring-password"), "pw login")      # locked with the checked password only
        self.assertTrue(os.path.exists(backup))         # kept: GRUB's fallback entry still points at it
        module = checked_module()
        code, out = self.run_installer("revert", **({"IMAGE_MISSING": module} if module else {}))
        self.assertEqual(code, 0, out)
        if module:                                       # the rebuilt image fails its check: the one from before goes back
            self.assertIn("the copy from before fast boot", out)
            self.assertEqual(self.image(), self.original_image)
        self.assert_clean()
        code, out = self.run_installer("revert")
        self.assertEqual(code, 0, out)
        self.assertIn("nothing to undo", out)

    def test_install_stops_when_the_image_cant_be_built(self):
        code, out = self.run_installer("install", self.INSTALL, FAIL_INITRAMFS="1")
        self.assertEqual(code, 1, out)
        self.assertIn("couldn't be built, so the old one is back", out)
        self.assertEqual(self.image(), self.original_image)
        self.assertFalse(os.path.exists(self.path("etc/initramfs-tools/conf.d/lemontart-fast-boot")))
        self.assertNotIn("LEMONTART", self.read("etc/initramfs-tools/modules"))
        self.assertFalse(os.path.exists(self.path("etc/default/grub.d/90-lemontart-fast-boot.cfg")))
        code, out = self.run_installer("revert", [("PIN (Enter to skip)", "4821"), ("Login password", "pw login")])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.secret("keyring-password"), "pw login")
        self.assert_clean()

    def test_pin_login_test_fails(self):
        code, out = self.run_installer("install", self.INSTALL, FAIL_PAM="1")
        self.assertEqual(code, 1, out)
        self.assertIn("The PIN login test failed, so PIN login was switched off again", out)
        self.assertNotIn("LEMONTART", self.read("etc/pam.d/lightdm"))
        self.assertEqual(self.secret("keyring-password"), "pw login")      # untouched
        code, out = self.run_installer("revert")
        self.assertEqual(code, 0, out)
        self.assert_clean()


class ShellSyntax(unittest.TestCase):
    def test_bash_scripts(self):
        for path in [INSTALLER] + sorted(glob.glob(os.path.join(HERE, "*.sh"))):
            out = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, path + "\n" + out.stderr)

    def test_greeter_setup_is_posix_sh(self):
        path = os.path.join(HERE, "greeter", "lemontart-greeter-setup")
        if os.path.exists(path):
            out = subprocess.run(["sh", "-n", path], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
