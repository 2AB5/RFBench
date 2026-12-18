RF Bench - macOS (Apple silicon)
================================

1. Unzip and move RFBench.app to Applications.
2. The app is not notarised yet: the first time, right-click RFBench.app -> Open -> Open.
3. Try it without hardware: Instruments -> Add simulated analyzer / generator.

Instruments on a Mac
  The Mac is mainly meant as a remote client: keep the instruments on a lab computer
  (for example a Raspberry Pi) running 'rfbench-server', then use
  Add instrument -> Remote bench with that computer's address and token.

  Direct USB control on macOS depends on vendor libraries for macOS:
    Signal Hound: check the Signal Hound SDK for macOS builds (put .dylib files in
                  RFBench.app/Contents/MacOS/sdk or /usr/local/lib).
    Vaunix:       experimental - build from the SDK source with Homebrew libusb:
                  brew install libusb pkg-config && linux-setup/build_vaunix.sh path/to/BLX_SDK.zip

Check an install:  RFBench.app/Contents/MacOS/RFBench --self-test ~/report.json
