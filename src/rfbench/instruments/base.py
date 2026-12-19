"""Vendor-neutral instrument interfaces and data types.

Drivers are plain, blocking, single-threaded objects. Run them on an
:class:`~rfbench.core.worker.InstrumentWorker` (one thread per instrument) and
use the async controllers in :mod:`rfbench.core.controllers` from GUI/scripts.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field, fields, replace
from enum import Enum
from typing import Any, ClassVar

import numpy as np


class InstrumentError(RuntimeError):
    """Base class for driver errors. ``transient`` errors are worth retrying."""

    def __init__(self, message: str, *, transient: bool = False):
        super().__init__(message)
        self.transient = transient


class NotConnectedError(InstrumentError):
    pass


class Kind(str, Enum):
    ANALYZER = "analyzer"
    GENERATOR = "generator"
    VNA = "vna"


@dataclass(frozen=True)
class DeviceAddress:
    """Where to find an instrument.

    String forms: ``bb60:12345``, ``sm:23456``, ``sm@192.168.2.10:51665``,
    ``vsg60:34567``, ``sim:analyzer``, ``bb60`` (first available).
    """

    driver: str
    serial: int | None = None
    host: str | None = None
    port: int | None = None
    #: Free-form name for simulated or user-labelled instruments.
    label: str | None = None

    def __str__(self) -> str:
        if self.host:
            return (f"{self.driver}@{self.host}" + (f":{self.port}" if self.port else "")
                    + (f"/{self.label}" if self.label else ""))
        if self.serial is not None:
            return f"{self.driver}:{self.serial}"
        if self.label:
            return f"{self.driver}:{self.label}"
        return self.driver

    @classmethod
    def parse(cls, text: str) -> "DeviceAddress":
        text = text.strip()
        if "@" in text:
            driver, rest = text.split("@", 1)
            rest, _, label = rest.partition("/")  # remote@host:port/inner-address
            host, _, port = rest.partition(":")
            return cls(driver.lower(), host=host, port=int(port) if port else None, label=label or None)
        driver, _, rest = text.partition(":")
        if not rest:
            return cls(driver.lower())
        if rest.isdigit():
            return cls(driver.lower(), serial=int(rest))
        return cls(driver.lower(), label=rest)

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "DeviceAddress":
        return cls(**{f.name: d.get(f.name) for f in fields(cls)})


@dataclass
class DeviceInfo:
    address: DeviceAddress
    kind: Kind
    vendor: str
    model: str
    serial: str = ""
    firmware: str = ""
    api_version: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def title(self) -> str:
        return f"{self.model} #{self.serial}" if self.serial else self.model

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["address"] = str(self.address)
        d["kind"] = self.kind.value
        return d


# ---- Spectrum analyzer --------------------------------------------------------------------

class Detector(str, Enum):
    AVERAGE = "average"
    MIN_MAX = "min_max"


class SweepSpeed(str, Enum):
    AUTO = "auto"
    NORMAL = "normal"
    FAST = "fast"


class RbwWindow(str, Enum):
    FLATTOP = "flattop"
    NUTTALL = "nuttall"


@dataclass
class AnalyzerSettings:
    """Sweep settings. Frequencies in Hz, levels in dBm."""

    center_hz: float = 1.0e9
    span_hz: float = 20.0e6
    rbw_hz: float = 30.0e3
    #: None = same as RBW (no video filtering).
    vbw_hz: float | None = None
    ref_level_dbm: float = -10.0
    #: None = automatic (recommended); otherwise attenuation in dB.
    atten_db: float | None = None
    detector: Detector = Detector.MIN_MAX
    sweep_time_s: float = 0.001
    window: RbwWindow = RbwWindow.FLATTOP
    spur_reject: bool = False
    #: SM series only.
    sweep_speed: SweepSpeed = SweepSpeed.AUTO
    #: SM series only (affects < 645 MHz).
    preselector: bool = False

    @property
    def start_hz(self) -> float:
        return self.center_hz - self.span_hz / 2

    @property
    def stop_hz(self) -> float:
        return self.center_hz + self.span_hz / 2

    def with_start_stop(self, start_hz: float, stop_hz: float) -> "AnalyzerSettings":
        return replace(self, center_hz=(start_hz + stop_hz) / 2, span_hz=abs(stop_hz - start_hz))

    @property
    def effective_vbw_hz(self) -> float:
        return self.rbw_hz if self.vbw_hz is None else min(self.vbw_hz, self.rbw_hz)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, Enum):
                d[k] = v.value
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AnalyzerSettings":
        known = {f.name: f for f in fields(cls)}
        kwargs: dict[str, Any] = {}
        for k, v in d.items():
            if k not in known:
                continue
            if k == "detector":
                v = Detector(v)
            elif k == "sweep_speed":
                v = SweepSpeed(v)
            elif k == "window":
                v = RbwWindow(v)
            kwargs[k] = v
        return cls(**kwargs)


@dataclass(frozen=True)
class AnalyzerCapabilities:
    min_freq_hz: float
    max_freq_hz: float
    min_span_hz: float
    min_rbw_hz: float
    max_rbw_hz: float
    max_ref_level_dbm: float = 20.0
    min_ref_level_dbm: float = -130.0
    atten_steps_db: tuple[float, ...] = ()
    has_preselector: bool = False
    has_sweep_speed: bool = False
    #: Highest IQ capture sample rate (0 = no IQ capture).
    max_iq_rate_hz: float = 0.0

    @property
    def max_span_hz(self) -> float:
        return self.max_freq_hz - self.min_freq_hz

    def clamp(self, s: AnalyzerSettings) -> AnalyzerSettings:
        """Return settings forced into this instrument's limits."""
        span = float(np.clip(s.span_hz, self.min_span_hz, self.max_span_hz))
        center = float(np.clip(s.center_hz, self.min_freq_hz + span / 2, self.max_freq_hz - span / 2))
        rbw = float(np.clip(s.rbw_hz, self.min_rbw_hz, self.max_rbw_hz))
        ref = float(np.clip(s.ref_level_dbm, self.min_ref_level_dbm, self.max_ref_level_dbm))
        atten = s.atten_db
        if atten is not None and self.atten_steps_db:
            atten = min(self.atten_steps_db, key=lambda a: abs(a - atten))
        vbw = None if s.vbw_hz is None else min(s.vbw_hz, rbw)
        return replace(s, center_hz=center, span_hz=span, rbw_hz=rbw, ref_level_dbm=ref,
                       atten_db=atten, vbw_hz=vbw)


@dataclass
class Trace:
    """One sweep. ``max_dbm`` is the main trace; ``min_dbm`` is set for min/max detection."""

    start_hz: float
    bin_hz: float
    max_dbm: np.ndarray
    min_dbm: np.ndarray | None = None
    timestamp: float = field(default_factory=time.time)
    rbw_hz: float = 0.0
    vbw_hz: float = 0.0
    overload: bool = False
    source: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def freqs_hz(self) -> np.ndarray:
        return self.start_hz + self.bin_hz * np.arange(len(self.max_dbm))

    @property
    def stop_hz(self) -> float:
        return self.start_hz + self.bin_hz * (len(self.max_dbm) - 1)

    def __len__(self) -> int:
        return len(self.max_dbm)

    def copy_with(self, **changes: Any) -> "Trace":
        return replace(self, **changes)


@dataclass
class IQCapture:
    """A block of baseband IQ samples from an analyzer.

    Scaled so that ``|iq|**2`` is the instantaneous power in mW at the analyzer input
    (Signal Hound's convention for 32-bit float IQ).
    """

    iq: np.ndarray
    sample_rate_hz: float
    center_hz: float
    bandwidth_hz: float = 0.0
    ref_level_dbm: float = 0.0
    timestamp: float = field(default_factory=time.time)
    source: str = ""
    sample_loss: bool = False

    def __len__(self) -> int:
        return len(self.iq)

    @property
    def duration_s(self) -> float:
        return len(self.iq) / self.sample_rate_hz if self.sample_rate_hz else 0.0

    @property
    def times_s(self) -> np.ndarray:
        return np.arange(len(self.iq)) / self.sample_rate_hz

    def power_dbm(self) -> np.ndarray:
        return 10 * np.log10(np.abs(self.iq.astype(np.complex64)) ** 2 + 1e-20)


def pick_decimation(base_rate_hz: float, requested_rate_hz: float, max_decimation: int) -> int:
    """Power-of-two decimation giving the lowest sample rate that is >= the requested rate."""
    dec = 1
    while dec * 2 <= max_decimation and base_rate_hz / (dec * 2) >= requested_rate_hz * 0.999:
        dec *= 2
    return dec


class SpectrumAnalyzer(ABC):
    """A swept spectrum analyzer. Blocking; not thread-safe."""

    kind: ClassVar[Kind] = Kind.ANALYZER
    driver_name: ClassVar[str] = ""

    def __init__(self, address: DeviceAddress):
        self.address = address
        self.settings = AnalyzerSettings()
        self.info: DeviceInfo | None = None

    # Discovery -------------------------------------------------------------------------
    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        """Devices of this type that can be opened (may be empty)."""
        return []

    # Lifecycle ---------------------------------------------------------------------------
    @abstractmethod
    def open(self) -> DeviceInfo: ...

    @abstractmethod
    def close(self) -> None: ...

    @property
    @abstractmethod
    def is_open(self) -> bool: ...

    @property
    @abstractmethod
    def capabilities(self) -> AnalyzerCapabilities: ...

    # Measurement -------------------------------------------------------------------------
    @abstractmethod
    def configure(self, settings: AnalyzerSettings) -> AnalyzerSettings:
        """Apply settings; returns what was actually applied (after clamping)."""

    @abstractmethod
    def sweep(self) -> Trace:
        """Acquire one sweep with the current configuration."""

    def abort(self) -> None:
        """Stop any running acquisition (no-op by default)."""

    def capture_iq(self, center_hz: float, sample_rate_hz: float, n_samples: int, *,
                   ref_level_dbm: float | None = None, bandwidth_hz: float | None = None) -> IQCapture:
        """Capture ``n_samples`` of IQ (zero span / time domain). Sweeping resumes afterwards.

        The sample rate is rounded to what the instrument supports; check the result.
        """
        raise InstrumentError(f"{type(self).__name__} cannot capture IQ")

    def diagnostics(self) -> dict[str, float]:
        return {}

    def __enter__(self) -> "SpectrumAnalyzer":
        self.open()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# ---- Signal generator ---------------------------------------------------------------------

@dataclass(frozen=True)
class GeneratorCapabilities:
    min_freq_hz: float
    max_freq_hz: float
    min_level_dbm: float
    max_level_dbm: float
    #: True if the generator can play arbitrary IQ waveforms.
    has_iq: bool = False
    min_sample_rate_hz: float = 0.0
    max_sample_rate_hz: float = 0.0
    #: Hardware pulse modulation (on time / period). IQ generators pulse via a waveform instead.
    has_hw_pulse: bool = False
    pulse_min_s: float = 0.0
    pulse_max_s: float = 0.0
    #: Level setting resolution in dB (0 = continuous).
    level_step_db: float = 0.0
    #: Instrument-timed frequency lists (hardware sequence): maximum steps, 0 = none.
    hw_list_max_steps: int = 0
    hw_list_min_dwell_s: float = 0.0
    model: str = ""

    @property
    def can_pulse(self) -> bool:
        return self.has_hw_pulse or self.has_iq


@dataclass
class GeneratorState:
    frequency_hz: float = 1.0e9
    level_dbm: float = -30.0
    rf_on: bool = False
    #: "cw" or "iq".
    mode: str = "cw"
    sample_rate_hz: float = 0.0
    waveform_name: str = ""
    waveform_samples: int = 0
    pulse_enabled: bool = False
    pulse_on_s: float = 10e-6
    pulse_period_s: float = 100e-6
    #: "hardware" (instrument pulse modulator) or "iq" (pulsed waveform).
    pulse_source: str = ""
    reference: str = "internal"

    @property
    def duty_cycle(self) -> float:
        if not self.pulse_enabled or self.pulse_period_s <= 0:
            return 1.0
        return min(self.pulse_on_s / self.pulse_period_s, 1.0)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SignalGenerator(ABC):
    """A CW or vector signal generator. Blocking; not thread-safe."""

    kind: ClassVar[Kind] = Kind.GENERATOR
    driver_name: ClassVar[str] = ""

    def __init__(self, address: DeviceAddress):
        self.address = address
        self.state = GeneratorState()
        self.info: DeviceInfo | None = None

    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        return []

    @abstractmethod
    def open(self) -> DeviceInfo:
        """Open the device and leave the RF output **off**."""

    @abstractmethod
    def close(self) -> None:
        """Turn RF off and release the device."""

    @property
    @abstractmethod
    def is_open(self) -> bool: ...

    @property
    @abstractmethod
    def capabilities(self) -> GeneratorCapabilities: ...

    @abstractmethod
    def set_frequency(self, hz: float) -> float: ...

    @abstractmethod
    def set_level(self, dbm: float) -> float:
        """Level of a full-scale (|IQ| = 1) signal, i.e. CW power / peak envelope power."""

    @abstractmethod
    def set_rf_output(self, on: bool) -> None: ...

    @abstractmethod
    def output_cw(self) -> None:
        """Switch to an unmodulated carrier at the set frequency."""

    def play_iq(self, iq: np.ndarray, sample_rate_hz: float, name: str = "") -> None:
        """Loop an IQ waveform (|IQ| <= 1) until stopped. Only for ``has_iq`` devices."""
        raise InstrumentError(f"{type(self).__name__} cannot play IQ waveforms")

    def set_pulse(self, on_time_s: float, period_s: float, enabled: bool) -> None:
        """Hardware pulse modulation (only when ``capabilities.has_hw_pulse``)."""
        raise InstrumentError(f"{type(self).__name__} has no pulse modulator")

    def run_hw_list(self, steps: list[tuple[float, float | None]], dwell_s: float, repeat: bool) -> None:
        """Play a frequency list timed by the instrument (``capabilities.hw_list_max_steps``)."""
        raise InstrumentError(f"{type(self).__name__} cannot run instrument-timed lists")

    def stop_hw_list(self) -> None:
        pass

    def stop(self) -> None:
        """Stop the waveform (keeps settings)."""

    def diagnostics(self) -> dict[str, float]:
        return {}

    def __enter__(self) -> "SignalGenerator":
        self.open()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
