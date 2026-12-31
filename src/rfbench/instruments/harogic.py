"""HAROGIC SA / NX series spectrum analyzers through HAROGIC's HTRA API (experimental).

Uses HAROGIC's own Python wrapper (see :mod:`rfbench.sdk.harogic` for where it goes).
Not yet verified on real hardware: it is tested against a simulated device built from
HAROGIC's SDK header (tests/harogic_sim).

Addresses::

    harogic              first USB device
    harogic:1            USB device number 1 (the SDK's DevNum, from 0)
    harogic@192.168.1.100[:5000]   NX series over Ethernet
"""

from __future__ import annotations

import ctypes
import logging
import time
from dataclasses import replace
from typing import Any

import numpy as np

from ..sdk import SdkError
from ..sdk import harogic as hsdk
from .base import (
    AnalyzerCapabilities, AnalyzerSettings, DeviceAddress, DeviceInfo, Detector, InstrumentError,
    IQCapture, Kind, NotConnectedError, RbwWindow, SpectrumAnalyzer, Trace, pick_decimation,
)

log = logging.getLogger(__name__)

ETH_DEFAULT_PORT = 5000
DEFAULT_IQ_RATE = 122.88e6
MAX_DECIMATION = 4096

# htra_api.h enum values (fixed by the C ABI).
USB, ETH = 0x00, 0x03
USB_PORT_AND_POWER_PORT = 0x00
START_STOP = 0
WINDOW_FLATTOP, WINDOW_NUTTALL = 0, 1
RBW_MANUAL = 0
VBW_MANUAL, VBW_EQUAL_RBW = 0, 1
TRACE_DETECT_MANUAL = 1
TRACE_POS_PEAK, TRACE_RMS = 2, 4
SPUR_BYPASS, SPUR_STANDARD = 0, 1
COMPLEX16 = 0
TRIGGER_BUS, FIXED_POINTS = 2, 0

#: Highest frequency by product core (lowest is 9 kHz); the SDK clamps to the real limit.
_MAX_FREQ = {"N45": 4.5e9, "N60": 6.3e9, "M60": 6.3e9, "TRX-60": 6.3e9, "M80": 8.0e9, "SAE-90": 9.5e9,
             "N90": 9.5e9, "PN90": 9.5e9, "N91": 9.5e9, "RX90": 9.5e9, "TX90": 9.5e9, "N150": 15.0e9,
             "SAE-200": 20.0e9, "ZRX-200": 20.0e9, "N400": 40.0e9}


def _caps(model: str, iq_rate: float) -> AnalyzerCapabilities:
    return AnalyzerCapabilities(
        min_freq_hz=9.0e3, max_freq_hz=_MAX_FREQ.get(model, 6.3e9), min_span_hz=100.0,
        min_rbw_hz=1.0, max_rbw_hz=5.0e6, max_ref_level_dbm=23.0, min_ref_level_dbm=-100.0,
        max_iq_rate_hz=iq_rate,
    )


def _wrap(exc: SdkError) -> InstrumentError:
    return InstrumentError(str(exc), transient=exc.transient)


def _boot_profile(h: Any, address: DeviceAddress) -> Any:
    bp = h.BootProfile_TypeDef()
    bp.DevicePowerSupply = USB_PORT_AND_POWER_PORT
    if address.host:
        parts = address.host.split(".")
        if len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) < 256 for p in parts):
            raise InstrumentError(f"HAROGIC Ethernet devices are addressed by IPv4 address, not '{address.host}'")
        bp.PhysicalInterface = ETH
        bp.ETH_IPVersion = 0  # IPv4
        bp.ETH_RemotePort = address.port or ETH_DEFAULT_PORT
        bp.ETH_ReadTimeOut = 5000
        for i, p in enumerate(parts):
            bp.ETH_IPAddress[i] = int(p)
    else:
        bp.PhysicalInterface = USB
    return bp


class HarogicAnalyzer(SpectrumAnalyzer):
    driver_name = "harogic"

    def __init__(self, address: DeviceAddress | None = None):
        super().__init__(address or DeviceAddress("harogic"))
        self._h: Any = None  # the wrapper module
        self._dev: ctypes.c_void_p | None = None
        self._model = ""
        self._iq_rate = DEFAULT_IQ_RATE
        self._caps = _caps("", DEFAULT_IQ_RATE)
        self._trace: Any = None
        self._partial_f: Any = None
        self._partial_p: Any = None
        self._rbw = 0.0
        self._vbw = 0.0
        self._config_warnings: list[str] = []

    # -- discovery / lifecycle -------------------------------------------------------------
    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        h = hsdk.load()
        bp = _boot_profile(h, DeviceAddress("harogic"))
        count = ctypes.c_uint8(0)
        nums = (ctypes.c_uint8 * 256)()
        infos = (h.DeviceInfo_TypeDef * 256)()
        try:
            hsdk.check("Device_List", h.dll.Device_List(ctypes.pointer(bp), ctypes.pointer(count), nums, infos))
        except SdkError as exc:
            if exc.code in (10068, 10069):  # no device
                return []
            raise
        out = []
        for i in range(count.value):
            info = infos[i]
            model = hsdk.MODEL_NAMES.get(int(info.Model), f"model {info.Model}")
            out.append(DeviceInfo(DeviceAddress("harogic", serial=int(nums[i])), Kind.ANALYZER, "HAROGIC", model,
                                  serial=f"{int(info.DeviceUID):016X}"))
        return out

    @property
    def is_open(self) -> bool:
        return self._dev is not None

    @property
    def capabilities(self) -> AnalyzerCapabilities:
        return self._caps

    def _ptr(self) -> Any:
        if self._dev is None:
            raise NotConnectedError("HAROGIC analyzer is not connected")
        return ctypes.pointer(self._dev)

    def open(self) -> DeviceInfo:
        if self._dev is not None:
            return self.info  # type: ignore[return-value]
        t0 = time.monotonic()
        try:
            h = self._h = hsdk.load()
            version = hsdk.api_version(h)
            if version[:2] != hsdk.TESTED_API_VERSION[:2]:
                log.warning("HAROGIC API %s: RF Bench was tested with %s", ".".join(map(str, version)),
                            ".".join(map(str, hsdk.TESTED_API_VERSION)))
            dev = ctypes.c_void_p()
            bp = _boot_profile(h, self.address)
            bi = h.BootInfo_TypeDef()
            num = self.address.serial or 0
            warnings: list[str] = []
            hsdk.check("Device_Open", h.dll.Device_Open(ctypes.pointer(dev), ctypes.c_int(num), ctypes.pointer(bp),
                                                        ctypes.pointer(bi)), warnings)
            self._dev = dev
            # Problems found while booting (missing calibration files, ...) that did not stop it.
            for codes, count in ((bi.ErrorCodes, bi.Errors), (bi.WarningCodes, bi.Warnings)):
                warnings += [f"boot: {hsdk.status_name(int(c))}" for c in list(codes)[:max(0, min(int(count), 7))]]
            if warnings:
                log.warning("HAROGIC open: %s", "; ".join(warnings))
            info = bi.DeviceInfo
            self._model = hsdk.MODEL_NAMES.get(int(info.Model), f"model {info.Model}")
            self._iq_rate = self._probe_iq_rate()
            self._caps = _caps(self._model, self._iq_rate)
            self.info = DeviceInfo(
                self.address if self.address.host else DeviceAddress("harogic", serial=num), Kind.ANALYZER,
                "HAROGIC", self._model, serial=f"{int(info.DeviceUID):016X}",
                firmware=f"MCU {int(info.MFWVersion):08X} / FPGA {int(info.FFWVersion):08X}",
                api_version=".".join(map(str, version)),
                extra={"hardware": f"{int(info.HardwareVersion):04X}", "bus_speed": int(bi.BusSpeed),
                       "model_code": int(info.Model), "open_warnings": warnings, "experimental": True},
            )
        except SdkError as exc:
            self._close_quietly()
            raise _wrap(exc) from exc
        except Exception:
            self._close_quietly()
            raise
        log.info("Opened HAROGIC %s in %.1f s", self.info.title, time.monotonic() - t0)
        return self.info

    def _close_quietly(self) -> None:
        if self._dev is not None and self._h is not None:
            try:
                self._h.dll.Device_Close(ctypes.pointer(self._dev))
            except Exception:  # noqa: BLE001
                pass
        self._dev = None

    def close(self) -> None:
        if self._dev is None:
            return
        try:
            hsdk.check("Device_Close", self._h.dll.Device_Close(ctypes.pointer(self._dev)))
        except SdkError as exc:
            log.warning("%s", exc)
        finally:
            self._dev = None
            self._trace = None

    # -- sweeping --------------------------------------------------------------------------
    def configure(self, settings: AnalyzerSettings) -> AnalyzerSettings:
        h, p = self._h, self._ptr()
        s = self._caps.clamp(settings)
        warnings: list[str] = []
        pin, pout, ti = h.SWP_Profile_TypeDef(), h.SWP_Profile_TypeDef(), h.SWP_TraceInfo_TypeDef()
        try:
            hsdk.check("SWP_ProfileDeInit", h.dll.SWP_ProfileDeInit(p, ctypes.pointer(pin)))
            pin.FreqAssignment = START_STOP
            pin.StartFreq_Hz = s.start_hz
            pin.StopFreq_Hz = s.stop_hz
            pin.RefLevel_dBm = s.ref_level_dbm
            pin.RBWMode = RBW_MANUAL
            pin.RBW_Hz = s.rbw_hz
            if s.vbw_hz is None:
                pin.VBWMode = VBW_EQUAL_RBW
            else:
                pin.VBWMode = VBW_MANUAL
                pin.VBW_Hz = s.vbw_hz
            pin.Window = WINDOW_NUTTALL if s.window == RbwWindow.NUTTALL else WINDOW_FLATTOP
            pin.TraceDetectMode = TRACE_DETECT_MANUAL
            pin.TraceDetector = TRACE_RMS if s.detector == Detector.AVERAGE else TRACE_POS_PEAK
            pin.SpurRejection = SPUR_STANDARD if s.spur_reject else SPUR_BYPASS
            hsdk.check("SWP_Configuration",
                       h.dll.SWP_Configuration(p, ctypes.pointer(pin), ctypes.pointer(pout), ctypes.pointer(ti)),
                       warnings)
        except SdkError as exc:
            raise _wrap(exc) from exc
        n = int(ti.PartialsweepTracePoints)
        if n <= 0 or ti.TotalHops <= 0:
            raise InstrumentError(f"HAROGIC SWP_Configuration returned an empty trace ({n} points x {ti.TotalHops})")
        self._trace = ti
        self._partial_f = (ctypes.c_double * n)()
        self._partial_p = (ctypes.c_float * n)()
        self._rbw, self._vbw = float(pout.RBW_Hz), float(pout.VBW_Hz)
        self._config_warnings = warnings
        start, stop = float(pout.StartFreq_Hz), float(pout.StopFreq_Hz)
        applied = replace(s, rbw_hz=self._rbw or s.rbw_hz)
        if stop > start:
            applied = applied.with_start_stop(start, stop)
        self.settings = applied
        return applied

    def sweep(self) -> Trace:
        h, p = self._h, self._ptr()
        if self._trace is None:
            self.configure(self.settings)
        ti = self._trace
        n, hops = int(ti.PartialsweepTracePoints), int(ti.TotalHops)
        full = np.full(n * hops, np.nan, dtype=np.float32)
        hop, frame = ctypes.c_int(0), ctypes.c_int(0)
        aux = hsdk.meas_aux_info(h)
        aux_arg = hsdk.as_arg(h, aux, "MeasAuxInfo_TypeDef")
        warnings = list(self._config_warnings)
        overload, reconfigure, stamp = False, False, 0.0
        try:
            for _ in range(hops):
                st = hsdk.check("SWP_GetPartialSweep", h.dll.SWP_GetPartialSweep(
                    p, self._partial_f, self._partial_p, ctypes.pointer(hop), ctypes.pointer(frame), aux_arg))
                overload |= st == hsdk.WARNING_IF_OVERFLOW
                reconfigure |= st == hsdk.WARNING_RECONFIGURE
                if st not in (0, hsdk.WARNING_IF_OVERFLOW):
                    warnings.append(f"SWP_GetPartialSweep: {hsdk.status_name(st)}")
                i = int(hop.value)
                if 0 <= i < hops:
                    full[i * n:(i + 1) * n] = np.frombuffer(self._partial_p, dtype=np.float32)
                if not stamp:
                    stamp = aux.nsSinceEpoch * 1e-9 if aux.nsSinceEpoch else time.time()
        except SdkError as exc:
            raise _wrap(exc) from exc
        lo, hi = int(ti.UserStartIndex), int(ti.UserStopIndex)
        if not (0 <= lo <= hi < len(full)):
            lo, hi = 0, len(full) - 1
        trace = full[lo:hi + 1].copy()
        if np.isnan(trace).any():
            warnings.append("missing sweep segments")
            trace = np.nan_to_num(trace, nan=-200.0)
        if reconfigure:
            log.info("HAROGIC recommends reconfiguring (temperature change): reconfiguring")
            self.configure(self.settings)
        return Trace(
            start_hz=float(ti.StartFreq_Hz) + lo * float(ti.TraceBinBW_Hz), bin_hz=float(ti.TraceBinBW_Hz),
            max_dbm=trace, timestamp=stamp or time.time(), rbw_hz=self._rbw, vbw_hz=self._vbw,
            overload=overload, source=self.info.title if self.info else "HAROGIC", warnings=sorted(set(warnings)),
        )

    def abort(self) -> None:
        if self._dev is not None:
            try:
                self._h.dll.IQS_BusTriggerStop(ctypes.pointer(self._dev))
            except Exception:  # noqa: BLE001
                pass

    # -- IQ ---------------------------------------------------------------------------------
    def _configure_iq(self, center_hz: float, ref_dbm: float, decimation: int, n: int) -> tuple[Any, Any]:
        h, p = self._h, self._ptr()
        qin, qout, si = h.IQS_Profile_TypeDef(), h.IQS_Profile_TypeDef(), h.IQS_StreamInfo_TypeDef()
        hsdk.check("IQS_ProfileDeInit", h.dll.IQS_ProfileDeInit(p, ctypes.pointer(qin)))
        qin.CenterFreq_Hz = center_hz
        qin.RefLevel_dBm = ref_dbm
        qin.DecimateFactor = decimation
        qin.DataFormat = COMPLEX16
        qin.TriggerSource = TRIGGER_BUS
        qin.TriggerMode = FIXED_POINTS
        qin.TriggerLength = n
        self._trace = None  # the next sweep() reconfigures sweep mode
        hsdk.check("IQS_Configuration",
                   h.dll.IQS_Configuration(p, ctypes.pointer(qin), ctypes.pointer(qout), ctypes.pointer(si)))
        return qout, si

    def _probe_iq_rate(self) -> float:
        """Native IQ sample rate (decimation 1); a default if the device does not say."""
        try:
            _, si = self._configure_iq(1.0e9, 0.0, 1, 16242)
            rate = float(si.IQSampleRate)
            return rate if rate > 0 else DEFAULT_IQ_RATE
        except SdkError as exc:
            log.info("HAROGIC IQ rate probe failed (%s); assuming %.2f MS/s", exc, DEFAULT_IQ_RATE / 1e6)
            return DEFAULT_IQ_RATE

    def capture_iq(self, center_hz: float, sample_rate_hz: float, n_samples: int, *,
                   ref_level_dbm: float | None = None, bandwidth_hz: float | None = None) -> IQCapture:
        h, p = self._h, self._ptr()
        dec = pick_decimation(self._iq_rate, sample_rate_hz, MAX_DECIMATION)
        ref = self.settings.ref_level_dbm if ref_level_dbm is None else ref_level_dbm
        n_samples = int(max(16, n_samples))
        out = np.empty(n_samples, dtype=np.complex64)
        buf = ctypes.POINTER(ctypes.c_int16)()
        scale = ctypes.c_float(0.0)
        trig = h.TriggerInfo_TypeDef()
        aux = hsdk.meas_aux_info(h)
        aux_arg = hsdk.as_arg(h, aux, "MeasAuxInfo_TypeDef")
        stamp, loss = 0.0, False
        started = False
        try:
            _, si = self._configure_iq(center_hz, ref, dec, n_samples)
            rate, bw = float(si.IQSampleRate), float(si.Bandwidth)
            per_packet = int(si.PacketSamples)
            packets = int(si.PacketCount) or -(-n_samples // max(per_packet, 1))
            hsdk.check("IQS_BusTriggerStart", h.dll.IQS_BusTriggerStart(p))
            started = True
            got = 0
            for _ in range(packets):
                st = hsdk.check("IQS_GetIQStream", h.dll.IQS_GetIQStream(
                    p, ctypes.pointer(buf), ctypes.pointer(scale), ctypes.pointer(trig), aux_arg))
                loss |= st in (-302, -303)
                take = min(per_packet, n_samples - got)
                raw = np.ctypeslib.as_array(buf, shape=(2 * take,)).astype(np.float32)
                # Volts = count * ScaleToV; P(mW) = 20 * V^2 (50 ohm), so scale by sqrt(20) for |iq|^2 = mW.
                k = np.float32(scale.value * np.sqrt(20.0))
                out[got:got + take].real = raw[0::2] * k
                out[got:got + take].imag = raw[1::2] * k
                if got == 0:
                    stamp = aux.nsSinceEpoch * 1e-9 if aux.nsSinceEpoch else time.time()
                got += take
                if got >= n_samples:
                    break
        except SdkError as exc:
            raise _wrap(exc) from exc
        finally:
            if started:
                try:
                    h.dll.IQS_BusTriggerStop(p)
                except Exception:  # noqa: BLE001
                    pass
        if got < n_samples:
            out = out[:got]
            loss = True
        return IQCapture(out, rate, center_hz, bandwidth_hz or bw, ref, stamp,
                         self.info.title if self.info else "HAROGIC", loss)

    # -- status -----------------------------------------------------------------------------
    def diagnostics(self) -> dict[str, float]:
        h, p = self._h, self._ptr()
        state = hsdk.device_state(h)
        try:
            hsdk.check("Device_QueryDeviceState",
                       h.dll.Device_QueryDeviceState(p, hsdk.as_arg(h, state, "DeviceState_TypeDef")))
        except SdkError as exc:
            raise _wrap(exc) from exc
        return {"temperature_c": state.Temperature / 100.0}
