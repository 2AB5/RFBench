# Simulated HAROGIC analyzer

A stand-in for HAROGIC's `libhtraapi.so`, so the HAROGIC driver can be tested without
hardware. HAROGIC's SDK declares a "virtual" bus, but it does not simulate a device: it
opens real USB hardware. So this folder builds its own library:

- it is compiled against HAROGIC's own `htra_api.h`, so every structure has the vendor layout;
- it is loaded by HAROGIC's own, unmodified `htra_api.py`, exactly as the real library is;
- it exports every function the header declares. The ones RF Bench uses behave like a
  device (sweeps, IQ streaming, device info and state). All others return
  `APIRETVAL_ERROR_NotSupported` (-97).

Nothing from HAROGIC is stored in this repository. The header and wrapper come from
HAROGIC's public downloads at build time.

## Build

```sh
# download HAROGIC's SDK and build (needs curl, unzip, g++)
tests/harogic_sim/fetch_and_build.sh /tmp/harogic-sim

# or, with the SDK already unpacked somewhere
tests/harogic_sim/build.sh path/to/SA_Linux_API path/to/SA_Linux_Python_Examples /tmp/harogic-sim
```

## Use

```sh
RFBENCH_HAROGIC_DIR=/tmp/harogic-sim python -m pytest tests/test_harogic.py
RFBENCH_HAROGIC_DIR=/tmp/harogic-sim rfbench          # the app sees a HAROGIC N60
```

The simulated device reads these environment variables when it is opened:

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

## What it found

HAROGIC's Python wrapper (API 0.55.100) declares two structures shorter than the C header
does:

| Structure | Python | C |
|---|---|---|
| `MeasAuxInfo_TypeDef` | 48 bytes | 80 bytes |
| `DeviceState_TypeDef` | 64 bytes | 72 bytes |

The library writes the full C structure, so code that passes the wrapper's own classes
corrupts memory on every sweep and IQ packet. The simulator writes the full layout the same
way: HAROGIC's example call sequence, run with the wrapper's own classes, crashed with a
segmentation fault during garbage collection. RF Bench passes full-size buffers instead
(`rfbench.sdk.harogic.meas_aux_info`, `device_state`).
