#!/bin/bash
# Full-PG entry count.
source /home/dev_path/experiments/deep1b-1b/scripts/env.sh
set -e
L=$X/logs/count.log
log "40: full-PG count (M = $PG)"
FULL=""
if [ $PG_MODE = training_derived ]; then
  $BIN/rados -c $CONF -p $POOL ls | sort > $X/logs/objects.txt
  FULL="--tree-search-budget 0 --full-pg-scan --object-list $X/logs/objects.txt"
fi
taskset -c $CLIENT_CORES $QBENCH --operation fanout-query --pool $POOL --index $INDEX $ROUTE --pivot-probe-budget $PG $QDSET \
  --m $PG --query-limit 10 --rounds 1 --query-concurrency 1 --fanout-mode parallel \
  --query-batch-size 1 --warmup-rounds 0 $FULL > $L 2>&1 || die "40: count run failed"
F=$(grep -a "^FANOUT_QUERY" $L | tail -1)
g() { echo "$F" | tr ' ' '\n' | grep "^$1=" | cut -d= -f2; }
R=$(g avg_total_matching_records_per_query); R=${R%%.*}
log "40: records=$R duplicate_entries=$(g duplicate_entries) failures=$(g failures) recall=$(g recall_at_top_k)"
[ "$R" = "$N" ] || die "40: entry count $R != $N"
[ $PG_MODE = training_derived ] || [ "$(g duplicate_entries)" -le $((N / 10000)) ] || die "40: too many duplicate entries"
echo "LOADED_OK d1b" >> $L
log "=== 40 complete ==="
