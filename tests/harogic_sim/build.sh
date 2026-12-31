#!/usr/bin/env bash
# Build the simulated HAROGIC analyzer.
#
#   tests/harogic_sim/build.sh SDK_API_DIR WRAPPER_DIR OUT_DIR
#
# SDK_API_DIR  HAROGIC's SA_Linux_API folder (holds htraapi/inc/htra_api.h)
# WRAPPER_DIR  folder holding HAROGIC's htra_api.py (SA_Linux_Python_Examples)
# OUT_DIR      where to put the result:
#                OUT_DIR/htra_api.py             HAROGIC's wrapper, unchanged
#                OUT_DIR/htraapi/libhtraapi.so   the simulator
#
# Point RF Bench at it with RFBENCH_HAROGIC_DIR=OUT_DIR. Nothing from HAROGIC is
# stored in this repository; the SDK is downloaded or supplied by whoever builds.
set -euo pipefail

sdk=$(cd "$1" && pwd)
wrapper_dir=$(cd "$2" && pwd)
mkdir -p "$3/htraapi"
out=$(cd "$3" && pwd)
here=$(cd "$(dirname "$0")" && pwd)

inc=$(dirname "$(find "$sdk" -name htra_api.h -path '*inc*' | head -n 1)")
[ -f "$inc/htra_api.h" ] || { echo "htra_api.h not found under $sdk" >&2; exit 1; }
[ -f "$wrapper_dir/htra_api.py" ] || { echo "htra_api.py not found in $wrapper_dir" >&2; exit 1; }

python3 "$here/gen_stubs.py" "$inc" "$here/htra_sim.cpp" "$out/stubs.c"
g++ -std=c++17 -O2 -fPIC -c -I"$inc" "$here/htra_sim.cpp" -o "$out/htra_sim.o"
gcc -O2 -fPIC -c "$out/stubs.c" -o "$out/stubs.o"
g++ -shared -o "$out/htraapi/libhtraapi.so" "$out/htra_sim.o" "$out/stubs.o"
rm -f "$out/htra_sim.o" "$out/stubs.o" "$out/stubs.c"
cp "$wrapper_dir/htra_api.py" "$out/htra_api.py"
echo "simulated HAROGIC analyzer: $out/htraapi/libhtraapi.so"
