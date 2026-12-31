#!/usr/bin/env python3
"""Render the LemonTart splash images (sized for a 1080-line screen; the script scales them).

    python3 make_assets.py OUT_DIR      (defaults = the shipped images: track 0.38, label 54 px, tracking 3.5)

Pills are cut into a left cap, a 1x1 middle (stretched by the script) and a right cap,
so the script can draw a rounded bar of any length with Image.Scale only.
Labels use BebasKai through FreeType (Pillow): the font file is PostScript Type 1,
which Pango/GTK can no longer load, and it is not in the initramfs anyway.
"""
import argparse
import math
import os

import cairo
from PIL import Image, ImageDraw, ImageFilter, ImageFont

YELLOW = (0xFF, 0xCC, 0x01)          # design token: accent yellow #ffcc01
PANEL_ALPHA = 0.38                   # design token: dark translucent panel rgba(0,0,0,0.38)
BAR_H = 6                            # progress bar height (px at 1080 lines)
PANEL_H = 30                         # message / prompt panel height
DOT_D = 8                            # password dot diameter
BEBAS = "/usr/share/fonts/truetype/BebasKai.ttf"

# Loading lines over the progress bar at boot, shown in turn (quip-0.png, quip-1.png, ...).
# Keep each narrower than the bar (422 px). The script's QUIP_COUNT must match the count.
QUIPS = (
    "WAKING THE SERVOS...",
    "SQUARING THE GANTRY...",
    "CHASING TENTHS...",
    "COUNTING FLUTES...",
    "LUBING THE WAYS...",
    "TRAMMING THE HEAD...",
    "BRIBING THE ETHERCAT BUS...",
    "SWEEPING UP CHIPS...",
    "TIGHTENING THE GIBS...",
    "FINDING ZERO...",
    "CONSULTING THE HANDBOOK...",
    "CALIBRATING VIBES...",
    "NEGOTIATING WITH THE CHIPS...",
    "DEBURRING THE BITS...",
)
QUIP_PX = 30


def pill_parts(out, name, h, rgb, alpha):
    """Write NAME-l.png, NAME-r.png (h/2 x h caps) and NAME-m.png (1x1 middle)."""
    r = h // 2
    w = 2 * r + 1
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    cr = cairo.Context(surf)
    cr.arc(r, r, r, math.pi / 2, 3 * math.pi / 2)
    cr.arc(r + 1, r, r, -math.pi / 2, math.pi / 2)
    cr.close_path()
    cr.set_source_rgba(rgb[0] / 255, rgb[1] / 255, rgb[2] / 255, alpha)
    cr.fill()
    surf.flush()

    def crop(x, cw, ch, path):
        part = cairo.ImageSurface(cairo.FORMAT_ARGB32, cw, ch)
        pc = cairo.Context(part)
        pc.set_source_surface(surf, -x, 0)
        pc.paint()
        part.write_to_png(path)

    crop(0, r, h, os.path.join(out, f"{name}-l.png"))
    crop(r + 1, r, h, os.path.join(out, f"{name}-r.png"))
    crop(r, 1, 1, os.path.join(out, f"{name}-m.png"))        # the middle column is solid


def dot(out, d):
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, d, d)
    cr = cairo.Context(surf)
    cr.arc(d / 2, d / 2, d / 2, 0, 2 * math.pi)
    cr.set_source_rgba(1, 1, 1, 1)
    cr.fill()
    surf.write_to_png(os.path.join(out, "dot.png"))


def label(out, fname, text, px, tracking, shadow_alpha=0.42, blur=3.0, drop=2, pad=12):
    """White BebasKai caps with a soft drop shadow, ink centred in the image."""
    font = ImageFont.truetype(BEBAS, px)
    big = Image.new("L", (px * (len(text) + 2), px * 3), 0)
    d = ImageDraw.Draw(big)
    x = px
    for i, ch in enumerate(text):
        # cumulative prefix length keeps the font's own spacing; tracking is added on top
        x = px + font.getlength(text[:i]) + i * tracking
        d.text((x, px), ch, font=font, fill=255)
    l, t, r, b = big.getbbox()
    w, h = (r - l) + 2 * pad, (b - t) + 2 * pad
    mask = Image.new("L", (w, h), 0)
    mask.paste(big.crop((l, t, r, b)), (pad, pad))
    shadow = Image.new("L", (w, h), 0)
    shadow.paste(mask.crop((0, 0, w, h - drop)), (0, drop))
    shadow = shadow.filter(ImageFilter.GaussianBlur(blur))
    shadow_rgba = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow_rgba.putalpha(shadow.point(lambda v: int(v * shadow_alpha)))
    text_rgba = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    text_rgba.putalpha(mask)
    Image.alpha_composite(shadow_rgba, text_rgba).save(os.path.join(out, fname), optimize=True)
    return w, h


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--track-alpha", type=float, default=0.38)
    ap.add_argument("--label-px", type=int, default=54)
    ap.add_argument("--tracking", type=float, default=3.5)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    pill_parts(a.out, "bar-track", BAR_H, (0, 0, 0), a.track_alpha)
    pill_parts(a.out, "bar-fill", BAR_H, YELLOW, 1.0)
    pill_parts(a.out, "panel", PANEL_H, (0, 0, 0), PANEL_ALPHA)
    dot(a.out, DOT_D)
    for fname, text in (("label-shutdown.png", "SHUTTING DOWN"), ("label-reboot.png", "RESTARTING")):
        print(fname, label(a.out, fname, text, a.label_px, a.tracking))
    for i, text in enumerate(QUIPS):
        w, h = label(a.out, f"quip-{i}.png", text, QUIP_PX, 2.0, shadow_alpha=0.5, blur=2.0, drop=1, pad=8)
        assert w <= 422, (text, w)
        print(f"quip-{i}.png", w, h, text)


if __name__ == "__main__":
    main()
