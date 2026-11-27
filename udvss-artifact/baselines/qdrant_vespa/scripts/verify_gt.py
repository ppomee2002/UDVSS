#!/usr/bin/env python3
"""Preflight: is each dataset's shipped ground truth really L2 top-10?

Brute-forces a sample of queries against the full base and compares the ids to
the .ivecs file.  Runs once, before anything is
fed to any engine.

Reads ~5.5 GB sequentially across all seven datasets, so do not run it while a
benchmark is being measured.

    verify_gt.py                      # all seven, 5 queries each
    verify_gt.py --datasets sift1m --queries 20
"""
import argparse, json, os, sys, time
import numpy as np
sys.path.insert(0, "/home/dev_path/milvus-motivation/scripts")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib.dataset import open_dataset, read_fvecs, read_ivecs, _probe_fvecs
import common as C

CHUNK = 50_000

def check(ds_name, n_queries, rng):
    d = open_dataset(ds_name, C.DATASET_DIR)
    dim, n_base = _probe_fvecs(d.base_path)
    q = read_fvecs(d.query_path)
    gt = read_ivecs(d.gt_path)
    pick = rng.choice(len(q), size=min(n_queries, len(q)), replace=False)
    qv = np.ascontiguousarray(q[pick].astype(np.float32))
    qsq = (qv * qv).sum(1)

    best_d = np.full((len(pick), C.TOPK), np.inf, dtype=np.float64)
    best_i = np.full((len(pick), C.TOPK), -1, dtype=np.int64)
    t0 = time.time()
    for off in range(0, n_base, CHUNK):
        blk = read_fvecs(d.base_path, off, CHUNK).astype(np.float32)
        # squared L2; the ranking is identical to L2 and avoids a sqrt
        dist = qsq[:, None] + (blk * blk).sum(1)[None, :] - 2.0 * (qv @ blk.T)
        k = min(C.TOPK, dist.shape[1])
        part = np.argpartition(dist, k - 1, axis=1)[:, :k]
        cand_d = np.take_along_axis(dist, part, axis=1)
        cand_i = part + off
        allall_d = np.concatenate([best_d, cand_d], axis=1)
        allall_i = np.concatenate([best_i, cand_i], axis=1)
        order = np.argsort(allall_d, axis=1)[:, :C.TOPK]
        best_d = np.take_along_axis(allall_d, order, axis=1)
        best_i = np.take_along_axis(allall_i, order, axis=1)

    overlaps, exact = [], 0
    for j, qi in enumerate(pick):
        mine = set(best_i[j].tolist())
        theirs = set(gt[qi][:C.TOPK].tolist())
        ov = len(mine & theirs) / C.TOPK
        overlaps.append(ov)
        exact += (ov == 1.0)
    mean = float(np.mean(overlaps))
    verdict = "OK" if mean >= 0.98 else ("SUSPECT" if mean >= 0.8 else "MISMATCH")
    print(f"{ds_name:<12} dim={dim:<4} base={n_base:<8} "
          f"queries={len(pick)} mean_top10_overlap={mean:.4f} "
          f"exact={exact}/{len(pick)} {time.time()-t0:6.1f}s  -> {verdict}", flush=True)
    return dict(dataset=ds_name, dim=int(dim), base_count=int(n_base),
                sampled=len(pick), mean_overlap=mean, exact=int(exact),
                verdict=verdict, meta_metric=d.metric,
                meta=d.meta.get("distance_metric"),
                source_metric=d.meta.get("source_metric"),
                normalized=d.meta.get("normalized"))

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--datasets", default=" ".join(C.DATASETS))
    ap.add_argument("--queries", type=int, default=5)
    ap.add_argument("--seed", type=int, default=1315423911)
    ap.add_argument("--out", default="/home/dev_path/corun/gt_verification.json")
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    print(f"{'dataset':<12} {'':<4}     {'':<8}     brute-force L2 top-{C.TOPK} vs shipped GT\n")
    rows = [check(n, a.queries, rng) for n in a.datasets.split()]
    json.dump(rows, open(a.out, "w"), indent=2)
    bad = [r for r in rows if r["verdict"] != "OK"]
    print(f"\n-> {a.out}")
    if bad:
        print("verification failed: " + ", ".join(f"{r['dataset']}({r['verdict']} {r['mean_overlap']:.3f})"
                                       for r in bad), file=sys.stderr)
    sys.exit(1 if bad else 0)
