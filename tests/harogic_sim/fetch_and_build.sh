#!/usr/bin/env bash
# Download HAROGIC's public Linux SDKs and Python examples, then build the simulators.
#
#   tests/harogic_sim/fetch_and_build.sh OUT_DIR
#
# Used by CI. The downloads stay in a temporary folder; only the build result
# (simulators + HAROGIC's unchanged wrappers) lands in OUT_DIR.
set -euo pipefail

sa_url=${HAROGIC_SA_SDK_URL:-https://www.harogic.com/wp-content/uploads/2026/09}
sg_url=${HAROGIC_SG_SDK_URL:-https://www.harogic.com/wp-content/uploads/2026/11}
sg_ver=${HAROGIC_SG_SDK_VERSION:-2.1.43}
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$1"
out=$(cd "$1" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

fetch() {  # url name
  curl -fsSL --retry 4 --retry-delay 5 -o "$tmp/$2.zip" "$1/$2.zip"
  # exit status 1 = warnings only (HAROGIC's SG zips use backslashes, which unzip converts)
  unzip -q -o "$tmp/$2.zip" -d "$tmp/$2" || [ $? -eq 1 ]
  chmod -R u+rwX "$tmp/$2"  # some of HAROGIC's zips store folders without search permission
}
fetch "$sa_url" SA_Linux_API
fetch "$sa_url" SA_Linux_Python_Examples
fetch "$sg_url" "SG_Linux_API_$sg_ver"
fetch "$sg_url" "SG_Linux_Python_Examples_$sg_ver"

wrapper_dir() {  # folder holding $2 below $1
  local f
  f=$(find "$1" -name "$2" | head -n 1)
  [ -n "$f" ] || { echo "SDK layout changed: $2 missing" >&2; exit 1; }
  dirname "$f"
}
"$here/build.sh" "$tmp/SA_Linux_API" "$(wrapper_dir "$tmp/SA_Linux_Python_Examples" htra_api.py)" "$out" \
  "$tmp/SG_Linux_API_$sg_ver" "$(wrapper_dir "$tmp/SG_Linux_Python_Examples_$sg_ver" h2_api.py)"
