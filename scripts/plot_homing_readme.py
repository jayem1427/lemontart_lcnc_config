#!/usr/bin/env python3
"""Build the README's switch-vs-index homing chart from the home_index CSVs.

    python3 scripts/plot_homing_readme.py . docs/assets/readme/homing_switch_vs_index.png
"""
import csv, sys, statistics as st
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
repo, out = sys.argv[1], sys.argv[2]
D = repo + "/logs/drive_homing/"
RUNS = [("X", "home switch", "2026-11-28_1634_home_index_X.csv"),
        ("X", "encoder index", "2026-11-28_1833_home_index_X.csv"),
        ("Y", "home switch", "2026-11-28_1758_home_index_Y.csv"),
        ("Y", "encoder index", "2026-11-28_1837_home_index_Y.csv")]
COL = {"home switch": "#f47230", "encoder index": "#257de0"}
INK, INK2, BG = "#191919", "#666666", "#ffffff"
fig, ax = plt.subplots(figsize=(11, 4.6), dpi=160, facecolor=BG)
ax.set_facecolor(BG)
ys = [3.0, 2.3, 1.0, 0.3]
for (axis, method, fn), y in zip(RUNS, ys):
    v = [float(r["index_machine_mm"]) for r in csv.DictReader(open(D + fn))]
    m = st.mean(v); dev = [(x - m) * 1000 for x in v]
    rng = max(dev) - min(dev)
    print(axis, method, len(dev), round(rng, 2), round(st.pstdev(dev), 2))
    ax.scatter(dev, [y] * len(dev), s=70, color=COL[method], edgecolor=BG, linewidth=1.2, zorder=3, alpha=0.95)
    ax.text(-37.5, y, f"{axis}  {method}", va="center", ha="left", color=INK, fontsize=11,
            fontweight="bold" if method == "encoder index" else "normal")
    ax.text(37.5, y, f"{len(dev)} homes within {rng:.2f} µm" if rng < 2 else f"{len(dev)} homes within {rng:.1f} µm",
            va="center", ha="right", color=INK, fontsize=11)
ax.axvline(0, color="#cfcfcf", lw=1, zorder=1)
ax.set_xlim(-38, 38); ax.set_ylim(-0.3, 3.6)
ax.set_xticks([-15, -10, -5, 0, 5, 10, 15]); ax.set_yticks([])
ax.set_xlabel("where each home landed, relative to that run's average (µm)", color=INK2, fontsize=10)
ax.tick_params(colors=INK2, length=0)
ax.grid(axis="x", color="#ececec", lw=1, zorder=0)
for s in ax.spines.values(): s.set_visible(False)
fig.suptitle("Homing repeatability: home switch vs encoder index", x=0.035, ha="left", fontsize=15, fontweight="bold", color=INK)
fig.text(0.035, 0.875, "Same machine, same day (2026-11-28). Each dot is one home, measured against the motor encoder's index pulse. 1 µm = 0.001 mm.",
         color=INK2, fontsize=9.5)
fig.subplots_adjust(left=0.035, right=0.975, top=0.83, bottom=0.14)
fig.savefig(out, facecolor=BG)
