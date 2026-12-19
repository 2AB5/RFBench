"""Async front-ends for instruments: the API used by the GUI and by scripts.

Each controller owns a driver and an :class:`InstrumentWorker`. Every method
is a coroutine that runs the driver call on the worker thread::

    async with AnalyzerController.from_address("bb60") as sa:
        await sa.configure(AnalyzerSettings(center_hz=2.4e9, span_hz=100e6))
        trace = await sa.sweep()
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Any, Callable

import numpy as np

from ..instruments import registry
from ..instruments.base import (
    AnalyzerSettings, DeviceAddress, DeviceInfo, InstrumentError, SignalGenerator, SpectrumAnalyzer,
    Trace,
)
from .corrections import Corrections
from .waveforms import Waveform, WaveformSpec, build, pulsed
from .worker import NO_RETRY, InstrumentWorker, RetryPolicy

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Timeouts:
    open_s: float = 60.0      # SM435B opens in ~20 s, networked SM units need longer
    configure_s: float = 15.0
    sweep_s: float = 30.0     # narrow RBW over wide spans can take a while
    command_s: float = 10.0
    waveform_s: float = 30.0


class _Base:
    def __init__(self, driver: Any, *, timeouts: Timeouts = Timeouts(),
                 retry: RetryPolicy = RetryPolicy()):
        self.driver = driver
        self.timeouts = timeouts
        self.retry = retry
        self.worker = InstrumentWorker(str(driver.address), default_timeout_s=timeouts.command_s,
                                       default_retry=retry)
        self.info: DeviceInfo | None = None

    @property
    def address(self) -> DeviceAddress:
        return self.driver.address

    @property
    def connected(self) -> bool:
        return self.info is not None

    @property
    def title(self) -> str:
        return self.info.title if self.info else str(self.address)

    async def connect(self) -> DeviceInfo:
        # Opening is not retried blindly: a half-open USB device needs a power cycle anyway.
        self.info = await self.worker.call(self.driver.open, timeout_s=self.timeouts.open_s,
                                           retry=RetryPolicy(attempts=2, initial_delay_s=1.0),
                                           name="open")
        return self.info

    async def disconnect(self) -> None:
        self.worker.stop_loop()
        try:
            await self.worker.call(self.driver.close, timeout_s=self.timeouts.command_s, retry=NO_RETRY,
                                   name="close")
        finally:
            self.info = None

    async def diagnostics(self) -> dict[str, float]:
        return await self.worker.call(self.driver.diagnostics, retry=NO_RETRY, name="diagnostics")

    def shutdown(self) -> None:
        """Close the instrument (best effort) and stop the worker thread. Blocking."""
        self.worker.stop_loop()
        if self.driver.is_open:
            try:
                self.worker.call_sync(self.driver.close, timeout_s=self.timeouts.command_s, retry=NO_RETRY)
            except Exception:  # noqa: BLE001
                log.exception("Error closing %s", self.title)
        self.info = None
        self.worker.shutdown()

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        try:
            await self.disconnect()
        finally:
            self.worker.shutdown()


class AnalyzerController(_Base):
    driver: SpectrumAnalyzer

    def __init__(self, driver: SpectrumAnalyzer, **kwargs: Any):
        super().__init__(driver, **kwargs)
        self.settings = driver.settings
        #: Path loss to the DUT; traces and IQ captures are returned referred to the DUT.
        self.corrections = Corrections()

    @classmethod
    def from_address(cls, address: DeviceAddress | str, **kwargs: Any) -> "AnalyzerController":
        driver = registry.create(address)
        if not isinstance(driver, SpectrumAnalyzer):
            raise ValueError(f"{address} is not a spectrum analyzer")
        return cls(driver, **kwargs)

    @property
    def capabilities(self):
        return self.driver.capabilities

    async def configure(self, settings: AnalyzerSettings) -> AnalyzerSettings:
        """Apply settings (takes effect from the next sweep). Returns the applied values."""
        self.settings = await self.worker.call(self.driver.configure, settings,
                                               timeout_s=self.timeouts.configure_s, name="configure")
        return self.settings

    async def update(self, **changes: Any) -> AnalyzerSettings:
        """Change some settings, e.g. ``await sa.update(center_hz=915e6, rbw_hz=10e3)``."""
        return await self.configure(replace(self.settings, **changes))

    async def sweep(self) -> Trace:
        """One sweep with the current settings."""
        trace = await self.worker.call(self.driver.sweep, timeout_s=self.timeouts.sweep_s, name="sweep")
        return self.corrections.apply_trace(trace)

    async def sweeps(self, count: int) -> list[Trace]:
        return [await self.sweep() for _ in range(count)]

    @property
    def can_capture_iq(self) -> bool:
        return self.capabilities.max_iq_rate_hz > 0

    async def capture_iq(self, center_hz: float, sample_rate_hz: float, n_samples: int, **kwargs: Any):
        """Capture IQ (time domain). Sweeps resume with the current settings afterwards."""
        timeout = self.timeouts.sweep_s + n_samples / max(sample_rate_hz, 1.0) * 4
        cap = await self.worker.call(self.driver.capture_iq, center_hz, sample_rate_hz, n_samples,
                                     timeout_s=timeout, retry=NO_RETRY, name="capture_iq", **kwargs)
        return self.corrections.apply_iq(cap)

    def start_continuous(self, on_trace: Callable[[Trace], None],
                         on_error: Callable[[BaseException], None], interval_s: float = 0.0) -> None:
        """Sweep continuously. Callbacks run on the worker thread."""
        def deliver(trace: Trace) -> None:
            on_trace(self.corrections.apply_trace(trace))

        self.worker.start_loop(self.driver.sweep, deliver, on_error, interval_s=interval_s,
                               retry=self.retry)

    def stop_continuous(self) -> None:
        self.worker.stop_loop()

    @property
    def running(self) -> bool:
        return self.worker.looping

    def state(self) -> dict[str, Any]:
        return {"address": str(self.address), "connected": self.connected,
                "info": self.info.to_dict() if self.info else None,
                "settings": self.settings.to_dict(), "running": self.running,
                "corrections": self.corrections.to_dict()}


class GeneratorController(_Base):
    driver: SignalGenerator

    def __init__(self, driver: SignalGenerator, **kwargs: Any):
        super().__init__(driver, **kwargs)
        self.waveform: Waveform | None = None
        #: For IQ pulsing: the un-pulsed waveform (None = CW) the pulse is applied to.
        self._pulse_base: Waveform | None = None
        #: "peak": level = power at |IQ| = 1 (instrument native). "average": mean output power.
        self.level_reference = "peak"
        self.requested_level_dbm = driver.state.level_dbm
        #: Path loss to the DUT: the instrument is set this much higher than the requested level.
        self.corrections = Corrections()

    @classmethod
    def from_address(cls, address: DeviceAddress | str, **kwargs: Any) -> "GeneratorController":
        driver = registry.create(address)
        if not isinstance(driver, SignalGenerator):
            raise ValueError(f"{address} is not a signal generator")
        return cls(driver, **kwargs)

    @property
    def capabilities(self):
        return self.driver.capabilities

    @property
    def state_snapshot(self):
        return self.driver.state

    def _native_level(self, dbm: float) -> float:
        if self.level_reference == "average" and self.waveform is not None and self.driver.state.mode == "iq":
            return dbm + self.waveform.papr_db
        return dbm

    async def set_frequency(self, hz: float) -> float:
        before = self.corrections.at(self.driver.state.frequency_hz)
        applied = await self.worker.call(self.driver.set_frequency, hz, name="set_frequency")
        if abs(self.corrections.at(applied) - before) > 1e-4:
            await self.set_level(self.requested_level_dbm)  # keep the level at the DUT constant
        return applied

    async def set_level(self, dbm: float, reference: str | None = None) -> float:
        """Set the output level. With ``reference="average"`` and a modulated waveform the
        instrument level is raised by the waveform's PAPR so the *average* power is ``dbm``.
        Returns the requested-reference level actually achieved."""
        if reference is not None:
            if reference not in ("peak", "average"):
                raise ValueError("reference must be 'peak' or 'average'")
            self.level_reference = reference
        self.requested_level_dbm = dbm
        loss = self.corrections.at(self.driver.state.frequency_hz)
        target = self._native_level(dbm) + loss
        native = await self.worker.call(self.driver.set_level, target, name="set_level")
        return native - (target - dbm)

    async def set_rf(self, on: bool) -> None:
        await self.worker.call(self.driver.set_rf_output, on, name="rf_on" if on else "rf_off")

    def _iq_pulse_active(self) -> bool:
        st = self.driver.state
        return st.pulse_enabled and st.pulse_source == "iq"

    async def cw(self) -> None:
        """Unmodulated carrier (pulsed, if IQ pulsing is on)."""
        if self._iq_pulse_active():
            self._pulse_base = None
            await self._play_pulsed()
            return
        await self.worker.call(self.driver.output_cw, name="output_cw")
        self.waveform = None
        await self.set_level(self.requested_level_dbm)

    async def _play_raw(self, waveform: Waveform) -> None:
        await self.worker.call(self.driver.play_iq, waveform.iq, waveform.sample_rate_hz, waveform.name,
                               timeout_s=self.timeouts.waveform_s, name="play_iq")
        self.waveform = waveform
        await self.set_level(self.requested_level_dbm)

    async def _play_pulsed(self) -> Waveform:
        st = self.driver.state
        caps = self.capabilities
        gated = await self.worker.call(pulsed, self._pulse_base, st.pulse_on_s, st.pulse_period_s,
                                       min_rate_hz=caps.min_sample_rate_hz, max_rate_hz=caps.max_sample_rate_hz,
                                       timeout_s=self.timeouts.waveform_s, retry=NO_RETRY, name="build_pulse")
        await self._play_raw(gated)
        # Gated modulation carries pulse_on_s / pulse_period_s; a plain pulsed CW carries width_s / period_s.
        # (Check the pulse keys first: a chirp's own "period_s" is not the pulse period.)
        prm = gated.spec.params
        st.pulse_on_s = float(prm.get("pulse_on_s", prm.get("width_s", st.pulse_on_s)))
        st.pulse_period_s = float(prm.get("pulse_period_s", prm.get("period_s", st.pulse_period_s)))
        return gated

    async def set_pulse(self, on_time_s: float, period_s: float, enabled: bool = True) -> None:
        """Pulse modulation. Uses the instrument's pulse modulator when it has one; IQ
        generators (VSG60A) play the current signal gated by the pulse train instead."""
        caps = self.capabilities
        if caps.has_hw_pulse:
            await self.worker.call(self.driver.set_pulse, on_time_s, period_s, enabled, name="set_pulse")
            return
        if not caps.has_iq:
            raise InstrumentError(f"{self.title} cannot pulse its output")
        st = self.driver.state
        if not enabled:
            was_active = self._iq_pulse_active()
            st.pulse_enabled, st.pulse_source = False, ""
            if was_active:
                base, self._pulse_base = self._pulse_base, None
                if base is None:
                    await self.cw()
                else:
                    await self._play_raw(base)
            return
        if not self._iq_pulse_active():
            self._pulse_base = self.waveform if self.driver.state.mode == "iq" else None
        previous = (st.pulse_on_s, st.pulse_period_s, st.pulse_enabled, st.pulse_source)
        st.pulse_on_s, st.pulse_period_s, st.pulse_enabled, st.pulse_source = on_time_s, period_s, True, "iq"
        try:
            await self._play_pulsed()
        except BaseException:
            st.pulse_on_s, st.pulse_period_s, st.pulse_enabled, st.pulse_source = previous
            raise

    async def run_hw_list(self, steps: list[tuple[float, float | None]], dwell_s: float, repeat: bool) -> None:
        """Instrument-timed frequency list (e.g. Vaunix BLX sequence, up to 50 steps)."""
        if self.corrections.active:
            steps = [(f, (self.requested_level_dbm if lvl is None else lvl) + self.corrections.at(f))
                     for f, lvl in steps]
        await self.worker.call(self.driver.run_hw_list, steps, dwell_s, repeat, name="run_hw_list")

    async def stop_hw_list(self) -> None:
        await self.worker.call(self.driver.stop_hw_list, name="stop_hw_list")

    async def play(self, waveform: Waveform | WaveformSpec) -> Waveform:
        """Load and loop a modulated waveform (built off the event loop if given a spec)."""
        if isinstance(waveform, WaveformSpec):
            spec = waveform
            waveform = await self.worker.call(build, spec, timeout_s=self.timeouts.waveform_s,
                                              retry=NO_RETRY, name="build_waveform")
        if waveform.spec.kind == "cw" and not float(waveform.spec.params.get("offset_hz", 0) or 0):
            await self.cw()  # unmodulated carrier: use the instrument's native CW output
            return waveform
        if not self.capabilities.has_iq:
            raise InstrumentError(f"{self.title} cannot play modulated waveforms")
        if self._iq_pulse_active():
            self._pulse_base = waveform
            await self._play_pulsed()
            return waveform
        await self._play_raw(waveform)
        return waveform

    async def stop(self) -> None:
        await self.worker.call(self.driver.stop, name="stop")

    def state(self) -> dict[str, Any]:
        s = self.driver.state.to_dict()
        s.update({"address": str(self.address), "connected": self.connected,
                  "info": self.info.to_dict() if self.info else None,
                  "level_reference": self.level_reference, "requested_level_dbm": self.requested_level_dbm,
                  "waveform": self.waveform.spec.to_dict() if self.waveform else None,
                  "waveform_papr_db": round(self.waveform.papr_db, 3) if self.waveform else None,
                  "corrections": self.corrections.to_dict()})
        return s

    def shutdown(self) -> None:
        """Always try to switch RF off before releasing the generator."""
        if self.driver.is_open:
            try:
                self.worker.call_sync(self.driver.set_rf_output, False, timeout_s=self.timeouts.command_s)
            except Exception:  # noqa: BLE001
                log.exception("Could not switch RF off on %s", self.title)
        super().shutdown()


class VnaController(_Base):
    """Async front-end for a vector network analyzer."""

    def __init__(self, driver, **kwargs: Any):
        super().__init__(driver, **kwargs)
        self.settings = driver.settings

    @classmethod
    def from_address(cls, address: DeviceAddress | str, **kwargs: Any) -> "VnaController":
        from ..instruments.vna import VectorNetworkAnalyzer
        driver = registry.create(address)
        if not isinstance(driver, VectorNetworkAnalyzer):
            raise ValueError(f"{address} is not a vector network analyzer")
        return cls(driver, **kwargs)

    @property
    def capabilities(self):
        return self.driver.capabilities

    async def configure(self, settings) -> Any:
        self.settings = await self.worker.call(self.driver.configure, settings,
                                               timeout_s=self.timeouts.configure_s, name="configure")
        return self.settings

    async def update(self, **changes: Any):
        return await self.configure(replace(self.settings, **changes))

    async def measure(self):
        """One sweep: :class:`~rfbench.instruments.vna.SParams`."""
        s = self.settings
        timeout = 30.0 + 3.0 * s.points / max(s.ifbw_hz, 1.0) * max(1, len(s.params))
        return await self.worker.call(self.driver.measure, timeout_s=timeout, retry=NO_RETRY, name="measure")

    def start_continuous(self, on_data: Callable[[Any], None], on_error: Callable[[BaseException], None]) -> None:
        self.worker.start_loop(self.driver.measure, on_data, on_error, interval_s=0.0, retry=self.retry)

    def stop_continuous(self) -> None:
        self.worker.stop_loop()

    @property
    def running(self) -> bool:
        return self.worker.looping

    def state(self) -> dict[str, Any]:
        return {"address": str(self.address), "connected": self.connected,
                "info": self.info.to_dict() if self.info else None, "settings": self.settings.to_dict(),
                "running": self.running}


def iq_peak(iq: np.ndarray) -> float:
    return float(np.max(np.abs(iq))) if len(iq) else 0.0
