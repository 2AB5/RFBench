"""Vector network analyzers: S-parameter sweeps over SCPI, plus a simulated VNA.

Addresses::

    vna@192.168.1.30               raw socket, port 5025; dialect from *IDN?
    vna@192.168.1.30:5025/znx      explicit dialect
    vna@127.0.0.1:19542/librevna   LibreVNA (its GUI's SCPI server)
    vna:TCPIP0::192.168.1.30::inst0::INSTR     VISA
    sim-vna                        simulated 2-port with a band-pass filter

Dialects (command sets as documented by the vendors; each runs a single sweep and reads
calibrated complex data, so the instrument's own calibration is used):

* ``ena``: Keysight ENA (E5061B, E5063A, E5071C, E5080 in ENA mode), Copper Mountain
  (S2VNA/S4VNA software: Planar, Cobalt, TR), Siglent SNA5000, Rigol RSA/RNA in ENA mode.
* ``pna``: Keysight PNA / PNA-X / E5080A/B / Streamline P50xx / M98xx.
* ``znx``: Rohde & Schwarz ZNB, ZNBT, ZNL, ZNLE, ZNA, ZVA.
* ``librevna``: LibreVNA.
* ``harogic``: HAROGIC VN / PN series through VNStudio's SCPI server (GUI: System -> SCPI;
  or ``VNStudio.exe --no-gui --listen-address <ip> --listen-port 5025``; PN units run it
  themselves with ``./app.sh --no-gui --allow-remote ...``). Per the HAROGIC VNA SCPI
  Application Guide V1.0.10. The S-parameters must be shown as traces in VNStudio.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar

import numpy as np

from .base import DeviceAddress, DeviceInfo, InstrumentError, Kind, NotConnectedError
from .scpi import ScpiSession, target_of

log = logging.getLogger(__name__)

PARAMS_2PORT = ("S11", "S21", "S12", "S22")


@dataclass
class VnaSettings:
    start_hz: float = 100e6
    stop_hz: float = 3e9
    points: int = 401
    ifbw_hz: float = 1e3
    power_dbm: float = -10.0
    params: tuple[str, ...] = ("S11", "S21")

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["params"] = list(self.params)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "VnaSettings":
        known = {k: d[k] for k in ("start_hz", "stop_hz", "points", "ifbw_hz", "power_dbm") if k in d}
        s = cls(**known)
        if d.get("params"):
            s.params = tuple(str(p).upper() for p in d["params"])
        return s


@dataclass(frozen=True)
class VnaCapabilities:
    min_freq_hz: float
    max_freq_hz: float
    ports: int = 2
    max_points: int = 10001
    min_power_dbm: float = -50.0
    max_power_dbm: float = 10.0
    min_ifbw_hz: float = 1.0
    max_ifbw_hz: float = 1e6

    def clamp(self, s: VnaSettings) -> VnaSettings:
        start = float(np.clip(s.start_hz, self.min_freq_hz, self.max_freq_hz))
        stop = float(np.clip(s.stop_hz, start, self.max_freq_hz))
        allowed = PARAMS_2PORT if self.ports >= 2 else ("S11",)
        params = tuple(p for p in s.params if p in allowed) or ("S11",)
        return replace(s, start_hz=start, stop_hz=stop, points=int(np.clip(s.points, 2, self.max_points)),
                       ifbw_hz=float(np.clip(s.ifbw_hz, self.min_ifbw_hz, self.max_ifbw_hz)),
                       power_dbm=float(np.clip(s.power_dbm, self.min_power_dbm, self.max_power_dbm)),
                       params=params)


@dataclass
class SParams:
    freqs_hz: np.ndarray
    #: "S21" -> complex array (linear).
    data: dict[str, np.ndarray]
    timestamp: float = field(default_factory=time.time)
    source: str = ""
    z0: float = 50.0

    def db(self, param: str) -> np.ndarray:
        return 20 * np.log10(np.abs(self.data[param]) + 1e-15)

    def phase_deg(self, param: str, unwrap: bool = False) -> np.ndarray:
        ph = np.angle(self.data[param])
        return np.degrees(np.unwrap(ph) if unwrap else ph)

    def vswr(self, param: str) -> np.ndarray:
        g = np.clip(np.abs(self.data[param]), 0, 0.999999)
        return (1 + g) / (1 - g)

    def group_delay_s(self, param: str) -> np.ndarray:
        ph = np.unwrap(np.angle(self.data[param]))
        return -np.gradient(ph, 2 * np.pi * self.freqs_hz)

    def save_touchstone(self, path: str | Path) -> Path:
        """``.s1p`` when only S11 was measured, otherwise ``.s2p`` (unmeasured terms written as 0)."""
        path = Path(path)
        one_port = set(self.data) <= {"S11"}
        if path.suffix.lower() not in (".s1p", ".s2p"):
            path = path.with_suffix(".s1p" if one_port else ".s2p")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.timestamp))
        lines = [f"! RF Bench {stamp}", f"! {self.source}"]
        missing = [p for p in (("S11",) if one_port else PARAMS_2PORT) if p not in self.data]
        if missing:
            lines.append(f"! not measured (written as 0): {', '.join(missing)}")
        lines.append(f"# Hz S RI R {self.z0:g}")
        order = ("S11",) if one_port else PARAMS_2PORT  # Touchstone v1 two-port order: 11 21 12 22
        zero = np.zeros(len(self.freqs_hz), dtype=complex)
        cols = [self.data.get(p, zero) for p in order]
        for i, f in enumerate(self.freqs_hz):
            lines.append(f"{f:.0f} " + " ".join(f"{c[i].real:.9g} {c[i].imag:.9g}" for c in cols))
        path.write_text("\n".join(lines) + "\n", encoding="ascii")
        return path


class VectorNetworkAnalyzer(ABC):
    kind: ClassVar[Kind] = Kind.VNA
    driver_name: ClassVar[str] = ""

    def __init__(self, address: DeviceAddress):
        self.address = address
        self.settings = VnaSettings()
        self.info: DeviceInfo | None = None

    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        return []

    @abstractmethod
    def open(self) -> DeviceInfo: ...

    @abstractmethod
    def close(self) -> None: ...

    @property
    @abstractmethod
    def is_open(self) -> bool: ...

    @property
    @abstractmethod
    def capabilities(self) -> VnaCapabilities: ...

    @abstractmethod
    def configure(self, settings: VnaSettings) -> VnaSettings: ...

    @abstractmethod
    def measure(self) -> SParams:
        """One sweep of all configured parameters (blocking)."""

    def diagnostics(self) -> dict[str, float]:
        return {}


# ---- simulator ------------------------------------------------------------------------------

class SimVna(VectorNetworkAnalyzer):
    """A 2-port with a 3-pole band-pass filter (1 GHz, 100 MHz wide) behind 30 cm of cable."""

    driver_name = "sim-vna"
    CAPS = VnaCapabilities(100e3, 8.5e9, 2, 16001, -55.0, 10.0, 10.0, 500e3)

    def __init__(self, address: DeviceAddress | None = None, seed: int | None = 0):
        super().__init__(address or DeviceAddress("sim-vna"))
        self._open = False
        self._rng = np.random.default_rng(seed)

    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        return [DeviceInfo(DeviceAddress("sim-vna"), Kind.VNA, "RF Bench", "Simulated VNA", serial="SIM")]

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def capabilities(self) -> VnaCapabilities:
        return self.CAPS

    def open(self) -> DeviceInfo:
        self._open = True
        self.info = DeviceInfo(self.address, Kind.VNA, "RF Bench", "Simulated VNA", serial="SIM",
                               api_version="sim")
        return self.info

    def close(self) -> None:
        self._open = False

    def configure(self, settings: VnaSettings) -> VnaSettings:
        if not self._open:
            raise NotConnectedError("simulated VNA is not open")
        self.settings = self.CAPS.clamp(settings)
        return self.settings

    @staticmethod
    def model(f: np.ndarray) -> dict[str, np.ndarray]:
        f0, bw = 1e9, 100e6
        x = (f / f0 - f0 / f) * f0 / bw
        h = 1 / (1 + 1j * x) ** 3 * 10 ** (-1.5 / 20)  # 3 poles, 1.5 dB insertion loss
        cable = np.exp(-2j * np.pi * f * 0.3 / (0.7 * 3e8)) * 10 ** (-0.05 * np.sqrt(f / 1e9) / 20)
        s21 = h * cable
        s11 = np.sqrt(np.clip(1 - np.abs(h) ** 2 - 0.02, 0.003, 1)) * np.exp(1j * (np.angle(h) * 2 + 0.6)) * cable ** 2
        return {"S11": s11, "S21": s21, "S12": s21, "S22": s11 * np.exp(0.3j)}

    def measure(self) -> SParams:
        if not self._open:
            raise NotConnectedError("simulated VNA is not open")
        s = self.settings
        f = np.linspace(s.start_hz, s.stop_hz, s.points)
        truth = self.model(f)
        noise = 10 ** ((-110 + 10 * np.log10(s.ifbw_hz) - s.power_dbm - 10) / 20)  # trace noise ~ IFBW / power
        data = {}
        for p in s.params:
            n = noise * (self._rng.standard_normal(len(f)) + 1j * self._rng.standard_normal(len(f))) / np.sqrt(2)
            data[p] = truth[p] + n
        time.sleep(min(0.2, s.points / s.ifbw_hz * 0.1))
        return SParams(f, data, source="Simulated VNA")


# ---- SCPI drivers ---------------------------------------------------------------------------

class _Dialect:
    name = ""

    def __init__(self, s: ScpiSession):
        self.s = s

    def configure(self, st: VnaSettings) -> None: ...
    def sweep(self, timeout_s: float) -> None: ...
    def freqs(self) -> np.ndarray: ...
    def data(self, param: str, index: int) -> np.ndarray: ...

    @staticmethod
    def complex_pairs(values: np.ndarray) -> np.ndarray:
        if len(values) % 2:
            raise InstrumentError("odd number of values in complex trace data")
        return values[0::2] + 1j * values[1::2]


class _Ena(_Dialect):
    name = "ena"

    def configure(self, st: VnaSettings) -> None:
        s = self.s
        s.write(":FORM:DATA ASC")
        s.write(f":SENS1:FREQ:STAR {st.start_hz:.6f}")
        s.write(f":SENS1:FREQ:STOP {st.stop_hz:.6f}")
        s.write(f":SENS1:SWE:POIN {st.points}")
        s.write(f":SENS1:BWID {st.ifbw_hz:.6g}")
        s.write(f":SOUR1:POW {st.power_dbm:.3f}")
        s.write(f":CALC1:PAR:COUN {len(st.params)}")
        for i, p in enumerate(st.params, 1):
            s.write(f":CALC1:PAR{i}:DEF {p}")
        s.write(":INIT1:CONT ON")
        s.write(":TRIG:SOUR BUS")

    def sweep(self, timeout_s: float) -> None:
        self.s.write(":TRIG:SING")
        self.s.wait(timeout_s)

    def freqs(self) -> np.ndarray:
        return self.s.query_values(":SENS1:FREQ:DATA?")

    def data(self, param: str, index: int) -> np.ndarray:
        self.s.write(f":CALC1:PAR{index}:SEL")
        return self.complex_pairs(self.s.query_values(":CALC1:DATA:SDAT?"))


class _Pna(_Dialect):
    name = "pna"

    def configure(self, st: VnaSettings) -> None:
        s = self.s
        s.write("FORM:DATA ASCII,0")
        s.write("CALC1:PAR:DEL:ALL")
        s.write("DISP:WIND1:STAT ON")
        for i, p in enumerate(st.params, 1):
            s.write(f"CALC1:PAR:DEF:EXT 'RFB_{p}',{p}")
            s.write(f"DISP:WIND1:TRAC{i}:FEED 'RFB_{p}'")
        s.write(f"SENS1:FREQ:STAR {st.start_hz:.6f}")
        s.write(f"SENS1:FREQ:STOP {st.stop_hz:.6f}")
        s.write(f"SENS1:SWE:POIN {st.points}")
        s.write(f"SENS1:BWID {st.ifbw_hz:.6g}")
        s.write(f"SOUR1:POW1 {st.power_dbm:.3f}")
        s.write("SENS1:SWE:MODE HOLD")

    def sweep(self, timeout_s: float) -> None:
        self.s.write("SENS1:SWE:MODE SING")
        self.s.wait(timeout_s)

    def freqs(self) -> np.ndarray:
        return self.s.query_values("SENS1:X?")

    def data(self, param: str, index: int) -> np.ndarray:
        self.s.write(f"CALC1:PAR:SEL 'RFB_{param}'")
        return self.complex_pairs(self.s.query_values("CALC1:DATA? SDATA"))


class _Znx(_Dialect):
    name = "znx"

    def configure(self, st: VnaSettings) -> None:
        s = self.s
        s.write("FORM:DATA ASC")
        s.write("CALC1:PAR:DEL:ALL")
        s.write("DISP:WIND1:STAT ON")
        for i, p in enumerate(st.params, 1):
            s.write(f"CALC1:PAR:SDEF 'RFB_{p}','{p}'")
            s.write(f"DISP:WIND1:TRAC{i}:FEED 'RFB_{p}'")
        s.write(f"SENS1:FREQ:STAR {st.start_hz:.6f}")
        s.write(f"SENS1:FREQ:STOP {st.stop_hz:.6f}")
        s.write(f"SENS1:SWE:POIN {st.points}")
        s.write(f"SENS1:BAND {st.ifbw_hz:.6g}")
        s.write(f"SOUR1:POW {st.power_dbm:.3f}")
        s.write("INIT1:CONT OFF")

    def sweep(self, timeout_s: float) -> None:
        self.s.write("INIT1:IMM")
        self.s.wait(timeout_s)

    def freqs(self) -> np.ndarray:
        return self.s.query_values("CALC1:DATA:STIM?")

    def data(self, param: str, index: int) -> np.ndarray:
        self.s.write(f"CALC1:PAR:SEL 'RFB_{param}'")
        return self.complex_pairs(self.s.query_values("CALC1:DATA? SDAT"))


class _LibreVna(_Dialect):
    name = "librevna"

    def configure(self, st: VnaSettings) -> None:
        s = self.s
        s.write(":DEV:MODE VNA")
        s.write(":VNA:SWEEP FREQUENCY")
        s.write(f":VNA:FREQ:START {st.start_hz:.0f}")
        s.write(f":VNA:FREQ:STOP {st.stop_hz:.0f}")
        s.write(f":VNA:ACQ:POINTS {st.points}")
        s.write(f":VNA:ACQ:IFBW {st.ifbw_hz:.0f}")
        s.write(f":VNA:STIM:LVL {st.power_dbm:.2f}")
        s.write(":VNA:ACQ:SINGLE TRUE")

    def sweep(self, timeout_s: float) -> None:
        self.s.write(":VNA:ACQ:RUN")
        deadline = time.monotonic() + timeout_s
        while self.s.query(":VNA:ACQ:FIN?").strip().upper() != "TRUE":
            if time.monotonic() > deadline:
                raise InstrumentError("LibreVNA sweep did not finish", transient=True)
            time.sleep(0.05)

    def _trace(self, param: str) -> np.ndarray:
        text = self.s.query(f":VNA:TRACE:DATA? {param}")
        vals = np.array([float(v) for v in text.replace("[", "").replace("]", "").split(",") if v.strip()])
        if len(vals) % 3:
            raise InstrumentError(f"unexpected LibreVNA trace data for {param}")
        return vals.reshape(-1, 3)

    def freqs(self) -> np.ndarray:
        return self._freqs

    def data(self, param: str, index: int) -> np.ndarray:
        t = self._trace(param)
        self._freqs = t[:, 0]
        return t[:, 1] + 1j * t[:, 2]


class _Harogic(_LibreVna):
    """HAROGIC VNStudio (VNA SCPI Application Guide V1.0.10)."""

    name = "harogic"

    def limits(self) -> VnaCapabilities:
        q = self.s.query_float
        return VnaCapabilities(q("DEV:INF:LIM:MINF?"), q("DEV:INF:LIM:MAXF?"), 2, int(q("DEV:INF:LIM:MAXP?")),
                               q("DEV:INF:LIM:MINPOW?"), q("DEV:INF:LIM:MAXPOW?"),
                               q("DEV:INF:LIM:MINIFBW?"), q("DEV:INF:LIM:MAXIFBW?"))

    def configure(self, st: VnaSettings) -> None:
        s = self.s
        s.write("VNA:SWEEP FREQUENCY")
        s.write("VNA:SWEEPTYPE LIN")
        s.write(f"VNA:FREQ:START {st.start_hz:.0f}")
        s.write(f"VNA:FREQ:STOP {st.stop_hz:.0f}")
        s.write(f"VNA:ACQ:POINTS {st.points}")
        s.write(f"VNA:ACQ:IFBW {st.ifbw_hz:.0f}")
        s.write(f"VNA:STIM:LVL {st.power_dbm:.2f}")

    def sweep(self, timeout_s: float) -> None:
        s = self.s
        expected = s.query_float("VNA:ACQ:SWE:TIME?")
        s.write("VNA:ACQ:SINGLE TRUE")  # in single mode, each of these triggers one sweep
        s.query("*OPC?")
        t0 = time.monotonic()
        seen_running = False
        while True:
            running = s.query("VNA:ACQ:RUN?").strip().upper() == "TRUE"
            seen_running |= running
            elapsed = time.monotonic() - t0
            # Done when it has been seen running and stopped, or when it never showed as running
            # but the sweep time has clearly passed (a short sweep can finish between polls).
            if not running and (seen_running or elapsed > 1.5 * expected + 0.05):
                return
            if elapsed > timeout_s:
                raise InstrumentError("HAROGIC sweep did not finish", transient=True)
            time.sleep(min(0.05, max(expected / 10, 0.005)))

    def _trace(self, param: str) -> np.ndarray:
        text = self.s.query(f"VNA:TRAC:DATA? {param}")
        if not text.strip() or text.strip().upper().startswith(("SERVER_NOT_READY", "GATEWAY")):
            raise InstrumentError(f"VNStudio returned no {param} data ({text.strip()[:40] or 'empty'}): "
                                  f"show {param} as a trace in VNStudio")
        vals = np.array([float(v) for v in text.replace("[", "").replace("]", "").split(",") if v.strip()])
        if len(vals) % 3:
            raise InstrumentError(f"unexpected trace data for {param}")
        return vals.reshape(-1, 3)


DIALECTS = {d.name: d for d in (_Ena, _Pna, _Znx, _LibreVna, _Harogic)}


def dialect_for(vendor: str, model: str) -> str:
    v, m = vendor.lower(), model.upper()
    if "rohde" in v or v.startswith("r&s"):
        return "znx"
    if "harogic" in v:
        return "harogic"
    if "librevna" in v.replace(" ", "") or "LIBREVNA" in m.replace(" ", ""):
        return "librevna"
    if any(k in v for k in ("keysight", "agilent")):
        if m.startswith(("E50", "E5061", "E5063", "E5071", "E5072")) and not m.startswith("E5080"):
            return "ena"
        return "pna"
    return "ena"  # Copper Mountain, Siglent, Rigol and most others follow the ENA command set


class ScpiVna(VectorNetworkAnalyzer):
    driver_name = "vna"

    def __init__(self, address: DeviceAddress | None = None):
        super().__init__(address or DeviceAddress("vna"))
        self.scpi: ScpiSession | None = None
        self.dialect: _Dialect | None = None
        self._caps = VnaCapabilities(100e3, 8.5e9)

    @property
    def is_open(self) -> bool:
        return self.scpi is not None

    @property
    def capabilities(self) -> VnaCapabilities:
        return self._caps

    def _d(self) -> _Dialect:
        if self.dialect is None:
            raise NotConnectedError("VNA is not connected")
        return self.dialect

    def open(self) -> DeviceInfo:
        if self.scpi is not None:
            return self.info  # type: ignore[return-value]
        a = self.address
        s = ScpiSession.open(target_of(a))
        try:
            idn = s.idn()
            hint = (a.label or "").lower() if a.host else ""
            name = hint if hint in DIALECTS else dialect_for(idn["vendor"], idn["model"])
            self.dialect = DIALECTS[name](s)
            if name == "harogic":
                self._caps = self.dialect.limits()
                s.errors()
            elif name != "librevna":
                s.write("*CLS")
                fmin = fmax = None
                for q in ("SENS1:FREQ:STAR? MIN", "SENS1:FREQ:STOP? MAX"):
                    try:
                        v = s.query_float(q)
                        fmin, fmax = (v, fmax) if "STAR" in q else (fmin, v)
                    except InstrumentError:
                        pass
                s.errors()
                if fmin is not None and fmax is not None and fmin < fmax:
                    self._caps = replace(self._caps, min_freq_hz=fmin, max_freq_hz=fmax)
            else:
                self._caps = VnaCapabilities(100e3, 6e9, 2, 4501, -42.0, -10.0, 10.0, 50e3)
            self.scpi = s
        except BaseException:
            self.dialect = None
            s.close()
            raise
        self.info = DeviceInfo(a, Kind.VNA, idn["vendor"] or "SCPI", idn["model"] or "VNA", serial=idn["serial"],
                               firmware=idn["firmware"], api_version="SCPI",
                               extra={"dialect": self.dialect.name, "target": target_of(a)})
        log.info("Opened VNA %s %s (%s dialect)", idn["vendor"], idn["model"], self.dialect.name)
        return self.info

    def close(self) -> None:
        if self.scpi is not None:
            self.scpi.close()
        self.scpi = None
        self.dialect = None

    def configure(self, settings: VnaSettings) -> VnaSettings:
        st = self._caps.clamp(settings)
        d = self._d()
        d.configure(st)
        if d.name != "librevna":  # LibreVNA has no error queue
            d.s.check("configure")
        self.settings = st
        return st

    def measure(self) -> SParams:
        d = self._d()
        st = self.settings
        timeout = 10.0 + 3.0 * st.points / max(st.ifbw_hz, 1.0) * max(1, len(st.params))
        d.sweep(timeout)
        data = {p: d.data(p, i) for i, p in enumerate(st.params, 1)}
        f = d.freqs()
        for p, v in data.items():
            if len(v) != len(f):
                raise InstrumentError(f"{p}: {len(v)} points but {len(f)} frequencies")
        return SParams(np.asarray(f, dtype=float), data, source=self.info.title if self.info else "VNA")
