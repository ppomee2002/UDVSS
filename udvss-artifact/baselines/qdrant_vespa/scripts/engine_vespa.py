"""Vespa arm of the workload-generality study.

Two differences from the other engines are recorded in every row:

  * query-time exploration.  Vespa has no `ef`.  The nearestNeighbor operator
    takes {targetHits:K, hnsw.exploreAdditionalHits:E}, and the search widens to
    roughly K+E.  The sweep holds targetHits at topk and moves E, recording
    `explore_additional` and the derived `ef_equivalent = topk + E`.  The build
    side does map cleanly: max-links-per-node = M and
    neighbors-to-explore-at-insert = efConstruction.

  * request shape.  Vespa serves one query per HTTP request, so there is no
    nq=1024 request.  A "logical request" here is a client-side bundle of NQ
    queries and its latency is the bundle's wall time, which is NOT the same
    quantity as the B=1024 request latency of Ceph / Milvus / Qdrant.  It goes
    in its own column; only qps_vectors is directly comparable.
"""
import io, json, os, subprocess, sys, time, zipfile
import urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, "/home/dev_path/milvus-motivation/scripts")
import common as C
from lib.dataset import open_dataset, read_fvecs

NAME      = "vespa"
ENDPOINT  = os.environ.get("VB_ENDPOINT", "http://127.0.0.1:8080")
CONFIG    = os.environ.get("VB_CONFIG",   "http://127.0.0.1:19071")
CPUSET    = os.environ.get("VB_CPUSET",   "12-19")
ROOT      = "/home/dev_path/vespa-bench"
NAMESPACE = "wg"
SCHEMA    = "vec"
FEED_THREADS = int(os.environ.get("VB_FEED_THREADS", "16"))
DISK_LIMIT = os.environ.get("VB_DISK_LIMIT", "0.90")
MEM_LIMIT  = os.environ.get("VB_MEM_LIMIT", "0.85")
# VB_PAGED=1: vectors as a paged (mmap) attribute, HNSW graph stays in memory --
# the memory-capped (48G) 100M arm. Default off = the original in-memory config.
PAGED = "\n      attribute: paged" if os.environ.get("VB_PAGED") == "1" else ""

SSH = ["ssh", "-o", "BatchMode=yes", "-p", "31234", "ubuntu@127.0.0.1"]

BATCH_MODE = "client_side_bundle_1024"   # NOT a native batch API

def _host(cmd, timeout=60):
    r = subprocess.run(SSH + [cmd], capture_output=True, text=True, timeout=timeout)
    return r.stdout.strip()

PROC_MATCH = "vespa"

_CG = None
def cgroup():
    """Matched on cpuset AND a process naming this engine -- a cpuset-only match
    is ambiguous whenever another container shares the same pinning."""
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
    out = _host("du -sk /home/ubuntu/vespa-bench/volumes/vespa 2>/dev/null | cut -f1")
    return int(out) / 1048576 if out else 0.0

def free_gb():
    out = _host("df -P /home/ubuntu | awk 'NR==2{print $4}'")
    return int(out) / 1048576 if out else float("nan")

def version():
    try:
        return _post_json(f"{ENDPOINT}/state/v1/version", None, method="GET").get("version", "unknown")
    except Exception:
        return "unknown"

# --- HTTP -------------------------------------------------------------------
# One HTTP request per query means connection setup is on the measured path.
# urllib opens a fresh TCP connection every call, which at C=512 makes the
# CLIENT the bottleneck and the row a measurement of Python, not of Vespa.
# Each worker thread gets its own keep-alive session with a large pool.
import threading as _th
import requests as _rq

_local = _th.local()

def _session():
    s = getattr(_local, "s", None)
    if s is None:
        s = _rq.Session()
        ad = _rq.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=4,
                                      max_retries=0, pool_block=False)
        s.mount("http://", ad)
        s.headers.update({"Content-Type": "application/json",
                          "Connection": "keep-alive"})
        _local.s = s
    return s

def _post_json(url, body, method="POST", timeout=600):
    s = _session()
    if method == "GET":
        r = s.get(url, timeout=timeout)
    elif method == "DELETE":
        r = s.delete(url, timeout=timeout)
    else:
        r = s.post(url, data=json.dumps(body).encode() if body is not None else None,
                   timeout=timeout)
    r.raise_for_status()
    return r.json() if r.content else {}

# --- application package ----------------------------------------------------
SERVICES = """<?xml version="1.0" encoding="utf-8" ?>
<services version="1.0">
  <container id="default" version="1.0">
    <document-api/>
    <search/>
    <nodes><node hostalias="node1"/></nodes>
  </container>
  <content id="vecs" version="1.0">
    <redundancy>{redundancy}</redundancy>
    <!-- The host filesystem is ~85% full.  Vespa's default disk resource limit
         is 0.75, which would put the content node straight into "feed blocked"
         and the feed would fail with no obvious cause.  Raised here. -->
    <tuning>
      <resource-limits>
        <disk>{disk_limit}</disk>
        <memory>{mem_limit}</memory>
      </resource-limits>
    </tuning>
    <documents><document type="{schema}" mode="index"/></documents>
    <nodes><node hostalias="node1" distribution-key="0"/></nodes>
  </content>
</services>
"""

SCHEMA_SD = """schema {schema} {{
  document {schema} {{
    field doc_id type int {{
      indexing: attribute | summary
    }}
    field vector type tensor<float>(x[{dim}]) {{
      indexing: attribute | index
      attribute {{ distance-metric: euclidean }}{paged}
      index {{
        hnsw {{
          max-links-per-node: {m}
          neighbors-to-explore-at-insert: {efc}
        }}
      }}
    }}
  }}
  rank-profile ann {{
    inputs {{ query(qvec) tensor<float>(x[{dim}]) }}
    first-phase {{ expression: closeness(field, vector) }}
  }}
}}
"""

# The host named here must be the content/container node's real hostname, which
# the compose file pins to vb-vespa so the config server accepts itself.
HOSTNAME = os.environ.get("VB_HOSTNAME", "vb-vespa")
HOSTS = """<?xml version="1.0" encoding="utf-8" ?>
<hosts>
  <host name="{host}"><alias>node1</alias></host>
</hosts>
"""

# Every dataset has a different dimension, so each redeploy changes
# `vector` from tensor<float>(x[d1]) to x[d2].  Vespa refuses that by default
# ("Field type changes: ... To allow this add <allow until=...>"), which would
# have failed on the SECOND dataset of every sweep.  The old documents are
# always dropped before the redeploy, so there is nothing to preserve.
# `until` must be within 30 days, so it is computed rather than hard-coded.
VALIDATION_OVERRIDES = """<?xml version="1.0" encoding="utf-8" ?>
<validation-overrides>
  <allow until="{until}">field-type-change</allow>
  <allow until="{until}">indexing-change</allow>
  <allow until="{until}">paged-setting-removal</allow>
</validation-overrides>
"""

def _package(dim):
    import datetime
    until = (datetime.date.today() + datetime.timedelta(days=25)).isoformat()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("services.xml", SERVICES.format(redundancy=C.REPLICAS, schema=SCHEMA,
                                        disk_limit=DISK_LIMIT, mem_limit=MEM_LIMIT))
        z.writestr("hosts.xml", HOSTS.format(host=HOSTNAME))
        z.writestr("validation-overrides.xml", VALIDATION_OVERRIDES.format(until=until))
        z.writestr(f"schemas/{SCHEMA}.sd",
                   SCHEMA_SD.format(schema=SCHEMA, dim=dim, m=C.HNSW_M, efc=C.HNSW_EFC,
                                    paged=PAGED))
    return buf.getvalue()

def deploy(dim, log=print, timeout_s=900):
    """Deploy the dim-specific package and wait until the container serves."""
    pkg = _package(dim)
    os.makedirs(f"{ROOT}/app", exist_ok=True)
    open(f"{ROOT}/app/last_package_dim{dim}.zip", "wb").write(pkg)
    req = urllib.request.Request(
        f"{CONFIG}/application/v2/tenant/default/prepareandactivate",
        data=pkg, method="POST", headers={"Content-Type": "application/zip"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as r:
            out = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        # The body carries the actual reason; the bare "HTTP Error 400" does not.
        raise RuntimeError(f"deploy failed HTTP {e.code}: {e.read().decode()[:600]}") from None
    log(f"  deployed dim={dim} m={C.HNSW_M} efc={C.HNSW_EFC}: "
        f"{out.get('message', json.dumps(out))[:160]}")
    t0 = time.time()
    ready = False
    while time.time() - t0 < timeout_s:
        try:
            _post_json(f"{ENDPOINT}/ApplicationStatus", None, method="GET", timeout=10)
            log(f"  container ready after {int(time.time()-t0)}s")
            ready = True
            break
        except Exception:
            time.sleep(5)
    if not ready:
        raise RuntimeError("Vespa container did not become ready")

    # ApplicationStatus is NOT the test. prepareandactivate returning 200 means the
    # session is activated, not that the new schema has propagated to the
    # container; the OLD application keeps serving until it has, so
    # ApplicationStatus answers 200 throughout the window. Feeding into that
    # window is what produced 10,439 HTTP 400s over the first ~10s of deep1m
    # (96-dim documents arriving at a still-active 256-dim schema) and aborted
    # the sweep after one dataset.
    #
    # The decisive test is a write in the NEW dimension: if the container accepts
    # it, the new schema is live.
    t1 = time.time()
    while time.time() - t1 < timeout_s:
        if _canary_ok(dim):
            log(f"  schema dim={dim} live after {int(time.time()-t1)}s (canary write accepted)")
            time.sleep(3)          # let the canary's delete become visible before
            return out             # the caller uses totalCount as a completion test
        time.sleep(2)
    raise RuntimeError(f"new schema (dim={dim}) never became active")


# doc_id is `int` (32-bit) and real ids run to ~1.2M, so this cannot collide.
CANARY_ID = 2_000_000_000

def _canary_ok(dim, timeout=10):
    """Write one document of the new dimension, then delete it.

    Returns True only if the write was accepted, i.e. the active schema really is
    `dim` wide. A 400 here is the same 400 the feed would get.
    """
    url = f"{ENDPOINT}/document/v1/{NAMESPACE}/{SCHEMA}/docid/{CANARY_ID}"
    try:
        _post_json(url, {"fields": {"doc_id": CANARY_ID,
                                    "vector": {"values": [0.0] * dim}}},
                   method="POST", timeout=timeout)
    except Exception:
        return False
    for _ in range(5):
        try:
            _post_json(url, None, method="DELETE", timeout=timeout)
            return True
        except Exception:
            time.sleep(1)
    # The schema is live either way; a surviving canary would corrupt the
    # totalCount completion test, so say so loudly rather than continue.
    raise RuntimeError("canary document could not be deleted -- totalCount is now off by one")

# --- lifecycle --------------------------------------------------------------
def _put(i, vec):
    url = f"{ENDPOINT}/document/v1/{NAMESPACE}/{SCHEMA}/docid/{i}"
    body = {"fields": {"doc_id": int(i), "vector": {"values": vec}}}
    for attempt in range(5):
        try:
            _post_json(url, body, method="POST", timeout=120)
            return None
        except _rq.HTTPError as e:
            code = e.response.status_code if e.response is not None else 0
            if code in (429, 503) and attempt < 4:
                time.sleep(0.5 * (attempt + 1)); continue
            return f"{i}: {e}"
        except Exception as e:
            if attempt < 4:
                time.sleep(0.5 * (attempt + 1)); continue
            return f"{i}: {e}"

def load(dataset, log=print):
    d = open_dataset(dataset, C.DATASET_DIR)
    log(f"{dataset}: {d.count} x {d.dim} euclidean -> {SCHEMA}")
    # Wipe BEFORE the redeploy: the leftovers must be removed while the schema
    # still matches them, and a non-empty index makes totalCount meaningless as
    # a completion test.
    n0 = _total_count()
    if n0 != 0:
        log(f"  index holds {n0} documents from a previous dataset -- wiping first")
        if not wipe(log=log):
            raise RuntimeError(f"{dataset}: could not empty the index before feeding")
    deploy(d.dim, log=log)
    # stream the base (100M = 38 GB would not fit beside the server otherwise)
    t0, errs = time.time(), 0
    with ThreadPoolExecutor(max_workers=FEED_THREADS) as ex:
        CH = 20_000
        for off in range(0, d.count, CH):
            blk = read_fvecs(d.base_path, off, min(CH, d.count - off)).tolist()
            for e in ex.map(lambda t: _put(t[0], t[1]),
                            ((off + j, blk[j]) for j in range(len(blk)))):
                if e:
                    errs += 1
                    if errs <= 3:
                        log(f"  feed error: {e}")
            log(f"  fed {off + len(blk):>8}/{d.count}  {time.time()-t0:6.1f}s errors={errs}")
    t_feed = time.time() - t0
    log(f"  feed {t_feed:.1f}s errors={errs}")
    if errs:
        raise RuntimeError(f"{dataset}: {errs} feed errors")

    t0 = time.time()
    ok, info = wait_indexed(dataset, d.count, log=log)
    t_index = time.time() - t0
    if not ok:
        raise RuntimeError(f"{dataset}: Vespa document count never settled")
    log(f"  searchable+settled {t_index:.1f}s")
    return dict(feed_seconds=round(t_feed, 1), index_seconds=round(t_index, 1),
                dim=d.dim, **info)

def _total_count():
    body = {"yql": f"select * from {SCHEMA} where true", "hits": 0,
            "ranking.profile": "unranked", "timeout": "30s"}
    r = _post_json(f"{ENDPOINT}/search/", body, timeout=120)
    return int(r.get("root", {}).get("fields", {}).get("totalCount", -1))

def wait_indexed(dataset, expect_count, stable_polls=4, poll=15,
                 timeout_s=int(os.environ.get("VB_INDEX_TIMEOUT", "14400")), log=print):
    """Every fed document searchable, and the count unchanged over several polls.

    Vespa builds HNSW inline during feed, so there is no separate build to wait
    on -- what has to settle is visibility and the background flush.
    """
    t0, streak, last = time.time(), 0, None
    while time.time() - t0 < timeout_s:
        n = _total_count()
        good = (n == expect_count and n == last)
        streak = streak + 1 if good else 0
        log(f"  +{int(time.time()-t0):5d}s totalCount={n}/{expect_count} "
            f"streak={streak}/{stable_polls}")
        last = n
        if streak >= stable_polls:
            return True, dict(total_count=n, hnsw_max_links=C.HNSW_M,
                              hnsw_neighbors_to_explore_at_insert=C.HNSW_EFC)
        time.sleep(poll)
    return False, {}

def wipe(log=print, timeout_s=3600):
    """Delete every document.

    Vespa deletes documents in chunks; follow the continuation tokens until
    deletion completes.
    """
    base = f"{ENDPOINT}/document/v1/{NAMESPACE}/{SCHEMA}/docid?selection=true&cluster=vecs"
    cont, rounds, t0 = None, 0, time.time()
    while time.time() - t0 < timeout_s:
        url = base + (f"&continuation={cont}" if cont else "")
        try:
            r = _post_json(url, None, method="DELETE", timeout=600)
        except Exception as e:
            log(f"  delete chunk failed: {e}")
            time.sleep(5)
            continue
        rounds += 1
        cont = r.get("continuation")
        log(f"  delete round {rounds}: documentCount={r.get('documentCount')} "
            f"continuation={'yes' if cont else 'no'}")
        if not cont:
            break
    for _ in range(40):
        n = _total_count()
        if n == 0:
            log(f"  wiped clean after {rounds} rounds")
            return True
        log(f"  waiting for visibility: totalCount={n}")
        time.sleep(15)
    log(f"  FAILED to wipe: totalCount still {_total_count()}")
    return False

def drop(dataset, log=print):
    ok = wipe(log=log)
    log(f"  storage={storage_gb():.3f}G free={free_gb():.1f}G")
    return ok

# --- query ------------------------------------------------------------------
def make_searcher(dataset, ef):
    """targetHits stays at topk; the widening goes into exploreAdditionalHits."""
    explore = max(0, ef - C.TOPK)
    yql = (f"select doc_id from {SCHEMA} where "
           f"{{targetHits:{C.TOPK}, hnsw.exploreAdditionalHits:{explore}}}"
           f"nearestNeighbor(vector, qvec)")
    def one(v):
        body = {"yql": yql, "input.query(qvec)": {"values": v},
                "ranking.profile": "ann", "hits": C.TOPK, "timeout": "60s"}
        r = _post_json(f"{ENDPOINT}/search/", body, timeout=120)
        return [h["fields"]["doc_id"] for h in r.get("root", {}).get("children", [])]
    def search(vecs):
        """A client-side bundle of NQ single-query requests."""
        return [one(v) for v in vecs.tolist()]
    search.explore_additional = explore
    return search

UNIT_VECTORS = 1         # one query per HTTP request; bundled client-side
# Same C ladder and same query-count rule as the Ceph and Milvus arms.  C means
# in-flight REQUESTS on every arm, which is the quantity those arms swept; that a
# Vespa request carries 1 vector and a Ceph/Milvus/Qdrant request carries 1024 is
# recorded in unit_vectors rather than papered over with a different ladder.
# Each arm still picks its own C by arg-max QPS, exactly as Ceph and Milvus did.
C_LADDER     = C.C_LADDER
COARSE_C     = C.COARSE_C
