"""Shared ctypes plumbing for the vendor SDK bindings.

Each vendor module (``bb_api``, ``sm_api``, ``vsg_api``) declares a table of
C prototypes and wraps it in a :class:`VendorLibrary`. The library:

* finds and loads the DLL lazily (so the app starts without any SDK installed),
* sets ``argtypes``/``restype`` on every function before first use,
* turns negative status codes into :class:`SdkError` and logs positive ones
  (warnings such as "setting clamped" or "ADC overload").
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

log = logging.getLogger("rfbench.sdk")

#: Environment variable with extra DLL folders (separated by os.pathsep).
SDK_DIR_ENV = "RFBENCH_SDK_DIR"

Prototype = tuple[Any, Sequence[Any]]  # (restype, argtypes)

# os.add_dll_directory() handles: the folder is removed again when a handle is
# garbage-collected, so keep them for the life of the process.
_DLL_DIR_HANDLES: dict[str, Any] = {}


class SdkError(RuntimeError):
    """A vendor API call returned an error status (< 0)."""

    def __init__(self, vendor: str, func: str, code: int, message: str, transient: bool = False):
        self.vendor = vendor
        self.func = func
        self.code = code
        self.message = message
        #: True when retrying (or reconnecting) has a reasonable chance to help.
        self.transient = transient
        super().__init__(f"{vendor} {func} failed: {message} (status {code})")


class SdkNotFoundError(OSError):
    """The vendor DLL could not be found or loaded."""


@dataclass
class SdkWarning:
    func: str
    code: int
    message: str


def _app_dirs() -> list[Path]:
    """Folders that belong to the application itself (frozen or source tree)."""
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        dirs += [exe_dir / "sdk", exe_dir]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs += [Path(meipass) / "sdk", Path(meipass)]
    # Source checkout: <repo>/src/rfbench/sdk/_lib.py -> <repo>/sdk
    repo = Path(__file__).resolve().parents[3]
    dirs.append(repo / "sdk")
    dirs.append(Path.cwd() / "sdk")
    return dirs


def _system_dirs() -> list[Path]:
    """Standard library folders (Linux/macOS), where vendor install scripts put .so files."""
    if sys.platform == "win32":
        return []
    import platform
    machine = platform.machine().lower()
    triplet = {"x86_64": "x86_64-linux-gnu", "amd64": "x86_64-linux-gnu", "aarch64": "aarch64-linux-gnu",
               "arm64": "aarch64-linux-gnu", "armv7l": "arm-linux-gnueabihf"}.get(machine)
    dirs = [Path.home() / ".local" / "lib" / "vaunix", Path.home() / ".local" / "lib" / "rfbench",
            Path("/usr/local/lib"), Path("/usr/lib")]
    if triplet:
        dirs += [Path("/usr/local/lib") / triplet, Path("/usr/lib") / triplet]
    return dirs


def search_dirs(extra: Iterable[str | os.PathLike] = ()) -> list[Path]:
    """Ordered list of folders searched for vendor DLLs."""
    dirs: list[Path] = []
    env = os.environ.get(SDK_DIR_ENV, "")
    dirs += [Path(p) for p in env.split(os.pathsep) if p.strip()]
    dirs += _app_dirs()
    dirs += [Path(p) for p in extra]
    dirs += _system_dirs()
    seen: set[str] = set()
    unique = []
    for d in dirs:
        key = os.path.normcase(str(d))
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def _library_filenames(base: str) -> list[str]:
    if sys.platform == "win32":
        return [f"{base}.dll"]
    if sys.platform == "darwin":
        return [f"lib{base}.dylib"]
    return [f"lib{base}.so"]


def _candidates(folder: Path, names: list[str]) -> list[Path]:
    """Files in ``folder`` matching ``names``, plus versioned Linux names (libx.so.1.2.3, newest first)."""
    out = [folder / n for n in names]
    if sys.platform.startswith("linux"):
        for n in names:
            try:
                versioned = sorted(folder.glob(n + ".*"), key=lambda p: _version_key(p.name), reverse=True)
            except OSError:
                versioned = []
            out += versioned
    return out


def _version_key(name: str) -> tuple[int, ...]:
    parts = name.split(".so.", 1)[-1].split(".")
    return tuple(int(x) if x.isdigit() else -1 for x in parts)


def load_shared_library(base: str | Sequence[str], install_dirs: Iterable[str] = ()) -> tuple[ctypes.CDLL, str]:
    """Find and load ``base`` (e.g. ``"bb_api"``, or several alternative names). Returns the
    library and its path.

    Search order: ``RFBENCH_SDK_DIR``, the app's ``sdk`` folder, vendor install folders,
    standard system library folders, then the normal OS search (``PATH`` / ``LD_LIBRARY_PATH``).
    """
    bases = [base] if isinstance(base, str) else list(base)
    names = [n for b in bases for n in _library_filenames(b)]
    tried: list[str] = []
    for folder in search_dirs(install_dirs):
        for candidate in _candidates(folder, names):
            if candidate.is_file():
                tried.append(str(candidate))
                try:
                    if sys.platform == "win32":
                        # Let the DLL find its own dependencies (e.g. ftd2xx.dll) next to it.
                        key = os.path.normcase(str(folder))
                        if key not in _DLL_DIR_HANDLES:
                            _DLL_DIR_HANDLES[key] = os.add_dll_directory(str(folder))
                    return ctypes.CDLL(str(candidate)), str(candidate)
                except OSError as exc:  # wrong bitness, missing VC++ runtime, ...
                    log.warning("Could not load %s: %s", candidate, exc)
    for name in names:  # Fall back to the OS loader (PATH / LD_LIBRARY_PATH).
        tried.append(name)
        try:
            return ctypes.CDLL(name), name
        except OSError:
            pass
    raise SdkNotFoundError(
        f"{names[0]} not found. Copy it into the 'sdk' folder next to the app, "
        f"set {SDK_DIR_ENV}, or add its folder to PATH. Tried: {', '.join(tried)}"
    )


@dataclass
class VendorLibrary:
    """Lazily loaded vendor DLL with typed functions and status checking."""

    vendor: str
    #: Library base name, or alternatives tried in order (e.g. 64-bit and 32-bit DLL names).
    base_name: str | tuple[str, ...]
    prototypes: Mapping[str, Prototype]
    error_string_func: str
    transient_codes: frozenset[int] = frozenset()
    install_dirs: tuple[str, ...] = ()
    #: Functions that may be missing in older DLLs; calling one raises SdkError.
    optional: frozenset[str] = frozenset()
    status_names: Mapping[int, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._lib: ctypes.CDLL | None = None
        self._funcs: dict[str, Callable[..., Any]] = {}
        self._path: str | None = None
        self._lock = threading.Lock()
        self.warning_hook: Callable[[SdkWarning], None] | None = None

    # -- loading -------------------------------------------------------------------
    def load(self) -> None:
        with self._lock:
            if self._lib is not None:
                return
            lib, path = load_shared_library(self.base_name, self.install_dirs)
            funcs: dict[str, Callable[..., Any]] = {}
            missing = []
            for name, (restype, argtypes) in self.prototypes.items():
                try:
                    fn = getattr(lib, name)
                except AttributeError:
                    missing.append(name)
                    continue
                fn.restype = restype
                fn.argtypes = list(argtypes)
                funcs[name] = fn
            required_missing = [m for m in missing if m not in self.optional]
            if required_missing:
                raise SdkNotFoundError(
                    f"{path} is missing functions {required_missing}; the DLL is too old or not a "
                    f"{self.vendor} API"
                )
            self._lib, self._funcs, self._path = lib, funcs, path
            log.info("Loaded %s API from %s", self.vendor, path)

    @property
    def loaded(self) -> bool:
        return self._lib is not None

    @property
    def path(self) -> str | None:
        return self._path

    def has(self, name: str) -> bool:
        self.load()
        return name in self._funcs

    def raw(self, name: str) -> Callable[..., Any]:
        """The typed ctypes function, without status checking."""
        self.load()
        try:
            return self._funcs[name]
        except KeyError:
            raise SdkError(self.vendor, name, -9999, "function not available in this DLL") from None

    # -- calling -------------------------------------------------------------------
    def error_string(self, code: int) -> str:
        try:
            msg = self.raw(self.error_string_func)(code)
            if msg:
                return msg.decode("ascii", "replace")
        except Exception:  # noqa: BLE001 - never let error reporting fail
            pass
        return self.status_names.get(code, f"status {code}")

    def call(self, name: str, *args: Any) -> int:
        """Call ``name`` and check its status. Returns the status (0 or a warning code)."""
        status = int(self.raw(name)(*args))
        if status < 0:
            raise SdkError(
                self.vendor, name, status, self.error_string(status), status in self.transient_codes
            )
        if status > 0:
            warning = SdkWarning(name, status, self.error_string(status))
            log.debug("%s %s warning: %s (%d)", self.vendor, name, warning.message, status)
            if self.warning_hook:
                self.warning_hook(warning)
        return status


# Short aliases used by the prototype tables.
c_int = ctypes.c_int
c_uint = ctypes.c_uint
c_int16 = ctypes.c_int16
c_uint8 = ctypes.c_uint8
c_uint16 = ctypes.c_uint16
c_uint32 = ctypes.c_uint32
c_int64 = ctypes.c_int64
c_uint64 = ctypes.c_uint64
c_float = ctypes.c_float
c_double = ctypes.c_double
c_bool = ctypes.c_bool
c_char_p = ctypes.c_char_p
c_void_p = ctypes.c_void_p
P = ctypes.POINTER


def fptr(array: Any) -> Any:
    """Pointer to a numpy float32 array's data (or NULL for None)."""
    if array is None:
        return None
    return array.ctypes.data_as(P(c_float))


def dptr(array: Any) -> Any:
    """Pointer to a numpy float64 array's data (or NULL for None)."""
    if array is None:
        return None
    return array.ctypes.data_as(P(c_double))
