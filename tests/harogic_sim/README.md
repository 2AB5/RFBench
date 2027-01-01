# Simulated HAROGIC instruments

Stand-ins for HAROGIC's `libhtraapi.so` (spectrum analyzers) and `libh2api.so` (signal
generators), so the HAROGIC drivers can be tested without hardware. HAROGIC's analyzer SDK
declares a "virtual" bus, but it does not simulate a device: it opens real USB hardware.
The generator SDK has no virtual device at all. So this folder builds its own libraries:

- each is compiled against HAROGIC's own header (`htra_api.h`, `h2_api.h`), so every
  structure has the vendor layout;
- each is loaded by HAROGIC's own, unmodified wrapper (`htra_api.py`, `h2_api.py`),
  exactly as the real library is;
- each exports every function its headers declare. The ones RF Bench uses behave like a
  device: analyzer sweeps and IQ streaming; generator CW, waveform download and playback;
  device info, state and temperature for both. All others return -97 ("not supported").

Nothing from HAROGIC is stored in this repository. The headers and wrappers come from
HAROGIC's public downloads at build time.

## Build

```sh
# download HAROGIC's SDKs and build both (needs curl, unzip, gcc, g++)
tests/harogic_sim/fetch_and_build.sh /tmp/harogic-sim

# or, with the SDKs already unpacked somewhere (the last two arguments are optional)
tests/harogic_sim/build.sh path/to/SA_Linux_API path/to/SA_Linux_Python_Examples /tmp/harogic-sim \
    path/to/SG_Linux_API_2.1.43 path/to/SG_Linux_Python_Examples_2.1.43
```

## Use

```sh
RFBENCH_HAROGIC_DIR=/tmp/harogic-sim python -m pytest tests/test_harogic.py tests/test_harogic_sg.py
RFBENCH_HAROGIC_DIR=/tmp/harogic-sim rfbench   # the app sees a HAROGIC N60 and a generator
```

The simulated analyzer reads these environment variables when it is opened:

| Variable | Default | Meaning |
|---|---|---|
| `HTRA_SIM_DEVICES` | 1 | devices on the bus |
| `HTRA_SIM_MODEL` | 58 (N60) | `DeviceInfo.Model` code |
| `HTRA_SIM_MIN_HZ`, `HTRA_SIM_MAX_HZ` | 9e3, 6.3e9 | frequency range |
| `HTRA_SIM_TONES` | `1e9:-30,2.4e9:-55` | CW tones, `freq:dBm` |
| `HTRA_SIM_PULSE` | off | `width_s:period_s`: pulse every tone |
| `HTRA_SIM_NOISE` | -160 | noise density, dBm/Hz |
| `HTRA_SIM_RATE` | 122.88e6 | native IQ sample rate |
| `HTRA_SIM_OPEN_ERROR` | none | make `Device_Open` return this status |
| `HTRA_SIM_SEED` | 1 | noise seed |

The simulated generator reads these:

| Variable | Default | Meaning |
|---|---|---|
| `H2_SIM_DEVICES` | 1 | devices on the bus |
| `H2_SIM_CHANNELS` | 1 | TX channels per device |
| `H2_SIM_MODEL` | `SIM-60` | model name |
| `H2_SIM_MIN_HZ`, `H2_SIM_MAX_HZ` | 9e3, 6.3e9 | frequency range |
| `H2_SIM_MIN_DBM`, `H2_SIM_MAX_DBM` | -120, 10 | level range |
| `H2_SIM_MAX_SRATE` | 125e6 | highest playback sample rate |
| `H2_SIM_OPEN_ERROR` | none | make `device_open_*` return this status |

As HAROGIC's reconfigure example describes for the hardware, frequency, level and stream
settings take effect at `channel_start()`. The simulator models this, so a driver that
forgets to restart the channel after a change fails the tests. `h2sim_output()` reports
what the simulated RF connector carries.

## Virtual RF bus

The two simulators are connected by a virtual RF bus (`sim_bus.h`), like an ideal cable
from every simulated generator to every simulated analyzer:

- whatever a generator channel emits (CW or a looping waveform, at its frequency and
  level) is published on the bus;
- the analyzer adds every published signal to its input, in sweeps (CW as a tone, a
  waveform as its spectrum) and in IQ (the waveform itself, at the right frequency offset);
- in sweeps, the average detector shows a waveform's average spectrum. The peak detector
  shows more, up to the envelope peak (average x peak-to-average ratio) once the RBW spans
  the signal's 99 % bandwidth; a 10 % duty pulse reads its on-power with a wide RBW. This
  is a simple model, not a full detector simulation;
- the bus is a memory-mapped file, so it works within one process and across processes,
  e.g. the app with the analyzer and `rfbench-server` with the generator;
- a generator that closes releases its slot. A generator process that dies is ignored, so
  it leaves no ghost signal. Up to 8 channels can transmit at once, and their signals add.

| Variable | Default | Meaning |
|---|---|---|
| `HAROGIC_SIM_BUS` | `/tmp/harogic-sim-bus-<uid>` | bus file; `off` disconnects the instruments |

Set `HTRA_SIM_TONES=` (empty) to remove the analyzer's built-in test tones, so it sees only
what the generators send. There is no simulated mixer: with the mixer mode the analyzer sees
the IF and LO generators' own signals. The test suite uses a private bus file
(`tests/conftest.py`).

Both libraries also export `htrasim_struct_size()` / `h2sim_struct_size()` (the header's
`sizeof`). The tests use these to compare HAROGIC's Python wrappers against the headers.

## What it found

HAROGIC's analyzer Python wrapper (API 0.55.100) declares two structures shorter than the C
header does (the generator wrapper, 2.1.43, matches its header):

| Structure | Python | C |
|---|---|---|
| `MeasAuxInfo_TypeDef` | 48 bytes | 80 bytes |
| `DeviceState_TypeDef` | 64 bytes | 72 bytes |

The library writes the full C structure, so code that passes the wrapper's own classes
corrupts memory on every sweep and IQ packet. The simulator writes the full layout the same
way: HAROGIC's example call sequence, run with the wrapper's own classes, crashed with a
segmentation fault during garbage collection. RF Bench passes full-size buffers instead
(`rfbench.sdk.harogic.meas_aux_info`, `device_state`).
