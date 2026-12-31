#!/usr/bin/env python3
"""Run lemontart.script through plyscript.py in every state and save what it draws.

    python3 preview.py SCRIPT ASSET_DIR OUT_DIR [STATE,...]
    e.g. python3 preview.py ../lemontart.script .. /tmp/splash-preview

ASSET_DIR holds the theme PNGs. wallpaper.png is made here the way the installer makes it:
the desktop wallpaper (or $LEMONTART_WALLPAPER) cover-scaled to 1920x1080, plus the
installer's 1x1 dark grey fallback for the edge cases. Needs pycairo, PyGObject (Pango), Pillow.
"""
import os
import sys

import cairo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import plyscript as P  # noqa: E402

SCRIPT, ASSETS, OUT = sys.argv[1:4]
os.makedirs(OUT, exist_ok=True)


def _wallpapers():
    """(real, grey) folders holding wallpaper.png as the installer makes it."""
    import atexit
    import shutil
    import subprocess
    import tempfile
    from PIL import Image
    tmp = tempfile.mkdtemp(prefix="lemontart-splash-")
    atexit.register(shutil.rmtree, tmp, True)
    real, grey = os.path.join(tmp, "real"), os.path.join(tmp, "grey")
    os.makedirs(real)
    os.makedirs(grey)
    Image.new("RGB", (1, 1), (0x2A, 0x2A, 0x2A)).save(os.path.join(grey, "wallpaper.png"))
    src = os.environ.get("LEMONTART_WALLPAPER") or subprocess.run(
        [os.path.join(HERE, "..", "..", "sync_login_wallpaper.sh"), "--print"],
        capture_output=True, text=True).stdout.strip()
    if src and os.path.isfile(src):
        img = Image.open(src).convert("RGB")
        k = max(1920 / img.width, 1080 / img.height)
        img = img.resize((max(1920, round(img.width * k)), max(1080, round(img.height * k))),
                         Image.LANCZOS)
        left, top = (img.width - 1920) // 2, (img.height - 1080) // 2
        img.crop((left, top, left + 1920, top + 1080)).save(os.path.join(real, "wallpaper.png"))
    else:
        Image.new("RGB", (1, 1), (0x2A, 0x2A, 0x2A)).save(os.path.join(real, "wallpaper.png"))
    return real, grey


WALL, GREY = _wallpapers()


class Sim:
    """Plymouth's clock: refresh at 50 Hz, boot progress at 30 Hz."""

    def __init__(self, mode="boot", w=1920, h=1080, wall=WALL, progress=0.0):
        self.it = P.Interp(ASSETS, mode=mode, width=w, height=h, extra_dirs=[wall])
        self.it.run_file(SCRIPT)
        self.n = 0
        self.progress = progress

    def step(self, frames=1):
        for _ in range(frames):
            self.n += 1
            if (self.n * 30) // 50 != ((self.n - 1) * 30) // 50:
                self.it.call_cb("BootProgress", self.n / 50.0, self.progress)
            self.it.call_cb("Refresh")
        return self

    def save(self, name, crop=True):
        surf = self.it.render(os.path.join(OUT, name + ".png"))
        self.it.render(os.path.join(OUT, "small_" + name + ".png"), scale=0.5)
        if crop:
            W, H = self.it.width, self.it.height
            cx, cy = int(W * 0.78), int(H * 0.70)
            cw, ch = min(820, W), 240
            c = cairo.ImageSurface(cairo.FORMAT_RGB24, cw, ch)
            cr = cairo.Context(c)
            cr.set_source_surface(surf, -(cx - cw // 2), -(cy - ch // 2))
            cr.paint()
            c.write_to_png(os.path.join(OUT, "crop_" + name + ".png"))
        return surf


def sheet(name, sim, marks, scale=0.2):
    """Contact sheet of the fade-in at the given frame numbers."""
    W, H = int(sim.it.width * scale), int(sim.it.height * scale)
    cols = 4
    rows = (len(marks) + cols - 1) // cols
    out = cairo.ImageSurface(cairo.FORMAT_RGB24, cols * (W + 6), rows * (H + 22))
    oc = cairo.Context(out)
    oc.set_source_rgb(1, 1, 1)
    oc.paint()
    for i, m in enumerate(marks):
        sim.step(m - sim.n)
        f = sim.it.render()
        x, y = (i % cols) * (W + 6), (i // cols) * (H + 22)
        oc.save()
        oc.translate(x, y + 18)
        oc.scale(scale, scale)
        oc.set_source_surface(f)
        oc.get_source().set_filter(cairo.FILTER_GOOD)
        oc.paint()
        oc.restore()
        oc.set_source_rgb(0, 0, 0)
        oc.set_font_size(13)
        oc.move_to(x + 2, y + 14)
        oc.show_text(f"frame {m}  ({m * 20} ms)")
    out.write_to_png(os.path.join(OUT, name + ".png"))


def run(label, fn):
    try:
        fn()
        print(f"ok    {label}")
    except P.ScriptError as e:
        print(f"FAIL  {label}: {e}")
        raise


# ---- boot: fade, then the bar at 0 / 0.4 / 1.0
def boot_states():
    s = Sim("boot", progress=0.0)
    sheet("fade_boot", s, [0, 1, 5, 10, 15, 20, 25, 30, 35, 40, 45, 60])
    s.step(30)
    s.save("boot_p000")
    s.progress = 0.4
    s.step(8)
    s.save("boot_p040_easing_8frames")
    s.step(150)
    s.save("boot_p040")
    st0 = dict(s.it.stats)
    s.step(50)
    idle = {k: s.it.stats[k] - st0.get(k, 0) for k in s.it.stats}
    print("      work during 50 idle frames after converging:", {k: v for k, v in idle.items() if v} or "none")
    s.progress = 1.0
    s.step(200)
    s.save("boot_p100")
    s.it.call_cb("Quit")
    s.save("boot_after_quit", crop=False)


def boot_progress_trace():
    """How the bar follows a progress jump (Plymouth recalibrating at switch-root)."""
    s = Sim("boot", progress=0.03)
    s.step(60)
    s.progress = 0.30
    xs = []
    for _ in range(40):
        s.step(1)
        xs.append(round(s.it.g["shown"], 3))
    print("      shown after a 0.03 -> 0.30 jump, per frame:", xs[:12], "...", xs[-1])


def shutdown_states():
    for mode in ("shutdown", "reboot"):
        s = Sim(mode, progress=0.5)
        s.step(80)
        s.save(mode)
    s = Sim("shutdown")
    sheet("fade_shutdown", s, [0, 10, 20, 30, 40, 60])


def message_states():
    s = Sim("boot", progress=0.4)
    s.step(200)
    s.it.call_cb("DisplayMessage", "Checking disk /dev/sda2: 42% done")
    s.step(2)
    s.save("boot_message")
    s.it.call_cb("HideMessage", "Checking disk /dev/sda2: 42% done")
    s.step(2)
    s.save("boot_message_hidden", crop=True)
    s = Sim("shutdown")
    s.step(80)
    s.it.call_cb("DisplayMessage", "Unmounting file systems")
    s.step(2)
    s.save("shutdown_message")
    s = Sim("boot", progress=0.4)
    s.step(200)
    s.it.call_cb("DisplayMessage", "A very long message that just keeps going to show what happens near the right edge of the screen with the panel kept on screen")
    s.step(2)
    s.save("boot_message_long")


def prompt_states():
    s = Sim("boot", progress=0.4)
    s.step(200)
    s.it.call_cb("DisplayPassword", "Passphrase for disk sda3", 7)
    s.step(2)
    s.save("boot_password")
    s.it.call_cb("DisplayPassword", None, 0)
    s.step(1)
    s.save("boot_password_noprompt", crop=True)
    s.it.call_cb("DisplayQuestion", "Continue anyway? (y/n)", "y")
    s.step(1)
    s.save("boot_question")
    s.it.call_cb("DisplayNormal")
    s.step(1)
    s.save("boot_after_prompt", crop=True)


def edge_cases():
    s = Sim("boot", wall=GREY, progress=0.4)
    s.step(200)
    s.save("boot_grey_fallback", crop=False)
    for (w, h) in ((1366, 768), (2560, 1440), (1280, 1024)):
        s = Sim("boot", w=w, h=h, progress=0.4)
        s.step(200)
        s.it.call_cb("DisplayMessage", "Checking disk /dev/sda2: 42% done")
        s.step(1)
        s.save(f"boot_{w}x{h}", crop=False)
    # no screen at start, then one appears (hotplug)
    s = Sim("boot", w=0, h=0, progress=0.4)
    s.step(10)
    s.it.width, s.it.height = 1920, 1080
    s.it.call_cb("DisplayHotplug")
    s.step(200)
    s.save("boot_after_hotplug", crop=False)
    # shutdown with an unknown mode string behaves like boot
    s = Sim("system-upgrade", progress=0.6)
    s.step(200)
    s.save("mode_system_upgrade", crop=False)


def quick():
    """Just the two frames used to compare styles."""
    s = Sim("boot", progress=0.4)
    s.step(200)
    s.save("boot_p040")
    s = Sim("shutdown")
    s.step(80)
    s.save("shutdown")


ONLY = sys.argv[4].split(",") if len(sys.argv) > 4 else None
for label, fn in (("boot states", boot_states), ("progress trace", boot_progress_trace),
                  ("shutdown / reboot", shutdown_states), ("messages", message_states),
                  ("prompts", prompt_states), ("edge cases", edge_cases), ("quick", quick)):
    if (ONLY is None and fn is not quick) or (ONLY and fn.__name__ in ONLY):
        run(label, fn)
if ONLY is None:
    print("images loaded:", sorted(set(Sim("shutdown").it.loaded) | set(Sim("reboot").it.loaded) | set(Sim("boot").it.loaded)))
