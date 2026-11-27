#!/usr/bin/env bash
# Qdrant, then Vespa, one engine at a time (--solo).
set -u
R=/home/dev_path/corun
PY=$R/.venv/bin/python

echo "===== $(date -u +%FT%TZ)  Qdrant solo start ====="
taskset -c 8-11,32-35 $PY -u $R/scripts/run_sweep.py --engine qdrant --solo \
    > /home/dev_path/qdrant-bench/logs/sweep.log 2>&1
echo "===== $(date -u +%FT%TZ)  Qdrant end rc=$? ====="

echo "===== $(date -u +%FT%TZ)  Vespa solo start ====="
taskset -c 20-23,44-47 $PY -u $R/scripts/run_sweep.py --engine vespa --solo \
    > /home/dev_path/vespa-bench/logs/sweep.log 2>&1
echo "===== $(date -u +%FT%TZ)  Vespa end rc=$? ====="
echo "===== all done $(date -u +%FT%TZ) ====="
