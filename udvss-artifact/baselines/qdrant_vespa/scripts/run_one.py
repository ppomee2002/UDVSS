#!/usr/bin/env python3
"""One case of a co-run sweep: (engine, dataset, ef, C) -> one .row file.

Mirrors milvus-bench/scripts/run_one.py.  Fixed: NQ=1024 query vectors per
logical request, topk=10, L2, HNSW M=30 / efConstruction=360, 1 shard, 1 replica.

Per-engine differences are recorded as columns:

  unit_vectors   Qdrant 1024 (one native batch request) / Vespa 1 (one query
                 per HTTP request, bundled client-side)
  concurrency    in-flight units.  C is NOT a matched condition between engines
                 -- each arm tunes its own C to saturate its own eight cores,
                 exactly as the Ceph and Milvus arms each chose their own.
  ef_equivalent  Vespa has no ef; targetHits stays at 10 and the widening goes
                 into hnsw.exploreAdditionalHits, so ef_equivalent = 10 + E.

qps_vectors is the one throughput number that means the same thing everywhere.
Latency percentiles are per unit and are only comparable between engines with
the same unit_vectors.
"""
import argparse, importlib, multiprocessing as mp, os, sys, threading, time
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, "/home/dev_path/milvus-motivation/scripts")
import common as C
from lib.dataset import open_dataset, read_fvecs, read_ivecs

COLS = ["engine", "dataset", "ef", "ef_equivalent", "explore_additional", "nq",
        "unit_vectors", "batch_mode", "concurrency", "repeat", "waves", "queries",
        "units", "topk", "index_type", "index_M", "index_efConstruction", "metric",
        "num_shards", "replica_number", "completed_vectors", "failures", "first_error",
        "seconds", "qps_vectors", "unit_latency_us_avg", "unit_latency_us_p50",
        "unit_latency_us_p95", "unit_latency_us_p99", "per_vector_us_avg",
        "recall_at_10", "recall_scored_queries", "engine_cpu_cores", "client_cpu_cores",
        "storage_gb", "free_gb", "co_run", "peer_busy", "start_utc", "end_utc",
        "engine_version", "status",
        # appended last so rows written before time-bound runs still parse
        "min_seconds"]

# --- client workers ---------------------------------------------------------
#
# These live at module level and run in SEPARATE PROCESSES. One Python process
# cannot drive this benchmark: a single process was pinned
# at 1.22 of its 8 client cores by the GIL while Vespa's engine sat at 2.5 of 8,
# and QPS was flat from C=10 to C=80 with latency growing linearly -- a client
# ceiling, not an engine ceiling. Splitting the SAME total concurrency over two
# processes took nytimes ef=64 from 1666 to 2947 vec/s (1.77x) and pushed engine
# CPU from 2.50 to 4.32 cores. It hits Vespa hardest because Vespa issues one
# HTTP request per vector (unit_vectors=1) where Qdrant issues one per 1024.
#
# Layout is P processes x T threads with P*T = concurrency, so in-flight requests
# and the unit-to-worker assignment are exactly what the threaded version had.
_W = {}

def _init_worker(engine, dataset, ef, unit, score_until):
    global _W
    E = importlib.import_module(f"engine_{engine}")
    ds = open_dataset(dataset, C.DATASET_DIR)
    q = read_fvecs(ds.query_path)
    _W = dict(search=E.make_searcher(dataset, ef), q=q, gt=read_ivecs(ds.gt_path),
              unit=unit, nq_total=len(q), score_until=score_until)

def _ready(_):
    return len(_W)

def _slice_for(u):
    lo = (u * _W["unit"]) % _W["nq_total"]
    idx = np.arange(lo, lo + _W["unit"]) % _W["nq_total"]
    return idx, _W["q"][idx]

def _worker_units(spec):
    """Unit numbers for one worker: a fixed list, or (time-bound) w, w+C, w+2C, ...
    until the shared deadline passes."""
    if isinstance(spec, list):
        yield from spec
        return
    w, conc, deadline = spec
    u = w
    while time.time() < deadline:
        yield u
        u += conc

def _run_chunks(chunks):
    """One client process: its share of the C workers, as threads inside it."""
    search, gt, score_until = _W["search"], _W["gt"], _W["score_until"]
    lat, agg, lock = [], {"hits": 0, "scored": 0, "failures": 0, "first_error": ""}, threading.Lock()

    def work(us):
        local = []
        for u in _worker_units(us):
            idx, v = _slice_for(u)
            t0 = time.perf_counter()
            try:
                res = search(v)
            except Exception as exc:
                with lock:
                    agg["failures"] += 1
                    if not agg["first_error"]:
                        # newlines too, not just tabs: a multi-line gRPC error (Qdrant returns one
                        # on a server-side search timeout) split a FAILED row across 4
                        # lines of the TSV, which corrupts make_csv and the status check.
                        agg["first_error"] = " ".join(str(exc)[:200].split())
                continue
            local.append((time.perf_counter() - t0) * 1e6)
            if u < score_until:
                h = 0
                for j, ids in enumerate(res):
                    h += len(set(ids) & set(gt[idx[j]][:C.TOPK].tolist()))
                with lock:
                    agg["hits"] += h
                    agg["scored"] += len(res)
        with lock:
            lat.extend(local)

    ts = [threading.Thread(target=work, args=(us,)) for us in chunks]
    for t in ts: t.start()
    for t in ts: t.join()
    return lat, agg

def client_cpu_seconds():
    t = os.times()
    return t.user + t.system + t.children_user + t.children_system

def row_path(E, dataset, ef, c, rep, waves, out_dir=None, min_seconds=0):
    w = "" if waves == C.FINAL_WAVES else f"_w{waves}"
    if min_seconds > 0:
        w = f"_t{int(min_seconds)}"
    d = out_dir or f"{E.ROOT}/results/{dataset}"
    os.makedirs(d, exist_ok=True)
    return f"{d}/ef{ef}_nq{C.NQ}_c{c}{w}_r{rep}.row"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", required=True, choices=["qdrant", "vespa"])
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--ef", type=int, required=True)
    ap.add_argument("--concurrency", type=int, required=True)
    ap.add_argument("--repeat", default="1")
    ap.add_argument("--waves", type=int, default=C.FINAL_WAVES)
    ap.add_argument("--queries", type=int, default=None)
    ap.add_argument("--out-dir", default=None,
                    help="write the row here instead of <engine>/results/<dataset>")
    ap.add_argument("--client-procs", type=int, default=0,
                    help="client PROCESSES (0 = auto: min(C, $VB_CLIENT_PROCS or 8)). "
                         "One process is GIL-bound at ~1.2 cores and caps QPS.")
    ap.add_argument("--co-run", type=int, default=1,
                    help="1 if the peer engine is running the same phase; recorded")
    ap.add_argument("--min-seconds", type=float, default=0,
                    help="time-bound: every worker keeps issuing units until this many "
                         "seconds have passed (0 = count-bound, queries = C*NQ*waves)")
    a = ap.parse_args()

    E = importlib.import_module(f"engine_{a.engine}")
    unit = getattr(E, "UNIT_VECTORS", C.NQ)
    ds = open_dataset(a.dataset, C.DATASET_DIR)
    rp = row_path(E, a.dataset, a.ef, a.concurrency, a.repeat, a.waves, a.out_dir,
                  a.min_seconds)

    # The Ceph rule, on every arm: queries = C * NQ * waves.  Not specialised per
    # engine -- the measurement method has to be the one Ceph and Milvus used.
    queries = a.queries or a.concurrency * C.NQ * a.waves
    units = max(1, queries // unit)

    q = read_fvecs(ds.query_path)
    gt = read_ivecs(ds.gt_path)
    nq_total = len(q)
    search = E.make_searcher(a.dataset, a.ef)
    explore = getattr(search, "explore_additional", "NA")
    ef_equiv = a.ef if explore == "NA" else C.TOPK + explore

    def slice_for(u):
        lo = (u * unit) % nq_total
        idx = np.arange(lo, lo + unit) % nq_total
        return idx, q[idx]

    # warm-up: one unit per worker, discarded. PARALLEL_WARMUP=1 sends the C units at
    # once (same units, still discarded): at 1B one unit takes > 10 min, so the
    # sequential warm-up alone would take hours.
    if os.environ.get("PARALLEL_WARMUP") == "1":
        ws = [threading.Thread(target=lambda u=u: search(slice_for(u)[1]))
              for u in range(a.concurrency)]
        for t in ws: t.start()
        for t in ws: t.join()
    else:
        for u in range(a.concurrency):
            _, v = slice_for(u)
            search(v)

    score_until = (nq_total + unit - 1) // unit      # first pass over the query set

    # Heartbeat + peer sampling: a case that ran while the peer engine was idle
    # is not the same measurement as one that ran paired, so record it.
    stop_beat = threading.Event()
    def beater():
        while not stop_beat.is_set():
            C.beat(a.dataset, a.engine)
            stop_beat.wait(20)
    hb = threading.Thread(target=beater, daemon=True); hb.start()
    peer_at_start = C.peer_busy(a.dataset, a.engine)

    chunks = [list(range(w, units, a.concurrency)) for w in range(a.concurrency)]
    nproc = a.client_procs or min(a.concurrency, int(os.environ.get("VB_CLIENT_PROCS", 8)))
    nproc = max(1, min(nproc, a.concurrency))
    per_proc = [chunks[p::nproc] for p in range(nproc)]
    per_proc = [g for g in per_proc if g]

    ctx = mp.get_context("fork")
    pool = ctx.Pool(len(per_proc), initializer=_init_worker,
                    initargs=(a.engine, a.dataset, a.ef, unit, score_until))
    # Fork + per-child session setup must NOT land inside the timed window.
    pool.map(_ready, range(len(per_proc)))

    if a.min_seconds > 0:
        # one (worker, C, deadline) spec per worker; the deadline is set just before
        # the clock starts, so every worker shares it.
        deadline = time.time() + 2 + a.min_seconds
        specs = [(w, a.concurrency, deadline) for w in range(a.concurrency)]
        per_proc = [g for g in ([specs[k::nproc] for k in range(nproc)]) if g]
        time.sleep(max(0.0, deadline - a.min_seconds - time.time()))
    cpu0, e0 = client_cpu_seconds(), E.cpu_usec()
    start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    t0 = time.perf_counter()
    parts = pool.map(_run_chunks, per_proc)
    wall = time.perf_counter() - t0
    pool.close(); pool.join()      # reap children so os.times() counts their CPU

    lat, hits, scored, failures, first_error = [], 0, 0, 0, ""
    for pl, pa in parts:
        lat.extend(pl); hits += pa["hits"]; scored += pa["scored"]
        failures += pa["failures"]
        if not first_error:
            first_error = pa["first_error"]
    end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    e1, cpu1 = E.cpu_usec(), client_cpu_seconds()
    peer_at_end = C.peer_busy(a.dataset, a.engine)
    stop_beat.set()
    peer = {(True, True): "both", (True, False): "start_only",
            (False, True): "end_only", (False, False): "none"}[(peer_at_start, peer_at_end)]

    done_units = len(lat)
    if a.min_seconds > 0:
        queries, units = done_units * unit, done_units
    done_vec = done_units * unit
    p = lambda k: float(np.percentile(lat, k)) if lat else float("nan")
    row = {
        "engine": a.engine, "dataset": a.dataset, "ef": a.ef,
        "ef_equivalent": ef_equiv, "explore_additional": explore, "nq": C.NQ,
        "unit_vectors": unit, "batch_mode": getattr(E, "BATCH_MODE", "NA"),
        "concurrency": a.concurrency, "repeat": a.repeat, "waves": a.waves,
        "queries": queries, "units": units, "topk": C.TOPK, "index_type": "HNSW",
        "index_M": C.HNSW_M, "index_efConstruction": C.HNSW_EFC, "metric": C.METRIC,
        "num_shards": C.SHARDS, "replica_number": C.REPLICAS,
        "completed_vectors": done_vec, "failures": failures, "first_error": first_error,
        "seconds": round(wall, 3), "qps_vectors": round(done_vec / wall, 3),
        "unit_latency_us_avg": round(float(np.mean(lat)), 1) if lat else float("nan"),
        "unit_latency_us_p50": round(p(50), 1), "unit_latency_us_p95": round(p(95), 1),
        "unit_latency_us_p99": round(p(99), 1),
        "per_vector_us_avg": round(float(np.mean(lat)) / unit, 2) if lat else float("nan"),
        "recall_at_10": round(hits / (scored * C.TOPK), 6) if scored else float("nan"),
        "recall_scored_queries": scored,
        "engine_cpu_cores": round((e1 - e0) / 1e6 / wall, 3) if (e0 and e1) else "NA",
        "client_cpu_cores": round((cpu1 - cpu0) / wall, 3),
        "storage_gb": round(E.storage_gb(), 3), "free_gb": round(E.free_gb(), 2),
        "co_run": a.co_run, "peer_busy": peer,
        "start_utc": start, "end_utc": end, "engine_version": E.version(),
        "status": "OK" if failures == 0 else "FAILED",
        "min_seconds": a.min_seconds,
    }
    with open(rp, "w") as fh:
        fh.write("\t".join(str(row[k]) for k in COLS) + "\n")
    print(f"{a.engine} {a.dataset} ef={a.ef}(eq{ef_equiv}) C={a.concurrency} "
          f"rep={a.repeat} -> {row['status']} qps={row['qps_vectors']:.1f} "
          f"recall={row['recall_at_10']} p50={row['unit_latency_us_p50']/1000:.1f}ms "
          f"engine_cpu={row['engine_cpu_cores']} co_run={a.co_run} peer={peer} "
          f"failures={failures} {wall:.1f}s")
    print(f"  row={rp}")
    return 0 if failures == 0 else 1

if __name__ == "__main__":
    sys.exit(main())
