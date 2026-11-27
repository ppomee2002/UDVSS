#!/bin/bash
# disk_snapshot.sh <phase> <dataset> [--require-free-gb N]
#
# Records free space on /home/dev_path and the size of each Milvus volume, one
# TSV line per call, and fails if the volume is below the floor.
#
# /home/dev_path holds the seven Ceph clusters (262G) as well as these volumes
# and is 89% full, so a dataset that does not give its space back has to stop
# the sweep rather than eat into them.  Milvus frees dropped segments
# asynchronously; the compose file lowers dataCoord.gc.* so that takes minutes.
set -u
ROOT=/home/dev_path/milvus-bench
VOL=$ROOT/volumes
LOG=$ROOT/logs/disk.tsv
FLOOR_GB=25

PHASE=${1:?usage: disk_snapshot.sh <phase> <dataset> [--require-free-gb N]}
DS=${2:?}
shift 2
while [ $# -gt 0 ]; do
  case "$1" in
    --require-free-gb) FLOOR_GB=$2; shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

avail_kb=$(df -P /home/dev_path | awk 'NR==2{print $4}')
avail_gb=$(awk -v k="$avail_kb" 'BEGIN{printf "%.1f", k/1048576}')
used_pct=$(df -P /home/dev_path | awk 'NR==2{print $5}')
du_of() { du -sk "$1" 2>/dev/null | awk '{printf "%.2f", $1/1048576}'; }

[ -f "$LOG" ] || printf 'utc\tphase\tdataset\tavail_gb\tused_pct\tminio_gb\tmilvus_gb\tetcd_gb\n' > "$LOG"
printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
  "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$PHASE" "$DS" "$avail_gb" "$used_pct" \
  "$(du_of "$VOL/minio")" "$(du_of "$VOL/milvus")" "$(du_of "$VOL/etcd")" | tee -a "$LOG"

if awk -v a="$avail_gb" -v f="$FLOOR_GB" 'BEGIN{exit !(a < f)}'; then
  echo "FATAL: only ${avail_gb}G free on /home/dev_path (floor ${FLOOR_GB}G)." >&2
  echo "       The Ceph clusters live on this volume -- not continuing." >&2
  exit 1
fi
