"""Vaunix Lab Brick BLX / LMS signal generator driver (USB or Ethernet).

Addresses: ``vaunix`` (first USB unit), ``vaunix:12345`` (USB serial),
``vaunix@192.168.100.10`` (BLX over Ethernet), ``vaunix:test`` (the vendor
library's simulated LMS-103/LMS-123).
"""

from __future__ import annotations

import logging

from ..sdk import search_dirs
from .base import (
    DeviceAddress, DeviceInfo, GeneratorCapabilities, InstrumentError, Kind, NotConnectedError, SignalGenerator,
)

log = logging.getLogger(__name__)


def _vx():
    import vaunix
    return vaunix


def _library_path(transport) -> str:
    vx = _vx()
    return vx.find_library(transport, extra_dirs=[str(d) for d in search_dirs()])


def _wrap(exc: Exception) -> InstrumentError:
    return InstrumentError(str(exc), transient=bool(getattr(exc, "transient", False)))


class VaunixGenerator(SignalGenerator):
    driver_name = "vaunix"

    def __init__(self, address: DeviceAddress | None = None):
        super().__init__(address or DeviceAddress("vaunix"))
        self._dev = None
        self._caps = GeneratorCapabilities(10e6, 40e9, -60.0, 20.0, has_hw_pulse=True, pulse_min_s=100e-9,
                                           pulse_max_s=1000.0, level_step_db=0.5)

    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        vx = _vx()
        try:
            devices = vx.LMS.list_usb(_library_path(vx.Transport.USB))
        except vx.LibraryNotFound as exc:
            from ..sdk import SdkNotFoundError
            raise SdkNotFoundError(str(exc)) from exc
        return [DeviceInfo(DeviceAddress("vaunix", serial=d.serial), Kind.GENERATOR, "Vaunix", d.model,
                           serial=str(d.serial)) for d in devices]

    @property
    def is_open(self) -> bool:
        return self._dev is not None and self._dev.is_open

    @property
    def capabilities(self) -> GeneratorCapabilities:
        return self._caps

    def _d(self):
        if self._dev is None:
            raise NotConnectedError("Vaunix generator is not connected")
        return self._dev

    def open(self) -> DeviceInfo:
        if self._dev is not None:
            return self.info  # type: ignore[return-value]
        vx = _vx()
        a = self.address
        try:
            if a.host:
                dev = vx.LMS.open_ethernet(a.host, path=_library_path(vx.Transport.ETHERNET))
            else:
                dev = vx.LMS.open_usb(a.serial, path=_library_path(vx.Transport.USB), test_mode=a.label == "test")
            dev.rf_on = False  # safe state: the unit may power up with RF on (saved settings)
            info = dev.info
            self._caps = GeneratorCapabilities(
                info.min_frequency_hz, info.max_frequency_hz, info.min_power_dbm, info.max_power_dbm,
                has_hw_pulse=info.has_pulse, pulse_min_s=100e-9, pulse_max_s=1000.0, level_step_db=0.5,
                hw_list_max_steps=50 if info.stepped_sweep else 0, hw_list_min_dwell_s=0.010, model=info.model)
            self._dev = dev
            pulse = dev.pulse() if info.has_pulse else None
            self.state.frequency_hz = dev.frequency_hz
            self.state.level_dbm = dev.power_dbm
            self.state.rf_on = False
            self.state.mode = "cw"
            self.state.reference = "internal" if dev.internal_reference else "external"
            if pulse is not None:
                self.state.pulse_enabled = pulse.enabled
                self.state.pulse_on_s = pulse.on_time_s or self.state.pulse_on_s
                self.state.pulse_period_s = pulse.period_s or self.state.pulse_period_s
                self.state.pulse_source = "hardware" if pulse.enabled else ""
        except Exception as exc:  # noqa: BLE001 - vendor errors become InstrumentError
            self._dev = None
            if isinstance(exc, InstrumentError):
                raise
            raise _wrap(exc) from exc
        where = a.host or f"USB #{info.serial}"
        self.info = DeviceInfo(DeviceAddress("vaunix", serial=info.serial, host=a.host, label=a.label),
                               Kind.GENERATOR, "Vaunix", info.model, serial=str(info.serial),
                               api_version=info.library_version,
                               extra={"transport": info.transport, "connection": where,
                                      "has_chirp": info.has_chirp, "stepped_sweep": info.stepped_sweep})
        log.info("Opened Vaunix %s #%s via %s (library %s)", info.model, info.serial, where, info.library_version)
        return self.info

    def close(self) -> None:
        if self._dev is None:
            return
        try:
            try:
                self._dev.rf_on = False
            except Exception:  # noqa: BLE001
                pass
            self._dev.close()
        finally:
            self._dev = None
            self.state.rf_on = False

    def _call(self, fn):
        try:
            return fn(self._d())
        except InstrumentError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _wrap(exc) from exc

    def set_frequency(self, hz: float) -> float:
        c = self._caps
        hz = min(max(hz, c.min_freq_hz), c.max_freq_hz)
        self._call(lambda d: setattr(d, "frequency_hz", hz))
        self.state.frequency_hz = self._call(lambda d: d.frequency_hz)
        return self.state.frequency_hz

    def set_level(self, dbm: float) -> float:
        c = self._caps
        dbm = min(max(dbm, c.min_level_dbm), c.max_level_dbm)
        self._call(lambda d: setattr(d, "power_dbm", dbm))
        self.state.level_dbm = self._call(lambda d: d.power_dbm)
        return self.state.level_dbm

    def set_rf_output(self, on: bool) -> None:
        self._call(lambda d: setattr(d, "rf_on", bool(on)))
        self.state.rf_on = bool(on)

    def output_cw(self) -> None:
        self.state.mode = "cw"

    def set_pulse(self, on_time_s: float, period_s: float, enabled: bool) -> None:
        if not self._caps.has_hw_pulse:
            raise InstrumentError(f"{self._caps.model} has no pulse modulation option")
        if enabled:
            p = self._call(lambda d: d.set_pulse(on_time_s, period_s, True))
            self.state.pulse_on_s, self.state.pulse_period_s = p.on_time_s, p.period_s
        else:
            self._call(lambda d: d.pulse_off())
        self.state.pulse_enabled = bool(enabled)
        self.state.pulse_source = "hardware" if enabled else ""

    def run_hw_list(self, steps: list[tuple[float, float | None]], dwell_s: float, repeat: bool) -> None:
        if not self._caps.hw_list_max_steps:
            raise InstrumentError(f"{self._caps.model} has no sequence mode")

        def go(d):
            d.load_sequence(steps, dwell_s)
            d.start_sequence(repeat)
        self._call(go)

    def stop_hw_list(self) -> None:
        if self._dev is not None and self._caps.hw_list_max_steps:
            self._call(lambda d: d.stop_sequence())

    def set_reference(self, external: bool) -> None:
        self._call(lambda d: setattr(d, "internal_reference", not external))
        self.state.reference = "external" if external else "internal"

    def stop(self) -> None:
        self.stop_hw_list()

    def diagnostics(self) -> dict[str, float]:
        st = self._call(lambda d: d.status())
        return {"pll_locked": float(st.pll_locked)}
