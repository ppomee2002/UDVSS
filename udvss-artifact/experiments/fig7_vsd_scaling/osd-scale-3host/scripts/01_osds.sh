#!/bin/bash
# Usage: 01_osds.sh <N> (on 94) -- stop/remove every osd3 OSD on the 3 hosts,
# fresh mon/mgr on 109 (as exp 1, per N), then N OSDs: osd.i on host i%3, slot i/3.
source /home/dev_path/experiments/osd-scale-3host/scripts/host.sh
set -e
N=$1
MEM=$(( (56 + N - 1) / N + 4 )); [ $MEM -lt 10 ] && MEM=10
DEV=$(( (256 + N - 1) / N )); [ $DEV -lt 48 ] && DEV=48
dlog "01: N=$N mem/osd=${MEM}G dev/osd=${DEV}G"
for h in 0 1 2; do
  on $h "for p in \$(ps -eo pid,args | grep '$(osd_pat $h)' | awk '{print \$1}'); do kill \$p; done; \
    for t in \$(seq 1 60); do ps -eo args | grep -q '$(osd_pat $h)' || break; sleep 2; done; \
    for p in \$(ps -eo pid,args | grep '$(osd_pat $h)' | awk '{print \$1}'); do kill -9 \$p; done; \
    rm -rf ${H_ODIR[$h]}; mkdir -p ${H_ODIR[$h]}/dev ${H_ODIR[$h]}/out ${H_ODIR[$h]}/asok"
  dlog "01: host ${H_NAME[$h]} cleared"
done
c109 'for p in $(mon_pids); do kill $p; done; for t in $(seq 1 30); do [ -z "$(mon_pids)" ] && break; sleep 1; done; for p in $(mon_pids); do kill -9 $p; done; bash ~/osd3/scripts/00_mon.sh > ~/osd3/logs/00_mon_osd'$N'.log 2>&1 && echo MON_OK' | grep -q MON_OK || ddie "00_mon"
FSID=$(ceph3 fsid)
MONHOST=$(c109 'grep -oP "mon host\s*=\s*\K.*" $CONF | tail -1')
[ -n "$FSID" ] && [ -n "$MONHOST" ] || ddie "no fsid/mon host"
for h in 0 1 2; do
  on $h "cat > ${H_ODIR[$h]}/ceph.conf <<EOC
[global]
        fsid = $FSID
        mon host = $MONHOST
        auth cluster required = none
        auth service required = none
        auth client required = none
        ms bind msgr2 = true
        ms bind msgr1 = false
        ms mon client mode = crc
        enable experimental unrecoverable data corrupting features = *
        seastore_experimental_vector_node = true
        osd_pool_default_pg_autoscale_mode = off
[osd]
        osd data = ${H_ODIR[$h]}/dev/osd\\\$id
        log file = ${H_ODIR[$h]}/out/\\\$name.log
        admin socket = ${H_ODIR[$h]}/asok/\\\$name.asok
        osd class dir = ${H_CLS[$h]}
        osd objectstore = seastore
        seastore device size = ${DEV}G
        seastore_max_concurrent_transactions = 256
        public addr = ${H_IP[$h]}
        cluster addr = ${H_IP[$h]}
        osd_check_max_object_name_len_on_startup = false
        osd fast shutdown = false
EOC"
done
ceph3 config set osd crimson_memory ${MEM}G
for i in $(seq 0 $((N - 1))); do
  h=$(( i % 3 )); s=$(( i / 3 )); uuid=$(uuidgen)
  id=$(ceph3 osd new $uuid); [ "$id" = "$i" ] || ddie "expected osd.$i got '$id'"
  ceph3 config set osd.$i crimson_cpu_set $(osd_cpus $h $s)
  O=${H_ODIR[$h]}
  on $h "ulimit -n 1048576; mkdir -p $O/dev/osd$i && cd $O && ${H_OSD[$h]} -i $i -c $O/ceph.conf --mkfs --osd-uuid $uuid > $O/out/mkfs.$i.log 2>&1 \
    && CRIMSON_VECTOR_NO_OMAP_IDENTITY=1 setsid -f ${H_OSD[$h]} -i $i -c $O/ceph.conf -f > $O/out/osd.$i.stdout 2>&1 < /dev/null && echo started" \
    | grep -q started || ddie "mkfs/start osd.$i on ${H_NAME[$h]} ($(on $h "tail -3 $O/out/mkfs.$i.log"))"
  dlog "01: osd.$i on ${H_NAME[$h]} slot $s cpus $(osd_cpus $h $s)"
done
for t in $(seq 1 120); do up=$(c109 num_up); [ "$up" = "$N" ] && break; sleep 5; done
[ "$up" = "$N" ] || ddie "only $up/$N OSDs up"
for h in 0 1 2; do dlog "01: ${H_NAME[$h]}: $(on $h "ps -eo args | grep -c '$(osd_pat $h)'") OSD procs, noomap env: $(on $h "for p in \$(ps -eo pid,args | grep '$(osd_pat $h)' | awk '{print \$1}'); do tr '\\\\0' '\\\\n' < /proc/\$p/environ | grep -c NO_OMAP; done | tr '\\\\n' ' '")"; done
echo -e "$(date -u +%FT%TZ)\t$N\t${MEM}G\t${DEV}G\t6" >> $L/results/osd_configs.tsv
dlog "=== 01 complete (N=$N) ==="
