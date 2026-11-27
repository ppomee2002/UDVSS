"""Shared config + phase barrier for the Qdrant / Vespa co-run.

Conditions mirror milvus-bench/scripts/bench_env.py, which in turn mirrors
experiments/workload-bench.  Settings that differ between engines are
recorded in each row.
"""
import json, os, sys, time

sys.path.insert(0, "/home/dev_path/milvus-motivation/scripts")

DATASET_DIR = "/home/dev_path/datasets"
STATE_DIR   = "/home/dev_path/corun/state"

# --- fixed, identical to the Ceph and Milvus arms -------------------------
NQ      = 1024          # query vectors per logical request (Ceph B=1024)
TOPK    = 10
METRIC  = "L2"          # every dataset is euclidean; verified by verify_gt.py
HNSW_M  = 30            # Milvus server default, pinned explicitly
HNSW_EFC = 360
SHARDS   = 1
REPLICAS = 1

# --- variables -------------------------------------------------------------
# gist1m last: it is the largest on disk, and the two engines hold one dataset
# each at the same time.
DATASETS  = ["nytimes", "deep1m", "msspacev1m", "glove100", "sift1m", "cohere1m", "gist1m"]
# Extended to 120/160. With the GIL-bound client fixed, Vespa's
# arg-max landed on 80 -- the old ladder's maximum -- for all 7 datasets, and 5 of
# the 14 (dataset x ef) points were still climbing there (NOT-PLATEAUED). Qdrant
# plateaued inside the old ladder (0 flags, winners scattered over 10..80), so
# stopping at 80 would compare Vespa before saturation against Qdrant at it.
C_LADDER  = [10, 20, 40, 60, 80, 120, 160]
EF_TUNING = [64, 128]
EF_CURVE  = [10, 16, 32, 64, 128, 256, 512, 1024]
# 160 joins the coarse probe so the top of the ladder is actually reached: the
# refinement step only tries the winner's immediate neighbours, so with a coarse
# set ending at 80 the run could never see 160.
COARSE_C  = [10, 40, 80, 160]   # then the ladder neighbours of the winner
SEARCH_WAVES = 2                # C search and ef curve
FINAL_WAVES  = 4                # finals, = the Ceph rule ceil(C*B*4/query_limit)
REPEATS      = 3

def queries_for(c, waves):
    return c * NQ * waves

# ---------------------------------------------------------------------------
# Phase barrier
#
# Feeding + HNSW build saturates memory bandwidth and the NVMe, so a query
# measured on one engine while the other is still indexing is not a
# measurement.  Both sweeps therefore step through
#
#     load+index -> BARRIER -> query -> BARRIER -> drop -> BARRIER -> next
#
# The barrier is a directory of sentinel files, so either side can be started,
# killed and restarted without a daemon.  --solo skips it entirely.
# ---------------------------------------------------------------------------
PEERS = ("qdrant", "vespa")

def _p(dataset, phase, engine):
    return os.path.join(STATE_DIR, dataset, f"{engine}.{phase}")

def arrive(dataset, phase, engine, info=None):
    d = os.path.join(STATE_DIR, dataset)
    os.makedirs(d, exist_ok=True)
    with open(_p(dataset, phase, engine), "w") as fh:
        json.dump(dict(utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       engine=engine, phase=phase, dataset=dataset, info=info or {}), fh)

def wait(dataset, phase, engine, timeout_s=14400, solo=False, poll=15):
    """Signal arrival at `phase`, then block until the peer arrives too."""
    arrive(dataset, phase, engine)
    if solo:
        return True
    peer = [p for p in PEERS if p != engine][0]
    t0 = time.time()
    last = -1
    while time.time() - t0 < timeout_s:
        if os.path.exists(_p(dataset, phase, peer)):
            print(f"  [barrier] {dataset}/{phase}: {peer} arrived, continue", flush=True)
            return True
        waited = int(time.time() - t0)
        if waited // 60 != last:
            last = waited // 60
            print(f"  [barrier] {dataset}/{phase}: {peer} waiting {waited}s", flush=True)
        time.sleep(poll)
    print(f"  [barrier] TIMEOUT {timeout_s}s waiting for {peer} at {dataset}/{phase}",
          file=sys.stderr, flush=True)
    return False

def clear(dataset):
    d = os.path.join(STATE_DIR, dataset)
    if os.path.isdir(d):
        for f in os.listdir(d):
            os.unlink(os.path.join(d, f))

# ---------------------------------------------------------------------------
# Heartbeat -- makes co-run contamination auditable per case.
#
# The two sweeps meet at a barrier before querying, but they do not finish their
# query phases at the same moment, so the slower engine's last cases run on a
# quieter machine than its first ones.  Each case
# records whether the peer was actually busy while it ran.
# ---------------------------------------------------------------------------
def beat(dataset, engine):
    d = os.path.join(STATE_DIR, dataset)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{engine}.beat"), "w") as fh:
        fh.write(str(time.time()))

def peer_busy(dataset, engine, stale_s=90):
    peer = [p for p in PEERS if p != engine][0]
    f = os.path.join(STATE_DIR, dataset, f"{peer}.beat")
    try:
        return (time.time() - os.path.getmtime(f)) < stale_s
    except OSError:
        return False
