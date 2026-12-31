#!/usr/bin/python3 -I
"""
Offscreen preview of the LemonTart login screen (lightdm-gtk-greeter 2.0.9, GTK 3).

Rebuilds what the greeter's main() does, from the installed binary, without showing
anything on screen and without LightDM or PAM:
  * the GtkBuilder UI and both CSS strings are read out of /usr/sbin/lightdm-gtk-greeter;
  * GreeterMenuBar is re-implemented here (same size_allocate as greetermenubar.c), so
    ~spacer items center the clock like the real panel;
  * config = /usr/share/lightdm/lightdm-gtk-greeter.conf.d/*.conf, then the repo's
    lightdm-gtk-greeter.conf (the file the installer puts in /etc), merged like
    greeterconfiguration.c does;
  * the theme is looked up by name through XDG_DATA_HOME, so a theme folder in the repo
    is loaded exactly as /usr/share/themes/<name> would be;
  * CSS priorities as in the greeter: theme = THEME, greeter CSS = APPLICATION (or the
    fallback part at FALLBACK when the theme defines lightdm-gtk-greeter-override-defaults);
  * the wallpaper is scaled like greeterbackground.c (zoomed, bilinear);
  * the window is made "active" with a synthetic focus-in, as the greeter's own window is
    (it focuses every window it maps), so :focus/:backdrop and the placeholder match.

Usage: preview_greeter.py OUTDIR [--conf FILE] [--theme-dir DIR] [--wallpaper FILE]
Writes OUTDIR/login-normal.png, login-typing.png, login-checking.png,
login-wrong-pin.png, power-dialog.png and *-align.png (splash bar outline drawn on top).
"""
import argparse
import configparser
import glob
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_GREETER = os.path.dirname(HERE)                # scripts/fast_boot/greeter
BINARY = "/usr/sbin/lightdm-gtk-greeter"

ap = argparse.ArgumentParser()
ap.add_argument("outdir")
ap.add_argument("--conf", default=os.path.join(REPO_GREETER, "lightdm-gtk-greeter.conf"))
ap.add_argument("--theme-dir", default=os.path.join(REPO_GREETER, "theme"))
def _desktop_wallpaper():
    import subprocess
    try:
        out = subprocess.run([os.path.join(REPO_GREETER, "..", "sync_login_wallpaper.sh"), "--print"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        out = ""
    return out or os.path.expanduser("~/Pictures/lemontart-wallpaper.jpg")


ap.add_argument("--wallpaper", default=None, help="default: the desktop wallpaper")
ap.add_argument("--size", default="1920x1080")
ap.add_argument("--prefix", default="")
ap.add_argument("--scenario", choices=("pin", "other"), default="pin",
                help="pin: the normal flow; other: 'Other...' picked (username + password fields)")
ap.add_argument("--font-dir", default="",
                help="extra font folder, for experiments only. Default: none, i.e. exactly the "
                     "system fonts the greeter's user gets (temp HOME, so no personal fonts)")
ap.add_argument("--reject", default="",
                help="comma-separated ABSOLUTE font file globs (e.g. /usr/share/fonts/*/lato/*) to hide from "
                     "fontconfig, to preview a missing font")
args = ap.parse_args()
args.wallpaper = args.wallpaper or _desktop_wallpaper()
os.makedirs(args.outdir, exist_ok=True)
SCREEN_W, SCREEN_H = (int(v) for v in args.size.split("x"))

# ---------------------------------------------------------------- config (greeterconfiguration.c order)
def read_conf(paths):
    merged = {}
    for path in paths:
        cp = configparser.RawConfigParser(strict=False, interpolation=None)
        cp.optionxform = str
        try:
            cp.read(path)
        except configparser.Error as e:
            print("config parse error", path, e)
            continue
        if cp.has_section("greeter"):
            for k, v in cp.items("greeter"):
                merged[k] = v
    return merged

conf_files = sorted(glob.glob("/usr/share/lightdm/lightdm-gtk-greeter.conf.d/*.conf"))
conf_files += sorted(glob.glob("/etc/xdg/lightdm/lightdm-gtk-greeter.conf.d/*.conf"))
conf_files.append(args.conf)
CONF = read_conf(conf_files)
print("config files:", conf_files)
print("config:", CONF)

def conf_bool(key, default=False):
    v = CONF.get(key)
    return default if v is None else v.strip().lower() in ("true", "1", "yes")

# ---------------------------------------------------------------- environment like the greeter's (before GTK starts)
theme_name = CONF.get("theme-name")
home = tempfile.mkdtemp(prefix="greeter-home-", dir=args.outdir)
os.makedirs(os.path.join(home, ".local/share/themes"))
os.makedirs(os.path.join(home, ".config"))
if theme_name and os.path.isdir(args.theme_dir) and not os.path.isdir("/usr/share/themes/" + theme_name):
    os.symlink(os.path.abspath(args.theme_dir), os.path.join(home, ".local/share/themes", theme_name))
os.environ["XAUTHORITY"] = os.environ.get("XAUTHORITY") or os.path.expanduser("~/.Xauthority")
os.environ.update({
    "HOME": home,
    "XDG_DATA_HOME": os.path.join(home, ".local/share"),
    "XDG_CONFIG_HOME": os.path.join(home, ".config"),   # no user gtk.css / settings.ini / fontconfig
    "XDG_CACHE_HOME": os.path.join(home, ".cache"),
    "XDG_DATA_DIRS": "/usr/local/share/:/usr/share/",
    "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
    "GTK_IM_MODULE": "gtk-im-context-simple",            # don't talk to the desktop's input method
    "NO_AT_BRIDGE": "1",
    "GDK_CORE_DEVICE_EVENTS": "1",
})
if args.font_dir or args.reject:
    fc = os.path.join(home, "fonts.conf")
    extra = "  <dir>%s</dir>\n" % os.path.abspath(args.font_dir) if args.font_dir else ""
    if args.reject:
        extra += "  <selectfont><rejectfont>%s</rejectfont></selectfont>\n" % "".join(
            "<glob>%s</glob>" % g for g in args.reject.split(","))
    with open(fc, "w") as fh:
        fh.write('<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
                 '<fontconfig>\n  <include>/etc/fonts/fonts.conf</include>\n%s'
                 '  <cachedir>%s</cachedir>\n</fontconfig>\n'
                 % (extra, os.path.join(home, ".cache", "fontconfig")))
    os.environ["FONTCONFIG_FILE"] = fc
else:
    os.environ.pop("FONTCONFIG_FILE", None)
    os.environ.pop("FONTCONFIG_PATH", None)
for v in ("GTK_THEME", "GTK2_RC_FILES", "GDK_SCALE", "GDK_DPI_SCALE", "LANGUAGE"):
    os.environ.pop(v, None)

import gi  # noqa: E402
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, GObject, Gtk  # noqa: E402
import cairo  # noqa: E402

# ---------------------------------------------------------------- strings embedded in the binary
DATA = open(BINARY, "rb").read()

def cstring(marker):
    i = DATA.find(marker)
    assert i >= 0, marker
    return DATA[DATA.rfind(b"\0", 0, i) + 1:DATA.find(b"\0", i)]

UI = cstring(b'<?xml version="1.0"').decode("utf-8")
APP_CSS = cstring(b"-GtkWidget-window-dragging")
FALLBACK_CSS = cstring(b"#layout_menuitem>GtkLabel")

# ---------------------------------------------------------------- GreeterMenuBar (greetermenubar.c)
def distribute_natural_allocation(extra, sizes):
    """gtk_distribute_natural_allocation's return value: the space left once every child has
    its natural width (GreeterMenuBar then allocates natural widths and ignores the rest)."""
    if extra < 0:
        return 0
    return max(0, extra - sum(nat - mn for mn, nat in sizes))


class GreeterMenuBar(Gtk.MenuBar):
    __gtype_name__ = "GreeterMenuBar"

    def do_size_allocate(self, allocation):
        self.set_allocation(allocation)
        pack = self.get_pack_direction()
        children = [c for c in self.get_children() if c.get_visible()]
        expand = [i for i, c in enumerate(children) if c.compute_expand(Gtk.Orientation.HORIZONTAL)]
        if self.get_realized():
            self.get_window().move_resize(allocation.x, allocation.y, allocation.width, allocation.height)
        if not children:
            return
        ctx = self.get_style_context()
        flags = self.get_state_flags()
        bw = self.get_border_width()
        pad = ctx.get_padding(flags)
        rx, ry = bw + pad.left, bw + pad.top
        rw = allocation.width - 2 * bw - pad.left - pad.right
        rh = allocation.height - 2 * bw - pad.top - pad.bottom
        if self.style_get_property("shadow-type") != Gtk.ShadowType.NONE:
            b = ctx.get_border(flags)
            rx += b.left
            ry += b.top
            rw -= b.left + b.right
            rh -= b.top + b.bottom
        reqs = []
        size = rw
        for c in children:
            mn, nat = c.get_preferred_width_for_height(rh)
            t = c.toggle_size_request(0)
            c.toggle_size_allocate(t)
            reqs.append([mn + t, nat + t])
            size -= mn + t
        size = distribute_natural_allocation(size, [list(r) for r in reqs])
        if size > 0 and expand:
            exp = sorted(expand, key=lambda i: -reqs[i][1])
            first = 0
            max_size = reqs[exp[0]][1]
            needed = -1
            total = sum(max_size - reqs[i][1] for i in exp[1:])
            while first < len(exp):
                if size >= total:
                    needed = max_size + (size - total) // len(expand)
                    break
                total -= max_size - reqs[exp[first]][1]
                first += 1
                if first < len(exp):
                    max_size = reqs[exp[first]][1]
            for i in exp[first:]:
                d = min(needed - reqs[i][1], size)
                size -= d
                reqs[i][1] += d
        ltr = (self.get_direction() == Gtk.TextDirection.LTR) == (pack == Gtk.PackDirection.LTR)
        for c, (mn, nat) in zip(children, reqs):
            r = Gdk.Rectangle()
            r.x, r.y, r.width, r.height = rx, ry, nat, rh
            rw -= nat
            if ltr:
                rx += nat
            else:
                r.x += rw
            c.size_allocate(r)


# ---------------------------------------------------------------- GTK settings (greeter main())
settings = Gtk.Settings.get_default()
# The greeter has no XSETTINGS daemon; this preview runs on a desktop that has one, so pin
# everything the desktop could override to what the greeter gets.
settings.set_property("gtk-xft-dpi", 1024 * int(CONF.get("xft-dpi", "96")))
if "xft-antialias" in CONF:
    settings.set_property("gtk-xft-antialias", 1 if conf_bool("xft-antialias") else 0)
settings.set_property("gtk-xft-hinting", 1)
if "xft-hintstyle" in CONF:
    settings.set_property("gtk-xft-hintstyle", CONF["xft-hintstyle"])
if "xft-rgba" in CONF:
    settings.set_property("gtk-xft-rgba", CONF["xft-rgba"])
settings.set_property("gtk-cursor-blink", False)          # so the caret is in the picture
settings.set_property("gtk-enable-animations", False)     # final state of the info bar reveal
settings.set_property("gtk-application-prefer-dark-theme", False)
if theme_name:
    settings.set_property("gtk-theme-name", theme_name)
settings.set_property("gtk-icon-theme-name", CONF.get("icon-theme-name", "Adwaita"))
settings.set_property("gtk-font-name", CONF.get("font-name", "Sans 10"))
print("theme:", settings.get_property("gtk-theme-name"), "font:", settings.get_property("gtk-font-name"))

# Theme parse errors (GTK also prints them; this makes them loud)
theme_css = None
for cand in [os.path.join(args.theme_dir, "gtk-3.0", "gtk.css")]:
    if theme_name == "LemonTart-Login" and os.path.isfile(cand):
        theme_css = cand
if theme_css:
    chk = Gtk.CssProvider()
    errors = []
    chk.connect("parsing-error", lambda p, sec, err: errors.append(
        "%s:%d: %s" % (os.path.basename(sec.get_file().get_path() if sec.get_file() else "?"),
                       sec.get_start_line() + 1, err.message)))
    chk.load_from_path(theme_css)
    print("theme parse errors:", errors or "none")

# ---------------------------------------------------------------- UI
builder = Gtk.Builder()
builder.add_from_string(UI)
g = builder.get_object
screen_overlay = g("screen_overlay")
login_window = g("login_window")
user_image = g("user_image")
user_combo = g("user_combobox")
username_entry = g("username_entry")
password_entry = g("password_entry")
info_bar = g("greeter_infobar")
message_label = g("message_label")
cancel_button = g("cancel_button")
login_button = g("login_button")
panel_window = g("panel_window")
menubar = g("menubar")
power_menuitem = g("power_menuitem")
clock_menuitem = g("clock_menuitem")
power_window = g("power_window")
power_ok_button = g("power_ok_button")
power_title = g("power_title")
power_text = g("power_text")
power_icon = g("power_icon")

screen_overlay.add_overlay(login_window)
screen_overlay.add_overlay(panel_window)
screen_overlay.add_overlay(power_window)

# init_indicators()
builtin = {"~power": g("power_menuitem"), "~session": g("session_menuitem"), "~language": g("language_menuitem"),
           "~a11y": g("a11y_menuitem"), "~layout": g("layout_menuitem"), "~host": g("host_menuitem"),
           "~clock": g("clock_menuitem")}
for w in builtin.values():
    menubar.remove(w)
names = [n.strip() for n in CONF.get("indicators", "~host;~spacer;~clock;~spacer;~session;~language;~a11y;~power").split(";") if n.strip()]
PANEL_STYLES = {"indicator": "panel-item-indicator", "spacer": "panel-item-spacer",
                "separator": "panel-item-separator", "text": "panel-item-text"}

def panel_add_item(widget, index, kind):
    pos = 0
    for child in menubar.get_children():
        if getattr(child, "_lt_index", -1) < index:
            break
        pos += 1
    widget._lt_index = index
    widget.get_style_context().add_class("panel-item")
    widget.get_style_context().add_class(PANEL_STYLES[kind])
    widget.show()
    menubar.insert(widget, pos)

for i, n in enumerate(names):
    if not n.startswith("~"):
        print("indicator not emulated:", n)
        continue
    kind = "indicator"
    if n in builtin:
        w = builtin.pop(n)
    elif n == "~separator":
        kind = "separator"
        w = Gtk.SeparatorMenuItem()
        sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        sep.show()
        w.add(sep)
    elif n == "~spacer":
        kind = "spacer"
        w = Gtk.SeparatorMenuItem()
        w.set_label("")
        w.set_hexpand(True)
    elif n.startswith("~~"):
        kind = "text"
        w = Gtk.SeparatorMenuItem()
        w.set_label(n[2:])
    else:
        continue
    panel_add_item(w, i, kind)
for w in builtin.values():
    w.hide()
if not menubar.get_children():
    panel_window.hide()

if conf_bool("hide-user-image"):
    g("user_image_border").hide()
    user_image.hide()
    user_combo.set_size_request(250, -1)

if power_menuitem.get_visible():
    theme = Gtk.IconTheme.get_default()
    name = "system-shutdown-symbolic" if theme.has_icon("system-shutdown-symbolic") else "system-shutdown"
    img = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.MENU)
    img.show()
    power_menuitem.add(img)

clock_label = None
if clock_menuitem.get_visible():
    clock_menuitem.set_label("")
    clock_label = clock_menuitem.get_child()
    fmt = CONF.get("clock-format", "%a, %H:%M")
    clock_label.set_markup("<b>%s</b>" % GLib.markup_escape_text(time.strftime(fmt)))

# CSS, same order and priorities as the greeter
app_provider = Gtk.CssProvider()
app_provider.load_from_data(APP_CSS)
Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), app_provider,
                                         Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
fb_priority = Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
ok, _color = login_window.get_style_context().lookup_color("lightdm-gtk-greeter-override-defaults")
if ok:
    fb_priority = Gtk.STYLE_PROVIDER_PRIORITY_FALLBACK
fb_provider = Gtk.CssProvider()
fb_provider.load_from_data(FALLBACK_CSS)
Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), fb_provider, fb_priority)
print("greeter fallback CSS priority:", "FALLBACK" if ok else "APPLICATION")

# Background window (greeterbackground.c): app-paintable toplevel that paints the wallpaper
win = Gtk.OffscreenWindow()
win.set_app_paintable(True)
win.set_size_request(SCREEN_W, SCREEN_H)
win.get_style_context().add_class("lightdm-gtk-greeter")
win.set_name("monitor-0")

def zoomed(path, w, h):
    src = GdkPixbuf.Pixbuf.new_from_file(path)
    pw, ph = src.get_width(), src.get_height()
    sx, sy = w / pw, h / ph
    ox = oy = 0
    if sx < sy:
        sx = sy
        ox = int((w - pw * sx) / 2)
    else:
        sy = sx
        oy = int((h - ph * sy) / 2)
    dst = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, src.get_bits_per_sample(), w, h)
    src.composite(dst, 0, 0, w, h, ox, oy, sx, sy, GdkPixbuf.InterpType.BILINEAR, 255)
    return dst

WALL = zoomed(args.wallpaper, SCREEN_W, SCREEN_H) if args.wallpaper and os.path.isfile(args.wallpaper) else None

def draw_bg(widget, cr):
    if WALL is not None:
        Gdk.cairo_set_source_pixbuf(cr, WALL, 0, 0)
        cr.paint()
    return False

win.connect("draw", draw_bg)
win.add(screen_overlay)

# position= handling (screen_overlay_get_child_position_cb)
def parse_dim(s):
    parts = s.split(",", 1)
    tok = parts[0]
    num = ""
    j = 0
    if tok[:1] in "+-":
        num += tok[0]
        j = 1
    while j < len(tok) and tok[j].isdigit():
        num += tok[j]
        j += 1
    value = int(num) if num not in ("", "+", "-") else 0
    pct = tok[j:j + 1] == "%"
    sign = -1 if (value < 0 or (value == 0 and tok.startswith("-"))) else 1
    value = abs(value)
    anchor = {"start": -1, "center": 0, "end": 1}.get(parts[1] if len(parts) > 1 else None,
                                                     -1 if sign > 0 else 1)
    return value, pct, sign, anchor

def parse_position(s):
    if not s:
        return (50, True, 1, 0), (50, True, 1, 0)
    xs, _, ys = s.partition(" ")
    x = parse_dim(xs)
    y = parse_dim(ys) if ys else x
    return x, y

def absolute(p, screen, window):
    value, pct, sign, anchor = p
    x = (screen * value) // 100 if pct else value
    x = screen - x if sign < 0 else x
    if anchor > 0:
        x -= window
    elif anchor == 0:
        x -= window // 2
    if x < 0:
        return 0
    if x + window > screen:
        return screen - window
    return x

POS = parse_position(CONF.get("position"))

def get_child_position(overlay, widget, alloc):
    if widget is not login_window:
        return False
    sw, sh = overlay.get_allocated_width(), overlay.get_allocated_height()
    _, w = widget.get_preferred_width()
    _, h = widget.get_preferred_height()
    alloc.width, alloc.height = w, h
    alloc.x = absolute(POS[0], sw, w)
    alloc.y = absolute(POS[1], sh, h)
    ph = panel_window.get_allocated_height()
    if ph and panel_window.get_visible():
        if panel_window.get_valign() == Gtk.Align.START and alloc.y < ph:
            alloc.y = ph
        elif panel_window.get_valign() == Gtk.Align.END and sh - alloc.y - alloc.height < ph:
            alloc.y = sh - alloc.height - ph
    return True

screen_overlay.connect("get-child-position", get_child_position)

# load_user_list(): jon, then "Other..."; set_displayed_user("jon")
model = user_combo.get_model()
model.append(["jon", "jon", 400])
model.append(["*other", "Other...", 400])
user_combo.set_active(0)
username_entry.hide()
cancel_button.hide()
login_button.set_label("Log In")
user_combo.set_tooltip_text("jon")
cancel_button.hide()
user_combo.show()

panel_window.set_valign(Gtk.Align.END if CONF.get("panel-position") == "bottom" else Gtk.Align.START)
screen_overlay.show()
win.show()

# ---------------------------------------------------------------- states
def pump(ms=250):
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        time.sleep(0.01)

FOCUS_EVENTS = []

def activate_window():
    ev = Gdk.Event.new(Gdk.EventType.FOCUS_CHANGE)
    ev.focus_change.window = win.get_window()
    ev.focus_change.in_ = 1
    FOCUS_EVENTS.append(ev)       # kept alive: freeing it would unref the window it doesn't own
    win.send_focus_change(ev)

def set_message_label(kind, text):
    info_bar.set_message_type(Gtk.MessageType.INFO if kind == "info" else Gtk.MessageType.ERROR)
    message_label.set_text(text or "")
    info_bar.set_visible(bool(text))

def prompt_password():                 # process_prompts() for the secret "Password: " prompt
    username_entry.set_sensitive(True)
    password_entry.set_sensitive(True)
    password_entry.show()
    password_entry.grab_focus()
    password_entry.set_text("")
    password_entry.set_visibility(False)

def win_rect(widget):
    x, y = widget.translate_coordinates(win, 0, 0)[-2:]
    a = widget.get_allocation()
    return (x, y, a.width, a.height)

def snapshot(name):
    win.queue_draw()
    pump(300)
    pb = win.get_pixbuf()
    path = os.path.join(args.outdir, args.prefix + name + ".png")
    pb.savev(path, "png", [], [])
    # alignment copy: the splash bar (lemontart.script: 22 % wide, centred at 78 %, top at 70 %, 5 px)
    bar_w = int(SCREEN_W * 0.22)
    bar_h = max(4, int(SCREEN_H / 216 + 0.5))
    bar_x = int(SCREEN_W * 0.78) - int(bar_w / 2)
    bar_y = int(SCREEN_H * 0.70)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, SCREEN_W, SCREEN_H)
    cr = cairo.Context(surf)
    Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
    cr.paint()
    cr.set_source_rgba(0, 1, 1, 0.9)
    cr.set_line_width(1)
    cr.rectangle(bar_x - 0.5, bar_y - 0.5, bar_w + 1, bar_h + 1)
    cr.stroke()
    surf.write_to_png(os.path.join(args.outdir, args.prefix + name + "-align.png"))
    print("%-12s box=%s entry=%s button=%s infobar=%s | splash bar x=%d..%d y=%d..%d" % (
        name, win_rect(login_window), win_rect(password_entry), win_rect(login_button),
        win_rect(info_bar) if info_bar.get_visible() else "-",
        bar_x, bar_x + bar_w - 1, bar_y, bar_y + bar_h - 1))
    return path

pump(200)
if args.scenario == "other":
    # set_displayed_user("*other") + process_prompts() special case for PAM's "login:" prompt
    user_combo.set_active(1)
    user_combo.set_tooltip_text("Other")
    username_entry.show()
    cancel_button.show()
    set_message_label("info", None)
    password_entry.show()
    username_entry.grab_focus()
    activate_window()
    snapshot("login-other")
    username_entry.set_text("jon")
    password_entry.grab_focus()
    password_entry.set_text("1234")
    password_entry.set_position(-1)
    snapshot("login-other-typed")
    sys.stdout.flush()
    os._exit(0)
set_message_label("info", None)
prompt_password()
activate_window()
pump(200)
print("focus:", password_entry.has_focus(), "state:", password_entry.get_state_flags(),
      "window active:", win.is_active())


def real_font(w):                      # the font Pango really loads, so a silent fallback shows
    ctx = w.get_pango_context()
    desc = ctx.get_font_description()
    font = ctx.load_font(desc)
    return "%-38s -> %s" % (desc.to_string(), font.describe().to_string() if font else "NONE")


for fname, fw in (("user name", user_combo.get_child()), ("PIN field", password_entry),
                  ("Log In", login_button.get_child()), ("message", message_label), ("clock", clock_label)):
    if fw is not None:
        print("font %-10s %s" % (fname, real_font(fw)))
snapshot("login-normal")

password_entry.set_text("1234")
password_entry.set_position(-1)      # typed, so the caret is at the end
snapshot("login-typing")

# login_cb(): entries insensitive, label cleared, waiting for PAM (about 2 s on a wrong PIN)
username_entry.set_sensitive(False)
password_entry.set_sensitive(False)
set_message_label("info", None)
snapshot("login-checking")

# authentication_complete_cb() on failure, then start_authentication() -> new prompt
password_entry.set_text("")
set_message_label("error", "Your password is incorrect. Please try again.")
prompt_password()
snapshot("login-wrong-pin")

# show_power_prompt("shutdown", ...)
set_message_label("info", None)
power_window.set_name("shutdown_dialog")
power_ok_button.set_name("shutdown_button")
power_ok_button.set_label("Shut Down")
power_title.set_label("Shut Down")
power_text.set_markup("Are you sure you want to close all programs and shut down the computer?")
power_icon.set_from_icon_name("system-shutdown-symbolic", Gtk.IconSize.DIALOG)
login_window.hide()
power_window.show()
power_ok_button.grab_focus()
snapshot("power-dialog")

sys.stdout.flush()
os._exit(0)
