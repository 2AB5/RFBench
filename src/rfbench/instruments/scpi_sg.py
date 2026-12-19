"""Signal generators controlled by SCPI (Keysight, R&S, Anritsu, Rigol, Siglent ...).

Addresses::

    scpi-sg@192.168.1.20            raw socket, port 5025
    scpi-sg@192.168.1.20:5025/rs    with an explicit dialect
    scpi-sg:USB0::0x0957::0x1F01::MY123::INSTR      VISA (needs pyvisa)

Frequency, level and RF on/off are standard SCPI and work on nearly every generator.
Pulse modulation commands differ, so they follow a dialect chosen from ``*IDN?``
(or forced with ``/keysight``, ``/rs``, ``/generic``):

* ``keysight``: MXG/EXG/PSG/N51xx (also Agilent, Anritsu MG369x uses the same subset)
* ``rs``: SMA100A/B, SMB100A/B, SMBV, SMW, SGS
* ``generic``: no pulse (frequency, level, RF only)
"""

from __future__ import annotations

import logging

from .base import DeviceAddress, DeviceInfo, GeneratorCapabilities, InstrumentError, Kind, NotConnectedError, SignalGenerator
from .scpi import ScpiSession, target_of

log = logging.getLogger(__name__)

PULSE = {
    "keysight": {"setup": ("PULM:SOUR INT", "PULM:SOUR:INT FRUN"),
                 "period": "PULM:INT:PER {s:.12g}", "width": "PULM:INT:PWID {s:.12g}",
                 "on": ("PULM:STAT ON", "OUTP:MOD ON"), "off": ("PULM:STAT OFF",),
                 "query_period": "PULM:INT:PER?", "query_width": "PULM:INT:PWID?"},
    "rs": {"setup": ("PULM:SOUR INT", "PULM:MODE SING"),
           "period": "PULM:PER {s:.12g}", "width": "PULM:WIDT {s:.12g}",
           "on": ("PULM:STAT ON",), "off": ("PULM:STAT OFF",),
           "query_period": "PULM:PER?", "query_width": "PULM:WIDT?"},
}


def dialect_for(vendor: str, model: str) -> str:
    v = vendor.lower()
    if any(k in v for k in ("keysight", "agilent", "hewlett", "anritsu")):
        return "keysight"
    if "rohde" in v or v.startswith("r&s") or v == "rs":
        return "rs"
    return "generic"


class ScpiGenerator(SignalGenerator):
    driver_name = "scpi-sg"

    def __init__(self, address: DeviceAddress | None = None):
        super().__init__(address or DeviceAddress("scpi-sg"))
        self.scpi: ScpiSession | None = None
        self.dialect = "generic"
        self._caps = GeneratorCapabilities(9e3, 6e9, -130.0, 20.0)

    @property
    def is_open(self) -> bool:
        return self.scpi is not None

    @property
    def capabilities(self) -> GeneratorCapabilities:
        return self._caps

    def _s(self) -> ScpiSession:
        if self.scpi is None:
            raise NotConnectedError("SCPI generator is not connected")
        return self.scpi

    def _range(self, query: str, lo: float, hi: float) -> tuple[float, float]:
        s = self._s()
        try:
            a, b = s.query_float(f"{query}? MIN"), s.query_float(f"{query}? MAX")
            s.errors()  # some units log an error for MIN/MAX; never mind
            if a < b:
                return a, b
        except InstrumentError:
            s.errors()
        return lo, hi

    def open(self) -> DeviceInfo:
        if self.scpi is not None:
            return self.info  # type: ignore[return-value]
        a = self.address
        s = ScpiSession.open(target_of(a))
        try:
            idn = s.idn()
            s.write("*CLS")
            hint = (a.label or "").lower() if a.host else ""
            self.dialect = hint if hint in ("keysight", "rs", "generic") else dialect_for(idn["vendor"], idn["model"])
            self.scpi = s
            s.write("OUTP OFF")  # safe state
            fmin, fmax = self._range("FREQ", 9e3, 6e9)
            pmin, pmax = self._range("POW", -130.0, 20.0)
            has_pulse = self.dialect in PULSE
            if has_pulse:
                # Without the pulse option the query is rejected and gets no reply at all, so ask
                # with a short timeout (a late reply is drained before the next command).
                reply = s.try_query(PULSE[self.dialect]["query_period"], timeout_s=1.5)
                has_pulse = reply is not None and not s.errors()
                s.errors()
            self._caps = GeneratorCapabilities(fmin, fmax, pmin, pmax, has_hw_pulse=has_pulse,
                                               pulse_min_s=20e-9, pulse_max_s=40.0, level_step_db=0.01,
                                               model=idn["model"])
            st = self.state
            st.frequency_hz = s.query_float("FREQ?")
            st.level_dbm = s.query_float("POW?")
            st.rf_on, st.mode = False, "cw"
            s.check("open")
        except BaseException:
            self.scpi = None
            s.close()
            raise
        self.info = DeviceInfo(a, Kind.GENERATOR, idn["vendor"] or "SCPI", idn["model"] or "SCPI generator",
                               serial=idn["serial"], firmware=idn["firmware"], api_version="SCPI",
                               extra={"dialect": self.dialect, "target": target_of(a)})
        log.info("Opened %s %s via SCPI (%s dialect)", idn["vendor"], idn["model"], self.dialect)
        return self.info

    def close(self) -> None:
        if self.scpi is None:
            return
        try:
            self.scpi.write("OUTP OFF")
        except InstrumentError:
            pass
        finally:
            self.scpi.close()
            self.scpi = None
            self.state.rf_on = False

    def set_frequency(self, hz: float) -> float:
        c = self._caps
        s = self._s()
        s.write(f"FREQ {min(max(hz, c.min_freq_hz), c.max_freq_hz):.6f}")
        self.state.frequency_hz = s.query_float("FREQ?")
        return self.state.frequency_hz

    def set_level(self, dbm: float) -> float:
        c = self._caps
        s = self._s()
        s.write(f"POW {min(max(dbm, c.min_level_dbm), c.max_level_dbm):.3f}")
        self.state.level_dbm = s.query_float("POW?")
        return self.state.level_dbm

    def set_rf_output(self, on: bool) -> None:
        s = self._s()
        s.write(f"OUTP {'ON' if on else 'OFF'}")
        s.check("RF output")
        self.state.rf_on = bool(on)

    def output_cw(self) -> None:
        self.state.mode = "cw"

    def set_pulse(self, on_time_s: float, period_s: float, enabled: bool) -> None:
        if not self._caps.has_hw_pulse:
            raise InstrumentError(f"{self._caps.model or 'this generator'}: no pulse modulation "
                                  f"({self.dialect} dialect)")
        d = PULSE[self.dialect]
        s = self._s()
        if enabled:
            for cmd in d["setup"]:
                s.write(cmd)
            s.write(d["period"].format(s=period_s))
            s.write(d["width"].format(s=on_time_s))
            for cmd in d["on"]:
                s.write(cmd)
            s.check("pulse")
            self.state.pulse_period_s = s.query_float(d["query_period"])
            self.state.pulse_on_s = s.query_float(d["query_width"])
        else:
            for cmd in d["off"]:
                s.write(cmd)
        self.state.pulse_enabled = bool(enabled)
        self.state.pulse_source = "hardware" if enabled else ""

    def diagnostics(self) -> dict[str, float]:
        return {}
