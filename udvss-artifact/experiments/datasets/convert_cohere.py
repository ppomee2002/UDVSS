#!/usr/bin/env python3
"""Cohere 1M (768-d, VectorDBBench mirror) -> SIFT-style fvecs/ivecs.

Ground truth is recomputed here with the EUCLIDEAN metric, because
ceph-vector-bench-native hard-codes vector_distance_metric_euclidean; the
shipped neighbors.parquet is cosine. Overlap between the two is printed as
a sanity check (they agree exactly when the embeddings are unit-norm).
"""
import numpy as np, pyarrow.parquet as pq, sys, os

D = '/home/dev_path/ceph/cohere1m'
RAW = f'{D}/raw'
N_SUB = 100_000          # pilot subset size
GT_K = 100

def emb_matrix(path, limit=None):
    t = pq.read_table(path, columns=['id', 'emb'])
    ids = np.asarray(t.column('id').to_numpy())
    flat = t.column('emb').combine_chunks().flatten().to_numpy(zero_copy_only=False)
    dim = flat.size // len(ids)
    m = flat.reshape(len(ids), dim).astype(np.float32)
    if limit:
        m, ids = m[:limit], ids[:limit]
    return ids, m

def write_fvecs(path, m):
    n, d = m.shape
    out = np.empty((n, d + 1), dtype=np.float32)
    out[:, 0] = np.frombuffer(np.int32(d).tobytes(), dtype=np.float32)[0]
    out[:, 1:] = m
    out.tofile(path)

def write_ivecs(path, idx):
    n, k = idx.shape
    out = np.empty((n, k + 1), dtype=np.int32)
    out[:, 0] = k
    out[:, 1:] = idx.astype(np.int32)
    out.tofile(path)

def brute_force(base, queries, k):
    # ||q-v||^2 = ||q||^2 + ||v||^2 - 2 q.v ; ||q||^2 is constant per row.
    bn = (base * base).sum(1)
    out = np.empty((len(queries), k), dtype=np.int64)
    for i in range(0, len(queries), 64):
        q = queries[i:i + 64]
        d2 = bn[None, :] - 2.0 * (q @ base.T)
        part = np.argpartition(d2, k, axis=1)[:, :k]
        rows = np.arange(len(q))[:, None]
        order = np.argsort(d2[rows, part], axis=1)
        out[i:i + 64] = part[rows, order]
    return out

qids, qm = emb_matrix(f'{RAW}/test.parquet')
print('queries', qm.shape, 'norm mean', float(np.linalg.norm(qm, axis=1).mean()))
bids, bm = emb_matrix(f'{RAW}/train.parquet')
print('base', bm.shape, 'norm mean', float(np.linalg.norm(bm, axis=1).mean()))
assert np.array_equal(bids, np.arange(len(bids))), 'base ids are not 0..N-1 in order'

write_fvecs(f'{D}/cohere_query.fvecs', qm)
write_fvecs(f'{D}/cohere_base.fvecs', bm)
gt = brute_force(bm, qm, GT_K)
write_ivecs(f'{D}/cohere_groundtruth.ivecs', gt)

# sanity: how much does the L2 top-10 agree with the shipped cosine top-10?
ship = np.array(pq.read_table(f'{RAW}/neighbors.parquet')
                .column('neighbors_id').to_pylist(), dtype=np.int64)[:, :10]
ov = np.mean([len(set(a) & set(b)) / 10 for a, b in zip(gt[:, :10], ship)])
print(f'top-10 overlap L2 vs shipped cosine: {ov:.4f}')

# pilot subset: first N_SUB rows, ground truth recomputed over just those
write_fvecs(f'{D}/cohere_base_{N_SUB//1000}k.fvecs', bm[:N_SUB])
gts = brute_force(bm[:N_SUB], qm, GT_K)
write_ivecs(f'{D}/cohere_groundtruth_{N_SUB//1000}k.ivecs', gts)
print('done')
