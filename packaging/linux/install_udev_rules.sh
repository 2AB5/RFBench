#!/usr/bin/env bash
# Let non-root users open Signal Hound and Vaunix USB instruments. Run once with sudo.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
install -m 0644 "$HERE/99-rfbench.rules" /etc/udev/rules.d/99-rfbench.rules
udevadm control --reload-rules
udevadm trigger
echo "Installed /etc/udev/rules.d/99-rfbench.rules. Unplug and replug the instruments."
