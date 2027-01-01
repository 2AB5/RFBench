# RF Bench

Desktop app and Python API for RF bench instruments: spectrum analyzers, signal generators
and vector network analyzers from several vendors, in one interface. Runs on Windows, Linux
(x86-64 and Raspberry Pi) and macOS. Simulated instruments are built in, so everything can
be tried without hardware.

## Supported instruments

| Instrument | Type | Connection |
|---|---|---|
| Signal Hound BB60D / BB60C | Spectrum analyzer, 9 kHz – 6.4 GHz | USB 3.0 |
| Signal Hound SM435B / SM200 (SM435C / SM200C) | Spectrum analyzer, up to 43.5 GHz | USB 3.0, 10 GbE |
| Signal Hound VSG60A | Vector signal generator, 30 MHz – 6 GHz | USB 3.0 |
| HAROGIC SAE / SAM / SAN / NX series | Spectrum analyzer, up to 40 GHz by model | USB, Ethernet |
| HAROGIC vector signal generators (H2 API) | Vector signal generator | USB, Ethernet |
| Vaunix Lab Brick BLX / LMS | CW / pulsed signal generator | USB, Ethernet |
| SCPI signal generators (Keysight, R&S, Rigol, Siglent …) | CW / pulsed signal generator | LAN, VISA |
| SCPI VNAs (Keysight ENA / PNA, Copper Mountain, Siglent, R&S ZNx, LibreVNA, HAROGIC) | Vector network analyzer | LAN, VISA |

HAROGIC support is experimental: it is tested against simulated devices but not yet on
hardware.

## Features

- **Spectrum:** markers and delta markers, peak search, channel power, occupied bandwidth,
  harmonics, limit lines, averaging and hold, waterfall, drag / scroll to zoom.
- **Time and pulse:** IQ capture with pulse width, PRI, duty cycle, rise and fall time,
  overshoot, droop, ripple, frequency offset, chirp and phase-code detection (IEEE 181),
  gated power.
- **Generators:** CW, AM, FM, FSK, PSK, QAM, chirp, multitone, noise and IQ file playback
  (SigMF, WAV, CSV, NumPy); pulse modulation; frequency and level sweeps and lists, each
  step measured by an analyzer.
- **Test bench:** sequences built in a step editor or as JSON, operator prompts, DUT serial
  numbers, run history with yield, production mode, HTML / PDF / CSV reports.
- **Corrections:** cable, attenuator and amplifier loss tables (CSV or Touchstone), so
  readings and levels refer to the DUT.
- **Mixer mode:** an IF and an LO generator driven as one generator at RF.
- **VNA:** S-parameter sweeps, markers, Touchstone export, S21 straight into a loss table.
- **Tools:** SCPI console, pulse calculator, SigMF viewer with spectrogram and annotations.
- **Remote bench:** run `rfbench-server` on the computer the instruments are plugged into
  (for example a Raspberry Pi) and use them from another PC.

## Install

Download the package for your platform from [Releases](../../releases). Each archive has a
README with the setup steps.

On Windows, run `RFBench-<version>-win64-setup.exe` (per-user install, no admin rights
needed; your `sdk` folder is kept on updates) or unzip `RFBench-<version>-win64.zip`
anywhere. The builds are not code-signed, so SmartScreen may ask for confirmation the first
time (More info → Run anyway).

## Vendor libraries

Vendor libraries are not included. Copy them into the `sdk` folder next to the app, or set
`RFBENCH_SDK_DIR` to their folder. [`sdk/README.md`](sdk/README.md) has the details for
each vendor.

| Instrument | Files | From |
|---|---|---|
| BB60 | `bb_api.dll`, `ftd2xx.dll` / `libbb_api.so` | Signal Hound SDK |
| SM | `sm_api.dll` / `libsm_api.so` | Signal Hound SDK |
| VSG60 | `vsg_api.dll` / `libvsg_api.so` | Signal Hound SDK |
| Vaunix | `vnx_fmsynth64.dll`, `VNX_Eth_BLX64.dll` / `liblmshid.so`, `libblxsock.so` | Vaunix SDK |
| HAROGIC analyzers | `htra_api.py` and the HTRA API library, in `sdk/harogic` | HAROGIC Spectrum Analyzer SDK |
| HAROGIC generators | `h2_api.py` and the H2 API library, in `sdk/harogic` | HAROGIC Signal Generator SDK |

Vaunix control uses [py-vaunix](https://github.com/2AB5/py-vaunix). On Linux, build the
Vaunix libraries with `packaging/linux/build_vaunix.sh path/to/BLX_SDK.zip`, and install
the USB rules with `packaging/linux/install_udev_rules.sh`.

SCPI instruments need no vendor library. LAN instruments use a raw socket (port 5025 by
default); for USB, GPIB or serial instruments install the `visa` extra and give a VISA
resource string as the address.

## Run from source

Python 3.12 or newer.

```
pip install -e ".[gui]"
rfbench                 # desktop app
rfbench --sim           # with simulated instruments
rfbench-cli --help      # command line
rfbench-server --help   # remote bench server
```

## Python API

```python
import asyncio
from rfbench.core import AnalyzerController, GeneratorController
from rfbench.core.measurements import find_peaks

async def main():
    async with AnalyzerController.from_address("bb60") as sa, \
               GeneratorController.from_address("vsg60") as sg:
        await sg.set_frequency(1e9)
        await sg.set_level(-20)
        await sg.set_rf(True)
        await sa.update(center_hz=1e9, span_hz=1e6, rbw_hz=10e3, ref_level_dbm=0)
        print(find_peaks(await sa.sweep(), 1)[0])

asyncio.run(main())
```

Addresses look like `bb60`, `sm:12345`, `sm@192.168.2.10`, `harogic`, `vaunix:12345` or
`scpi-sg@192.168.1.20`; `sim-analyzer` and `sim-generator` are simulated. More in
[`examples/`](examples/README.md): corrections, test sequences, pulse analysis to SigMF,
mixer mode and SCPI. Every example runs without hardware with `--sim`.

## Development

```
pip install -e ".[gui,dev]"
pytest
```

The HAROGIC tests run against simulated devices built from HAROGIC's public SDKs; see
[`tests/harogic_sim`](tests/harogic_sim/README.md). Without them those tests are skipped.

Build a package with PyInstaller:

```
pip install -r packaging/requirements-build.txt
pyinstaller packaging/rfbench.spec
```

GitHub Actions runs the tests on Windows, Linux and macOS for every push, and builds and
self-tests the release packages.

## Project layout

```
src/rfbench/
  instruments/   drivers (one per instrument family) and simulated instruments
  sdk/           vendor library loading and bindings
  core/          controllers, measurements, waveforms, sequences, corrections
  gui/           desktop app (PySide6)
  remote/        remote bench server and client
examples/        scripts for the Python API
tests/           test suite and the HAROGIC simulators
packaging/       PyInstaller spec, installers, Linux desktop files
docs/            hardware test checklist and release notes
```
