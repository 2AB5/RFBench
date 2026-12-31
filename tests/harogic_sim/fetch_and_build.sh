#!/usr/bin/env bash
# Download HAROGIC's public Linux SDK and Python examples, then build the simulator.
#
#   tests/harogic_sim/fetch_and_build.sh OUT_DIR
#
# Used by CI. The downloads stay in a temporary folder; only the build result
# (simulator + HAROGIC's unchanged htra_api.py) lands in OUT_DIR.
set -euo pipefail

base=${HAROGIC_SDK_URL:-https://www.harogic.com/wp-content/uploads/2026/09}
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$1"
out=$(cd "$1" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

for name in SA_Linux_API SA_Linux_Python_Examples; do
  curl -fsSL --retry 4 --retry-delay 5 -o "$tmp/$name.zip" "$base/$name.zip"
  unzip -q -o "$tmp/$name.zip" -d "$tmp/$name"
done

header=$(find "$tmp/SA_Linux_API" -name htra_api.h -path '*inc*' | head -n 1)
wrapper=$(find "$tmp/SA_Linux_Python_Examples" -name htra_api.py | head -n 1)
[ -n "$header" ] && [ -n "$wrapper" ] || { echo "SDK layout changed: htra_api.h or htra_api.py missing" >&2; exit 1; }
grep -E "API_Version|define\s+API_Version" "$header" | head -n 1 || true
"$here/build.sh" "$(dirname "$(dirname "$(dirname "$header")")")" "$(dirname "$wrapper")" "$out"
