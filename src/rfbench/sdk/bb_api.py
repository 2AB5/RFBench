"""ctypes binding for the Signal Hound BB60 API (``bb_api.h`` 5.0.x).

Prototypes are transcribed from the official header (verified against
``bb_api.dll`` 5.0.9 exports). Methods on :class:`BBApi` return Python values
and raise :class:`~rfbench.sdk._lib.SdkError` on errors.

Not thread-safe: call it from one thread per process (the instrument worker).
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

import numpy as np

from ._lib import (
    P, VendorLibrary, c_bool, c_char_p, c_double, c_float, c_int, c_uint8, c_uint32,
    c_void_p, fptr,
)

# ---- Constants (bb_api.h) -------------------------------------------------------------
BB_TRUE, BB_FALSE = 1, 0
BB_DEVICE_NONE, BB_DEVICE_BB60A, BB_DEVICE_BB60C, BB_DEVICE_BB60D = 0, 1, 2, 3
DEVICE_NAMES = {0: "none", 1: "BB60A", 2: "BB60C", 3: "BB60D"}
BB_MAX_DEVICES = 8

BB_MIN_FREQ = 9.0e3
BB_MAX_FREQ = 6.4e9
BB_MIN_SPAN = 20.0
BB_MAX_SPAN = BB_MAX_FREQ - BB_MIN_FREQ
BB_MIN_RBW = 0.602006912
BB_MAX_RBW = 10100000.0
BB_MIN_SWEEP_TIME = 0.00001
BB_MAX_SWEEP_TIME = 1.0
BB_MIN_RT_RBW = 2465.820313
BB_MAX_RT_RBW = 631250.0
BB_MIN_RT_SPAN = 200.0e3
BB60C_MAX_RT_SPAN = 27.0e6
BB_MIN_USB_VOLTAGE = 4.4
BB_MAX_REFERENCE = 20.0
BB_AUTO_ATTEN = -1
BB_MAX_ATTEN = 3
BB_AUTO_GAIN = -1
BB_MAX_GAIN = 3
BB_MIN_DECIMATION = 1
BB_MAX_DECIMATION = 8192
BB_IQ_BASE_RATE = 40.0e6

# Modes for bbInitiate
BB_IDLE, BB_SWEEPING, BB_REAL_TIME, BB_STREAMING, BB_AUDIO_DEMOD, BB_TG_SWEEPING = -1, 0, 1, 4, 7, 8
BB_NO_SPUR_REJECT, BB_SPUR_REJECT = 0, 1
BB_LOG_SCALE, BB_LIN_SCALE, BB_LOG_FULL_SCALE, BB_LIN_FULL_SCALE = 0, 1, 2, 3
BB_RBW_SHAPE_NUTTALL, BB_RBW_SHAPE_FLATTOP, BB_RBW_SHAPE_CISPR = 0, 1, 2
BB_MIN_AND_MAX, BB_AVERAGE = 0, 1
BB_LOG, BB_VOLTAGE, BB_POWER, BB_SAMPLE = 0, 1, 2, 3
BB_STREAM_IQ, BB_DIRECT_RF, BB_TIME_STAMP = 0x0, 0x2, 0x10

# BB60D IO ports (BB60D has its own values; do not use the BB60C bitmasks)
BB60D_PORT1_DISABLED, BB60D_PORT1_10MHZ_REF_IN = 0, 1
(BB60D_PORT2_DISABLED, BB60D_PORT2_10MHZ_REF_OUT, BB60D_PORT2_IN_TRIG_RISING_EDGE,
 BB60D_PORT2_IN_TRIG_FALLING_EDGE, BB60D_PORT2_OUT_LOGIC_LOW, BB60D_PORT2_OUT_LOGIC_HIGH,
 BB60D_PORT2_OUT_UART) = range(7)

# BB60C / BB60A IO ports (bitmasks)
BB60C_PORT1_AC_COUPLED, BB60C_PORT1_DC_COUPLED = 0x00, 0x04
BB60C_PORT1_10MHZ_USE_INT, BB60C_PORT1_10MHZ_REF_OUT, BB60C_PORT1_10MHZ_REF_IN = 0x00, 0x100, 0x8
BB60C_PORT2_OUT_LOGIC_LOW, BB60C_PORT2_IN_TRIG_RISING_EDGE = 0x00, 0x40

bbDataType32fc, bbDataType16sc = 0, 1
bbPowerStateOn, bbPowerStateStandby = 0, 1

#: Gain steps (dB) for gain index 0..3 (bbConfigureGainAtten). Atten index 0..3 = 0/10/20/30 dB.
BB60D_GAIN_DB = (0, 5, 15, 20)
BB60C_GAIN_DB = (0, 5, 30, 35)
BB_ATTEN_DB = (0, 10, 20, 30)

STATUS_NAMES = {
    -112: "bbInvalidModeErr", -111: "bbReferenceLevelErr", -110: "bbInvalidVideoUnitsErr",
    -109: "bbInvalidWindowErr", -108: "bbInvalidBandwidthTypeErr", -107: "bbInvalidSweepTimeErr",
    -106: "bbBandwidthErr", -105: "bbInvalidGainErr", -104: "bbAttenuationErr",
    -103: "bbFrequencyRangeErr", -102: "bbInvalidSpanErr", -101: "bbInvalidScaleErr",
    -100: "bbInvalidDetectorErr", -19: "bbInvalidFileSizeErr", -18: "bbLibusbError",
    -17: "bbNotSupportedErr", -16: "bbTrackingGeneratorNotFound", -15: "bbUSBTimeoutErr",
    -14: "bbDeviceConnectionErr", -13: "bbPacketFramingErr", -12: "bbGPSErr",
    -11: "bbGainNotSetErr", -10: "bbDeviceNotIdleErr", -9: "bbDeviceInvalidErr",
    -8: "bbBufferTooSmallErr", -7: "bbNullPtrErr", -6: "bbAllocationLimitErr",
    -5: "bbDeviceAlreadyStreamingErr", -4: "bbInvalidParameterErr", -3: "bbDeviceNotConfiguredErr",
    -2: "bbDeviceNotStreamingErr", -1: "bbDeviceNotOpenErr", 0: "bbNoError",
    1: "bbAdjustedParameter", 2: "bbADCOverflow", 3: "bbNoTriggerFound",
    4: "bbClampedToUpperLimit", 5: "bbClampedToLowerLimit", 6: "bbUncalibratedDevice",
    7: "bbDataBreak", 8: "bbUncalSweep", 9: "bbInvalidCalData",
}
bbADCOverflow = 2
#: Errors where a retry or reconnect may help.
TRANSIENT = frozenset({-18, -15, -14, -13})


class bbIQPacket(ctypes.Structure):
    _fields_ = [
        ("iqData", c_void_p), ("iqCount", c_int), ("triggers", P(c_int)), ("triggerCount", c_int),
        ("purge", c_int), ("dataRemaining", c_int), ("sampleLoss", c_int), ("sec", c_int),
        ("nano", c_int),
    ]


I, U32, D, F = c_int, c_uint32, c_double, c_float
PI, PD, PF = P(c_int), P(c_double), P(c_float)
PROTOTYPES = {
    "bbGetSerialNumberList": (I, [PI, PI]),
    "bbGetSerialNumberList2": (I, [PI, PI, PI]),
    "bbOpenDevice": (I, [PI]),
    "bbOpenDeviceBySerialNumber": (I, [PI, I]),
    "bbCloseDevice": (I, [I]),
    "bbSetPowerState": (I, [I, I]),
    "bbGetPowerState": (I, [I, PI]),
    "bbPreset": (I, [I]),
    "bbPresetFull": (I, [PI]),
    "bbSelfCal": (I, [I]),
    "bbGetSerialNumber": (I, [I, P(U32)]),
    "bbGetDeviceType": (I, [I, PI]),
    "bbGetFirmwareVersion": (I, [I, PI]),
    "bbGetDeviceDiagnostics": (I, [I, PF, PF, PF]),
    "bbConfigureIO": (I, [I, U32, U32]),
    "bbSyncCPUtoGPS": (I, [I, I]),
    "bbSetUARTRate": (I, [I, I]),
    "bbEnableUARTSweeping": (I, [I, PD, P(c_uint8), I]),
    "bbDisableUARTSweeping": (I, [I]),
    "bbEnableUARTStreaming": (I, [I, P(c_uint8), P(U32), I]),
    "bbDisableUARTStreaming": (I, [I]),
    "bbWriteUARTImm": (I, [I, c_uint8]),
    "bbConfigureRefLevel": (I, [I, D]),
    "bbConfigureGainAtten": (I, [I, I, I]),
    "bbConfigureCenterSpan": (I, [I, D, D]),
    "bbConfigureSweepCoupling": (I, [I, D, D, D, U32, U32]),
    "bbConfigureAcquisition": (I, [I, U32, U32]),
    "bbConfigureProcUnits": (I, [I, U32]),
    "bbConfigureRealTime": (I, [I, D, I]),
    "bbConfigureRealTimeOverlap": (I, [I, D]),
    "bbConfigureIQCenter": (I, [I, D]),
    "bbConfigureIQ": (I, [I, I, D]),
    "bbConfigureIQDataType": (I, [I, I]),
    "bbConfigureIQTriggerSentinel": (I, [I]),  # no device argument
    "bbConfigureDemod": (I, [I, I, D, F, F, F, F]),
    "bbInitiate": (I, [I, U32, U32]),
    "bbAbort": (I, [I]),
    "bbQueryTraceInfo": (I, [I, P(U32), PD, PD]),
    "bbQueryRealTimeInfo": (I, [I, PI, PI]),
    "bbQueryRealTimePoi": (I, [I, PD]),
    "bbQueryIQParameters": (I, [I, PD, PD]),
    "bbGetIQCorrection": (I, [I, PF]),
    "bbFetchTrace_32f": (I, [I, I, PF, PF]),
    "bbFetchTrace": (I, [I, I, PD, PD]),
    "bbFetchRealTimeFrame": (I, [I, PF, PF, PF, PF]),
    "bbGetIQ": (I, [I, P(bbIQPacket)]),
    "bbGetIQUnpacked": (I, [I, c_void_p, I, PI, I, I, PI, PI, PI, PI]),
    "bbFetchAudio": (I, [I, PF]),
    "bbAttachTg": (I, [I]),
    "bbIsTgAttached": (I, [I, P(c_bool)]),
    "bbConfigTgSweep": (I, [I, I, c_bool, c_bool]),
    "bbStoreTgThru": (I, [I, I]),
    "bbSetTg": (I, [I, D, D]),
    "bbGetTgFreqAmpl": (I, [I, PD, PD]),
    "bbSetTgReference": (I, [I, I]),
    "bbGetAPIVersion": (c_char_p, []),
    "bbGetProductID": (c_char_p, []),
    "bbGetErrorString": (c_char_p, [I]),
}

WINDOWS_INSTALL_DIRS = (
    r"C:\Program Files\Signal Hound\Spike",
    r"C:\Program Files\Signal Hound\Spike\api",
)


@dataclass
class TraceInfo:
    length: int
    bin_size_hz: float
    start_hz: float


@dataclass
class IQBlock:
    iq: np.ndarray  # complex64
    sample_loss: bool
    data_remaining: int
    timestamp_s: float


class BBApi:
    """Pythonic access to ``bb_api``. One instance per process (see :data:`api`)."""

    def __init__(self) -> None:
        self.lib = VendorLibrary(
            vendor="BB60",
            base_name="bb_api",
            prototypes=PROTOTYPES,
            error_string_func="bbGetErrorString",
            transient_codes=TRANSIENT,
            install_dirs=WINDOWS_INSTALL_DIRS,
            optional=frozenset({"bbGetSerialNumberList2", "bbSetPowerState", "bbGetPowerState",
                                "bbSelfCal", "bbConfigureRefLevel", "bbConfigureGainAtten"}),
            status_names=STATUS_NAMES,
        )

    # -- library / discovery ------------------------------------------------------
    def api_version(self) -> str:
        return self.lib.raw("bbGetAPIVersion")().decode()

    def list_devices(self) -> list[tuple[int, str]]:
        """Unopened devices as ``(serial, model)`` pairs."""
        serials = (c_int * BB_MAX_DEVICES)()
        types = (c_int * BB_MAX_DEVICES)()
        count = c_int(0)
        if self.lib.has("bbGetSerialNumberList2"):
            self.lib.call("bbGetSerialNumberList2", serials, types, ctypes.byref(count))
            return [(serials[i], DEVICE_NAMES.get(types[i], "BB60?")) for i in range(count.value)]
        self.lib.call("bbGetSerialNumberList", serials, ctypes.byref(count))
        return [(serials[i], "BB60") for i in range(count.value)]

    def open(self, serial: int | None = None) -> int:
        handle = c_int(-1)
        if serial is None:
            self.lib.call("bbOpenDevice", ctypes.byref(handle))
        else:
            self.lib.call("bbOpenDeviceBySerialNumber", ctypes.byref(handle), int(serial))
        return handle.value

    def close(self, h: int) -> None:
        self.lib.call("bbCloseDevice", h)

    # -- info -------------------------------------------------------------------------
    def serial(self, h: int) -> int:
        v = c_uint32(0)
        self.lib.call("bbGetSerialNumber", h, ctypes.byref(v))
        return int(v.value)

    def device_type(self, h: int) -> int:
        v = c_int(0)
        self.lib.call("bbGetDeviceType", h, ctypes.byref(v))
        return v.value

    def firmware(self, h: int) -> int:
        v = c_int(0)
        self.lib.call("bbGetFirmwareVersion", h, ctypes.byref(v))
        return v.value

    def diagnostics(self, h: int) -> dict[str, float]:
        t, v, i = c_float(), c_float(), c_float()
        self.lib.call("bbGetDeviceDiagnostics", h, ctypes.byref(t), ctypes.byref(v), ctypes.byref(i))
        return {"temperature_c": t.value, "usb_voltage_v": v.value, "usb_current_ma": i.value}

    def set_power_state(self, h: int, standby: bool) -> None:
        self.lib.call("bbSetPowerState", h, bbPowerStateStandby if standby else bbPowerStateOn)

    # -- configuration -------------------------------------------------------------
    def configure_ref_level(self, h: int, ref_dbm: float) -> None:
        self.lib.call("bbConfigureRefLevel", h, float(ref_dbm))

    def configure_gain_atten(self, h: int, gain: int, atten: int) -> None:
        self.lib.call("bbConfigureGainAtten", h, int(gain), int(atten))

    def configure_center_span(self, h: int, center: float, span: float) -> None:
        self.lib.call("bbConfigureCenterSpan", h, float(center), float(span))

    def configure_sweep_coupling(self, h: int, rbw: float, vbw: float, sweep_time: float,
                                 rbw_shape: int, spur_reject: bool) -> None:
        self.lib.call("bbConfigureSweepCoupling", h, float(rbw), float(vbw), float(sweep_time),
                      rbw_shape, BB_SPUR_REJECT if spur_reject else BB_NO_SPUR_REJECT)

    def configure_acquisition(self, h: int, detector: int, scale: int = BB_LOG_SCALE) -> None:
        self.lib.call("bbConfigureAcquisition", h, detector, scale)

    def configure_proc_units(self, h: int, units: int) -> None:
        self.lib.call("bbConfigureProcUnits", h, units)

    def configure_io(self, h: int, port1: int, port2: int) -> None:
        self.lib.call("bbConfigureIO", h, port1, port2)

    def configure_iq(self, h: int, center: float, decimation: int, bandwidth: float,
                     data_type: int = bbDataType32fc) -> None:
        self.lib.call("bbConfigureIQCenter", h, float(center))
        self.lib.call("bbConfigureIQ", h, int(decimation), float(bandwidth))
        self.lib.call("bbConfigureIQDataType", h, data_type)

    # -- measurement ---------------------------------------------------------------
    def initiate(self, h: int, mode: int, flag: int = 0) -> None:
        self.lib.call("bbInitiate", h, mode, flag)

    def abort(self, h: int) -> None:
        self.lib.call("bbAbort", h)

    def query_trace_info(self, h: int) -> TraceInfo:
        n, b, s = c_uint32(), c_double(), c_double()
        self.lib.call("bbQueryTraceInfo", h, ctypes.byref(n), ctypes.byref(b), ctypes.byref(s))
        return TraceInfo(int(n.value), b.value, s.value)

    def fetch_trace(self, h: int, length: int, want_min: bool = True) -> tuple[np.ndarray | None, np.ndarray, int]:
        """Fetch one sweep. Returns ``(min, max, status)``; status 2 means ADC overload."""
        tmax = np.empty(length, dtype=np.float32)
        tmin = np.empty(length, dtype=np.float32) if want_min else None
        status = self.lib.call("bbFetchTrace_32f", h, length, fptr(tmin), fptr(tmax))
        return tmin, tmax, status

    def query_iq_parameters(self, h: int) -> tuple[float, float]:
        sr, bw = c_double(), c_double()
        self.lib.call("bbQueryIQParameters", h, ctypes.byref(sr), ctypes.byref(bw))
        return sr.value, bw.value

    def get_iq(self, h: int, count: int, purge: bool = False) -> IQBlock:
        buf = np.empty(count, dtype=np.complex64)
        remaining, loss, sec, nano = c_int(), c_int(), c_int(), c_int()
        self.lib.call("bbGetIQUnpacked", h, buf.ctypes.data_as(c_void_p), count, None, 0,
                      BB_TRUE if purge else BB_FALSE, ctypes.byref(remaining), ctypes.byref(loss),
                      ctypes.byref(sec), ctypes.byref(nano))
        return IQBlock(buf, bool(loss.value), remaining.value, sec.value + nano.value * 1e-9)


api = BBApi()
