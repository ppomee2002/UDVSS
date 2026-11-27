#!/usr/bin/env python3
"""Find the server-side HNSW build defaults by fingerprinting the index size.

describe_index only echoes the params the client passed, and the container logs
to stdout only, so the defaults cannot be read out.  M decides the graph degree,
so an index built with no params has the on-disk size of exactly one candidate M.
Each collection is built from the same 200k vectors; the delta in the MinIO
volume after each index build is the fingerprint.
"""
import subprocess, sys, time
import numpy as np
sys.path.insert(0, "/home/dev_path/milvus-motivation/scripts")
from lib.dataset import read_fvecs
from pymilvus import MilvusClient, DataType

N = 200_000
HOST_VOL = "/home/ubuntu/milvus-bench/volumes/minio"

def vol_kb():
    out = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-p", "31234", "ubuntu@127.0.0.1",
         f"du -sk {HOST_VOL}"], capture_output=True, text=True, timeout=60)
    return int(out.stdout.split()[0])

base = read_fvecs("/home/dev_path/datasets/deep1m/deep1m_base.fvecs")[:N]
print(f"base {base.shape} dtype={base.dtype}")
c = MilvusClient(uri="http://127.0.0.1:19530")

CASES = [
    ("default", {}),
    ("m30_efc360", {"M": 30, "efConstruction": 360}),
    ("m16_efc200", {"M": 16, "efConstruction": 200}),
    ("m18_efc240", {"M": 18, "efConstruction": 240}),
]

print(f"{'case':<12}{'params':<32}{'index_delta_MB':>15}")
for name, params in CASES:
    coll = f"probe_{name}"
    if c.has_collection(coll): c.drop_collection(coll)
    s = c.create_schema(auto_id=False, enable_dynamic_field=False)
    s.add_field("id", DataType.INT64, is_primary=True)
    s.add_field("vector", DataType.FLOAT_VECTOR, dim=base.shape[1])
    c.create_collection(coll, schema=s, num_shards=1)
    for i in range(0, N, 50_000):
        chunk = base[i:i+50_000]
        c.insert(coll, [{"id": int(i+j), "vector": chunk[j].tolist()} for j in range(len(chunk))])
    c.flush(coll)
    before = vol_kb()                      # after data, before index
    ip = c.prepare_index_params()
    ip.add_index(field_name="vector", index_type="HNSW", metric_type="L2", params=params)
    c.create_index(coll, ip)
    for _ in range(300):
        if c.describe_index(coll, "vector").get("state") == "Finished": break
        time.sleep(2)
    time.sleep(5)
    after = vol_kb()
    print(f"{name:<12}{str(params):<32}{(after-before)/1024:>15.1f}")

print("\ncollections left (drop after reading):", [x for x in c.list_collections() if x.startswith("probe_")])
