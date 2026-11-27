#!/bin/bash
# Usage: SRC=<repo> build_td.sh -- patch_1b_td.py applied to the repository's
# bench source, compiled with the flags of $SRC/build and linked to its libraries.
set -e
W=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SRC=${SRC:?set SRC to the repository root}
B=$SRC/build
D=$B/src/tools/CMakeFiles/ceph-vector-bench-native.dir; F=$D/flags.make
mkdir -p $W/obj
cp $SRC/src/tools/ceph_vector_bench_native.cc $W/obj/b1b_td.cc
python3 $W/patch_1b_td.py $W/obj/b1b_td.cc
DEF=$(grep '^CXX_DEFINES' $F | cut -d= -f2-); INC=$(grep '^CXX_INCLUDES' $F | cut -d= -f2-)
FL=$(grep '^CXX_FLAGS' $F | cut -d= -f2-)
CXX=${CXX:-$(command -v g++-13 || command -v g++)}
(cd $B/src/tools && eval "$CXX $DEF $INC -I$SRC/src/tools $FL -c $W/obj/b1b_td.cc -o $W/obj/b1b_td.o")
LK=$(sed -e "s#CMakeFiles/ceph-vector-bench-native.dir/ceph_vector_bench_native.cc.o#$W/obj/b1b_td.o#" \
         -e "s#-o ../../bin/ceph-vector-bench-native#-o $W/obj/ceph-vector-bench-native-td#" $D/link.txt)
(cd $B/src/tools && eval "$LK")
