# UDVSS

**Unifying Distributed Vector Search and Storage with a Vector-Aware Namespace**

This repository provides the implementation of UDVSS. UDVSS is a distributed vector storage system that supports both vector storage and vector search, and it is implemented on Ceph (Crimson).

## 1. Overview

UDVSS is implemented by extending Ceph's Crimson OSD and SeaStore. We use the CRUSH-based placement, replication, and cluster management of Ceph as they are, and we add only the parts needed for vector processing to the client (LibRADOS), the OSD, and the storage backend. The VSD in the paper corresponds to a Crimson OSD process.

- **LibUDVSS (client)**: We extend LibRADOS to add the Vector API (`put_vectors`, `query_vectors`). The client computes the PG value and the vector address from a vector, and sends the request with the vector address instead of an object name. The PG ID is computed by `PG value & bitmask` instead of hashing, and it is given to CRUSH as it is. Selective multi-probing is also performed in the client-side routing layer.
- **Crimson OSD (VSD)**: When a vector query arrives, the OSD traverses the ONode tree in the PG and returns a local top-k for each PG. We implement VSD-level batching, which builds one query matrix from multiple queries and processes them in a single traversal. SIMD is used for distance computation.
- **SeaStore**: We modify the existing ONode and prefix B-tree (staged-fltree), so that vector traversal is performed when the key has the vector address prefix (`_VA`). The LBA of an ONode points to the VectorNode where the actual vectors are stored, and a VectorNode manages blocks for each (dimension, vector type). SQ8 quantization is also supported.
- **Object compatibility**: Normal objects are placed by `hash(object name) & bitmask` in the same way as original Ceph, so objects and vectors can be stored together in the same cluster. Vector features are enabled with the `seastore_experimental_vector_node=true` option.

![Figure 4. Overview of UDVSS Architecture](docs/figure4.png)

*Figure 4. Overview of UDVSS Architecture.*

## 2. Implementation

### 2.1. Vector-aware Namespace

- Global ID: `POOL ID + PG ID + Vector Address`
- Vector Address: `_VA ∥ Distance ∥ ResidualBits`
  - Distance and residual sign bits are computed based on a global anchor for each dimension.
- To specify a specific vector: `_VEC + hash`
- Vector API: `put_vectors`, `query_vectors`

### 2.2. Vector-aware PG Placement and Routing

**PG Value Generation**

The client (LibUDVSS) computes the PG value of a vector. Three modes are supported.

- **Hierarchical binary partitioning (default)**: For each region, bits are built from the LSB using a pivot and a hyperplane.
- **Training-derived partitioning**: For each region, a bit is decided using a trained pivot `p_R` and distance boundary `r_R`.
- **Pivot**: One PG is assigned to each trained pivot, and a vector is placed in the PG of the nearest pivot.

**Placement and Routing**

- **PG ID**: Computed by `PG value & bitmask`, and CRUSH selects VSDs based on this PG ID.
- **PG split/merge**: PGs are split or merged by increasing or decreasing the bitmask, while keeping the locality of vectors.
- **Selective multi-probing**: PGs to query are selected by a ProbeScore threshold, and the search is finished by early stopping (patience).

### 2.3. SeaStore Integration

- **ONode B+Tree**: A prefix B+Tree based on the vector address.
- **VectorNode**: Builds an index table per (dimension, vector type), and stores vectors aligned in block units.
- **SQ8**: 8-bit scalar quantization is supported.

### 2.4. Server-side Vector Search and Batch Processing

**Boundary-aware Traversal**

A VSD traverses the ONode tree inside a PG in best-first order.

- **Adaptive key space pruning**: Reduces the key space to search.
- **Budgeted boundary exploration**: Limits the number of ONodes to read with an ONode budget.

**VSD-level Batching**

- Multiple queries are processed as a batch during traversal.
- SIMD is used for distance computation.

## 3. Repository Structure

| Component | Path |
|---|---|
| LibUDVSS (Vector API, PG value, routing) | `src/librados/vector_*.h`, `src/librados/IoCtxImpl.cc` |
| PG value generation (Hierarchical / Training-derived / Pivot) | `src/common/vector_pg_lsh_hierarchical.h`, `src/common/vector_pivot_tree.h` (training-derived), `src/tools/ceph_vector_bench_native.cc` (Pivot) |
| VSD query processing and batching | `src/crimson/osd/pg.cc` (batching), `src/crimson/osd/pg_backend.cc` |
| VectorNode | `src/crimson/os/seastore/vector_node.{h,cc}`, `src/crimson/os/seastore/vector_node_layout.{h,cc}` |
| ONode B+Tree traversal | `src/crimson/os/seastore/onode_manager/staged-fltree/` (`fltree_onode_manager.cc`, `node.cc`), `src/crimson/os/seastore/seastore.cc` |
| Benchmark tool | `src/tools/ceph_vector_bench_native.cc` |
| Unit tests | `src/test/common/test_vector_*.cc` |
| Build scripts | `udvss-artifact/build/` |
| Experiment scripts | `udvss-artifact/experiments/` |
| Baseline measurement scripts (Milvus / Qdrant / Vespa) | `udvss-artifact/baselines/` |

## 4. Prerequisites

| Item | Environment |
|---|---|
| Operating System | Ubuntu 24.04 LTS |
| Ceph | Ceph main branch (post-Tentacle development version) |
| Storage Backend | Crimson OSD + SeaStore |
| Compiler | GCC 13 |
| Dependencies | Ceph `install-deps.sh` |
| Baseline Systems | Milvus, Qdrant, Vespa |
| Container Environment | Docker Compose |
| Distributed Experiments | Kubernetes |

## 5. Build Instructions

Install the dependencies, and then run the build script.

```bash
./install-deps.sh                          # install Ceph build dependencies
./udvss-artifact/build/build_release.sh    # cmake + build (output: build/)
```

Options: `JOBS=16 BUILD_DIR=/path/to/build CC=gcc-13 CXX=g++-13`

Build targets are as follows.

- `crimson-osd`
- `vstart-base`
- `ceph-vector-bench-native`
- `unittest_vector_*`

## 6. Quick Start

### 6.1. Start a Local Ceph Cluster

Start a local Ceph cluster based on Crimson/SeaStore.

```bash
cd build
MON=1 OSD=1 MGR=1 MDS=0 RGW=0 ../src/vstart.sh -n -X --crimson --seastore \
  --crimson-smp 2 --seastore-device-size 16G --without-dashboard \
  -o osd_pool_default_size=1 \
  -o seastore_experimental_vector_node=true \
  -o crimson_allow_pg_merge=true
```

### 6.2. Create a Vector Pool

Create a pool for vector storage and search.

```bash
./bin/ceph osd pool create vec 64 64
./bin/ceph osd pool set vec pg_autoscale_mode off
./bin/ceph osd pool application enable vec rados
```

### 6.3. Insert Vectors (put_vectors)

Set the parameters for vector placement and the dataset. `sift_*.fvecs` should be downloaded from TEXMEX.

```bash
IB="--routing-mode pg-suboid --raw-euclidean-geometry --k 10 --l 4 --d 1 \
  --seed 1315423911 --distance-bucket-bits 4 --residual-bits 4 --lsh-aligned-locators"

DSET="--base sift_base.fvecs --base-limit 100000 \
  --query sift_query.fvecs --groundtruth sift_groundtruth.ivecs"
```

Store vectors with the benchmark tool.

```bash
./bin/ceph-vector-bench-native --operation load --pool vec --index vec_index \
  $IB --pg-num 64 $DSET --load-concurrency 32
```

### 6.4. Perform Top-K Vector Search (query_vectors)

Run Top-K search on the stored vectors.

```bash
./bin/ceph-vector-bench-native --operation fanout-query --pool vec --index vec_index \
  $IB --pg-num 64 --m 8 --top-k 10 --margin-ordered-probes $DSET --query-limit 200
```

The output metrics are as follows.

- Recall@10
- QPS
- Query Latency

To use training-derived partitioning, add the following options.

```bash
--placement-mode training_derived --pivot-build-sample 65536
```

## 7. Datasets

The datasets used in the paper are as follows.

| Dataset | Scale | Used in |
|---|---|---|
| SIFT | 1M | Fig. 10, 12, Table 4 |
| GIST | 1M | Table 4 |
| Deep | 1M / 10M / 100M / 1B | Fig. 3, 7, 8, 9, 11, Table 4 |
| Cohere | 1M | Table 2, 3, 4 |

**Dataset Preparation**

- **Deep 1M/10M/100M**: `fig3_workload_scale/workload-scale-sq8/scripts/01_download_109.sh` (download and conversion), `02_groundtruth_109.py` (L2 GT)
- **Deep 1B**: `table4_and_100m_load/deep1b-1b/scripts/00_prep.py` (uses the official GT)
- **Cohere 1M**: `datasets/convert_cohere.py` (converts parquet to fvecs, and recomputes GT with L2)
- **SIFT 1M, GIST 1M**: The original TEXMEX fvecs/ivecs are used as they are.

All of these paths are under `udvss-artifact/experiments/`.

## 8. Reproducing Paper Results

We provide scripts to reproduce the main experiments of the paper.

| Figure / Table | Experiment | Directory |
|---|---|---|
| Fig. 2, Table 1 | Milvus fan-out | `fig2_table1_motivation/` |
| Fig. 3 | Experiment with increasing number of vectors | `fig3_workload_scale/` |
| Fig. 7 | Performance by number of VSDs | `fig7_vsd_scaling/` |
| Fig. 8 | CRUSH vs. UDVSS | `fig8_crush_vs_udvss/` + `fig7_vsd_scaling/osd-scale-deep/scripts/30_mmax_exp2.sh`, `40_crush_exp2.sh` |
| Fig. 9 | Fan-out and query path | `fig9_fanout/` |
| Fig. 10 | ONode budget | `fig10_onode_budget/` |
| Fig. 11 | PG split/merge | `fig11_split_merge/` |
| Fig. 12 | Selective PG probing | `fig12_selective/` |
| Table 2, 3 | Experiment under 4 GiB memory | `table2_table3_memory/` |
| Table 4 | Comparison by recall threshold | `table4_and_100m_load/` |

All experiment directories are located under `udvss-artifact/experiments/`. Graph generation scripts are located in `common_plot/`.

**Baseline Experiments**

The performance of Milvus, Qdrant, and Vespa is measured with benchmark scripts that follow the test method of VectorDBBench. The scripts for the comparison experiments are located in `udvss-artifact/baselines/`.

## 9. License

The original Ceph code follows the Ceph license (LGPL-2.1 / LGPL-3.0, see `COPYING*`).
