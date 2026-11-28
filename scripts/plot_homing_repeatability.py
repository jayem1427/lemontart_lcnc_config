#!/usr/bin/env python3
"""Build logs/drive_homing/homing_repeatability.html from the home_index CSVs.

Static, phone-width page with inline SVG strip plots: where each home landed
relative to that run's mean, measured against the encoder index. Switch
homing and index (drive) homing get separate charts with their own scales,
then one chart on a common scale.

    python3 scripts/plot_homing_repeatability.py
"""
import csv, os, statistics as st
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D = os.path.join(REPO, "logs", "drive_homing")
RUNS = [  # key, file, axis, method, label
    ("xs", "2026-11-28_1634_home_index_X.csv", "X", "switch", "X on its switch"),
    ("ys", "2026-11-28_1636_home_index_Y.csv", "Y", "switch", "Y on its switch, afternoon"),
    ("ys2", "2026-11-28_1758_home_index_Y.csv", "Y", "switch", "Y on its switch, evening"),
    ("zs", "2026-11-28_1637_home_index_Z.csv", "Z", "switch", "Z on its switch"),
    ("xi", "2026-11-28_1833_home_index_X.csv", "X", "index", "X on its index"),
    ("xi0", "2026-11-28_1733_home_index_X.csv", "X", "index", "X on its index, first set"),
    ("yi", "2026-11-28_1837_home_index_Y.csv", "Y", "index", "Y on its index"),
]
data = {}
for key, fn, axis, method, label in RUNS:
    v = [float(r["index_machine_mm"]) for r in csv.DictReader(open(os.path.join(D, fn)))]
    m = st.mean(v)
    dev = [(x - m) * 1000 for x in v]
    data[key] = dict(axis=axis, method=method, label=label, dev=dev, n=len(dev),
                     rng=max(dev) - min(dev), sd=st.pstdev(dev))

W, PADL, PADR = 360, 14, 14
def X(v, lim): return PADL + (v + lim) / (2 * lim) * (W - PADL - PADR)

def swarm(dev, lim, cy, maxoff, r=3.3):
    """Stack dots that would overlap, up to maxoff above/below the row centre.
    A run whose whole spread is narrower than one dot is drawn as one mark."""
    if (max(dev) - min(dev)) / (2 * lim) * (W - PADL - PADR) < 2 * r:
        maxoff = 0
    pts = []
    for v in sorted(dev):
        x = X(v, lim); k = 0
        while True:
            y = cy + (((k + 1) // 2) * (2 * r + 0.6)) * (1 if k % 2 else -1)
            if abs(y - cy) > maxoff: y = cy; break
            if all((x - px) ** 2 + (y - py) ** 2 >= (2 * r + 0.4) ** 2 for px, py, _ in pts): break
            k += 1
        pts.append((x, y, v))
    return pts

def fmt(v, lim): return ("%.2f" if lim < 2 else "%.1f") % v

def chart(keys, lim, ticks, title_id, desc, note_count=False, rowh=62):
    top = 8
    H = top + rowh * len(keys) + 30
    o = ['<svg viewBox="0 0 %d %d" role="img" aria-labelledby="%s" class="chart">' % (W, H, title_id),
         '<title id="%s">%s</title>' % (title_id, desc)]
    y0, y1 = top + 14, top + rowh * len(keys) - 6
    for t in ticks:
        x = X(t, lim)
        o.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" class="%s"/>' % (x, y0, x, y1 + 8, "zero" if t == 0 else "grid"))
        o.append('<text x="%.1f" y="%d" class="tick" text-anchor="middle">%s</text>' % (x, y1 + 21, ("%+g" % t) if t else "0"))
    o.append('<text x="%d" y="%d" class="tick" text-anchor="end">µm from the mean</text>' % (W - PADR, H - 1))
    if note_count:
        cx = X(-lim * 0.94, lim); cw = 0.0763 / (2 * lim) * (W - PADL - PADR)
        o.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" class="count"/>' % (cx, H - 5, cx + cw, H - 5))
        o.append('<text x="%.1f" y="%d" class="tick">1 encoder count</text>' % (cx + cw + 4, H - 1))
    for i, k in enumerate(keys):
        d = data[k]; cy = top + rowh * i + 14 + (rowh - 14 - 12) / 2
        o.append('<text x="%d" y="%d" class="rowlabel">%s</text>' % (PADL, top + rowh * i + 11, d["label"]))
        o.append('<text x="%d" y="%d" class="rowstat" text-anchor="end">%d homes · range %s µm</text>' % (
            W - PADR, top + rowh * i + 11, d["n"], ("%.2f" if d["rng"] < 2 else "%.1f") % d["rng"]))
        lo, hi = X(min(d["dev"]), lim), X(max(d["dev"]), lim)
        base = top + rowh * (i + 1) - 9
        o.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" class="span %s"/>' % (lo, base, max(hi, lo + 0.1), base, d["method"]))
        for x, y, v in swarm(d["dev"], lim, cy, (rowh - 14 - 12) / 2 - 5):
            o.append('<circle cx="%.1f" cy="%.1f" r="3.3" class="dot %s"><title>%s: %+.2f µm</title></circle>' % (x, y, d["method"], d["label"], v))
    o.append("</svg>")
    return "\n".join(o)

c_switch = chart(["xs", "ys", "ys2", "zs"], 18, [-15, -10, -5, 0, 5, 10, 15], "t1",
                 "Where each switch home landed, micrometres from the mean of its run")
c_index = chart(["xi", "xi0", "yi"], 0.4, [-0.3, -0.2, -0.1, 0, 0.1, 0.2, 0.3], "t2",
                "Where each index home landed, micrometres from the mean of its run", note_count=True, rowh=84)
c_same = chart(["xs", "xi", "ys2", "yi"], 18, [-15, -10, -5, 0, 5, 10, 15], "t3",
               "Switch and index homes for X and Y on one scale")
d = data
rows = "".join('<tr><td>%s</td><td><span class="key %s"></span>%s</td><td class="num">%d</td><td class="num">%s</td><td class="num">%s</td></tr>' % (
    v["axis"], v["method"], "Switch" if v["method"] == "switch" else "Index", v["n"],
    ("%.2f" if v["rng"] < 2 else "%.1f") % v["rng"], ("%.2f" if v["sd"] < 1 else "%.1f") % v["sd"])
    for k, v in ((k, d[k]) for k in ("xs", "xi", "ys", "ys2", "yi", "zs")))

html = """<title>Mill Homing Repeatability</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=Space+Grotesk:wght@500;600&display=swap">
<style>
/* layout: one reading column, phone first; charts are full-width SVG strips */
:root { --bg:#f6f5f2; --surface:#fcfcfb; --fg:#0b0b0b; --fg2:#52514e; --line:#dedcd6; --switch:#eb6834; --index:#2a78d6;
  --display:"Space Grotesk","Inter",system-ui,sans-serif; --body:"Inter",system-ui,-apple-system,sans-serif }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --bg:#0d0d0d; --surface:#1a1a19; --fg:#f0efec; --fg2:#c3c2b7; --line:#34342f; --switch:#d95926; --index:#3987e5; color-scheme: dark } }
:root[data-theme="dark"] { --bg:#0d0d0d; --surface:#1a1a19; --fg:#f0efec; --fg2:#c3c2b7; --line:#34342f; --switch:#d95926; --index:#3987e5; color-scheme: dark }
body { background:var(--bg); color:var(--fg); font:400 15px/1.5 var(--body); padding-block:20px 40px;
  padding-left:max(16px, env(safe-area-inset-left, 0px)); padding-right:max(16px, env(safe-area-inset-right, 0px)) }
main { max-width:680px; margin:0 auto; display:flex; flex-direction:column; gap:22px }
h1 { font:600 26px/1.15 var(--display); margin:0; text-wrap:balance; letter-spacing:-0.01em }
h2 { font:600 18px/1.25 var(--display); margin:0 0 4px; text-wrap:balance }
p { margin:0; max-width:65ch } .lede { color:var(--fg2) } .cap { color:var(--fg2); font-size:13.5px; margin-top:8px }
.eyebrow { font:500 12px/1 var(--body); letter-spacing:.08em; text-transform:uppercase; color:var(--fg2); margin-bottom:8px }
.tiles { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px }
.tile { background:var(--surface); border:1px solid var(--line); border-radius:10px; padding:14px 14px 12px; min-width:0 }
.tile .ax { font:500 12px/1 var(--body); letter-spacing:.08em; text-transform:uppercase; color:var(--fg2) }
.tile .big { font:600 30px/1.1 var(--display); margin-top:8px; font-variant-numeric:tabular-nums }
.tile .big small { font:500 14px var(--body); color:var(--fg2) }
.tile .was { color:var(--fg2); font-size:13.5px; margin-top:4px; font-variant-numeric:tabular-nums }
section.fig { background:var(--surface); border:1px solid var(--line); border-radius:10px; padding:16px 12px 12px; min-width:0 }
section.fig > h2, section.fig > p { padding:0 4px }
.chart { width:100%%; height:auto; display:block; margin-top:10px }
.chart .grid { stroke:var(--line); stroke-width:1 } .chart .zero { stroke:var(--fg2); stroke-width:1; opacity:.55 }
.chart .tick { fill:var(--fg2); font:400 9.5px var(--body) } .chart .rowlabel { fill:var(--fg); font:600 11.5px var(--body) }
.chart .rowstat { fill:var(--fg2); font:400 10.5px var(--body); font-variant-numeric:tabular-nums }
.chart .dot { stroke:var(--surface); stroke-width:1.2 } .chart .dot.switch { fill:var(--switch) } .chart .dot.index { fill:var(--index) }
.chart .span { stroke-width:2; stroke-linecap:round } .chart .span.switch { stroke:var(--switch) } .chart .span.index { stroke:var(--index) }
.chart .count { stroke:var(--fg); stroke-width:2 }
.legend { display:flex; gap:16px; flex-wrap:wrap; font-size:13px; color:var(--fg2); padding:0 4px; margin-top:6px }
.key { display:inline-block; width:10px; height:10px; border-radius:50%%; margin-right:6px; vertical-align:-1px }
.key.switch { background:var(--switch) } .key.index { background:var(--index) }
.tablewrap { overflow-x:auto } table { border-collapse:collapse; width:100%%; font-size:14px; font-variant-numeric:tabular-nums }
th,td { text-align:left; padding:7px 8px; border-bottom:1px solid var(--line); white-space:nowrap } th { color:var(--fg2); font-weight:500; font-size:12.5px }
td.num, th.num { text-align:right }
ul { margin:0; padding-left:18px; display:flex; flex-direction:column; gap:6px; max-width:65ch } li { color:var(--fg) }
.foot { color:var(--fg2); font-size:13px }
</style>
<main>
<header>
  <div class="eyebrow">Lemontart EtherCAT mill · 28 Nov 2026</div>
  <h1>Homing on the encoder index repeats 50 to 80 times tighter than the switches</h1>
</header>
<p class="lede">Every dot is one home. After each home the axis crept across its encoder index while the drive latched the exact count, which shows where that home landed relative to a mark that never moves. One encoder count is 0.076&nbsp;µm.</p>

<div class="tiles">
  <div class="tile"><div class="ax">X axis, spread over 20 homes</div><div class="big">%(xi).2f <small>µm</small></div><div class="was">on its switch: %(xs).1f µm</div></div>
  <div class="tile"><div class="ax">Y axis, spread over 20 homes</div><div class="big">%(yi).2f <small>µm</small></div><div class="was">on its switch: %(ys).1f to %(ys2).1f µm</div></div>
</div>

<section class="fig">
  <h2>On the home switches</h2>
  <p class="cap">The usual way: the axis backs onto a switch and zero is wherever the switch trips. X and Y scatter over 22 to 29 µm, Z over 7 µm.</p>
  %(c_switch)s
</section>

<section class="fig">
  <h2>On the encoder index</h2>
  <p class="cap">The drive finds the switch only to pick the right screw turn, then stops on its own index. Note the scale: this chart is 45 times finer than the one above.</p>
  %(c_index)s
</section>

<section class="fig">
  <h2>Both on the same scale</h2>
  <p class="cap">On the switch scale, all 20 index homes sit on top of each other as one dot.</p>
  <div class="legend"><span><span class="key switch"></span>Switch homing</span><span><span class="key index"></span>Index homing</span></div>
  %(c_same)s
</section>

<section>
  <h2>The numbers</h2>
  <div class="tablewrap"><table>
  <thead><tr><th>Axis</th><th>Homing</th><th class="num">Homes</th><th class="num">Range µm</th><th class="num">Std dev µm</th></tr></thead>
  <tbody>%(rows)s</tbody></table></div>
  <p class="cap">Y on its switch was measured twice, in the afternoon and in the evening.</p>
</section>

<section>
  <h2>What this does and doesn't show</h2>
  <ul>
    <li>It measures how repeatably each home finds its reference, using the same encoder the drive homes with. That is the part the home switches were getting wrong.</li>
    <li>It does not see thermal growth, or anything between the motor and the table. Probing a fixed block across several power cycles is still the whole-machine check.</li>
    <li>Z is still on its switch. Its switch isn't wired to the Z drive yet, so it can't home on its index.</li>
    <li>All of this is one evening, one session per run, with the machine at one temperature.</li>
  </ul>
</section>
<p class="foot">Data: logs/drive_homing/2026-11-28_*_home_index_*.csv, from scripts/home_index_repeat.py. Page built by scripts/plot_homing_repeatability.py.</p>
</main>
""" % dict(xi=d["xi"]["rng"], xs=d["xs"]["rng"], yi=d["yi"]["rng"], ys=d["ys"]["rng"], ys2=d["ys2"]["rng"],
           c_switch=c_switch, c_index=c_index, c_same=c_same, rows=rows)
out = os.path.join(D, "homing_repeatability.html")
open(out, "w").write(html)
print(out, len(html), "bytes; X %.1fx, Y %.1f-%.1fx" % (d["xs"]["rng"] / d["xi"]["rng"], d["ys"]["rng"] / d["yi"]["rng"], d["ys2"]["rng"] / d["yi"]["rng"]))
