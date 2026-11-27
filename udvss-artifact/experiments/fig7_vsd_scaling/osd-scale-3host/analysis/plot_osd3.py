#!/usr/bin/env python3
"""QPS vs OSD count with the OSDs spread over 3 servers (109 / 110 / 94),
Deep 100M, PG 16384. N=1 is exp 1's single OSD on 109 (same placement, same
query binary). Mean of r1-r3 at the chosen C; M=16384 (all PGs, B=256, C=1)
is one rep per N. Dashed gray = linear scaling from N=1.
usage: plot_osd3.py <osd3 runs.csv> <exp1 runs.csv> <outdir> [--no-linear]"""
import argparse
import sys
from pathlib import Path
import matplotlib.pyplot as plt
import pandas as pd
sys.path.insert(0, '/home/dev_path/lsh-selective-results-20260827')
import plot_selective as P  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument('csv', type=Path)
ap.add_argument('exp1', type=Path)
ap.add_argument('outdir', type=Path)
ap.add_argument('--no-linear', action='store_true')
a = ap.parse_args()

new = pd.read_csv(a.csv)
old = pd.read_csv(a.exp1)
old = old[(old.scale == '100m') & (old.osd == 1)]
rows = pd.concat([old, new])
rows = rows[rows.status == 'OK']
reps = rows[rows.tag.str.match(r'r\d')]
s = (reps.groupby(['osd', 'm'])
         .agg(qps=('qps', 'mean'), qps_sd=('qps', 'std'), recall=('recall', 'mean'),
              c=('c', 'first'), n=('qps', 'size'))
         .reset_index())
full = rows[rows.tag.str.startswith('b256')].groupby('osd').agg(qps=('qps', 'mean'),
                                                              recall=('recall', 'mean')).reset_index()
base = s[s.osd == 1].set_index('m').qps
s['speedup'] = [r.qps / base.get(r.m, float('nan')) for r in s.itertuples()]
s['per_osd'] = s.qps / s.osd
a.outdir.mkdir(parents=True, exist_ok=True)
s.to_csv(a.outdir / 'osd3_summary.csv', index=False)
full.to_csv(a.outdir / 'osd3_full_scan.csv', index=False)
print(s.round(3).to_string(index=False))
print('M=16384 (B=256):'); print(full.round(3).to_string(index=False))

NS = [1, 3, 6, 9, 12, 15, 18]
SERIES = [(16, 'M=16', '#1f77b4', 'o'), (32, 'M=32', '#ff7f0e', 's')]
P.style()
fig, ax = plt.subplots(figsize=(4.6, 3.6), layout='constrained')
for m, label, color, marker in SERIES:
    r = s[s.m == m].set_index('osd').reindex(NS)
    P.line(ax, NS, r.qps, (label, color, marker))
    b = r.qps.get(1)
    if pd.notna(b) and not a.no_linear:
        ax.plot(NS, [b * n for n in NS], ls='--', lw=1, color='#9a9a9a', zorder=1)
    last = r.dropna(subset=['qps'])
    if len(last):
        ax.annotate(f"{last.qps.iloc[-1] / b:.1f}×", (last.index[-1], last.qps.iloc[-1]),
                    textcoords='offset points', xytext=(-4, 6), ha='right', fontsize=8,
                    color='#444444')
for r in full.itertuples():
    ax.plot([r.osd], [r.qps], ls='none', marker='^', ms=8, color='#6a3d9a',
            markeredgecolor='white', markeredgewidth=1.5, zorder=5, clip_on=False,
            label='M=16384 (all PGs, B=256)' if r.osd == full.osd.min() else None)
ax.set_xticks(NS)
ax.set_ylim(0, 1.12 * s.qps.max())
P.grid(ax, 'OSD count (3 servers)', 'QPS')
h, l = ax.get_legend_handles_labels()
if not a.no_linear:
    h.append(plt.Line2D([], [], ls='--', lw=1, color='#9a9a9a'))
    l.append('linear (from 1 OSD)')
fig.legend(h, l, loc='outside lower center', ncol=2, fontsize=8, frameon=False)
P.save(fig, a.outdir, 'osd3_qps_100m', '')
