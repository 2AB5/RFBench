# RFBench

Desktop app and Python API for RF bench instruments: Signal Hound spectrum analyzers and
vector signal generators, HAROGIC spectrum analyzers and signal generators, Vaunix Lab Brick signal generators, and SCPI signal generators and
vector network analyzers. Windows, Linux (x86-64, Raspberry Pi) and macOS.

| Instrument | Type | Connection |
|---|---|---|
| Signal Hound BB60D / BB60C | Spectrum analyzer, 9 kHz - 6.4 GHz | USB 3.0 |
| Signal Hound SM435B / SM200 (SM435C, SM200C over 10GbE) | Spectrum analyzer, up to 43.5 GHz | USB 3.0, Ethernet |
| HAROGIC SAE / SAM / SAN / NX series (experimental) | Spectrum analyzer, 9 kHz - 4.5 to 40 GHz by model | USB, Ethernet |
| HAROGIC vector signal generators, H2 API (experimental) | Vector signal generator | USB, Ethernet |
| Signal Hound VSG60A | Vector signal generator, 30 MHz - 6 GHz | USB 3.0 |
| Vaunix BLX / LMS (e.g. BLX-403-20) | CW / pulsed signal generator | USB, Ethernet |
| SCPI signal generators (Keysight, R&S, Rigol, Siglent ...) | CW / pulsed signal generator | LAN, VISA |
| SCPI VNAs: Keysight ENA / PNA, Copper Mountain, Siglent, R&S ZNx, LibreVNA, HAROGIC | Vector network analyzer | LAN, VISA |

Simulated instruments are included, so everything can be tried without hardware.

## Features

- Spectrum: markers and delta markers, peak search, channel power, occupied bandwidth,
  harmonics, limit lines, trace averaging and hold, waterfall.
- Time / pulse (IQ capture): pulse width, PRI, duty cycle, rise/fall time, overshoot, droop,
  ripple, frequency offset, chirp and phase-code detection (IEEE 181), gated power.
- Generators: CW, AM, FM, FSK, PSK, QAM, chirp, multitone, noise, IQ file playback (SigMF,
  WAV, CSV, NumPy); pulse modulation; frequency / level sweeps and lists, measured by an
  analyzer at each step.
- Test bench: sequences built in a step editor (or JSON), operator prompts, DUT serial
  numbers, run history with yield, production mode, HTML / PDF / CSV reports.
- Corrections: cable / attenuator / amplifier loss tables (CSV or Touchstone) on analyzers and
  generators, so readings and levels refer to the DUT.
- Mixer mode: an IF generator and an LO generator driven as one generator at RF.
- VNA: S-parameter sweeps, markers, Touchstone export, S21 straight into a loss table.
- SCPI console for any LAN / VISA instrument.
- Pulse calculator: expected spectrum peak and zero-span power for a pulsed carrier.
- Remote bench: run `rfbench-server` on the computer the instruments are plugged into
  (e.g. a Raspberry Pi) and control them from another PC.
- IQ recordings: SigMF viewer with spectrogram and annotations; trace / plot export.

## Download

Packages for Windows, Linux x86-64, Linux arm64 (Raspberry Pi) and macOS are on the
[Releases](../../releases) page. Each archive has a README with the setup steps.

On Windows, either run `RFBench-<version>-win64-setup.exe` (installs for your user without
admin rights, Start menu entry, uninstaller; your `sdk` DLLs are kept on updates) or unzip
`RFBench-<version>-win64.zip` anywhere. Both are unsigned, so Windows SmartScreen may ask
for confirmation the first time (More info → Run anyway).

## Vendor libraries

The vendor libraries are not included. Copy them into the `sdk` folder next to the app
(see `sdk/README.md`), or point `RFBENCH_SDK_DIR` at their folder.

| Instrument | Library | Source |
|---|---|---|
| BB60 | `bb_api.dll` + `ftd2xx.dll` / `libbb_api.so` | Signal Hound SDK |
| SM | `sm_api.dll` / `libsm_api.so` | Signal Hound SDK |
| VSG60 | `vsg_api.dll` / `libvsg_api.so` | Signal Hound SDK |
| Vaunix | `vnx_fmsynth64.dll`, `VNX_Eth_BLX64.dll` / `liblmshid.so`, `libblxsock.so` | Vaunix SDK |

Vaunix control uses [py-vaunix](https://github.com/2AB5/py-vaunix). On Linux, build the
Vaunix libraries with `packaging/linux/build_vaunix.sh path/to/BLX_SDK.zip`.

SCPI instruments need no vendor library: LAN instruments use a raw socket (port 5025 by
default). For USB, GPIB or serial SCPI instruments, install `pyvisa` and `pyvisa-py` (or a
system VISA) and give the VISA resource string as the address.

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

More in [`examples/`](examples/README.md): corrections, test sequences with history, pulse
analysis to SigMF, mixer mode, and SCPI (raw commands, SCPI generators, VNAs, command scripts).
Every example runs without hardware with `--sim`.

## Tests

```
pip install -e ".[gui,dev]"
pytest
```

## Build

```
pip install -r packaging/requirements-build.txt
pyinstaller packaging/rfbench.spec
```

Releases are built and self-tested on GitHub Actions for every platform.
