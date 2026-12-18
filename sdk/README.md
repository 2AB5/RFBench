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
