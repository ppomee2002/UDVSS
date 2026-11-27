# osd-scale-3host: exp 1 again with the OSDs spread over
# 3 servers -- 109 (Xeon 6548N), 110 (Xeon 8470), 94 (TR 7960X).
# Deep 100M, PG 16384, N = 3/6/9/12/15/18 (N/3 OSDs per server; N=1 = exp 1 on 109).
# mon/mgr + client on 109 (as exp 1); all traffic on one 1 GbE network.
# Same per-OSD resources as exp 1: 6 reactors (3 physical cores + siblings),
# crimson_memory ceil(56/N)+4G, device ceil(256/N)G (>= 48G), PG i -> osd i%N,
# NO_OMAP identity, pg log dups 100 / min 50. Data placement = exp 1's exactly
# (placement file, digest db2414d2a52e38d2), loaded without per-row ranking.
# This file is sourced on 109 (scripts 00/02/03).
set -u
export X=$HOME/osd3
export SRC=${SRC:-/home/dev_path/ceph-vectornode-seastore-batch}
export OB=$SRC/build/bin
export BUNDLE=$X/bundle
export VDEST=$X/cluster
export CONF=$VDEST/ceph.conf
export PORT=7640
export IP=${NODE109_IP:?set NODE109_IP}
export OSD_PORT_MIN=7400 OSD_PORT_MAX=7599
export LOAD_CONC=${LOAD_CONC:-1024}
export MIN_SECONDS=${MIN_SECONDS:-120}
export BATCH=1024
export PROBE_BUDGET=96
export CMDLOG=$X/logs/commands.log
export CLIENT_CPUS=$(echo $(seq 38 63) $(seq 102 127) | tr ' ' ,)
export MON_CPUS=0,1,64,65
D=$HOME/osdscale/data/deep1b100m
SCALE=100m; BASE_COUNT=100000000; PG=16384; TOT_MEM=56; DEV_TOT=256
PLACEMENT=$X/data/placement_pg16384.bin
DSET="--base $D/deep1b100m_base.fvecs --query $D/deep1b100m_query.fvecs --groundtruth $D/deep1b100m_groundtruth.ivecs"
ROUTE="--pivot-build-sample 1048576 --pivot-refine-iters 25 --pivot-balance-eps 0.1 --pivot-place-cap-eps 0.1 --pivot-model-file $D/pivot_model_pg16384.bin"
export PG_MODE=${PG_MODE:-pivot}
case $PG_MODE in pivot|training_derived) ;; *) echo "PG_MODE must be pivot or training_derived" >&2; exit 1 ;; esac
td_args() {
  local k=10; while [ $(( 1 << k )) -lt $1 ]; do k=$(( k + 1 )); done
  echo "--routing-mode pg-suboid --placement-mode training_derived --lsh-aligned-locators \
--raw-euclidean-geometry --k $k --l 4 --seed 1315423911 --d 1 --distance-bucket-bits 4 --residual-bits 4 \
--pivot-build-sample $2 --pg-num $1 --probe-limit-per-pg 1 --hamming-radius $k --query-table-count 1 \
--margin-ordered-probes --tree-search-budget 64 --tree-no-improve-patience 4 --top-k 10"
}
full_scan_args() {
  [ $PG_MODE = training_derived ] || return 0
  ceph_rados -p $1 ls 2>/dev/null | sort > $2
  echo "--tree-search-budget 0 --full-pg-scan --object-list $2"
}
POOL=os3_d100m; INDEX=${POOL}_index
IDXARGS="--routing-mode pivot --k 10 --l 4 --seed 1315423911 --d 1 --top-k 10 $ROUTE --pg-num $PG --pivot-probe-budget $PROBE_BUDGET"
[ $PG_MODE = training_derived ] && IDXARGS=$(td_args $PG 1048576)
mkdir -p $X/logs $X/results
log() { echo "[$(date -u +%FT%TZ)] $*"; }
die() { log "FATAL: $*"; exit 1; }
ceph_() { $OB/ceph -c $CONF "$@" 2>/dev/null; }
ceph_rados() { $OB/rados -c $CONF "$@"; }
bench() {  # query bench = exp 1's (382f02df); BENCH_BIN=ceph-vector-bench-native-1b for loads
  echo "[$(date -u +%FT%TZ)] bench $*" >> $CMDLOG
  taskset -c $CLIENT_CPUS $BUNDLE/run.sh ${BENCH_BIN:-ceph-vector-bench-native} --conf $CONF "$@"
}
num_up() { ceph_ osd stat -f json | python3 -c 'import json,sys;print(json.load(sys.stdin)["num_up_osds"])' 2>/dev/null || echo 0; }
osd_pids() { ps -eo pid,args | grep "[o]sd3/bundle/bin/crimson-osd" | awk '{print $1}'; }
mon_pids() { ps -eo pid,args | grep "[o]sd3/cluster/ceph.conf" | grep -E "ceph-mon|ceph-mgr" | awk '{print $1}'; }
