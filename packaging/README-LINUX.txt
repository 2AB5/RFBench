RF Bench - Linux / Raspberry Pi
===============================

linux-x86_64: Ubuntu 22.04+, Debian 12+ and similar (64-bit PC).
linux-arm64 : Raspberry Pi 4/5 with the 64-bit Raspberry Pi OS "Trixie" (or Ubuntu 24.04+ arm64).

1. Unpack:            tar -xzf RFBench-<version>-<platform>.tar.gz
2. Qt libraries:      sudo apt install libegl1 libgl1 libxkbcommon-x11-0 libxcb-cursor0 libfontconfig1
3. USB permissions:   sudo RFBench/linux-setup/install_udev_rules.sh   (then replug the instruments)
4. Run:               RFBench/RFBench          (or RFBench/RFBench --sim to try without hardware)

Vendor libraries go in RFBench/sdk (or /usr/local/lib):
  Signal Hound: libbb_api.so (+ libftd2xx.so), libsm_api.so, libvsg_api.so from the Signal Hound SDK
                (Linux builds; check the SDK for arm64 builds before using a Raspberry Pi).
  Vaunix:       build from the Vaunix SDK source on this computer:
                RFBench/linux-setup/build_vaunix.sh path/to/BLX_SDK.zip

Lab server (instruments on this computer, app on another):
  The packaged app is the desktop GUI. For a headless server use the Python install instead:
      git clone <repository> && cd <repository>
      packaging/linux/install.sh --server --service --vaunix-sdk path/to/BLX_SDK.zip
  then on your PC: Add instrument -> Remote bench -> this computer's address and the token
  printed by 'rfbench-server --show-token'.

Check an install:  RFBench/RFBench --self-test report.json   (exit code 0 = pass)
