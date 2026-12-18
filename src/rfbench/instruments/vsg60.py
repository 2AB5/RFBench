"""Signal Hound VSG60A vector signal generator driver (USB 3.0)."""

from __future__ import annotations

import logging

import numpy as np

from ..sdk import SdkError
from ..sdk import vsg_api as vsg
from .base import (
    DeviceAddress, DeviceInfo, GeneratorCapabilities, InstrumentError, Kind, NotConnectedError,
    SignalGenerator,
)

log = logging.getLogger(__name__)

CAPS = GeneratorCapabilities(
    min_freq_hz=vsg.VSG60_MIN_FREQ,
    max_freq_hz=vsg.VSG60_MAX_FREQ,
    min_level_dbm=vsg.VSG_MIN_LEVEL,
    max_level_dbm=vsg.VSG_MAX_LEVEL,
    has_iq=True,
    min_sample_rate_hz=vsg.VSG_MIN_SAMPLE_RATE,
    max_sample_rate_hz=vsg.VSG_MAX_SAMPLE_RATE,
)


def _wrap(exc: SdkError) -> InstrumentError:
    return InstrumentError(str(exc), transient=exc.transient)


class VSG60Generator(SignalGenerator):
    driver_name = "vsg60"

    def __init__(self, address: DeviceAddress | None = None):
        super().__init__(address or DeviceAddress("vsg60"))
        self._h: int | None = None
        self._iq: np.ndarray | None = None  # waveform to restart after RF off/on

    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        return [
            DeviceInfo(DeviceAddress("vsg60", serial=s), Kind.GENERATOR, "Signal Hound", "VSG60A",
                       serial=str(s))
            for s in vsg.api.list_devices()
        ]

    @property
    def is_open(self) -> bool:
        return self._h is not None

    @property
    def capabilities(self) -> GeneratorCapabilities:
        return CAPS

    def _handle(self) -> int:
        if self._h is None:
            raise NotConnectedError("VSG60 is not connected")
        return self._h

    def open(self) -> DeviceInfo:
        if self._h is not None:
            return self.info  # type: ignore[return-value]
        try:
            self._h = vsg.api.open(self.address.serial)
            # The VSG60 powers up with RF ON. Make the safe state explicit.
            vsg.api.set_rf_output(self._h, False)
            serial = vsg.api.serial(self._h)
            self.info = DeviceInfo(
                DeviceAddress("vsg60", serial=serial), Kind.GENERATOR, "Signal Hound", "VSG60A",
                serial=str(serial), firmware=str(vsg.api.firmware(self._h)),
                api_version=vsg.api.api_version(),
            )
            self.state.frequency_hz = vsg.api.get_frequency(self._h)
            self.state.level_dbm = vsg.api.get_level(self._h)
            self.state.rf_on = False
            self.state.mode = "cw"
        except SdkError as exc:
            if self._h is not None:
                try:
                    vsg.api.close(self._h)
                except SdkError:
                    pass
            self._h = None
            raise _wrap(exc) from exc
        log.info("Opened %s (API %s)", self.info.title, self.info.api_version)
        return self.info

    def close(self) -> None:
        if self._h is None:
            return
        try:
            vsg.api.set_rf_output(self._h, False)
        except SdkError:
            pass
        try:
            vsg.api.close(self._h)
        finally:
            self._h = None
            self.state.rf_on = False

    def set_frequency(self, hz: float) -> float:
        h = self._handle()
        hz = float(np.clip(hz, CAPS.min_freq_hz, CAPS.max_freq_hz))
        try:
            vsg.api.set_frequency(h, hz)
            self.state.frequency_hz = vsg.api.get_frequency(h)
        except SdkError as exc:
            raise _wrap(exc) from exc
        return self.state.frequency_hz

    def set_level(self, dbm: float) -> float:
        h = self._handle()
        dbm = float(np.clip(dbm, CAPS.min_level_dbm, CAPS.max_level_dbm))
        try:
            vsg.api.set_level(h, dbm)
            self.state.level_dbm = vsg.api.get_level(h)
        except SdkError as exc:
            raise _wrap(exc) from exc
        return self.state.level_dbm

    def set_rf_output(self, on: bool) -> None:
        h = self._handle()
        try:
            vsg.api.set_rf_output(h, on)
            if on:
                # Turning RF off aborted the output; start it again.
                self._restart_output(h)
        except SdkError as exc:
            raise _wrap(exc) from exc
        self.state.rf_on = on

    def _restart_output(self, h: int) -> None:
        if self.state.mode == "iq" and self._iq is not None:
            vsg.api.repeat_waveform(h, self._iq)
        else:
            vsg.api.output_cw(h)

    def output_cw(self) -> None:
        h = self._handle()
        try:
            if self.state.rf_on:
                vsg.api.output_cw(h)
        except SdkError as exc:
            raise _wrap(exc) from exc
        self._iq = None
        self.state.mode = "cw"
        self.state.waveform_name = ""
        self.state.waveform_samples = 0

    def play_iq(self, iq: np.ndarray, sample_rate_hz: float, name: str = "") -> None:
        h = self._handle()
        iq = np.ascontiguousarray(iq, dtype=np.complex64)
        if iq.ndim != 1 or len(iq) == 0:
            raise InstrumentError("IQ waveform must be a non-empty 1-D array")
        peak = float(np.max(np.abs(iq)))
        if peak > 1.0 + 1e-6:
            raise InstrumentError(f"IQ magnitude must be <= 1.0 (peak is {peak:.3f})")
        sr = float(np.clip(sample_rate_hz, CAPS.min_sample_rate_hz, CAPS.max_sample_rate_hz))
        try:
            if abs(vsg.api.get_sample_rate(h) - sr) > 1e-3:
                vsg.api.set_sample_rate(h, sr)  # ~250 ms
            self.state.sample_rate_hz = vsg.api.get_sample_rate(h)
            if self.state.rf_on:
                vsg.api.repeat_waveform(h, iq)
        except SdkError as exc:
            raise _wrap(exc) from exc
        self._iq = iq
        self.state.mode = "iq"
        self.state.waveform_name = name
        self.state.waveform_samples = len(iq)

    def stop(self) -> None:
        h = self._handle()
        try:
            vsg.api.abort(h)
        except SdkError as exc:
            raise _wrap(exc) from exc

    def diagnostics(self) -> dict[str, float]:
        h = self._handle()
        try:
            return {"temperature_c": vsg.api.temperature(h), "iq_scale": vsg.api.iq_scale(h)}
        except SdkError as exc:
            raise _wrap(exc) from exc
