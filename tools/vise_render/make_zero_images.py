"""Render the pictures for the guided "find the vise zero" page.

    python3 make_zero_images.py [OUT_DIR]

OUT_DIR defaults to probe_basic/user_tabs/vise_zero/images.  Meshes come from
meshes/ (see make_meshes.py).  Same renderer, camera, size and +X/+Y indicator
as the VISE STOP pictures (make_images.py), jaws along machine Y, vise on the
52 mm zero-point plate.

The idea the pictures follow: clamp a 1-2-3 block, probe its four sides, lift
the vise, turn it 180 degrees on the plate, probe the block again.  The middle
of the two block centres is the centre the vise turns about.

Writes one PNG per view and meta.json (file, step, what it shows).  The VISE
ZERO tab loads jaw_z.png, probe_a.png, rotate.png and done.png by name; the
block_<side>_<a|b>.png and clamp_block.png views are there for it to use.
"""
import json
import os
import sys

import numpy as np
from PIL import ImageDraw

import make_images as mi
import render as r

HERE = os.path.dirname(os.path.abspath(__file__))
MESHES = os.path.join(HERE, "meshes")
DEFAULT_OUT = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, "probe_basic", "hub_tabs",
                                           "vise_zero", "images"))
SIZE, SS = mi.SIZE, mi.SS

# vise frame (as make_images.load): u along the jaws, v clamp axis, z up, z = 0 body top
BODY_H = 37.5
JAW_TOP = 29.5
JAW_FACE_MESH = 22.0        # jaw faces in the exported mesh
BLOCK_T, BLOCK_L, BLOCK_H = 25.4, 76.2, 50.8
BLOCK_Z = 3.0               # block sits on the jaw steps
SCREW_V, SCREW_Z = -54.0, -9.5     # hex of the vise screw, on the body end face
LIFT = 30.0                 # how far the vise is lifted off the plate in the turn picture
STYLUS = 38.0
BALL_R = 3.0                # drawn a little large so it reads at this size

M_PLATE = r.Material((132, 137, 143), metal=0.7, rough=0.45, spec=0.35)
M_BORE = r.Material((38, 40, 44), metal=0.2, rough=0.8, spec=0.1)
M_BLOCK = r.Material((196, 200, 206), metal=0.35, rough=0.5, spec=0.3)       # ground steel
M_PROBE = r.Material((58, 62, 68), metal=0.4, rough=0.45, spec=0.35)
M_BAND = r.Material((214, 150, 30), metal=0.3, rough=0.5, spec=0.3)          # marks it as the probe
M_STYLUS = r.Material((225, 228, 232), metal=0.9, rough=0.2, spec=0.7)
M_RUBY = r.Material((200, 30, 50), metal=0.1, rough=0.25, spec=0.8)
M_WRENCH = r.Material((205, 208, 212), metal=0.95, rough=0.2, spec=0.7)
M_GRIP = r.Material((40, 42, 46), metal=0.0, rough=0.9, spec=0.05)

R_Y = r.rot_z(90)           # jaws along machine Y: u -> +Y, v -> -X
R_180 = r.rot_z(180)
ROT_V = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0.0]])     # a +z cylinder laid along -v


def load():
    vise, jaws = mi.load(os.path.join(MESHES, "h67_vise.stl"), os.path.join(MESHES, "h67_jaws.stl"))
    # close the jaws onto the block: move each jaw in from the exported opening
    c = jaws.mean(1)[:, 1]
    shift = JAW_FACE_MESH - BLOCK_T / 2
    jaws = jaws.copy()
    jaws[c > 0] -= [0, shift, 0]
    jaws[c < 0] += [0, shift, 0]
    real = os.path.join(MESHES, "zero_plate_52.stl")
    plate = r.load_stl(real if os.path.exists(real) else os.path.join(MESHES, "zero_plate_52_standin.stl"))
    block = r.load_stl(os.path.join(MESHES, "block_123.stl"))        # x = 1 in, y = 3 in
    block = block @ r.rot_z(90).T + [0, 0, BLOCK_Z]                   # long side along the jaws (u)
    return dict(vise=vise, jaws=jaws, plate=plate, block=block, plate_is_standin=not os.path.exists(real))


def plate_parts(m):
    """Plate in the machine frame, top at the vise's underside, plus the 52 mm stud bores."""
    top = -BODY_H
    out = [(m["plate"] + [0, 0, top], M_PLATE)]
    if m["plate_is_standin"]:
        for sx in (-26.0, 26.0):
            for sy in (-26.0, 26.0):
                out.append((r.cylinder(sx, sy, top, top + 0.15, 8.0, n=40), M_BORE))
    return out


def vise_parts(m, turned=False, lift=0.0, block=True):
    """Vise (+ block) in the machine frame."""
    R = (R_180 @ R_Y) if turned else R_Y
    # the end of the vise screw, with a yellow ring: the only thing that tells the two
    # ends of this symmetric vise apart, so it is what shows the 180 degree turn
    hex_ = r.cylinder(0, 0, 0, 9, 7.0, n=6) @ ROT_V.T + [0, SCREW_V, SCREW_Z]
    ring = r.cylinder(0, 0, 9, 13, 8.5, n=40) @ ROT_V.T + [0, SCREW_V, SCREW_Z]
    parts = [(m["vise"], mi.M_BODY), (m["jaws"], mi.M_JAW), (hex_, M_WRENCH), (ring, M_BAND)]
    if block:
        parts.append((m["block"], M_BLOCK))
    return [(o @ R.T + [0, 0, lift], mat) for o, mat in parts]


def probe_parts(x, y, z_ball):
    """Touch probe in the spindle, ball centre at (x, y, z_ball), machine frame."""
    k = z_ball + STYLUS
    parts = [(r.cylinder(x, y, z_ball - BALL_R, z_ball + BALL_R, BALL_R * 0.6, n=24, r_top=BALL_R * 0.6), M_RUBY),
             (r.cylinder(x, y, z_ball - BALL_R * 0.55, z_ball + BALL_R * 0.55, BALL_R, n=32), M_RUBY),
             (r.cylinder(x, y, z_ball, k, 1.5, n=20), M_STYLUS),
             (r.cylinder(x, y, k, k + 6, 4.0, n=40, r_top=12.0, cap=False), M_PROBE),
             (r.cylinder(x, y, k + 6, k + 14, 15.0, n=64), M_PROBE),
             (r.cylinder(x, y, k + 14, k + 20, 15.6, n=64), M_BAND),
             (r.cylinder(x, y, k + 20, k + 34, 15.0, n=64), M_PROBE),
             (r.cylinder(x, y, k + 34, k + 46, 5.0, n=40), M_STYLUS),            # shank
             (r.cylinder(x, y, k + 46, k + 56, 13.5, n=72), mi.M_NUT),
             (r.cylinder(x, y, k + 56, k + 62, 17, n=72, r_top=19), mi.M_NUT),
             (r.cylinder(x, y, k + 62, k + 150, 21, n=72), mi.M_SPIN)]
    return parts


def wrench_parts():
    """Torque wrench on the vise screw, vise frame: socket on the hex, handle sticking up and out."""
    sock = r.cylinder(0, 0, 13, 26, 10.0, n=40) @ ROT_V.T + [0, SCREW_V, SCREW_Z]
    head = r.cylinder(0, 0, 24, 38, 11.0, n=40) @ ROT_V.T + [0, SCREW_V, SCREW_Z]
    v_handle = SCREW_V - 31.0
    lean = np.radians(14.0)                                   # handle leans along the jaws
    Rl = np.array([[np.cos(lean), 0, np.sin(lean)], [0, 1, 0], [-np.sin(lean), 0, np.cos(lean)]])
    bar = r.cylinder(0, 0, -8, 62, 5.0, n=32) @ Rl.T + [0, v_handle, SCREW_Z]
    grip = r.cylinder(0, 0, 62, 112, 8.5, n=40) @ Rl.T + [0, v_handle, SCREW_Z]
    return [(sock, M_WRENCH), (head, M_WRENCH), (bar, M_WRENCH), (grip, M_GRIP)]


def fit_volume():
    """One framing for every picture, so the vise does not jump between steps."""
    return [r.box(-60, -60, -BODY_H - 22, 60, 60, BLOCK_Z + BLOCK_H + 36)]


def draw_flat_arrow(d, cam, a, b, width, col=mi.C_PUSH):
    mi.draw_arrow(d, cam, np.eye(3), a, b, width, col)


def draw_down_arrow(d, cam, x, y, z_from, z_to, col=mi.C_PUSH):
    """Vertical arrow (screen space), for the Z touch."""
    a = cam.project(np.array([x, y, z_from]))[:2]
    b = cam.project(np.array([x, y, z_to]))[:2]
    t = (b - a) / np.linalg.norm(b - a)
    n = np.array([-t[1], t[0]])
    w, hl, hw = 3.5 * SS, 15 * SS, 9 * SS
    base = b - t * hl
    poly = [a + n * w, base + n * w, base + n * hw, b, base - n * hw, base - n * w, a - n * w]
    d.polygon([tuple(q) for q in poly], fill=col, outline=(20, 30, 40, 255), width=SS)


def draw_turn_arrow(d, cam, z, radius=56.0, start=200.0, sweep=180.0, width=9.0, col=mi.C_PUSH):
    """Curved arrow lying flat at height z: start angle and sweep in degrees, counter-clockwise."""
    head = 20.0                                              # degrees taken by the arrow head
    ang = np.radians(np.linspace(start, start + sweep - head, 40))
    outer = [(np.cos(a) * (radius + width / 2), np.sin(a) * (radius + width / 2), z) for a in ang]
    inner = [(np.cos(a) * (radius - width / 2), np.sin(a) * (radius - width / 2), z) for a in ang[::-1]]
    a1, a2 = ang[-1], np.radians(start + sweep)
    tip = (np.cos(a2) * radius, np.sin(a2) * radius, z)
    h_out = (np.cos(a1) * (radius + width * 1.5), np.sin(a1) * (radius + width * 1.5), z)
    h_in = (np.cos(a1) * (radius - width * 1.5), np.sin(a1) * (radius - width * 1.5), z)
    poly = outer + [h_out, tip, h_in] + inner
    pts = cam.project(np.array(poly))[:, :2]
    d.polygon([tuple(p) for p in pts], fill=col, outline=(20, 30, 40, 255), width=SS)


# the four block faces in the MACHINE frame (jaws along Y): which way the probe moves to touch it
SIDES = {"X-": ((-1, 0), "+X"), "X+": ((1, 0), "-X"), "Y-": ((0, -1), "+Y"), "Y+": ((0, 1), "-Y")}


def block_probe(side, beside=True):
    """Ball centre touching the given block face, and where the direction arrow goes."""
    (sx, sy), _ = SIDES[side]
    half = (BLOCK_T / 2, BLOCK_L / 2)                         # machine X half-width, Y half-length
    z = BLOCK_Z + BLOCK_H - 7.0                               # on the part of the block above the jaws
    x = sx * (half[0] + BALL_R)
    y = sy * (half[1] + BALL_R)
    # the arrow sits beside the probe, not on it: for the Y faces it is moved over in X,
    # because from this camera a move along Y runs straight up or down the picture
    off = np.array([24.0 * abs(sy), -20.0 * abs(sx), 0.0]) if beside else np.zeros(3)
    a = np.array([sx * (half[0] + 44.0), sy * (half[1] + 44.0), z]) + off
    b = np.array([sx * (half[0] + 10.0), sy * (half[1] + 10.0), z]) + off
    return (x, y, z), a, b


def render(objs, name, out_dir, overlay=None):
    cam = r.Ortho(mi.CAM_AZIMUTH, mi.CAM_ELEVATION)
    img, cam = r.render(objs, cam, size=SIZE, ss=SS, fit=fit_volume(), margin=0.04, ground=None)
    d = ImageDraw.Draw(img, "RGBA")
    mi.draw_axes(d, cam, SIZE)
    if overlay:
        overlay(d, cam)
    r.downsample(img, SS).save(os.path.join(out_dir, name), optimize=True)
    print("wrote", name, flush=True)


def main(out_dir=DEFAULT_OUT, only=None):
    os.makedirs(out_dir, exist_ok=True)
    m = load()
    images = []

    def shot(name, step, step_id, shows, objs, overlay=None, **extra):
        images.append(dict(file=name, step=step, step_id=step_id, shows=shows, **extra))
        if only is None or name in only:
            render(objs, name, out_dir, overlay)

    plate = plate_parts(m)

    # 1  empty vise, probe above the top of a jaw
    jx, jy, jz = -(BLOCK_T / 2 + 9.0), 0.0, JAW_TOP + 14.0     # over the jaw on the -X side
    shot("jaw_z.png", 1, "jaw_top_z", "Empty vise, touch probe above the top of a jaw (jaw-top Z)",
         plate + vise_parts(m, block=False) + probe_parts(jx, jy, jz),
         lambda d, cam: draw_down_arrow(d, cam, jx - 20.0, jy, jz + 26.0, JAW_TOP + 4.0), probe_move="-Z")

    # 2  block clamped, torque wrench on the screw
    wrench = [(o @ R_Y.T, mat) for o, mat in wrench_parts()]
    shot("clamp_block.png", 2, "clamp_block",
         "1-2-3 block clamped, long side parallel to the jaws, torque wrench on the vise screw",
         plate + vise_parts(m) + wrench)

    # 3 and 5  probe the block, before and after the turn
    def probing(step, step_id, turned, tag):
        for side in ("X-", "X+", "Y-", "Y+"):
            ball, a, b = block_probe(side)
            name = "block_%s_%s.png" % (side[0] + ("neg" if side[1] == "-" else "pos"), tag)
            shot(name, step, step_id,
                 "Probe touching the %s side of the block%s" % (side, ", vise turned 180" if turned else ""),
                 plate + vise_parts(m, turned=turned) + probe_parts(*ball),
                 lambda d, cam, a=a, b=b: draw_flat_arrow(d, cam, a, b, 8.0),
                 side=side, probe_move=SIDES[side][1], turned=turned,
                 screw_end="-X" if turned else "+X")

    # overview for the page's block step: probe over the block, an arrow at each side
    def four_arrows(d, cam):
        for side in SIDES:
            _, a, b = block_probe(side, beside=False)
            draw_flat_arrow(d, cam, a, b, 8.0)
    shot("probe_a.png", 3, "probe_block", "Block clamped, probe above it, the four sides it will touch",
         plate + vise_parts(m) + probe_parts(0.0, 0.0, BLOCK_Z + BLOCK_H + 12.0), four_arrows)

    probing(3, "probe_block", False, "a")

    # 4  vise lifted and turned 180 on the plate
    shot("rotate.png", 4, "turn_180", "Vise lifted off the plate and turned 180 degrees, block still clamped",
         plate + vise_parts(m, turned=True, lift=LIFT),
         lambda d, cam: draw_turn_arrow(d, cam, -BODY_H + 1.0))

    probing(5, "probe_block_turned", True, "b")

    # result: the zero that was found, X0 Y0 at the vise centre, Z0 on top of the jaws
    shot("done.png", 6, "done", "Empty vise with the work zero found: centre of the vise, top of the jaws",
         plate + vise_parts(m, block=False),
         lambda d, cam: mi.draw_triad(d, cam, np.eye(3), (0.0, 0.0, JAW_TOP), L=30.0))

    meta = dict(size=list(SIZE), jaw_axis="Y", plate_is_standin=m["plate_is_standin"],
                note="step = order on the page. side = block face in machine axes. probe_move = the "
                     "direction the probe travels to touch it. turned = vise turned 180 on the plate. "
                     "screw_end = machine side the vise screw (yellow ring) is on: the vise is "
                     "symmetric, so that ring is the only visible difference after the turn.",
                images=images)
    with open(os.path.join(out_dir, "meta.json"), "w") as fh:
        json.dump(meta, fh, indent=1)
        fh.write("\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_OUT, set(sys.argv[2:]) or None)
