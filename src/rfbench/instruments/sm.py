"""Signal Hound SM435B / SM200 spectrum analyzer driver.

USB models (SM200A/B, SM435B) are opened by serial number; 10 GbE models
(SM200C, SM435C) by IP address: ``sm@192.168.2.10:51665``. For networked units
``DeviceAddress.label`` may hold the host NIC address to bind to.
"""

from __future__ import annotations

import logging
import time
from dataclasses import replace

import numpy as np

from ..sdk import SdkError
from ..sdk import sm_api as sm
from .base import (
    AnalyzerCapabilities, AnalyzerSettings, DeviceAddress, DeviceInfo, Detector, InstrumentError,
    IQCapture, Kind, NotConnectedError, RbwWindow, SpectrumAnalyzer, SweepSpeed, Trace, pick_decimation,
)

log = logging.getLogger(__name__)

ATTEN_STEPS = tuple(float(5 * i) for i in range(sm.SM_MAX_ATTEN + 1))  # 0..30 dB


SM_IQ_BASE_RATE = 50.0e6
IQ_CHUNK = 262144


def _caps(device_type: int | None, has_if_output: bool = False) -> AnalyzerCapabilities:
    if device_type in sm.SM435_TYPES or device_type is None:
        max_freq = sm.SM435_MAX_FREQ_IF_OPT if has_if_output else sm.SM435_MAX_FREQ
    else:
        max_freq = sm.SM200_MAX_FREQ
    return AnalyzerCapabilities(
        min_freq_hz=sm.SM435_MIN_FREQ,
        max_freq_hz=max_freq,
        min_span_hz=10.0,
        min_rbw_hz=0.1,
        max_rbw_hz=3.0e6,
        max_ref_level_dbm=sm.SM_MAX_REF_LEVEL,
        min_ref_level_dbm=-130.0,
        atten_steps_db=ATTEN_STEPS,
        has_preselector=True,
        has_sweep_speed=True,
        max_iq_rate_hz=SM_IQ_BASE_RATE,
    )


def _wrap(exc: SdkError) -> InstrumentError:
    return InstrumentError(str(exc), transient=exc.transient)


class SMAnalyzer(SpectrumAnalyzer):
    driver_name = "sm"

    def __init__(self, address: DeviceAddress | None = None):
        super().__init__(address or DeviceAddress("sm"))
        self._h: int | None = None
        self._caps = _caps(None)
        self._len = 0
        self._start_hz = 0.0
        self._bin_hz = 0.0
        self._rbw = 0.0
        self._vbw = 0.0
        self._config_warnings: list[str] = []

    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        return [
            DeviceInfo(DeviceAddress("sm", serial=serial), Kind.ANALYZER, "Signal Hound", model,
                       serial=str(serial))
            for serial, model in sm.api.list_devices()
        ]

    @property
    def is_open(self) -> bool:
        return self._h is not None

    @property
    def capabilities(self) -> AnalyzerCapabilities:
        return self._caps

    def _handle(self) -> int:
        if self._h is None:
            raise NotConnectedError("SM analyzer is not connected")
        return self._h

    def open(self) -> DeviceInfo:
        if self._h is not None:
            return self.info  # type: ignore[return-value]
        t0 = time.monotonic()
        a = self.address
        try:
            if a.host:
                self._h = sm.api.open_networked(a.host, a.port or sm.SM_DEFAULT_PORT,
                                                a.label or sm.SM_ADDR_ANY)
            else:
                self._h = sm.api.open(a.serial)
            dev_type, serial = sm.api.device_info(self._h)
            has_if = sm.api.has_if_output(self._h)
            self._caps = _caps(dev_type, has_if)
            model = sm.DEVICE_NAMES.get(dev_type, "SM")
            self.info = DeviceInfo(
                a if a.host else DeviceAddress("sm", serial=serial), Kind.ANALYZER, "Signal Hound",
                model, serial=str(serial), firmware=sm.api.firmware(self._h),
                api_version=sm.api.api_version(), extra={"if_output_option": has_if},
            )
        except SdkError as exc:
            if self._h is not None:
                try:
                    sm.api.close(self._h)
                except SdkError:
                    pass
            self._h = None
            raise _wrap(exc) from exc
        log.info("Opened %s (API %s) in %.1f s", self.info.title, self.info.api_version,
                 time.monotonic() - t0)
        return self.info

    def close(self) -> None:
        if self._h is None:
            return
        try:
            sm.api.close(self._h)
        finally:
            self._h = None

    def configure(self, settings: AnalyzerSettings) -> AnalyzerSettings:
        h = self._handle()
        s = self._caps.clamp(settings)
        speed = s.sweep_speed
        if speed == SweepSpeed.FAST and s.rbw_hz < sm.SM_FAST_SWEEP_MIN_RBW:
            speed = SweepSpeed.AUTO  # fast sweeps need RBW >= 30 kHz
        if speed == SweepSpeed.FAST:
            s = replace(s, vbw_hz=None)  # fast sweeps need VBW == RBW
        warnings: list[str] = []
        hook_prev = sm.api.lib.warning_hook
        sm.api.lib.warning_hook = lambda w: warnings.append(f"{w.func}: {w.message}")
        try:
            atten = sm.SM_AUTO_ATTEN if s.atten_db is None else int(round(s.atten_db / 5))
            sm.api.set_attenuator(h, atten)
            sm.api.set_ref_level(h, s.ref_level_dbm)
            sm.api.set_preselector(h, s.preselector)
            sm.api.set_sweep_center_span(h, s.center_hz, s.span_hz)
            sm.api.set_sweep_coupling(h, s.rbw_hz, s.effective_vbw_hz,
                                      min(max(s.sweep_time_s, sm.SM_MIN_SWEEP_TIME), sm.SM_MAX_SWEEP_TIME))
            det = sm.smDetectorAverage if s.detector == Detector.AVERAGE else sm.smDetectorMinMax
            sm.api.set_sweep_detector(h, det, sm.smVideoPower)
            sm.api.set_sweep_scale(h, sm.smScaleLog)
            sm.api.set_sweep_window(h, sm.smWindowNutall if s.window == RbwWindow.NUTTALL else sm.smWindowFlatTop)
            sm.api.set_sweep_spur_reject(h, s.spur_reject)
            sm.api.set_sweep_speed(h, {SweepSpeed.AUTO: sm.smSweepSpeedAuto,
                                       SweepSpeed.NORMAL: sm.smSweepSpeedNormal,
                                       SweepSpeed.FAST: sm.smSweepSpeedFast}[speed])
            sm.api.configure(h, sm.smModeSweeping)
            p = sm.api.sweep_parameters(h)
        except SdkError as exc:
            raise _wrap(exc) from exc
        finally:
            sm.api.lib.warning_hook = hook_prev
        self._len, self._start_hz, self._bin_hz = p.length, p.start_hz, p.bin_size_hz
        self._rbw, self._vbw = p.rbw_hz, p.vbw_hz
        self._config_warnings = warnings
        self.settings = replace(s, sweep_speed=speed)
        if warnings:
            log.info("SM configure warnings: %s", "; ".join(warnings))
        return self.settings

    def sweep(self) -> Trace:
        h = self._handle()
        if self._len == 0:
            self.configure(self.settings)
        want_min = self.settings.detector == Detector.MIN_MAX
        try:
            smin, smax, ns, status = sm.api.get_sweep(h, self._len, want_min)
        except SdkError as exc:
            raise _wrap(exc) from exc
        warnings = list(self._config_warnings)
        if status > 0:
            warnings.append(sm.STATUS_NAMES.get(status, f"status {status}"))
        if status == sm.smTempDriftWarning:
            # Signal Hound recommends reconfiguring after temperature drift.
            log.info("SM temperature drift: reconfiguring")
            self.configure(self.settings)
        return Trace(
            start_hz=self._start_hz, bin_hz=self._bin_hz, max_dbm=smax, min_dbm=smin,
            timestamp=ns * 1e-9 if ns else time.time(), rbw_hz=self._rbw, vbw_hz=self._vbw,
            overload=status == sm.smAdcOverflow, source=self.info.title if self.info else "SM",
            warnings=warnings,
        )

    def capture_iq(self, center_hz: float, sample_rate_hz: float, n_samples: int, *,
                   ref_level_dbm: float | None = None, bandwidth_hz: float | None = None) -> IQCapture:
        h = self._handle()
        dec = pick_decimation(SM_IQ_BASE_RATE, sample_rate_hz, sm.SM_MAX_IQ_DECIMATION)
        bw = bandwidth_hz or 0.8 * SM_IQ_BASE_RATE / dec
        ref = self.settings.ref_level_dbm if ref_level_dbm is None else ref_level_dbm
        n_samples = int(max(16, n_samples))
        try:
            sm.api.abort(h)
            self._len = 0  # the next sweep() reconfigures sweep mode
            atten = sm.SM_AUTO_ATTEN if self.settings.atten_db is None else int(round(self.settings.atten_db / 5))
            sm.api.set_attenuator(h, atten)
            sm.api.set_ref_level(h, ref)
            sm.api.configure_iq(h, center_hz, dec, bw)
            sm.api.configure(h, sm.smModeIQStreaming)
            rate, real_bw = sm.api.iq_parameters(h)
            parts, loss, stamp, got = [], False, 0.0, 0
            while got < n_samples:
                iq, lost, _remaining, ns = sm.api.get_iq(h, min(IQ_CHUNK, n_samples - got), purge=got == 0)
                if got == 0:
                    stamp = ns * 1e-9 if ns else time.time()
                parts.append(iq)
                loss |= lost
                got += len(iq)
        except SdkError as exc:
            raise _wrap(exc) from exc
        finally:
            try:
                sm.api.abort(h)
            except SdkError:
                pass
        return IQCapture(np.concatenate(parts)[:n_samples], rate, center_hz, real_bw, ref, stamp,
                         self.info.title if self.info else "SM", loss)

    def abort(self) -> None:
        if self._h is not None:
            try:
                sm.api.abort(self._h)
            except SdkError:
                pass
            self._len = 0

    def diagnostics(self) -> dict[str, float]:
        try:
            return sm.api.diagnostics(self._handle())
        except SdkError as exc:
            raise _wrap(exc) from exc
