#!/usr/bin/env bash
# Build the Vaunix LMS/BLX libraries from the Vaunix SDK source (Linux x86-64, Raspberry Pi arm64/armhf).
#
#   packaging/linux/build_vaunix.sh path/to/BLX_SDK_07-21-2026.zip      # or the unpacked folder
#   packaging/linux/build_vaunix.sh --system path/to/sdk                # install to /usr/local/lib (sudo)
#
# Installs liblmshid.so (USB) and libblxsock.so (Ethernet) to ~/.local/lib/vaunix, where
# RF Bench and the vaunix package look for them. Needs gcc, make and libusb-1.0 headers:
#   sudo apt install build-essential libusb-1.0-0-dev
set -euo pipefail

DEST="${HOME}/.local/lib/vaunix"
SUDO=""
if [[ "${1:-}" == "--system" ]]; then
    DEST="/usr/local/lib"; SUDO="sudo"; shift
fi
SRC="${1:?usage: build_vaunix.sh [--system] <Vaunix SDK zip or folder>}"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

if [[ -f "$SRC" ]]; then
    unzip -q "$SRC" -d "$WORK/sdk"
else
    cp -r "$SRC" "$WORK/sdk"
fi
# The SDK ships its Linux parts as tar files inside the zip.
find "$WORK/sdk" -path "*Linux*" -name "*.tar" -print0 | while IFS= read -r -d '' t; do
    mkdir -p "$WORK/src/$(basename "$t" .tar)"; tar -xf "$t" -C "$WORK/src/$(basename "$t" .tar)"
done
mkdir -p "$WORK/src"
find "$WORK/sdk" -type d \( -name liblmsusb -o -name libblxsock \) -exec cp -r {} "$WORK/src/" \; 2>/dev/null || true

USB_DIR="$(find "$WORK/src" -type d -name liblmsusb | head -n1)"
ETH_DIR="$(find "$WORK/src" -type d -name libblxsock | head -n1)"
[[ -n "$USB_DIR" || -n "$ETH_DIR" ]] || { echo "No liblmsusb/libblxsock source found in $SRC" >&2; exit 1; }

CFLAGS="-O2 -Wall -fPIC -I/usr/include/libusb-1.0"
MAKE_LDFLAGS=()
if [[ "$(uname -s)" == "Darwin" ]]; then
    # macOS (experimental): libusb from Homebrew, no librt; build as .dylib.
    CFLAGS="-O2 -Wall -fPIC $(pkg-config --cflags libusb-1.0 2>/dev/null)"
    MAKE_LDFLAGS=(LDFLAGS="-lpthread -lm $(pkg-config --libs libusb-1.0 2>/dev/null)")
fi
$SUDO mkdir -p "$DEST"
if [[ -n "$USB_DIR" ]]; then
    if ! pkg-config --exists libusb-1.0 2>/dev/null && [[ ! -f /usr/include/libusb-1.0/libusb.h ]]; then
        echo "libusb-1.0 headers missing: sudo apt install libusb-1.0-0-dev" >&2; exit 1
    fi
    echo "== Building USB library ($(uname -m))"
    (cd "$USB_DIR" && rm -f ./*.so src/*.o && make CFLAGS="$CFLAGS" ${MAKE_LDFLAGS[@]+"${MAKE_LDFLAGS[@]}"} >"$WORK/usb.log" 2>&1) || { cat "$WORK/usb.log"; exit 1; }
    if [[ "$(uname -s)" == "Darwin" ]]; then
        $SUDO install -m 0755 "$USB_DIR/liblmshid.so" "$DEST/liblmshid.dylib"
    else
        $SUDO install -m 0755 "$USB_DIR/liblmshid.so" "$DEST/"
    fi
fi
if [[ -n "$ETH_DIR" ]]; then
    echo "== Building Ethernet library ($(uname -m))"
    (cd "$ETH_DIR" && rm -f ./*.so src/*.o && make CFLAGS="$CFLAGS" ${MAKE_LDFLAGS[@]+"${MAKE_LDFLAGS[@]}"} >"$WORK/eth.log" 2>&1) || { cat "$WORK/eth.log"; exit 1; }
    if [[ "$(uname -s)" == "Darwin" ]]; then
        $SUDO install -m 0755 "$ETH_DIR/libblxsock.so" "$DEST/libblxsock.dylib"
    else
        $SUDO install -m 0755 "$ETH_DIR/libblxsock.so" "$DEST/"
    fi
fi
[[ -n "$SUDO" ]] && sudo ldconfig || true
echo "== Installed to $DEST:"; ls -1 "$DEST" | grep -E "lmshid|blxsock"
echo "USB access without root needs the udev rules: sudo packaging/linux/install_udev_rules.sh"
