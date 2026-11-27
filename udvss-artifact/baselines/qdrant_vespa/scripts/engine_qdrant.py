"""Qdrant arm of the workload-generality study.

Index completion is NOT decided by indexed_vectors_count == points_count.
Qdrant documents both as approximate: the optimizer can report transient
duplicates or lag, and depending on configuration some vectors may legitimately
never enter an HNSW segment.  The completion condition here is, in order:

    1. collection status        == "green"
    2. optimizer_status         == "ok"
    3. exact Count API          == the dataset's base_count
    4. the HNSW config the server echoes back matches what was asked for
    5. (1)-(3) hold unchanged over several consecutive polls, i.e. the
       optimizer has actually stopped rather than being between passes

Only then does the barrier release and querying start.
"""
import os, sys, time
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, "/home/dev_path/milvus-motivation/scripts")
import common as C
from lib.dataset import open_dataset, read_fvecs
from qdrant_client import QdrantClient, models

NAME       = "qdrant"
URL        = os.environ.get("QB_URL", "http://127.0.0.1:6333")
GRPC_PORT  = int(os.environ.get("QB_GRPC_PORT", "6334"))
CPUSET     = os.environ.get("QB_CPUSET", "0-7")     # for host-side CPU accounting
ROOT       = "/home/dev_path/qdrant-bench"
UPSERT_CHUNK = 5_000
# mem48 memory-constrained arm (official disk-backed placement, same index/params):
# QB_VEC_ON_DISK=1 -> vectors mmap'd ("cold"); QB_HNSW_ON_DISK=1 -> graph too (last resort).
VEC_ON_DISK  = os.environ.get("QB_VEC_ON_DISK") == "1"
HNSW_ON_DISK = os.environ.get("QB_HNSW_ON_DISK") == "1"

SSH = ["ssh", "-o", "BatchMode=yes", "-p", "31234", "ubuntu@127.0.0.1"]

def collection(dataset):
    return f"wg_{dataset}"

# QB_TIMEOUT (s): client AND server-side search timeout. 600 was enough up to 100M;
# at 1B (110g cap, disk-bound) one 1024-vector batch alone takes > 600 s.
TIMEOUT = int(os.environ.get("QB_TIMEOUT", "600"))

def client():
    return QdrantClient(url=URL, grpc_port=GRPC_PORT, prefer_grpc=True, timeout=TIMEOUT)

# --- host-side accounting ---------------------------------------------------
import subprocess
def _host(cmd, timeout=60):
    r = subprocess.run(SSH + [cmd], capture_output=True, text=True, timeout=timeout)
    return r.stdout.strip()

PROC_MATCH = "qdrant"

_CG = None
def cgroup():
    """The engine container's cgroup.

    milvus-bench found its container by cpuset alone, which is wrong here: the
    Milvus standalone container is ALSO pinned to 0-7, so a cpuset-only match
    picked Milvus and reported its CPU as Qdrant's.  Matched on cpuset AND on a
    process inside the cgroup whose cmdline names this engine.
    """
    global _CG
    if _CG is None:
        _CG = _host(
            "for f in $(find /sys/fs/cgroup -maxdepth 4 -name cpuset.cpus.effective 2>/dev/null); do "
            f"  [ \"$(cat $f 2>/dev/null)\" = '{CPUSET}' ] || continue; "
            "  d=$(dirname $f); "
            "  for p in $(cat $d/cgroup.procs 2>/dev/null | head -20); do "
            f"    tr '\\0' ' ' < /proc/$p/cmdline 2>/dev/null | grep -qi '{PROC_MATCH}' && "
            "      { echo $d; break 2; }; "
            "  done; "
            "done")
    return _CG

def cpu_usec():
    cg = cgroup()
    if not cg:
        return None
    out = _host(f"awk '$1==\"usage_usec\"{{print $2}}' {cg}/cpu.stat 2>/dev/null")
    return int(out) if out else None

def storage_gb():
    out = _host("du -sk /home/ubuntu/qdrant-bench/volumes/qdrant 2>/dev/null | cut -f1")
    return int(out) / 1048576 if out else 0.0

def free_gb():
    out = _host("df -P /home/ubuntu | awk 'NR==2{print $4}'")
    return int(out) / 1048576 if out else float("nan")

def version():
    import urllib.request, json as _j
    try:
        with urllib.request.urlopen(f"{URL}/", timeout=10) as r:
            return _j.load(r).get("version", "unknown")
    except Exception:
        return "unknown"

# --- lifecycle --------------------------------------------------------------
def load(dataset, log=print):
    d = open_dataset(dataset, C.DATASET_DIR)
    c, name = client(), collection(dataset)
    log(f"{dataset}: {d.count} x {d.dim} L2 -> {name}")
    if c.collection_exists(name):
        log("  already exists, dropping first")
        c.delete_collection(name)

    c.create_collection(
        collection_name=name,
        vectors_config=models.VectorParams(
            size=d.dim, distance=models.Distance.EUCLID, on_disk=VEC_ON_DISK),
        hnsw_config=models.HnswConfigDiff(
            m=C.HNSW_M, ef_construct=C.HNSW_EFC, on_disk=HNSW_ON_DISK,
            # Explicit so no segment is silently served by brute force.  10 is the
            # server's minimum -- it rejects anything smaller with
            # "value 1 invalid, must be 10 or larger".
            full_scan_threshold=10),
        optimizers_config=models.OptimizersConfigDiff(
            # explicit, non-zero: 0 would DISABLE indexing in Qdrant
            indexing_threshold=1),
        shard_number=C.SHARDS,
        replication_factor=C.REPLICAS,
        on_disk_payload=False)

    # stream the base (100M = 38 GB would not fit beside the server otherwise)
    t0, n = time.time(), 0
    for i in range(0, d.count, UPSERT_CHUNK):
        ch = read_fvecs(d.base_path, i, min(UPSERT_CHUNK, d.count - i))
        c.upsert(collection_name=name, wait=False, points=models.Batch(
            ids=list(range(i, i + len(ch))), vectors=ch.tolist()))
        n += len(ch)
        if (i // UPSERT_CHUNK) % 40 == 0:
            log(f"  upserted {i + len(ch):>8}/{d.count}  {time.time()-t0:6.1f}s")
    assert n == d.count, f"{n} != {d.count}"
    t_feed = time.time() - t0
    log(f"  feed {t_feed:.1f}s")

    t0 = time.time()
    ok, info = wait_indexed(dataset, d.count, log=log)
    t_index = time.time() - t0
    if not ok:
        raise RuntimeError(f"{dataset}: Qdrant never reached a settled indexed state")
    log(f"  index settled {t_index:.1f}s  (m={C.HNSW_M} ef_construct={C.HNSW_EFC})")
    return dict(feed_seconds=round(t_feed, 1), index_seconds=round(t_index, 1), **info)

def wait_indexed(dataset, expect_count, stable_polls=4, poll=15,
                 timeout_s=int(os.environ.get("QB_INDEX_TIMEOUT", "14400")), log=print):
    """Green + optimizer ok + exact count, held over consecutive polls."""
    c, name = client(), collection(dataset)
    t0, streak = time.time(), 0
    while time.time() - t0 < timeout_s:
        ci = c.get_collection(name)
        status = str(getattr(ci, "status", "")).split(".")[-1].lower()
        opt = str(getattr(ci, "optimizer_status", "")).split(".")[-1].lower()
        exact = c.count(name, exact=True).count
        hp = ci.config.hnsw_config
        cfg_ok = (hp.m == C.HNSW_M and hp.ef_construct == C.HNSW_EFC)
        good = (status == "green" and opt == "ok" and exact == expect_count and cfg_ok)
        streak = streak + 1 if good else 0
        log(f"  +{int(time.time()-t0):5d}s status={status} optimizer={opt} "
            f"exact_count={exact}/{expect_count} hnsw(m={hp.m},efc={hp.ef_construct}) "
            f"streak={streak}/{stable_polls}")
        if streak >= stable_polls:
            return True, dict(status=status, optimizer_status=opt, exact_count=int(exact),
                              hnsw_m=int(hp.m), hnsw_ef_construct=int(hp.ef_construct),
                              # recorded, never used as the completion test
                              reported_points=int(ci.points_count or -1),
                              reported_indexed=int(ci.indexed_vectors_count or -1),
                              segments=int(ci.segments_count or -1))
        time.sleep(poll)
    return False, {}

def drop(dataset, log=print):
    c, name = client(), collection(dataset)
    if c.collection_exists(name):
        c.delete_collection(name)
        log(f"dropped {name}")
    for _ in range(40):
        time.sleep(15)
        s = storage_gb()
        log(f"  storage={s:.3f}G free={free_gb():.1f}G")
        if not c.collection_exists(name):
            return True
    return True

# --- query ------------------------------------------------------------------
def make_searcher(dataset, ef):
    c, name = client(), collection(dataset)
    params = models.SearchParams(hnsw_ef=ef, exact=False)
    def search(vecs):
        """vecs: (NQ, dim) float32 -> list of NQ id-lists.  One API call."""
        reqs = [models.QueryRequest(query=v, limit=C.TOPK, params=params,
                                    with_payload=False, with_vector=False)
                for v in vecs.tolist()]
        # Server-side timeout, not the client's. At C=160 a 1024-vector batch
        # queues behind 159 others and Qdrant aborted it with
        #   "Timeout error: Operation 'Search' timed out after 42s"
        # (74 failures on nytimes ef=128 C=160). The client was
        # already at timeout=600; this is the other half.
        res = c.query_batch_points(collection_name=name, requests=reqs, timeout=TIMEOUT)
        return [[p.id for p in r.points] for r in res]
    return search

# Qdrant takes all NQ queries in one request, exactly like Milvus's nq=1024,
# so its request latency is directly comparable with the Ceph/Milvus B=1024 column.
BATCH_MODE = "native_batch_1024"

UNIT_VECTORS = C.NQ      # one native 1024-vector batch request
C_LADDER     = C.C_LADDER
COARSE_C     = C.COARSE_C
