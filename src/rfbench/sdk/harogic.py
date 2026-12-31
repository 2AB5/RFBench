"""Load HAROGIC's own Python wrappers and libraries.

* spectrum analyzers: ``htra_api.py`` and the HTRA API library (``libhtraapi.so`` / ``htra_api.dll``);
* signal generators: ``h2_api.py`` and the H2 API library (``libh2api.so`` / ``h2_api.dll``).

RF Bench does not carry its own bindings for HAROGIC instruments: HAROGIC ships ctypes
wrappers with its SDKs, and those are what is used. This module finds the wrappers and the
libraries, imports the wrappers under private names, and adds the few things they lack.
For the analyzer wrapper that is:

* a fixed load location (the Linux wrapper loads ``./htraapi/libhtraapi.so`` relative to
  the *current directory*, the Windows wrapper ``HTRA_API/x64/htra_api/htra_api.dll``
  relative to itself);
* full-size buffers for the two structures the wrapper declares too short
  (``MeasAuxInfo_TypeDef`` and ``DeviceState_TypeDef``; the library writes the layout of
  ``htra_api.h``, which is longer, so the wrapper's own classes overflow);
* status codes turned into exceptions, with names.

Where the files go (any of these, first match wins)::

    $RFBENCH_HAROGIC_DIR/                  folder with htra_api.py
    <app>/sdk/harogic/                     (next to RFBench.exe, or <repo>/sdk/harogic)
    ~/.local/lib/rfbench/harogic/

Analyzers. Linux: copy ``htra_api.py`` from HAROGIC's SA_Linux_Python_Examples there and either
run HAROGIC's ``install_htraapi_lib.sh`` (installs to /opt/htraapi) or put the library folder
next to it as ``htraapi/`` (holding ``libhtraapi.so`` and its dependencies).
Windows: copy HAROGIC's SA_Python_Examples folder content there, i.e. ``htra_api.py`` plus
its ``HTRA_API/x64/htra_api/`` folder.

Generators. Linux: copy ``h2_api.py`` from SG_Linux_Python_Examples there and either run
HAROGIC's ``install_h2_lib.sh`` (installs to /opt/h2api) or put the library folder next to it
as ``api/``. Windows: copy ``h2_api.py`` plus its ``api/x64/`` folder.

HAROGIC's files are HAROGIC's: RF Bench never redistributes them.
"""

from __future__ import annotations

import ctypes
import importlib.util
import logging
import os
import platform
import sys
import tempfile
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

from ._lib import SdkError, SdkNotFoundError, search_dirs

log = logging.getLogger("rfbench.sdk.harogic")

HAROGIC_DIR_ENV = "RFBENCH_HAROGIC_DIR"
WRAPPER = "htra_api.py"
#: The API version this integration was written and tested against.
TESTED_API_VERSION = (0, 55, 100)

# Status codes from htra_api.h. Some negative codes are warnings and the 100xx codes are
# errors, so the sign alone does not tell; the name does.
STATUS_NAMES: dict[int, str] = {
    0: "NoError", -1: "ERROR_BusOpenFailed", -3: "ERROR_RFACalFileIsMissing",
    -4: "ERROR_IFACalFileIsMissing", -5: "ERROR_DeviceConfigFileIsMissing",
    -6: "ERROR_DeviceSpecFileIsMissing", -7: "ERROR_UpdateStrategyFailed", -8: "ERROR_BusError",
    -9: "ERROR_BusDataError", -10: "WARNING_BusTimeOut", -11: "ERROR_BusDownLoad",
    -12: "WARNING_IFOverflow", -14: "WARNING_ReconfigurationIsRecommended",
    -15: "WARNING_ClockUnlocked_SYSCLK", -16: "WARNING_ClockUnlocked_ADCCLK",
    -17: "WARNING_ClockUnlocked_RXIFLO", -18: "WARNING_ClockUnlocked_RXRFLO",
    -19: "WARNING_ADCConfigError", -20: "ERROR_OpenFileFailed", -21: "ERROR_ExecuteUpdateError",
    -22: "ERROR_FirmwareEraseError", -23: "ERROR_FirmwareDownloadError", -24: "ERROR_UpdateExitError",
    -25: "ERROR_SysPowerMode_ParamOutRange", -26: "ERROR_SysPowerMode_UpdateFailed",
    -29: "WARNING_TxLevelCalFileIsMissing", -30: "WARNING_TxLevelExceededRefLevel",
    -33: "WARNING_DefaultRFACalFileIsLoaded", -34: "WARNING_DefaultIFACalFileIsLoaded",
    -36: "WARNING_ClockRelocked_SYSCLK", -37: "WARNING_ClockRelocked_ADCCLK",
    -38: "WARNING_ClockRelocked_RXIFLO", -39: "WARNING_ClockRelocked_RXRFLO",
    -42: "WARNING_DefaultTxLevelCalFileIsLoaded", -43: "ERROR_IQCalFileIsMissing",
    -44: "WARNING_DefaultIQCalFileIsLoaded", -45: "ERROR_QueryResultsIncorrect", -46: "ERROR_ADCState",
    -47: "ERROR_Options_Missing", -48: "ERROR_CableLossFileIsMissing",
    -49: "ERROR_FirmwareVersionMismatch", -50: "WARNING_QECFileIsMissing",
    -51: "WARNING_DefaultQECFileIsLoaded", -97: "ERROR_NotSupported", -98: "ERROR_ParamOutRange",
    -99: "ERROR_FunctionInternalError", -201: "ERROR_DecimateFactorOutRange",
    -202: "ERROR_IQSDataFormatError", -203: "WARNING_CarrierLoss", -204: "WARNING_MeasUpdate",
    -301: "LastPacket", -302: "TriggerMissed", -303: "WARNING_LastPacketwithTriggerMissed",
    -304: "WARNING_DataNotReady", -305: "WARNING_ClockUnlocked_AUXS",
    10054: "ERROR_ETHDisconnected", 10060: "ERROR_ETHTimeOut", 10062: "ERROR_ETHDataError",
    10068: "ERROR_NoDeviceExist", 10069: "ERROR_DeviceNotFound", 10079: "ERROR_DeviceInfoError",
}
#: Errors worth retrying or reconnecting for.
TRANSIENT = frozenset({-8, -9, 10054, 10060, 10062})
WARNING_IF_OVERFLOW = -12
WARNING_RECONFIGURE = -14

#: DeviceInfo.Model -> product core name (DeviceClass_TypeDef in htra_api.h).
MODEL_NAMES: dict[int, str] = {
    **{c: "SAE-90" for c in range(10, 16)}, **{c: "SAE-200" for c in range(20, 24)},
    33: "TRX-60", 34: "TRX-60", 40: "ZRX-200", 53: "N60", 54: "M60", 55: "N45", 56: "M80", 57: "M60",
    58: "N60", 59: "N45", 60: "E310", 61: "E310", 65: "N45", 66: "N60", 67: "N90", 68: "PN90", 69: "N91",
    70: "E330", 80: "TX90", 90: "N400", 91: "N400", 92: "N400", 93: "N150", 94: "N400", 95: "N400",
    96: "N400", 100: "Simulator", 110: "RX90", 120: "A24", 121: "A24", 130: "C24",
}


def status_name(code: int) -> str:
    return STATUS_NAMES.get(code, f"status {code}")


def is_error(code: int) -> bool:
    if code == 0:
        return False
    name = STATUS_NAMES.get(code)
    if name is None:
        return code < 0 or code >= 10000
    return name.startswith("ERROR")


def decode_version(v: int) -> tuple[int, int, int]:
    return (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF


# ---- finding the files ---------------------------------------------------------------------

def _arch_dir() -> str:
    m = platform.machine().lower()
    return {"amd64": "x86_64", "x86_64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(
        m, "armv7" if m.startswith("arm") else m)


def candidate_dirs() -> list[Path]:
    dirs = [Path(p) for p in os.environ.get(HAROGIC_DIR_ENV, "").split(os.pathsep) if p.strip()]
    dirs += [d / "harogic" for d in search_dirs()]
    dirs.append(Path.home() / ".local" / "lib" / "rfbench" / "harogic")
    return dirs


def find_wrapper(name: str = WRAPPER) -> Path:
    for d in candidate_dirs():
        if (d / name).is_file():
            return d / name
    examples = ("SA_Linux_Python_Examples or SA_Python_Examples" if name == WRAPPER
                else "SG_Linux_Python_Examples or SG_Python_Examples")
    raise SdkNotFoundError(
        f"HAROGIC's {name} not found. Copy it from HAROGIC's Python examples ({examples}) into the "
        f"'sdk/harogic' folder next to RF Bench, or set {HAROGIC_DIR_ENV}. "
        f"Looked in: {', '.join(str(d) for d in candidate_dirs())}")


def find_linux_library(wrapper_dir: Path) -> Path:
    """Folder holding libhtraapi.so for the Linux wrapper."""
    for d in (wrapper_dir / "htraapi", wrapper_dir / "htraapi" / "lib" / _arch_dir(),
              Path("/opt/htraapi/lib") / _arch_dir()):
        if (d / "libhtraapi.so").exists() or any(d.glob("libhtraapi.so.*")):
            return d
    raise SdkNotFoundError(
        f"libhtraapi.so not found next to {wrapper_dir / WRAPPER} (htraapi/) or in /opt/htraapi/lib/"
        f"{_arch_dir()}. Run HAROGIC's install_htraapi_lib.sh or copy its htraapi/lib/{_arch_dir()} folder "
        f"to {wrapper_dir / 'htraapi'}.")


# ---- loading -------------------------------------------------------------------------------

_lock = threading.Lock()
_module: ModuleType | None = None
_shim_dir: tempfile.TemporaryDirectory | None = None


def _import_wrapper(path: Path, module_name: str = "rfbench_htra_api") -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise SdkNotFoundError(f"cannot import {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_linux(wrapper: Path) -> ModuleType:
    global _shim_dir
    libdir = find_linux_library(wrapper.parent).resolve()
    lib = libdir / "libhtraapi.so"
    if not lib.exists():
        versions = sorted(libdir.glob("libhtraapi.so.*"))
        lib = versions[-1]
    # Load by absolute path first (dependencies resolve through its RUNPATH=$ORIGIN, and a
    # failure gives a clear message); the wrapper's relative load then finds the same object.
    try:
        ctypes.CDLL(str(lib), mode=ctypes.RTLD_GLOBAL)
    except OSError as exc:
        raise SdkNotFoundError(f"Could not load {lib}: {exc}") from exc
    # The wrapper opens "./htraapi/libhtraapi.so": give it a folder where that path exists.
    _shim_dir = tempfile.TemporaryDirectory(prefix="rfbench-htra-")
    link = Path(_shim_dir.name) / "htraapi"
    os.symlink(libdir, link, target_is_directory=True)
    if not (link / "libhtraapi.so").exists():  # only versioned names in the folder
        link.unlink()
        link.mkdir()
        os.symlink(lib, link / "libhtraapi.so")
    old = os.getcwd()
    os.chdir(_shim_dir.name)
    try:
        return _import_wrapper(wrapper)
    finally:
        os.chdir(old)


def _load_windows(wrapper: Path) -> ModuleType:
    sub = "x64" if sys.maxsize > 2**32 else "x86"
    dll_dir = wrapper.parent / "HTRA_API" / sub / "htra_api"
    if not (dll_dir / "htra_api.dll").is_file():
        raise SdkNotFoundError(f"{dll_dir / 'htra_api.dll'} not found: copy HAROGIC's HTRA_API folder next to "
                               f"{wrapper}")
    from ._lib import _DLL_DIR_HANDLES
    key = os.path.normcase(str(dll_dir))
    if key not in _DLL_DIR_HANDLES:
        _DLL_DIR_HANDLES[key] = os.add_dll_directory(str(dll_dir))  # its own dependencies
    return _import_wrapper(wrapper)


def load() -> ModuleType:
    """HAROGIC's wrapper module (imported once). Raises SdkNotFoundError."""
    global _module
    with _lock:
        if _module is None:
            wrapper = find_wrapper()
            try:
                mod = _load_windows(wrapper) if sys.platform == "win32" else _load_linux(wrapper)
            except SdkNotFoundError:
                raise
            except OSError as exc:
                raise SdkNotFoundError(f"HAROGIC API failed to load from {wrapper.parent}: {exc}") from exc
            if not hasattr(mod, "dll"):
                raise SdkNotFoundError(f"{wrapper} does not look like HAROGIC's htra_api.py (no 'dll')")
            _module = mod
            log.info("Loaded HAROGIC wrapper %s (API %s)", wrapper, ".".join(map(str, api_version(mod))))
        return _module


def api_version(mod: ModuleType | None = None) -> tuple[int, int, int]:
    mod = mod or load()
    return decode_version(int(mod.dll.Get_APIVersion()))


# ---- structures the wrapper declares too short ---------------------------------------------

_full_classes: dict[str, type] = {}


def _extended(mod: ModuleType, name: str, tail: list[tuple[str, Any]], drop: tuple[str, ...] = ()) -> type:
    """``name`` from the wrapper with the fields of htra_api.h it is missing appended."""
    if name in _full_classes:
        return _full_classes[name]
    base = getattr(mod, name)
    fields = [f for f in base._fields_ if f[0] not in drop]
    have = {f[0] for f in fields}
    fields += [f for f in tail if f[0] not in have]
    cls = type(name + "_Full", (ctypes.Structure,), {"_fields_": fields})
    _full_classes[name] = cls
    return cls


def meas_aux_info(mod: ModuleType) -> Any:
    """A MeasAuxInfo buffer with the header's full layout (80 bytes in API 0.55)."""
    return _extended(mod, "MeasAuxInfo_TypeDef", [
        ("Altitude", ctypes.c_float), ("SATHealth", ctypes.c_float), ("IFAGCGain", ctypes.c_double),
        ("RefClkFreqOffset", ctypes.c_double), ("nsSinceEpoch", ctypes.c_uint64)])()


def device_state(mod: ModuleType) -> Any:
    """A DeviceState buffer with the header's full layout (72 bytes in API 0.55)."""
    return _extended(mod, "DeviceState_TypeDef", [("nsSinceEpoch", ctypes.c_uint64)],
                     drop=("LicenseCode",))()


def as_arg(mod: ModuleType, buf: Any, wrapper_type: str) -> Any:
    """Pointer to ``buf`` typed as the wrapper's own structure, for its argtypes."""
    return ctypes.cast(ctypes.pointer(buf), ctypes.POINTER(getattr(mod, wrapper_type)))


# ---- calling -------------------------------------------------------------------------------

def check(func: str, status: int, warnings: list[str] | None = None) -> int:
    """Raise SdkError for an error status; collect warnings."""
    status = int(status)
    if is_error(status):
        raise SdkError("HAROGIC", func, status, status_name(status), status in TRANSIENT)
    if status != 0 and warnings is not None:
        warnings.append(f"{func}: {status_name(status)}")
    return status


# ---- signal generators (H2 API) ------------------------------------------------------------

H2_WRAPPER = "h2_api.py"
#: The H2 API version this integration was written and tested against.
H2_TESTED_VERSION = "2.1.43"
#: H2 status codes (h2_api.h). Negative: errors, positive: warnings.
H2_STATUS_NAMES: dict[int, str] = {
    0: "NOERROR", -1: "ERROR_BUS_OPEN_FAILED", -8: "ERROR_BUS_DISCONNECT", -29: "ERROR_FILE_MISSING_TXRFCAL",
    -43: "ERROR_FILE_MISSING_TXBBCAL", -47: "ERROR_OPTION_UNAVAILABLE", -97: "not supported",
    10: "WARNING_BUS_TIMEOUT", 15: "WARNING_SYSCLK_UNLOCKED", 16: "WARNING_ADDACLK_UNLOCKED",
    17: "WARNING_DLREF_UNLOCKED", 18: "WARNING_RFLO_UNLOCKED", 19: "WARNING_IFLO_UNLOCKED",
    42: "WARNING_FILE_DEFAULT_TXRFCAL", 44: "WARNING_FILE_DEFAULT_TXBBCAL", 98: "WARNING_PARAMOUTRANGE (clamped)",
    99: "WARNING_UNLEVEL (level may be inaccurate)",
}
H2_TRANSIENT = frozenset({-8})
H2_WARNING_PARAMOUTRANGE = 98
H2_WARNING_UNLEVEL = 99

_h2_module: ModuleType | None = None
_h2_shim_dir: tempfile.TemporaryDirectory | None = None


def h2_status_name(code: int) -> str:
    return H2_STATUS_NAMES.get(code, f"status {code}")


def h2_check(func: str, status: int, warnings: list[str] | None = None) -> int:
    """Raise SdkError for an H2 error (< 0); collect warnings (> 0)."""
    status = int(status)
    if status < 0:
        raise SdkError("HAROGIC", func, status, h2_status_name(status), status in H2_TRANSIENT)
    if status > 0 and warnings is not None:
        warnings.append(f"{func}: {h2_status_name(status)}")
    return status


def _h2_linux_libdir(wrapper_dir: Path) -> Path:
    for d in (wrapper_dir / "api", Path("/opt/h2api/lib") / _arch_dir()):
        if (d / "libh2api.so").exists() or any(d.glob("libh2api.so.*")):
            return d
    raise SdkNotFoundError(
        f"libh2api.so not found next to {wrapper_dir / H2_WRAPPER} (api/) or in /opt/h2api/lib/{_arch_dir()}. "
        f"Run HAROGIC's install_h2_lib.sh or copy its h2api/lib/{_arch_dir()} folder to {wrapper_dir / 'api'}.")


def _load_h2_linux(wrapper: Path) -> ModuleType:
    global _h2_shim_dir
    libdir = _h2_linux_libdir(wrapper.parent).resolve()
    if libdir == (wrapper.parent / "api").resolve() and (libdir / "libh2api.so").exists():
        return _import_wrapper(wrapper, "rfbench_h2_api")
    # The wrapper loads <its folder>/api/libh2api.so: import it from a folder where that exists.
    _h2_shim_dir = tempfile.TemporaryDirectory(prefix="rfbench-h2-")
    shim = Path(_h2_shim_dir.name)
    os.symlink(wrapper, shim / H2_WRAPPER)
    (shim / "api").mkdir()
    lib = libdir / "libh2api.so"
    if not lib.exists():
        lib = sorted(libdir.glob("libh2api.so.*"), key=lambda p: p.name)[-1]
    os.symlink(lib, shim / "api" / "libh2api.so")
    # dependencies resolve through the library's RUNPATH=$ORIGIN; load it by real path first
    try:
        ctypes.CDLL(str(lib.resolve()), mode=ctypes.RTLD_GLOBAL)
    except OSError as exc:
        raise SdkNotFoundError(f"Could not load {lib}: {exc}") from exc
    return _import_wrapper(shim / H2_WRAPPER, "rfbench_h2_api")


def _load_h2_windows(wrapper: Path) -> ModuleType:
    sub = "x64" if sys.maxsize > 2**32 else "x86"
    dll = wrapper.parent / "api" / sub / "h2_api.dll"
    if not dll.is_file():
        raise SdkNotFoundError(f"{dll} not found: copy HAROGIC's api folder next to {wrapper}")
    return _import_wrapper(wrapper, "rfbench_h2_api")


def load_h2() -> ModuleType:
    """HAROGIC's H2 wrapper module (imported once). Raises SdkNotFoundError."""
    global _h2_module
    with _lock:
        if _h2_module is None:
            wrapper = find_wrapper(H2_WRAPPER)
            try:
                mod = _load_h2_windows(wrapper) if sys.platform == "win32" else _load_h2_linux(wrapper)
            except SdkNotFoundError:
                raise
            except OSError as exc:
                raise SdkNotFoundError(f"HAROGIC H2 API failed to load from {wrapper.parent}: {exc}") from exc
            if not hasattr(mod, "dll") or not hasattr(mod, "tx_stream"):
                raise SdkNotFoundError(f"{wrapper} does not look like HAROGIC's h2_api.py")
            _h2_module = mod
            log.info("Loaded HAROGIC H2 wrapper %s (API %s)", wrapper, h2_version(mod))
        return _h2_module


def h2_version(mod: ModuleType | None = None) -> str:
    mod = mod or load_h2()
    buf = ctypes.create_string_buffer(16)
    if mod.dll.device_query_apiversion(buf) != 0:
        return ""
    return buf.value.decode("ascii", "replace")


def _reset_for_tests() -> None:
    """Forget the loaded wrappers (tests only; the libraries themselves stay loaded)."""
    global _module, _h2_module
    with _lock:
        _module = None
        _h2_module = None
        _full_classes.clear()
