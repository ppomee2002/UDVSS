#!/usr/bin/env python3
"""Ceph VectorNode vs Milvus standalone, side by side.

Both were measured on node94 with the search engine confined to cores 0-7,
the client on 8-47, 1024 query vectors per request, top-k 10, L2, and the same
ground-truth files.  The knobs are not comparable to each other -- Ceph varies
its PG fan-out M, Milvus varies HNSW's ef -- so the comparison is made on the
plane both of them land in: recall against throughput.

    compare.py            # curves + iso-recall
    compare.py --csv OUT  # also write a tidy csv
"""
import argparse, glob, os, sys

CEPH = "/home/dev_path/experiments/workload-bench/results"
MILVUS = "/home/dev_path/milvus-bench/results"
# ceph name -> milvus name
PAIRS = [("msspacev", "msspacev1m"), ("deep", "deep1m"), ("glove", "glove100"),
         ("sift", "sift1m"), ("nytimes", "nytimes"), ("cohere", "cohere1m"),
         ("gist", "gist1m")]

def ceph_curve(wl):
    """The Ceph M curve: one row per M at the fixed C=10 it was run at."""
    out = {}
    for f in glob.glob(f"{CEPH}/{wl}/m*_b1024_c10_r1.row"):
        p = open(f).read().rstrip("\n").split("\t")
        if len(p) < 52 or p[51] != "OK":
            continue
        out[int(p[1])] = (float(p[16]), float(p[25]))   # qps, recall
    return out

def milvus_curve(ds):
    """The Milvus ef curve.  Repeat 1 rows only; _w2 and 4-wave rows both count,
    since QPS is a steady-state rate and the warm-up wave is already discarded."""
    out = {}
    for f in glob.glob(f"{MILVUS}/{ds}/ef*_r1.row"):
        p = open(f).read().rstrip("\n").split("\t")
        if len(p) < 34 or p[33] != "OK":
            continue
        ef = int(p[1])
        # prefer the curve C (the largest) if several C are present for one ef
        cand = (float(p[18]), float(p[24]), int(p[3]))
        if ef not in out or cand[2] > out[ef][2]:
            out[ef] = cand
    return {k: (v[0], v[1]) for k, v in out.items()}

def qps_at_recall(curve, target):
    """Highest QPS among the points that reach the target recall.

    Both curves trade throughput for recall monotonically, so the cheapest point
    that still clears the bar is the right one; None means the system never got
    there at any setting measured."""
    ok = [(q, r) for q, r in curve.values() if r >= target]
    return max(ok)[0] if ok else None

ap = argparse.ArgumentParser()
ap.add_argument("--csv")
a = ap.parse_args()

rows = []
print("=" * 78)
print("per-dataset curves   (knob  QPS/recall)")
print("=" * 78)
for cw, mw in PAIRS:
    c, m = ceph_curve(cw), milvus_curve(mw)
    if not c and not m:
        continue
    print(f"\n{cw}  (ceph) / {mw}  (milvus)")
    if c:
        print("  ceph  M : " + "  ".join(f"M{k}:{v[0]:.0f}/{v[1]:.3f}" for k, v in sorted(c.items())))
    if m:
        print("  milvus ef: " + "  ".join(f"ef{k}:{v[0]:.0f}/{v[1]:.3f}" for k, v in sorted(m.items())))
    for k, v in sorted(c.items()):
        rows.append((cw, "ceph", "M", k, v[0], v[1]))
    for k, v in sorted(m.items()):
        rows.append((cw, "milvus", "ef", k, v[0], v[1]))

print("\n" + "=" * 78)
print("iso-recall: QPS each system reaches while holding the recall bar")
print("=" * 78)
print(f"{'dataset':<10}{'recall':>8}{'ceph qps':>12}{'milvus qps':>12}{'milvus/ceph':>13}")
for cw, mw in PAIRS:
    c, m = ceph_curve(cw), milvus_curve(mw)
    if not c or not m:
        continue
    for bar in (0.90, 0.95, 0.99):
        qc, qm = qps_at_recall(c, bar), qps_at_recall(m, bar)
        f = lambda x: "  n/a" if x is None else f"{x:.0f}"
        ratio = f"{qm/qc:.1f}x" if (qc and qm) else "-"
        print(f"{cw:<10}{bar:>8.2f}{f(qc):>12}{f(qm):>12}{ratio:>13}")

if a.csv:
    with open(a.csv, "w") as fh:
        fh.write("dataset,system,knob_name,knob,qps,recall\n")
        for r in rows:
            fh.write(",".join(str(x) for x in r) + "\n")
    print(f"\ncsv: {a.csv}")
