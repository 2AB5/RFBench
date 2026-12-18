"""ctypes binding for the Signal Hound SM-series API (``sm_api.h`` 2.3.x).

Covers SM200A/B/C and SM435B/C. The SM435B and SM200A/B are USB 3.0 devices;
the SM200C/SM435C are 10 GbE devices opened by IP address.

Prototypes are transcribed from the official header (2.3.7) and cross-checked
against the exports of ``sm_api.dll`` 2.3.2 and ``libsm_api.so`` 2.3.7.
Only the sweep / IQ / info subset is bound; add more from the header as needed.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

import numpy as np

from ._lib import (
    P, VendorLibrary, c_char_p, c_double, c_float, c_int, c_int64, c_uint16, c_uint64, c_void_p,
    fptr,
)

# ---- Constants -------------------------------------------------------------------------
SM_TRUE, SM_FALSE = 1, 0
SM_MAX_DEVICES = 16
SM_DEFAULT_ADDR = "192.168.2.10"
SM_ADDR_ANY = "0.0.0.0"
SM_DEFAULT_PORT = 51665
SM_AUTO_ATTEN = -1
SM_MAX_ATTEN = 6  # index 0..6 = 0..30 dB in 5 dB steps
SM_MAX_REF_LEVEL = 20.0
SM200_MIN_FREQ, SM200_MAX_FREQ = 100.0e3, 20.6e9
SM435_MIN_FREQ, SM435_MAX_FREQ = 100.0e3, 44.2e9
SM435_MAX_FREQ_IF_OPT = 40.8e9
SM_MAX_IQ_DECIMATION = 4096
SM_PRESELECTOR_MAX_FREQ = 645.0e6
SM_FAST_SWEEP_MIN_RBW = 30.0e3
SM_REAL_TIME_MIN_SPAN, SM_REAL_TIME_MAX_SPAN = 200.0e3, 160.0e6
SM_MIN_SWEEP_TIME, SM_MAX_SWEEP_TIME = 1.0e-6, 100.0

# Enums (all 32-bit int)
smDataType32fc, smDataType16sc = 0, 1
(smModeIdle, smModeSweeping, smModeRealTime, smModeIQStreaming, smModeAudio,
 smModeIQSegmentedCapture, smModeIQSweepList) = range(7)
smSweepSpeedAuto, smSweepSpeedNormal, smSweepSpeedFast = 0, 1, 2
smIQStreamSampleRateNative, smIQStreamSampleRateLTE = 0, 1
smPowerStateOn, smPowerStateStandby = 0, 1
smDetectorAverage, smDetectorMinMax = 0, 1
smScaleLog, smScaleLin, smScaleFullScale = 0, 1, 2
smVideoLog, smVideoVoltage, smVideoPower, smVideoSample = 0, 1, 2, 3
# Value 1 is unused; "Nutall" is the header's spelling.
smWindowFlatTop, smWindowNutall, smWindowBlackman, smWindowHamming = 0, 2, 3, 4
smWindowGaussian6dB, smWindowRect = 5, 6
smTriggerEdgeRising, smTriggerEdgeFalling = 0, 1
smReferenceUseInternal, smReferenceUseExternal = 0, 1
(smDeviceTypeSM200A, smDeviceTypeSM200B, smDeviceTypeSM200C, smDeviceTypeSM435B,
 smDeviceTypeSM435C) = range(5)
DEVICE_NAMES = {0: "SM200A", 1: "SM200B", 2: "SM200C", 3: "SM435B", 4: "SM435C"}
NETWORKED_TYPES = frozenset({smDeviceTypeSM200C, smDeviceTypeSM435C})
SM435_TYPES = frozenset({smDeviceTypeSM435B, smDeviceTypeSM435C})

STATUS_NAMES = {
    -1003: "smCalErr", -1002: "smMeasErr", -1001: "smErrorIOErr",
    -200: "smInvalidCalibrationFileErr", -101: "smInvalidCenterFreqErr",
    -100: "smInvalidIQDecimationErr", -54: "smJESDErr", -53: "smNetworkErr", -52: "smFx3RunErr",
    -51: "smMaxDevicesConnectedErr", -50: "smFPGABootErr", -49: "smBootErr",
    -16: "smGpsNotLockedErr", -14: "smVersionMismatchErr", -13: "smAllocationErr",
    -11: "smSyncErr", -10: "smInvalidSweepPosition", -8: "smInvalidConfigurationErr",
    -6: "smConnectionLostErr", -5: "smInvalidParameterErr", -4: "smNullPtrErr",
    -3: "smInvalidDeviceErr", -2: "smDeviceNotFoundErr", 0: "smNoError",
    1: "smSettingClamped", 2: "smAdcOverflow", 3: "smUncalData", 4: "smTempDriftWarning",
    5: "smSpanExceedsPreselector", 6: "smTempHighWarning", 7: "smCpuLimited", 8: "smUpdateAPI",
    9: "smInvalidCalData",
}
smAdcOverflow = 2
smTempDriftWarning = 4
TRANSIENT = frozenset({-53, -11, -6})


class SmDeviceDiagnostics(ctypes.Structure):
    _fields_ = [(name, c_float) for name in (
        "voltage", "currentInput", "currentOCXO", "current58", "tempFPGAInternal",
        "tempFPGANear", "tempOCXO", "tempVCO", "tempRFBoardLO", "tempPowerSupply")]


I, D = c_int, c_double
PI, PD, PF = P(c_int), P(c_double), P(c_float)
PROTOTYPES = {
    "smGetDeviceList": (I, [PI, PI]),
    "smGetDeviceList2": (I, [PI, PI, PI]),
    "smOpenDevice": (I, [PI]),
    "smOpenDeviceBySerial": (I, [PI, I]),
    "smOpenNetworkedDevice": (I, [PI, c_char_p, c_char_p, c_uint16]),
    "smCloseDevice": (I, [I]),
    "smPreset": (I, [I]),
    "smPresetSerial": (I, [I]),
    "smNetworkedSpeedTest": (I, [I, D, PD]),
    "smGetDeviceInfo": (I, [I, PI, PI]),
    "smGetFirmwareVersion": (I, [I, PI, PI, PI]),
    "smHasIFOutput": (I, [I, PI]),
    "smGetDeviceDiagnostics": (I, [I, PF, PF, PF]),
    "smGetFullDeviceDiagnostics": (I, [I, P(SmDeviceDiagnostics)]),
    "smGetCalDate": (I, [I, P(c_uint64)]),
    "smGetAPIVersion": (c_char_p, []),
    "smGetErrorString": (c_char_p, [I]),
    "smSetPowerState": (I, [I, I]),
    "smGetPowerState": (I, [I, PI]),
    "smSetAttenuator": (I, [I, I]),
    "smGetAttenuator": (I, [I, PI]),
    "smSetRefLevel": (I, [I, D]),
    "smGetRefLevel": (I, [I, PD]),
    "smSetPreselector": (I, [I, I]),
    "smGetPreselector": (I, [I, PI]),
    "smSetExternalReference": (I, [I, I]),
    "smSetReference": (I, [I, I]),
    "smGetReference": (I, [I, PI]),
    "smSetSweepSpeed": (I, [I, I]),
    "smSetSweepCenterSpan": (I, [I, D, D]),
    "smSetSweepStartStop": (I, [I, D, D]),
    "smSetSweepCoupling": (I, [I, D, D, D]),
    "smSetSweepDetector": (I, [I, I, I]),
    "smSetSweepScale": (I, [I, I]),
    "smSetSweepWindow": (I, [I, I]),
    "smSetSweepSpurReject": (I, [I, I]),
    "smSetIQBaseSampleRate": (I, [I, I]),
    "smSetIQDataType": (I, [I, I]),
    "smSetIQCenterFreq": (I, [I, D]),
    "smSetIQSampleRate": (I, [I, I]),
    "smSetIQBandwidth": (I, [I, I, D]),
    "smSetIQTriggerSentinel": (I, [D]),  # no device argument
    "smConfigure": (I, [I, I]),
    "smGetCurrentMode": (I, [I, PI]),
    "smAbort": (I, [I]),
    "smGetSweepParameters": (I, [I, PD, PD, PD, PD, PI]),
    "smGetIQParameters": (I, [I, PD, PD]),
    "smGetIQCorrection": (I, [I, PF]),
    "smGetSweep": (I, [I, PF, PF, P(c_int64)]),
    "smStartSweep": (I, [I, I]),
    "smFinishSweep": (I, [I, I, PF, PF, P(c_int64)]),
    "smGetIQ": (I, [I, c_void_p, I, PD, I, P(c_int64), I, PI, PI]),
}

WINDOWS_INSTALL_DIRS = (
    r"C:\Program Files\Signal Hound\Spike",
    r"C:\Program Files\Signal Hound\Spike\api",
)


@dataclass
class SweepParameters:
    rbw_hz: float
    vbw_hz: float
    start_hz: float
    bin_size_hz: float
    length: int


class SMApi:
    """Pythonic access to ``sm_api``. One instance per process (see :data:`api`)."""

    def __init__(self) -> None:
        self.lib = VendorLibrary(
            vendor="SM",
            base_name="sm_api",
            prototypes=PROTOTYPES,
            error_string_func="smGetErrorString",
            transient_codes=TRANSIENT,
            install_dirs=WINDOWS_INSTALL_DIRS,
            status_names=STATUS_NAMES,
        )

    def api_version(self) -> str:
        return self.lib.raw("smGetAPIVersion")().decode()

    # -- discovery / open -----------------------------------------------------------
    def list_devices(self) -> list[tuple[int, str]]:
        """Unopened **USB** devices as ``(serial, model)``. Networked units are not listed."""
        serials = (c_int * SM_MAX_DEVICES)()
        types = (c_int * SM_MAX_DEVICES)()
        count = c_int(0)
        self.lib.call("smGetDeviceList2", serials, types, ctypes.byref(count))
        return [(serials[i], DEVICE_NAMES.get(types[i], "SM?")) for i in range(count.value)]

    def open(self, serial: int | None = None) -> int:
        h = c_int(-1)
        if serial is None:
            self.lib.call("smOpenDevice", ctypes.byref(h))
        else:
            self.lib.call("smOpenDeviceBySerial", ctypes.byref(h), int(serial))
        return h.value

    def open_networked(self, device_addr: str = SM_DEFAULT_ADDR, port: int = SM_DEFAULT_PORT,
                       host_addr: str = SM_ADDR_ANY) -> int:
        h = c_int(-1)
        self.lib.call("smOpenNetworkedDevice", ctypes.byref(h), host_addr.encode(),
                      device_addr.encode(), int(port))
        return h.value

    def close(self, h: int) -> None:
        self.lib.call("smCloseDevice", h)

    # -- info ---------------------------------------------------------------------------
    def device_info(self, h: int) -> tuple[int, int]:
        """``(device_type, serial)``."""
        t, s = c_int(), c_int()
        self.lib.call("smGetDeviceInfo", h, ctypes.byref(t), ctypes.byref(s))
        return t.value, s.value

    def firmware(self, h: int) -> str:
        a, b, c = c_int(), c_int(), c_int()
        self.lib.call("smGetFirmwareVersion", h, ctypes.byref(a), ctypes.byref(b), ctypes.byref(c))
        return f"{a.value}.{b.value}.{c.value}"

    def has_if_output(self, h: int) -> bool:
        v = c_int()
        self.lib.call("smHasIFOutput", h, ctypes.byref(v))
        return bool(v.value)

    def diagnostics(self, h: int) -> dict[str, float]:
        d = SmDeviceDiagnostics()
        self.lib.call("smGetFullDeviceDiagnostics", h, ctypes.byref(d))
        out = {name: float(getattr(d, name)) for name, _ in SmDeviceDiagnostics._fields_}
        # Unpopulated temperature sensors read 240 C.
        return {k: v for k, v in out.items() if not (k.startswith("temp") and v >= 239.0)}

    def cal_date(self, h: int) -> int:
        v = c_uint64()
        self.lib.call("smGetCalDate", h, ctypes.byref(v))
        return int(v.value)

    # -- configuration --------------------------------------------------------------
    def set_ref_level(self, h: int, ref_dbm: float) -> None:
        self.lib.call("smSetRefLevel", h, float(ref_dbm))

    def set_attenuator(self, h: int, index: int) -> None:
        self.lib.call("smSetAttenuator", h, int(index))

    def set_preselector(self, h: int, enabled: bool) -> None:
        self.lib.call("smSetPreselector", h, SM_TRUE if enabled else SM_FALSE)

    def set_reference(self, h: int, external: bool) -> None:
        self.lib.call("smSetReference", h, smReferenceUseExternal if external else smReferenceUseInternal)

    def set_sweep_center_span(self, h: int, center: float, span: float) -> None:
        self.lib.call("smSetSweepCenterSpan", h, float(center), float(span))

    def set_sweep_coupling(self, h: int, rbw: float, vbw: float, sweep_time: float) -> None:
        self.lib.call("smSetSweepCoupling", h, float(rbw), float(vbw), float(sweep_time))

    def set_sweep_detector(self, h: int, detector: int, video_units: int = smVideoPower) -> None:
        self.lib.call("smSetSweepDetector", h, detector, video_units)

    def set_sweep_scale(self, h: int, scale: int = smScaleLog) -> None:
        self.lib.call("smSetSweepScale", h, scale)

    def set_sweep_window(self, h: int, window: int) -> None:
        self.lib.call("smSetSweepWindow", h, window)

    def set_sweep_spur_reject(self, h: int, enabled: bool) -> None:
        self.lib.call("smSetSweepSpurReject", h, SM_TRUE if enabled else SM_FALSE)

    def set_sweep_speed(self, h: int, speed: int) -> None:
        self.lib.call("smSetSweepSpeed", h, speed)

    def configure(self, h: int, mode: int) -> int:
        """Apply settings (``smConfigure``). Returns the status (may be a warning)."""
        return self.lib.call("smConfigure", h, mode)

    def abort(self, h: int) -> None:
        self.lib.call("smAbort", h)

    # -- sweep ----------------------------------------------------------------------------
    def sweep_parameters(self, h: int) -> SweepParameters:
        rbw, vbw, start, bin_size, n = c_double(), c_double(), c_double(), c_double(), c_int()
        self.lib.call("smGetSweepParameters", h, ctypes.byref(rbw), ctypes.byref(vbw),
                      ctypes.byref(start), ctypes.byref(bin_size), ctypes.byref(n))
        return SweepParameters(rbw.value, vbw.value, start.value, bin_size.value, n.value)

    def get_sweep(self, h: int, length: int, want_min: bool = True) -> tuple[np.ndarray | None, np.ndarray, int, int]:
        """One blocking sweep: ``(min, max, ns_since_epoch, status)``."""
        smax = np.empty(length, dtype=np.float32)
        smin = np.empty(length, dtype=np.float32) if want_min else None
        ts = c_int64()
        status = self.lib.call("smGetSweep", h, fptr(smin), fptr(smax), ctypes.byref(ts))
        return smin, smax, int(ts.value), status

    # -- IQ --------------------------------------------------------------------------------
    def configure_iq(self, h: int, center: float, decimation: int, bandwidth: float) -> None:
        self.lib.call("smSetIQDataType", h, smDataType32fc)
        self.lib.call("smSetIQCenterFreq", h, float(center))
        self.lib.call("smSetIQSampleRate", h, int(decimation))
        self.lib.call("smSetIQBandwidth", h, SM_TRUE, float(bandwidth))

    def iq_parameters(self, h: int) -> tuple[float, float]:
        sr, bw = c_double(), c_double()
        self.lib.call("smGetIQParameters", h, ctypes.byref(sr), ctypes.byref(bw))
        return sr.value, bw.value

    def get_iq(self, h: int, count: int, purge: bool = False) -> tuple[np.ndarray, bool, int, int]:
        """``(iq complex64, sample_loss, samples_remaining, ns_since_epoch)``."""
        buf = np.empty(count, dtype=np.complex64)
        ts, loss, remaining = c_int64(), c_int(), c_int()
        self.lib.call("smGetIQ", h, buf.ctypes.data_as(c_void_p), count, None, 0, ctypes.byref(ts),
                      SM_TRUE if purge else SM_FALSE, ctypes.byref(loss), ctypes.byref(remaining))
        return buf, bool(loss.value), remaining.value, int(ts.value)


api = SMApi()
