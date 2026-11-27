#!/bin/bash
# Usage: 02_load.sh -- pool (size 1), pg-upmap PG i -> osd.(i mod N) before any
# data, load the 100M rows with exp 1's placement (placement file), full-PG count.
source $HOME/osd3/scripts/env.sh
set -e
N=$(num_up)
# 4096 in-flight puts: the 94 OSD (consumer SSD, slow flushes) gates the load and
# deeper queues let it batch more per journal flush
LOAD_CONC=${LOAD_CONC_FIXED:-4096}
R=$X/results/osd$N; mkdir -p $R
ceph_ balancer off || true
ceph_ osd set-require-min-compat-client luminous --yes-i-really-mean-it >/dev/null || true
ceph_ osd pool create $POOL $PG $PG --size 1 --autoscale-mode off
ceph_ osd pool set $POOL min_size 1 >/dev/null
POOLID=$(ceph_ osd pool ls detail -f json | python3 -c "import json,sys;print([p['pool_id'] for p in json.load(sys.stdin) if p['pool_name']=='$POOL'][0])")
# pg-upmap: each command waits for an osdmap commit (~1.5 s), the mon batches
# concurrent ones into one epoch -> 64 ceph processes, each reading its share
# of the commands from stdin (xargs -P16 of one CLI per PG took ~20 min).
upmap_batch() {  # stdin: "<pgid> <osd>" lines
  local T=$(mktemp -d) f
  awk -v d=$T '{print "osd pg-upmap", $1, $2 > (d "/c" (NR % 64))}'
  for f in $T/c*; do $OB/ceph -c $CONF < $f >/dev/null 2>&1 & done
  wait; rm -rf $T
}
log "pg-upmap $PG PGs -> osd (i mod $N)"
# one ceph process reading the 16384 commands from stdin (one CLI per PG took 20 min)
for i in $(seq 0 $((PG-1))); do echo "$POOLID.$(printf %x $i) $(( i % N ))"; done | upmap_batch
log "pg-upmap issued"
# Done only when TWO consecutive queries 20 s apart show every PG i with
# up_primary == acting_primary == i mod N and active+clean (a single check once
# passed while 1014-1510 PGs were still off target).
ok=0
for t in $(seq 1 720); do
  ceph_ pg ls-by-pool $POOL -f json | python3 -c "
import json,sys
try:
    d=json.load(sys.stdin); d=d['pg_stats'] if isinstance(d,dict) else d
except Exception:
    print('QUERYFAIL'); sys.exit(0)
if len(d) != $PG: print('QUERYFAIL short', len(d))
seen={int(p['pgid'].split('.')[1],16):p for p in d}
for i in range($PG):
    p=seen.get(i)
    if p is None or p['acting_primary']!=i%$N or p['up_primary']!=i%$N or 'active+clean' not in p['state']:
        print('$POOLID.%x %d %s' % (i, i%$N, 'missing' if p is None else p['state']))" > $R/pg_bad.txt 2>&1 || echo QUERYFAIL >> $R/pg_bad.txt
  bad=$(wc -l < $R/pg_bad.txt)
  log "  check $t: $bad PGs not on target"
  if [ "$bad" = 0 ]; then ok=$((ok + 1)); [ $ok -ge 2 ] && break; sleep 20; continue; fi
  ok=0
  if [ $((t % 3)) = 0 ]; then
    grep -vE "missing|QUERYFAIL" $R/pg_bad.txt | awk '{print $1, $2}' | upmap_batch
  fi
  sleep 10
done
[ "$bad" = 0 ] || die "$bad PGs not active+clean on their upmap target"
ceph_ pg ls-by-pool $POOL -f json | python3 -c "
import json,sys,collections
d=json.load(sys.stdin); d=d['pg_stats'] if isinstance(d,dict) else d
print('PGs per OSD:', dict(sorted(collections.Counter(p['acting_primary'] for p in d).items())))" | tee $R/placement.txt
log "load 100m into $POOL, $N OSDs, conc $LOAD_CONC (placement file)"
LL=$R/load.log; S=$(date +%s)
PLACE_ARGS="--placement-file $PLACEMENT"; LOAD_BIN=ceph-vector-bench-native-1b
[ $PG_MODE = training_derived ] && { PLACE_ARGS=""; LOAD_BIN=ceph-vector-bench-native; }
BENCH_BIN=$LOAD_BIN bench --operation load --pool $POOL --index $INDEX $IDXARGS $DSET \
  $PLACE_ARGS --load-concurrency $LOAD_CONC > $LL 2>&1 || { tail -5 $LL; die "load exited non-zero"; }
echo "load_seconds=$(( $(date +%s) - S ))" >> $LL
grep -aE "^PIVOT_MODEL|^TD_MODEL|^PLACEMENT_FILE|^LOAD " $LL | cut -c1-300
f() { grep -aoE "$1=[^ ]+" $LL | tail -1 | cut -d= -f2; }
[ "$(f completed)" = "$BASE_COUNT" ] || die "completed=$(f completed)"
[ "$(f failures)" = "0" ] || die "failures=$(f failures)"
[ $PG_MODE = training_derived ] || grep -q "digest=db2414d2a52e38d2" $LL || die "placement digest != exp 1's"
log "full-PG entry count"
CL=$R/count.log
bench --operation fanout-query --pool $POOL --index $INDEX $IDXARGS $DSET \
  --m $PG --pivot-probe-budget $PG --query-limit 10 --rounds 1 --query-concurrency 1 \
  --fanout-mode parallel --query-batch-size 1 --warmup-rounds 0 \
  $(full_scan_args $POOL $R/objects.txt) > $CL 2>&1 || die "full-PG scan failed"
L=$(grep -a "^FANOUT_QUERY" $CL | tail -1)
g() { echo "$L" | tr ' ' '\n' | grep "^$1=" | cut -d= -f2; }
REC=$(g avg_total_matching_records_per_query); REC=${REC%%.*}
log "records=$REC duplicate_entries=$(g duplicate_entries) failures=$(g failures)"
[ "$REC" = "$BASE_COUNT" ] || die "entry count $REC != $BASE_COUNT"
[ "$(g duplicate_entries)" -le 10000 ] || die "duplicate_entries=$(g duplicate_entries)"
echo "LOADED_OK osd$N"
