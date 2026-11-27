#!/usr/bin/env python3
"""Collect one engine's .row files into CSVs."""
import argparse, csv, glob, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C
from run_one import COLS
I = {c: i for i, c in enumerate(COLS)}
KNOB = {"qdrant": "hnsw_ef", "vespa": "exploreAdditionalHits(+targetHits=10)"}

ap = argparse.ArgumentParser()
ap.add_argument("--engines", default="qdrant")
ap.add_argument("--outdir", default="/home/dev_path/corun/final")
a = ap.parse_args()
os.makedirs(a.outdir, exist_ok=True)
engines = a.engines.split()

rows = []
for e in engines:
    root = f"/home/dev_path/{e}-bench/results"
    for ds in C.DATASETS:
        for p in sorted(glob.glob(f"{root}/{ds}/*.row")):
            f = open(p).read().rstrip("\n").split("\t")
            if len(f) < len(COLS) - 1:
                print(f"  skip short row: {p}"); continue
            f += [""] * (len(COLS) - len(f))
            rows.append((e, ds, os.path.basename(p), f))

raw = f"{a.outdir}/raw_{'_'.join(engines)}.csv"
with open(raw, "w", newline="") as fh:
    w = csv.writer(fh); w.writerow(["engine", "dataset", "row_file"] + COLS)
    for e, ds, name, f in rows:
        w.writerow([e, ds, name] + f)

# per (dataset, engine, knob): the row at that dataset's CHOSEN curve C.
#
# Taking the max-QPS row over every C measured looks like the same thing but is
# not, and it broke once the Vespa ladder was extended: results/ then held curve
# rows at both the old C=80 and the new C=160, and 26 of 56 knob points came from
# a C that was not the chosen one. A curve whose points sit at different
# concurrencies is not a recall-QPS trade-off curve for one operating point, and
# an engine that happens to have more C values measured gets more chances at a
# maximum than one that does not.
#
# chosen_c.tsv is written by run_sweep after the arg-max search, one per dataset.
# Fall back to the old behaviour only when it is absent.
def curve_c(root, ds):
    p = f"{root}/{ds}_chosen_c.tsv"
    if not os.path.exists(p):
        return None
    for ln in open(p).read().split("\n"):
        if ln.startswith("curve\t"):
            return int(ln.split("\t")[1])
    return None

CURVE = {}
best = {}
for e, ds, name, f in rows:
    if f[I["status"]] != "OK":
        continue
    cc = CURVE.setdefault((e, ds), curve_c(f"/home/dev_path/{e}-bench/results", ds))
    if cc is not None and int(f[I["concurrency"]]) != cc:
        continue
    k = (ds, e, int(f[I["ef"]]))
    if k not in best or float(f[I["qps_vectors"]]) > float(best[k][1][I["qps_vectors"]]):
        best[k] = (name, f)
missing = [k for k, v in CURVE.items() if v is None]
if missing:
    print(f"  !! no chosen_c.tsv for {missing} -- those fall back to max-QPS over all C")

final = f"{a.outdir}/final_argmax_c_{'_'.join(engines)}.csv"
with open(final, "w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["dataset", "engine", "knob_name", "knob", "ef_equivalent", "chosen_c",
                "waves", "repeat", "queries", "qps_vectors", "recall_at_10",
                "unit_vectors", "unit_latency_us_p50", "unit_latency_us_p95",
                "unit_latency_us_p99", "engine_cpu_cores", "client_cpu_cores",
                "co_run", "peer_busy", "row_file"])
    for (ds, e, ef), (name, f) in sorted(best.items(), key=lambda x: (x[0][0], x[0][1], x[0][2])):
        w.writerow([ds, e, KNOB[e], ef, f[I["ef_equivalent"]], f[I["concurrency"]],
                    f[I["waves"]], f[I["repeat"]], f[I["queries"]], f[I["qps_vectors"]],
                    f[I["recall_at_10"]], f[I["unit_vectors"]], f[I["unit_latency_us_p50"]],
                    f[I["unit_latency_us_p95"]], f[I["unit_latency_us_p99"]],
                    f[I["engine_cpu_cores"]], f[I["client_cpu_cores"]],
                    f[I["co_run"]], f[I["peer_busy"]], name])

comp = f"{a.outdir}/comparison_{'_'.join(engines)}.csv"
with open(comp, "w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["dataset", "system", "knob_name", "knob", "qps", "recall",
                "chosen_c", "unit_vectors", "latency_p50_us"])
    for (ds, e, ef), (name, f) in sorted(best.items(), key=lambda x: (x[0][0], x[0][1], x[0][2])):
        w.writerow([ds, e, KNOB[e], ef, f[I["qps_vectors"]], f[I["recall_at_10"]],
                    f[I["concurrency"]], f[I["unit_vectors"]], f[I["unit_latency_us_p50"]]])

print(f"rows={len(rows)}  argmax={len(best)}")
for p in (raw, final, comp):
    print(" ", p)
