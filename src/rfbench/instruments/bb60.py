"""Signal Hound BB60D / BB60C spectrum analyzer driver (USB 3.0)."""

from __future__ import annotations

import logging
import time

import numpy as np

from ..sdk import SdkError
from ..sdk import bb_api as bb
from .base import (
    AnalyzerCapabilities, AnalyzerSettings, DeviceAddress, DeviceInfo, Detector, InstrumentError,
    IQCapture, Kind, NotConnectedError, RbwWindow, SpectrumAnalyzer, Trace, pick_decimation,
)

log = logging.getLogger(__name__)

CAPS = AnalyzerCapabilities(
    min_freq_hz=bb.BB_MIN_FREQ,
    max_freq_hz=bb.BB_MAX_FREQ,
    min_span_hz=bb.BB_MIN_SPAN,
    min_rbw_hz=bb.BB_MIN_RBW,
    max_rbw_hz=bb.BB_MAX_RBW,
    max_ref_level_dbm=bb.BB_MAX_REFERENCE,
    min_ref_level_dbm=-130.0,
    # Attenuation/gain stay on auto: the reference level drives them (Signal Hound's
    # recommended mode). Manual gain+atten is possible via the raw API if ever needed.
    atten_steps_db=(),
    max_iq_rate_hz=bb.BB_IQ_BASE_RATE,
)

#: Largest usable IQ bandwidth for each decimation (BB60D/C datasheet values).
IQ_MAX_BW = {1: 27.0e6, 2: 17.8e6, 4: 8.0e6, 8: 3.75e6, 16: 2.0e6, 32: 1.0e6, 64: 0.5e6,
             128: 0.25e6, 256: 0.14e6, 512: 0.065e6, 1024: 0.032e6, 2048: 0.016e6,
             4096: 0.008e6, 8192: 0.004e6}
#: Samples per call when reading a capture.
IQ_CHUNK = 262144


def _wrap(exc: SdkError) -> InstrumentError:
    return InstrumentError(str(exc), transient=exc.transient)


class BB60Analyzer(SpectrumAnalyzer):
    driver_name = "bb60"

    def __init__(self, address: DeviceAddress | None = None):
        super().__init__(address or DeviceAddress("bb60"))
        self._h: int | None = None
        self._trace_len = 0
        self._start_hz = 0.0
        self._bin_hz = 0.0
        self._config_warnings: list[str] = []

    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        return [
            DeviceInfo(DeviceAddress("bb60", serial=serial), Kind.ANALYZER, "Signal Hound", model,
                       serial=str(serial))
            for serial, model in bb.api.list_devices()
        ]

    @property
    def is_open(self) -> bool:
        return self._h is not None

    @property
    def capabilities(self) -> AnalyzerCapabilities:
        return CAPS

    def _handle(self) -> int:
        if self._h is None:
            raise NotConnectedError("BB60 is not connected")
        return self._h

    def open(self) -> DeviceInfo:
        if self._h is not None:
            return self.info  # type: ignore[return-value]
        t0 = time.monotonic()
        try:
            self._h = bb.api.open(self.address.serial)
            serial = bb.api.serial(self._h)
            model = bb.DEVICE_NAMES.get(bb.api.device_type(self._h), "BB60")
            self.info = DeviceInfo(
                DeviceAddress("bb60", serial=serial), Kind.ANALYZER, "Signal Hound", model,
                serial=str(serial), firmware=str(bb.api.firmware(self._h)),
                api_version=bb.api.api_version(),
            )
        except SdkError as exc:
            self._h = None
            raise _wrap(exc) from exc
        log.info("Opened %s (API %s) in %.1f s", self.info.title, self.info.api_version,
                 time.monotonic() - t0)
        return self.info

    def close(self) -> None:
        if self._h is None:
            return
        try:
            bb.api.abort(self._h)
        except SdkError:
            pass
        try:
            bb.api.close(self._h)
        finally:
            self._h = None

    def configure(self, settings: AnalyzerSettings) -> AnalyzerSettings:
        h = self._handle()
        s = CAPS.clamp(settings)
        warnings: list[str] = []
        hook_prev = bb.api.lib.warning_hook
        bb.api.lib.warning_hook = lambda w: warnings.append(f"{w.func}: {w.message}")
        try:
            bb.api.configure_ref_level(h, s.ref_level_dbm)
            bb.api.configure_gain_atten(h, bb.BB_AUTO_GAIN, bb.BB_AUTO_ATTEN)
            bb.api.configure_center_span(h, s.center_hz, s.span_hz)
            shape = bb.BB_RBW_SHAPE_NUTTALL if s.window == RbwWindow.NUTTALL else bb.BB_RBW_SHAPE_FLATTOP
            sweep_time = min(max(s.sweep_time_s, 0.001), 0.1)
            bb.api.configure_sweep_coupling(h, s.rbw_hz, s.effective_vbw_hz, sweep_time, shape,
                                            s.spur_reject)
            det = bb.BB_AVERAGE if s.detector == Detector.AVERAGE else bb.BB_MIN_AND_MAX
            bb.api.configure_acquisition(h, det, bb.BB_LOG_SCALE)
            # Average in the power domain so noise and modulated signals read correctly.
            bb.api.configure_proc_units(h, bb.BB_POWER)
            bb.api.initiate(h, bb.BB_SWEEPING, 0)
            info = bb.api.query_trace_info(h)
        except SdkError as exc:
            raise _wrap(exc) from exc
        finally:
            bb.api.lib.warning_hook = hook_prev
        self._trace_len, self._start_hz, self._bin_hz = info.length, info.start_hz, info.bin_size_hz
        self._config_warnings = warnings
        self.settings = s
        if warnings:
            log.info("BB60 configure warnings: %s", "; ".join(warnings))
        return s

    def sweep(self) -> Trace:
        h = self._handle()
        if self._trace_len == 0:
            self.configure(self.settings)
        want_min = self.settings.detector == Detector.MIN_MAX
        try:
            tmin, tmax, status = bb.api.fetch_trace(h, self._trace_len, want_min)
        except SdkError as exc:
            raise _wrap(exc) from exc
        warnings = list(self._config_warnings)
        if status > 0:
            warnings.append(bb.STATUS_NAMES.get(status, f"status {status}"))
        return Trace(
            start_hz=self._start_hz, bin_hz=self._bin_hz, max_dbm=tmax, min_dbm=tmin,
            rbw_hz=self.settings.rbw_hz, vbw_hz=self.settings.effective_vbw_hz,
            overload=status == bb.bbADCOverflow, source=self.info.title if self.info else "BB60",
            warnings=warnings,
        )

    def capture_iq(self, center_hz: float, sample_rate_hz: float, n_samples: int, *,
                   ref_level_dbm: float | None = None, bandwidth_hz: float | None = None) -> IQCapture:
        h = self._handle()
        dec = pick_decimation(bb.BB_IQ_BASE_RATE, sample_rate_hz, max(IQ_MAX_BW))
        bw = min(bandwidth_hz or 0.8 * bb.BB_IQ_BASE_RATE / dec, IQ_MAX_BW[dec])
        ref = self.settings.ref_level_dbm if ref_level_dbm is None else ref_level_dbm
        center = min(max(center_hz, CAPS.min_freq_hz + bw / 2), CAPS.max_freq_hz - bw / 2)
        n_samples = int(max(16, n_samples))
        try:
            bb.api.abort(h)
            self._trace_len = 0  # the next sweep() reconfigures sweep mode
            bb.api.configure_ref_level(h, ref)
            bb.api.configure_gain_atten(h, bb.BB_AUTO_GAIN, bb.BB_AUTO_ATTEN)
            bb.api.configure_iq(h, center, dec, bw)
            bb.api.initiate(h, bb.BB_STREAMING, bb.BB_STREAM_IQ)
            rate, real_bw = bb.api.query_iq_parameters(h)
            parts, loss, stamp, got = [], False, 0.0, 0
            while got < n_samples:
                block = bb.api.get_iq(h, min(IQ_CHUNK, n_samples - got), purge=got == 0)
                if got == 0:
                    stamp = block.timestamp_s or time.time()
                parts.append(block.iq)
                loss |= block.sample_loss
                got += len(block.iq)
        except SdkError as exc:
            raise _wrap(exc) from exc
        finally:
            try:
                bb.api.abort(h)
            except SdkError:
                pass
        return IQCapture(np.concatenate(parts)[:n_samples], rate, center, real_bw, ref, stamp,
                         self.info.title if self.info else "BB60", loss)

    def abort(self) -> None:
        if self._h is not None:
            try:
                bb.api.abort(self._h)
            except SdkError:
                pass
            self._trace_len = 0

    def diagnostics(self) -> dict[str, float]:
        try:
            return bb.api.diagnostics(self._handle())
        except SdkError as exc:
            raise _wrap(exc) from exc
