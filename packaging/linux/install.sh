#!/usr/bin/env bash
# Install RF Bench on Linux (Ubuntu/Debian, Raspberry Pi OS 64-bit "Trixie").
#
#   packaging/linux/install.sh                      # desktop app + command line tools
#   packaging/linux/install.sh --server             # headless instrument server (no GUI packages)
#   packaging/linux/install.sh --server --service   # ... and start it at boot (systemd)
#   packaging/linux/install.sh --vaunix-sdk ~/BLX_SDK_07-21-2026.zip   # also build the Vaunix libraries
#
# Installs into ~/.local/share/rfbench/venv and links rfbench, rfbench-cli, rfbench-server
# and vaunix into ~/.local/bin. Re-run to update.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
SERVER_ONLY=0; SERVICE=0; VAUNIX_SDK=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --server) SERVER_ONLY=1 ;;
        --service) SERVICE=1 ;;
        --vaunix-sdk) VAUNIX_SDK="$2"; shift ;;
        -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
        *) echo "unknown option $1" >&2; exit 1 ;;
    esac
    shift
done

PY="${PYTHON:-python3}"
"$PY" - <<'EOF' || { echo "Python 3.11 or newer is required" >&2; exit 1; }
import sys; assert sys.version_info >= (3, 11)
EOF

if command -v apt-get >/dev/null; then
    PKGS="python3-venv python3-pip libusb-1.0-0"
    [[ -n "$VAUNIX_SDK" ]] && PKGS="$PKGS build-essential libusb-1.0-0-dev unzip"
    # Qt (PySide6) needs these on minimal / Raspberry Pi OS Lite images.
    [[ $SERVER_ONLY -eq 0 ]] && PKGS="$PKGS libegl1 libgl1 libxkbcommon-x11-0 libxcb-cursor0 libfontconfig1 libdbus-1-3"
    echo "== System packages: $PKGS"
    sudo apt-get install -y $PKGS
fi

VENV="$HOME/.local/share/rfbench/venv"
echo "== Python environment: $VENV"
"$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install --upgrade pip >/dev/null
if [[ $SERVER_ONLY -eq 1 ]]; then
    "$VENV/bin/python" -m pip install "$REPO"
else
    if ! "$VENV/bin/python" -m pip install "$REPO[gui]"; then
        echo "PySide6 did not install. On Raspberry Pi use the 64-bit Raspberry Pi OS 'Trixie' (glibc 2.39+)," >&2
        echo "or install only the server here (--server) and run the app on another computer." >&2
        exit 1
    fi
fi

mkdir -p "$HOME/.local/bin"
TOOLS="rfbench-cli rfbench-server vaunix"
[[ $SERVER_ONLY -eq 0 ]] && TOOLS="rfbench $TOOLS"
for tool in $TOOLS; do
    [[ -x "$VENV/bin/$tool" ]] && ln -sf "$VENV/bin/$tool" "$HOME/.local/bin/$tool"
done

if [[ -n "$VAUNIX_SDK" ]]; then
    bash "$HERE/build_vaunix.sh" "$VAUNIX_SDK"
fi

echo "== USB permissions (Signal Hound, Vaunix)"
sudo bash "$HERE/install_udev_rules.sh"

if [[ $SERVER_ONLY -eq 0 ]]; then
    APPS="$HOME/.local/share/applications"
    mkdir -p "$APPS"
    sed "s|@BIN@|$HOME/.local/bin|g" "$HERE/rfbench.desktop" > "$APPS/rfbench.desktop"
fi

if [[ $SERVICE -eq 1 ]]; then
    UNIT_DIR="$HOME/.config/systemd/user"
    mkdir -p "$UNIT_DIR"
    sed "s|@BIN@|$HOME/.local/bin|g" "$HERE/rfbench-server.service" > "$UNIT_DIR/rfbench-server.service"
    systemctl --user daemon-reload
    systemctl --user enable --now rfbench-server.service
    # Keep the user service running without an active login (headless Pi).
    sudo loginctl enable-linger "$USER" || true
    echo "== Server running. Token: $("$HOME/.local/bin/rfbench-server" --show-token)"
fi

echo
echo "Done. Make sure ~/.local/bin is on your PATH."
[[ $SERVER_ONLY -eq 0 ]] && echo "Start the app with: rfbench"
echo "Share this computer's instruments with: rfbench-server   (token: rfbench-server --show-token)"
