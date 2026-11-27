#!/bin/bash
# Same as 70_qdrant.sh without the Vespa wait/removal, with an 8-process upsert.
source /home/dev_path/experiments/deep1b-1b/scripts/env.sh
H() { ssh -o BatchMode=yes -p 31234 ubuntu@127.0.0.1 "$@" < /dev/null; }
QL=$X/logs/qdrant_1b.log; MT=$X/results/vespa_1b_paged_mem.tsv
log "71: Qdrant 1B with the parallel upsert (Vespa already removed by 70)"
cat > /tmp/udvss-job/qdrant-load.yml <<'EOF'
services:
  qdrant:
    cpuset: "0-39"
    environment:
      QDRANT__STORAGE__PERFORMANCE__MAX_OPTIMIZATION_THREADS: "40"
EOF
scp -q -P 31234 /tmp/udvss-job/qdrant-load.yml ubuntu@127.0.0.1:qdrant-bench/docker-compose.load1b.yml
H "cd ~/qdrant-bench && docker compose -f docker-compose.yml -f docker-compose.load1b.yml up -d" >> $QL 2>&1
for i in $(seq 1 60); do curl -sf http://127.0.0.1:6333/healthz >/dev/null && break; sleep 5; done
log "71: Qdrant up for load+index (cpuset $(H "docker inspect -f '{{.HostConfig.CpusetCpus}}' qb-qdrant")); vectors+HNSW on disk"
cd /home/dev_path/corun
QB_VEC_ON_DISK=1 QB_HNSW_ON_DISK=1 QB_INDEX_TIMEOUT=604800 taskset -c 40-47 .venv/bin/python -u $X/scripts/qdrant_load_par.py deep1b1b 8 >> $QL 2>&1
RC=$?
if [ $RC != 0 ]; then
  log "71: RESULT Qdrant 1B (vectors+HNSW on disk) load/index FAILED: $(grep -aE 'Error|error|Exception' $QL | tail -1 | cut -c1-200)"
  log "=== QDRANT 1B DONE ==="; exit 1
fi
log "71: Qdrant 1B loaded + indexed: $(tail -1 $QL | cut -c1-300)"
H "cd ~/qdrant-bench && docker compose -f docker-compose.yml -f docker-compose.load1b.yml stop -t 600 && docker compose -f docker-compose.yml up -d" >> $QL 2>&1
for i in $(seq 1 120); do curl -sf http://127.0.0.1:6333/healthz >/dev/null && break; sleep 5; done
log "71: Qdrant restarted on the standard compose (cpuset $(H "docker inspect -f '{{.HostConfig.CpusetCpus}}' qb-qdrant")); measuring"
QB_VEC_ON_DISK=1 QB_HNSW_ON_DISK=1 bash /home/dev_path/experiments/scale-deep/engines/run_engine.sh qdrant deep1b1b --no-load >> $QL 2>&1 \
  && log "71: qdrant deep1b1b measured" || log "71: qdrant measurement FAILED (see $QL)"
log "=== QDRANT 1B DONE ==="
