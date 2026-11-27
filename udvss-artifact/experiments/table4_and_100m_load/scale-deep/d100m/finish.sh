#!/bin/bash
# Restarts the OSD (journal replay) with warm-up and measures M4 x3 at C=80.
R=/home/dev_path/experiments/scale-deep; D=$R/d100m; S=$R/ceph/scripts; ARM=d100m_pg16384
export SEASTORE_DEVICE_SIZE=224G BENCH_PROBE_BUDGET=256
log() { echo "[$(date -u +%FT%TZ)] $*" | tee -a $D/driver.log >> $R/chain.log; }
log "restarting OSD for M4"
mkdir -p $R/ceph/results/$ARM/failed; mv $R/ceph/results/$ARM/m192_* $R/ceph/results/$ARM/failed/ 2>/dev/null
if bash $S/activate_workload.sh $ARM --skip-count > $R/ceph/logs/${ARM}_activate_after_oom.log 2>&1; then
  log "OSD restarted: $(tail -1 $R/ceph/logs/${ARM}_activate_after_oom.log | cut -c1-120)"
  for r in 1 2 3; do
    out=$(bash $S/run_one.sh $ARM 4 1024 80 r$r 2>&1 | tail -2 | head -1)
    echo "  [$ARM] $out" >> $R/ceph/logs/run_all.log
    log "M4 r$r: $(echo "$out" | grep -oE 'qps=[0-9.]+|recall=[0-9.]+|cand=[0-9.]+|failures=[0-9]+' | tr '\n' ' ')"
  done
else log "FAILED: OSD restart after OOM (see ${ARM}_activate_after_oom.log)"; fi
for p in $(pgrep -x crimson-osd); do grep -qa "/vstart-extra/sd-" /proc/$p/cmdline && kill $p; done
sleep 30; for p in $(pgrep -x crimson-osd); do grep -qa "/vstart-extra/sd-" /proc/$p/cmdline && kill -9 $p; done
log "OSD stopped (cluster kept)"; log "=== D100M DONE ==="
