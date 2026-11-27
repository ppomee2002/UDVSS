# Driver-side (94 dev1) host table for osd-scale-3host. OSD i lives on host i%3
# (0=109, 1=110, 2=94) in slot i/3 (0..5); 6 reactors per OSD everywhere.
set -u
L=/home/dev_path/experiments/osd-scale-3host
DLOG=$L/logs/driver.log
mkdir -p $L/logs $L/results
H_IP=(${NODE109_IP:?set NODE109_IP} ${NODE110_IP:?set NODE110_IP} ${NODE94_IP:?set NODE94_IP})
H_NAME=(109 110 94)
H_SSH=("ssh -o BatchMode=yes -o ServerAliveInterval=30 ${NODE109_SSH:?set NODE109_SSH}" "ssh -o BatchMode=yes -o ServerAliveInterval=30 ${NODE110_SSH:?set NODE110_SSH}" "")
# 94: on nvme0 (/vstart-extra, like the 1B OSD): the XFS /home/dev_path (nvme1)
# made SeaStore flush ~500x/s and capped that OSD at ~1k puts/s
H_ODIR=(${NODE109_HOME:?set NODE109_HOME}/osd3/osd ${NODE110_HOME:?set NODE110_HOME}/osd3/osd /vstart-extra/osd3/osd)
BLD94=${BLD94:-/home/dev_path/ceph-vectornode-seastore-batch/build}
# crimson-osd command per host: bundle on 109/110, the identical native build on 94
H_OSD=("${NODE109_HOME:?set NODE109_HOME}/osd3/bundle/run.sh crimson-osd" "${NODE110_HOME:?set NODE110_HOME}/osd3/bundle/run.sh crimson-osd" "env LD_LIBRARY_PATH=$BLD94/lib $BLD94/bin/crimson-osd")
H_CLS=(${NODE109_HOME:?set NODE109_HOME}/osd3/bundle/lib ${NODE110_HOME:?set NODE110_HOME}/osd3/bundle/lib $BLD94/lib)
# process pattern of this experiment's OSDs on each host (conf path names osd3/osd)
osd_pat() { echo "[c]rimson-osd -i [0-9]* -c ${H_ODIR[$1]}/ceph.conf"; }
dlog() { echo "[$(date -u +%FT%TZ)] $*" | tee -a $DLOG; }
ddie() { dlog "FATAL: $*"; exit 1; }
on() {  # on <host> <cmd...>
  local h=$1; shift
  if [ -z "${H_SSH[$h]}" ]; then bash -c "$*"; else ${H_SSH[$h]} "$*" < /dev/null; fi
}
c109() { on 0 "export NODE109_IP=$NODE109_IP; source ~/osd3/scripts/env.sh >/dev/null; $*"; }
ceph3() { c109 "ceph_ $*"; }
# 6 CPUs of slot s on host h: 3 physical cores + their SMT siblings
osd_cpus() {
  local h=$1 s=$2 j c out=""
  for j in 0 1 2; do
    case $h in
      0) c=$(( s % 2 + 2 * (1 + 3 * (s / 2) + j) )); out="$out,$c,$(( c + 64 ))" ;;   # exp 1's mapping
      1) c=$(( (s % 2) * 52 + 2 + 3 * (s / 2) + j )); out="$out,$c,$(( c + 104 ))" ;; # 2 NUMA, sib +104
      2) if [ $s -le 4 ]; then c=$(( 8 + 3 * s + j )); else c=$(( j + 3 * (s - 5) )); fi  # 8-22 as N<=12; slot 5 (N=18) wraps to cores 0-2
         out="$out,$c,$(( c + 24 ))" ;;
    esac
  done
  echo "${out#,}"
}
