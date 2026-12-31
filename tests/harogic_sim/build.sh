#!/usr/bin/env bash
# Build the simulated HAROGIC instruments.
#
#   tests/harogic_sim/build.sh SA_API_DIR SA_WRAPPER_DIR OUT_DIR [SG_API_DIR SG_WRAPPER_DIR]
#
# SA_API_DIR      HAROGIC's SA_Linux_API folder (holds htraapi/inc/htra_api.h)
# SA_WRAPPER_DIR  folder holding HAROGIC's htra_api.py (SA_Linux_Python_Examples)
# SG_API_DIR      HAROGIC's SG_Linux_API folder (holds h2api/inc/h2_api.h)      optional
# SG_WRAPPER_DIR  folder holding HAROGIC's h2_api.py (SG_Linux_Python_Examples)   optional
# OUT_DIR         gets the same layout HAROGIC's wrappers expect:
#                   OUT_DIR/htra_api.py  + OUT_DIR/htraapi/libhtraapi.so   (analyzer)
#                   OUT_DIR/h2_api.py    + OUT_DIR/api/libh2api.so         (signal generator)
#
# Point RF Bench at it with RFBENCH_HAROGIC_DIR=OUT_DIR. Nothing from HAROGIC is stored in
# this repository; the SDK is downloaded or supplied by whoever builds.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$3"
out=$(cd "$3" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

find_inc() {  # folder holding header $2 below $1
  local h
  h=$(find "$1" -name "$2" -path '*inc*' | head -n 1)
  [ -n "$h" ] || { echo "$2 not found under $1" >&2; exit 1; }
  dirname "$h"
}

# analyzer (HTRA API, C++ header)
inc=$(find_inc "$1" htra_api.h)
[ -f "$2/htra_api.py" ] || { echo "htra_api.py not found in $2" >&2; exit 1; }
mkdir -p "$out/htraapi"
python3 "$here/gen_stubs.py" "$inc" "$here/htra_sim.cpp" "$work/htra_stubs.c" HTRA_API
g++ -std=c++17 -O2 -fPIC -c -I"$inc" "$here/htra_sim.cpp" -o "$work/htra_sim.o"
gcc -O2 -fPIC -c "$work/htra_stubs.c" -o "$work/htra_stubs.o"
g++ -shared -o "$out/htraapi/libhtraapi.so" "$work/htra_sim.o" "$work/htra_stubs.o"
cp "$2/htra_api.py" "$out/htra_api.py"
echo "simulated HAROGIC analyzer:  $out/htraapi/libhtraapi.so"

# signal generator (H2 API, C header)
if [ $# -ge 5 ]; then
  inc=$(find_inc "$4" h2_api.h)
  [ -f "$5/h2_api.py" ] || { echo "h2_api.py not found in $5" >&2; exit 1; }
  mkdir -p "$out/api"
  python3 "$here/gen_stubs.py" "$inc" "$here/h2_sim.c" "$work/h2_stubs.c" H2_API
  gcc -std=c11 -O2 -fPIC -DH2_API_EXPORTS -c -I"$inc" "$here/h2_sim.c" -o "$work/h2_sim.o"
  gcc -O2 -fPIC -c "$work/h2_stubs.c" -o "$work/h2_stubs.o"
  gcc -shared -o "$out/api/libh2api.so" "$work/h2_sim.o" "$work/h2_stubs.o" -lm
  cp "$5/h2_api.py" "$out/h2_api.py"
  echo "simulated HAROGIC generator: $out/api/libh2api.so"
fi
