#!/usr/bin/python3 -I
"""Render the word PIN to a tight PNG (the label drawn inside the PIN field).
usage: make_pin_label.py OUT.png SIZE_PX RRGGBB [ALPHA] [FONT]   (FONT default: Nimbus Sans Narrow Bold)
Prints the font Pango really used, so a silent fallback shows."""
import sys

import cairo
import gi
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo

out, size, color = sys.argv[1], int(sys.argv[2]), sys.argv[3]
alpha = float(sys.argv[4]) if len(sys.argv) > 4 else 1.0
family = sys.argv[5] if len(sys.argv) > 5 else "Nimbus Sans Narrow Bold"
r, g, b = (int(color[i:i + 2], 16) / 255 for i in (0, 2, 4))

probe = cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1))
layout = PangoCairo.create_layout(probe)
layout.set_font_description(Pango.FontDescription.from_string("%s %dpx" % (family, size)))
layout.set_text("PIN", -1)
ink, _logical = layout.get_pixel_extents()
pad = 1
surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, ink.width + 2 * pad, ink.height + 2 * pad)
cr = cairo.Context(surf)
fo = cairo.FontOptions()
fo.set_antialias(cairo.ANTIALIAS_GRAY)
fo.set_hint_style(cairo.HINT_STYLE_SLIGHT)
PangoCairo.context_set_font_options(PangoCairo.create_context(cr), fo)
layout = PangoCairo.create_layout(cr)
PangoCairo.context_set_font_options(layout.get_context(), fo)
layout.set_font_description(Pango.FontDescription.from_string("%s %dpx" % (family, size)))
layout.set_text("PIN", -1)
cr.set_source_rgba(r, g, b, alpha)
cr.move_to(pad - ink.x, pad - ink.y)
PangoCairo.show_layout(cr, layout)
surf.write_to_png(out)
used = layout.get_context().load_font(layout.get_font_description()).describe()
print(out, surf.get_width(), "x", surf.get_height(), "font:", used.to_string())
