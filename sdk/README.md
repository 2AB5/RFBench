# Vendor SDK files

Copy the 64-bit Windows DLLs from the Signal Hound SDK
(https://signalhound.com/software/signal-hound-software-development-kit-sdk/)
into this folder. Git ignores them; the Windows build script copies them
into the release.

| File | From the SDK folder | Needed for |
|---|---|---|
| `bb_api.dll` | `device_apis/bb_series/lib/win/vs2019/x64/` | BB60D |
| `ftd2xx.dll` | same folder as `bb_api.dll` | BB60D (USB driver dependency) |
| `sm_api.dll` | `device_apis/sm_series/lib/win/vs2019/x64/` | SM435B / SM200 |
| `vsg_api.dll` | `device_apis/vsg60_series/lib/win/vs2019/x64/` | VSG60A |

The exact folder names vary between SDK releases. Use the **x64** builds.
Copy any other DLLs that sit next to an API DLL in the SDK as well.

The DLLs need the Microsoft Visual C++ 2015–2022 x64 runtime
(`vc_redist.x64.exe`). Most PCs with Signal Hound software installed have it.

You can also leave the DLLs where they are and point the app at them:

* set the environment variable `RFBENCH_SDK_DIR` to a folder (several folders
  can be separated with `;`), or
* put them on `PATH`, or
* install Signal Hound Spike / VSG software. The app checks
  `C:\Program Files\Signal Hound\...` too.

On startup the app logs which DLL it loaded and its API version
(Help → About also shows them).

## HAROGIC spectrum analyzers (experimental)

RF Bench uses HAROGIC's own Python wrapper, `htra_api.py`, and the HTRA API library from
HAROGIC's SDK downloads (https://www.harogic.com, "Spectrum Analyzer SDK"). HAROGIC's
software does not need to be running. Put the files in `sdk/harogic/` (or set
`RFBENCH_HAROGIC_DIR` to their folder):

**Windows**: copy the contents of HAROGIC's `SA_Python_Examples` folder: `htra_api.py`
and its `HTRA_API\x64\htra_api\` folder (the DLLs). Install HAROGIC's USB driver as well.

**Linux**: copy `htra_api.py` from `SA_Linux_Python_Examples`. For the library, either
run HAROGIC's `install_htraapi_lib.sh` from `SA_Linux_API` (installs to `/opt/htraapi`
and adds the USB rules), or copy `SA_Linux_API/htraapi/lib/x86_64` (or `aarch64`) to
`sdk/harogic/htraapi/`.

Addresses: `harogic` (first USB device), `harogic:1` (device number), and
`harogic@192.168.1.100` for NX units on Ethernet (port 5000 unless given).

The HTRA library keeps calibration data in a `CalFile` folder next to the running
program (`RFBench.exe`, or the Python interpreter when run from source).

Tested against a simulated device built from HAROGIC's SDK header
(`tests/harogic_sim`), with API 0.55.100. Not yet tested on real hardware: please report
what works.

## HAROGIC signal generators (experimental)

Same folder (`sdk/harogic/` or `RFBENCH_HAROGIC_DIR`), HAROGIC's H2 SDK
("Signal Generator SDK"):

**Windows**: copy `h2_api.py` from HAROGIC's SG Python examples and its `api\x64\` folder
(with `h2_api.dll`).

**Linux**: copy `h2_api.py` from `SG_Linux_Python_Examples_<version>`. For the library,
either run HAROGIC's `install_h2_lib.sh` from `SG_Linux_API_<version>` (installs to
`/opt/h2api` and adds the USB rules), or copy its `h2api/lib/x86_64` (or `aarch64`) folder
to `sdk/harogic/api/`.

Addresses: `harogic-sg` (first USB device), `harogic-sg:1`, `harogic-sg@192.168.1.100`.
CW and IQ waveform playback, so RF Bench's modulations and pulses work. The level is that
of a full-scale waveform, as for the VSG60. Calibration data goes in a `CalFile` folder next to the
running program, as for the analyzers.

Tested against a simulated device built from HAROGIC's H2 header (API 2.1.43). Not yet
tested on real hardware.
