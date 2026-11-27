#!/bin/bash
# Driver (on 94): for N in NS (default 3 6 9 12 15 18): 01 OSDs -> 02 load (109) -> 03 measure (109).
# Marker "=== OSD3 ALL DONE ===".
source /home/dev_path/experiments/osd-scale-3host/scripts/host.sh
NS=${NS:-"3 6 9 12 15 18"}
run109() {  # run109 <script> <logname> <ok-marker>: nohup on 109, poll until marker / FATAL / exit
  on 0 "cd ~/osd3 && PG_MODE=${PG_MODE:-pivot} NODE109_IP=$NODE109_IP nohup setsid bash scripts/$1 > logs/$2 2>&1 < /dev/null & echo launched" | grep -q launched || return 1
  sleep 30
  while true; do
    st=$(on 0 "cd ~/osd3; if grep -q '$3' logs/$2; then echo OK; elif grep -q FATAL logs/$2; then echo FAIL; elif ps -eo args | grep -q '[b]ash scripts/$1'; then echo RUN; else echo GONE; fi" 2>/dev/null || echo SSH)
    case $st in OK) return 0 ;; FAIL|GONE) on 0 "tail -5 ~/osd3/logs/$2" | tee -a $DLOG; return 1 ;; esac
    sleep 60
  done
}
for N in $NS; do
  bash $L/scripts/01_osds.sh $N || ddie "01 N=$N"
  dlog "02: load N=$N"; run109 02_load.sh 02_load_osd$N.log "LOADED_OK osd$N" || ddie "02 N=$N"
  dlog "02: $(on 0 "grep -aE 'records=|load_seconds|^LOAD ' ~/osd3/logs/02_load_osd$N.log ~/osd3/results/osd$N/load.log | cut -c1-200 | tr '\n' ' '")"
  dlog "03: measure N=$N"; run109 03_measure.sh 03_measure_osd$N.log "=== 03 complete" || ddie "03 N=$N"
  dlog "03: $(on 0 "grep -E 'chosen C|M=.* qps' ~/osd3/logs/03_measure_osd$N.log | tr '\n' ' '")"
done
dlog "=== OSD3 ALL DONE ==="
