"""ctypes binding for the Signal Hound VSG60 API (``vsg_api.h`` 1.0.x).

Transcribed from the official header and checked against the exports of
``vsg_api.dll`` 1.0.8 / ``libvsg_api.so`` 1.0.9.

IQ data is interleaved float32 (I, Q, I, Q, ...); ``len`` arguments count
complex samples. The set level is the output power for |IQ| = 1.0.
"""

from __future__ import annotations

import ctypes

import numpy as np

from ._lib import P, VendorLibrary, c_char_p, c_double, c_float, c_int, c_int16, c_uint32

VSG_MAX_DEVICES = 8
VSG60_MIN_FREQ = 30.0e6
VSG60_MAX_FREQ = 6.0e9
VSG_MIN_SAMPLE_RATE = 12.5e3
VSG_MAX_SAMPLE_RATE = 54.0e6
VSG_MIN_LEVEL = -120.0
VSG_MAX_LEVEL = 10.0
VSG_MIN_IQ_OFFSET, VSG_MAX_IQ_OFFSET = -1024, 1024
VSG_MIN_TRIGGER_LENGTH, VSG_MAX_TRIGGER_LENGTH = 0.1e-6, 0.1

vsgFalse, vsgTrue = 0, 1
vsgTimebaseStateInternal, vsgTimebaseStateExternal = 0, 1

STATUS_NAMES = {
    -1000: "vsgFileIOErr", -999: "vsgMemErr", -11: "vsgInvalidOperationErr",
    -10: "vsgWaveformAlreadyActiveErr", -9: "vsgWaveformNotActiveErr", -5: "vsgUsbXferErr",
    -4: "vsgInvalidParameterErr", -3: "vsgNullPtrErr", -2: "vsgInvalidDeviceErr",
    -1: "vsgDeviceNotFoundErr", 0: "vsgNoError", 1: "vsgAlreadyFlushed", 2: "vsgSettingClamped",
}
TRANSIENT = frozenset({-5})

I, D = c_int, c_double
PI, PD = P(c_int), P(c_double)
PF = P(c_float)
PROTOTYPES = {
    "vsgGetAPIVersion": (c_char_p, []),
    "vsgGetDeviceList": (I, [PI, PI]),
    "vsgOpenDevice": (I, [PI]),
    "vsgOpenDeviceBySerial": (I, [PI, I]),
    "vsgCloseDevice": (I, [I]),
    "vsgPreset": (I, [I]),
    "vsgRecal": (I, [I]),
    "vsgAbort": (I, [I]),
    "vsgGetSerialNumber": (I, [I, PI]),
    "vsgGetFirmwareVersion": (I, [I, PI]),
    "vsgGetCalDate": (I, [I, P(c_uint32)]),
    "vsgReadTemperature": (I, [I, PF]),
    "vsgSetRFOutputState": (I, [I, I]),
    "vsgGetRFOutputState": (I, [I, PI]),
    "vsgSetTimebase": (I, [I, I]),
    "vsgGetTimebase": (I, [I, PI]),
    "vsgSetTimebaseOffset": (I, [I, D]),
    "vsgGetTimebaseOffset": (I, [I, PD]),
    "vsgSetFrequency": (I, [I, D]),
    "vsgGetFrequency": (I, [I, PD]),
    "vsgSetSampleRate": (I, [I, D]),
    "vsgGetSampleRate": (I, [I, PD]),
    "vsgSetLevel": (I, [I, D]),
    "vsgGetLevel": (I, [I, PD]),
    "vsgSetAtten": (I, [I, I]),
    "vsgGetIQScale": (I, [I, PD]),
    "vsgSetIQOffset": (I, [I, c_int16, c_int16]),
    "vsgGetIQOffset": (I, [I, P(c_int16), P(c_int16)]),
    "vsgSetDigitalTuning": (I, [I, I]),
    "vsgGetDigitalTuning": (I, [I, PI]),
    "vsgSetTriggerLength": (I, [I, D]),
    "vsgGetTriggerLength": (I, [I, PD]),
    "vsgSubmitIQ": (I, [I, PF, I]),
    "vsgSubmitTrigger": (I, [I]),
    "vsgFlush": (I, [I]),
    "vsgFlushAndWait": (I, [I]),
    "vsgOutputWaveform": (I, [I, PF, I]),
    "vsgRepeatWaveform": (I, [I, PF, I]),
    "vsgOutputCW": (I, [I]),
    "vsgIsWaveformActive": (I, [I, PI]),
    "vsgGetUSBStatus": (I, [I]),
    "vsgEnablePowerSavingCpuMode": (None, [I]),
    "vsgGetErrorString": (c_char_p, [I]),
}

WINDOWS_INSTALL_DIRS = (
    r"C:\Program Files\Signal Hound\VSG60",
    r"C:\Program Files\Signal Hound\VSG",
    r"C:\Program Files\Signal Hound\VSG Software",
)


def _iq_buffer(iq: np.ndarray) -> np.ndarray:
    """Interleaved float32 view of a complex IQ array (copied only if needed)."""
    return np.ascontiguousarray(iq, dtype=np.complex64).view(np.float32)


class VSGApi:
    """Pythonic access to ``vsg_api``. One instance per process (see :data:`api`)."""

    def __init__(self) -> None:
        self.lib = VendorLibrary(
            vendor="VSG60",
            base_name="vsg_api",
            prototypes=PROTOTYPES,
            error_string_func="vsgGetErrorString",
            transient_codes=TRANSIENT,
            install_dirs=WINDOWS_INSTALL_DIRS,
            optional=frozenset({"vsgEnablePowerSavingCpuMode"}),
            status_names=STATUS_NAMES,
        )

    def api_version(self) -> str:
        return self.lib.raw("vsgGetAPIVersion")().decode()

    def list_devices(self) -> list[int]:
        serials = (c_int * VSG_MAX_DEVICES)()
        count = c_int(VSG_MAX_DEVICES)  # in/out
        self.lib.call("vsgGetDeviceList", serials, ctypes.byref(count))
        return [serials[i] for i in range(count.value)]

    def open(self, serial: int | None = None) -> int:
        h = c_int(-1)
        if serial is None:
            self.lib.call("vsgOpenDevice", ctypes.byref(h))
        else:
            self.lib.call("vsgOpenDeviceBySerial", ctypes.byref(h), int(serial))
        return h.value

    def close(self, h: int) -> None:
        self.lib.call("vsgCloseDevice", h)

    def serial(self, h: int) -> int:
        v = c_int()
        self.lib.call("vsgGetSerialNumber", h, ctypes.byref(v))
        return v.value

    def firmware(self, h: int) -> int:
        v = c_int()
        self.lib.call("vsgGetFirmwareVersion", h, ctypes.byref(v))
        return v.value

    def cal_date(self, h: int) -> int:
        v = c_uint32()
        self.lib.call("vsgGetCalDate", h, ctypes.byref(v))
        return int(v.value)

    def temperature(self, h: int) -> float:
        v = c_float()
        self.lib.call("vsgReadTemperature", h, ctypes.byref(v))
        return v.value

    def set_rf_output(self, h: int, on: bool) -> None:
        """Note: turning RF off also aborts the active waveform."""
        self.lib.call("vsgSetRFOutputState", h, vsgTrue if on else vsgFalse)

    def get_rf_output(self, h: int) -> bool:
        v = c_int()
        self.lib.call("vsgGetRFOutputState", h, ctypes.byref(v))
        return bool(v.value)

    def set_frequency(self, h: int, hz: float) -> None:
        self.lib.call("vsgSetFrequency", h, float(hz))

    def get_frequency(self, h: int) -> float:
        v = c_double()
        self.lib.call("vsgGetFrequency", h, ctypes.byref(v))
        return v.value

    def set_sample_rate(self, h: int, hz: float) -> None:
        self.lib.call("vsgSetSampleRate", h, float(hz))

    def get_sample_rate(self, h: int) -> float:
        v = c_double()
        self.lib.call("vsgGetSampleRate", h, ctypes.byref(v))
        return v.value

    def set_level(self, h: int, dbm: float) -> None:
        self.lib.call("vsgSetLevel", h, float(dbm))

    def get_level(self, h: int) -> float:
        v = c_double()
        self.lib.call("vsgGetLevel", h, ctypes.byref(v))
        return v.value

    def set_timebase(self, h: int, external: bool) -> None:
        self.lib.call("vsgSetTimebase", h, vsgTimebaseStateExternal if external else vsgTimebaseStateInternal)

    def iq_scale(self, h: int) -> float:
        v = c_double()
        self.lib.call("vsgGetIQScale", h, ctypes.byref(v))
        return v.value

    def output_cw(self, h: int) -> None:
        self.lib.call("vsgOutputCW", h)

    def repeat_waveform(self, h: int, iq: np.ndarray) -> None:
        buf = _iq_buffer(iq)
        self.lib.call("vsgRepeatWaveform", h, buf.ctypes.data_as(PF), len(buf) // 2)

    def output_waveform(self, h: int, iq: np.ndarray) -> None:
        buf = _iq_buffer(iq)
        self.lib.call("vsgOutputWaveform", h, buf.ctypes.data_as(PF), len(buf) // 2)

    def abort(self, h: int) -> None:
        self.lib.call("vsgAbort", h)

    def is_waveform_active(self, h: int) -> bool:
        v = c_int()
        self.lib.call("vsgIsWaveformActive", h, ctypes.byref(v))
        return bool(v.value)

    def preset(self, h: int) -> None:
        """Resets the device and **closes the handle**; reopen afterwards."""
        self.lib.call("vsgPreset", h)


api = VSGApi()
