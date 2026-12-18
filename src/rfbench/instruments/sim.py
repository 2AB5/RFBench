"""Simulated analyzer and generator for demos and tests (no hardware needed).

Simulated generators publish their output on a shared :data:`BENCH`; simulated
analyzers measure everything on it, so a generator -> analyzer loopback
works the same way it does with a cable between a VSG60A and a BB60D.
"""

from __future__ import annotations

import itertools
import threading
import time
from dataclasses import dataclass

import numpy as np

from .base import (
    AnalyzerCapabilities, AnalyzerSettings, DeviceAddress, DeviceInfo, Detector, GeneratorCapabilities,
    InstrumentError, IQCapture, Kind, NotConnectedError, SignalGenerator, SpectrumAnalyzer, Trace,
    pick_decimation,
)

MAX_LINES = 65536


@dataclass
class _Emitter:
    frequency_hz: float
    level_dbm: float
    rf_on: bool
    offsets_hz: np.ndarray  # spectral line offsets from the carrier
    powers: np.ndarray      # relative linear power of each line (sum = mean |IQ|^2)
    #: Time-domain output for IQ captures: the looped waveform (None = CW) ...
    iq: np.ndarray | None = None
    sample_rate_hz: float = 0.0
    #: ... and hardware pulse gating as (on time, period), or None.
    pulse: tuple[float, float] | None = None


def iq_to_lines(iq: np.ndarray, sample_rate_hz: float) -> tuple[np.ndarray, np.ndarray]:
    """Line spectrum of a periodic IQ waveform (Parseval-normalised)."""
    n = len(iq)
    spec = np.fft.fft(iq.astype(np.complex128)) / n
    p = np.abs(spec) ** 2
    f = np.fft.fftfreq(n, 1.0 / sample_rate_hz)
    keep = p > p.max() * 1e-13
    f, p = f[keep], p[keep]
    if len(f) > MAX_LINES:  # merge neighbouring lines to bound the cost per sweep
        order = np.argsort(f)
        f, p = f[order], p[order]
        groups = np.array_split(np.arange(len(f)), MAX_LINES)
        p_new = np.array([p[g].sum() for g in groups])
        f_new = np.array([np.average(f[g], weights=p[g] + 1e-30) for g in groups])
        f, p = f_new, p_new
    return f, p


class SimBench:
    """Shared simulated RF environment (thread-safe)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._emitters: dict[int, _Emitter] = {}
        self._ids = itertools.count(1)

    def add(self, emitter: _Emitter) -> int:
        with self._lock:
            key = next(self._ids)
            self._emitters[key] = emitter
            return key

    def update(self, key: int, **changes) -> None:
        with self._lock:
            e = self._emitters.get(key)
            if e:
                for k, v in changes.items():
                    setattr(e, k, v)

    def remove(self, key: int) -> None:
        with self._lock:
            self._emitters.pop(key, None)

    def snapshot(self) -> list[_Emitter]:
        with self._lock:
            return [_Emitter(**vars(e)) for e in self._emitters.values() if e.rf_on]

    def clear(self) -> None:
        with self._lock:
            self._emitters.clear()


BENCH = SimBench()

SIM_ANALYZER_CAPS = AnalyzerCapabilities(
    min_freq_hz=9.0e3, max_freq_hz=6.4e9, min_span_hz=100.0, min_rbw_hz=1.0, max_rbw_hz=10.0e6,
    max_ref_level_dbm=20.0, min_ref_level_dbm=-130.0, atten_steps_db=(0, 10, 20, 30),
    has_preselector=False, has_sweep_speed=False, max_iq_rate_hz=40.0e6,
)

SIM_GENERATOR_CAPS = GeneratorCapabilities(
    min_freq_hz=30.0e6, max_freq_hz=6.0e9, min_level_dbm=-120.0, max_level_dbm=10.0, has_iq=True,
    min_sample_rate_hz=12.5e3, max_sample_rate_hz=54.0e6,
)


class SimAnalyzer(SpectrumAnalyzer):
    """Behaves like a BB60D: noise floor, RBW filtering, min/max or average detection."""

    driver_name = "sim-analyzer"

    def __init__(self, address: DeviceAddress | None = None, *, seed: int | None = None,
                 sweep_delay_s: float = 0.02):
        super().__init__(address or DeviceAddress("sim-analyzer", label="SA1"))
        self._open = False
        self._rng = np.random.default_rng(seed)
        self.sweep_delay_s = sweep_delay_s
        #: Danl in dBm/Hz with 0 dB attenuation.
        self.noise_density_dbm_hz = -158.0
        #: Set to raise errors on the next N sweeps (for testing retry logic).
        self.fail_next_sweeps = 0

    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        return [DeviceInfo(DeviceAddress("sim-analyzer", label="SA1"), Kind.ANALYZER, "Simulated",
                           "Sim Analyzer", serial="SA1")]

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def capabilities(self) -> AnalyzerCapabilities:
        return SIM_ANALYZER_CAPS

    def open(self) -> DeviceInfo:
        self._open = True
        label = self.address.label or "SA1"
        self.info = DeviceInfo(self.address, Kind.ANALYZER, "Simulated", "Sim Analyzer", serial=label,
                               firmware="sim", api_version="sim")
        return self.info

    def close(self) -> None:
        self._open = False

    def configure(self, settings: AnalyzerSettings) -> AnalyzerSettings:
        if not self._open:
            raise NotConnectedError("Simulated analyzer is not connected")
        self.settings = SIM_ANALYZER_CAPS.clamp(settings)
        return self.settings

    def _noise_floor_dbm(self, s: AnalyzerSettings) -> float:
        # Higher reference levels mean more attenuation and a higher noise floor.
        atten = s.atten_db if s.atten_db is not None else float(np.clip(s.ref_level_dbm + 20, 0, 30))
        return self.noise_density_dbm_hz + 10 * np.log10(s.rbw_hz) + atten

    def sweep(self) -> Trace:
        if not self._open:
            raise NotConnectedError("Simulated analyzer is not connected")
        if self.fail_next_sweeps > 0:
            self.fail_next_sweeps -= 1
            raise InstrumentError("simulated USB timeout", transient=True)
        s = self.settings
        n = int(np.clip(round(s.span_hz / s.rbw_hz * 2.5) + 1, 401, 32001))
        bin_hz = s.span_hz / (n - 1)
        freqs = s.start_hz + bin_hz * np.arange(n)

        noise_lin = 10 ** (self._noise_floor_dbm(s) / 10)
        signal = np.zeros(n)
        total_in = 0.0
        for e in BENCH.snapshot():
            f = e.frequency_hz + e.offsets_hz
            p = 10 ** (e.level_dbm / 10) * e.powers
            total_in += p.sum()
            idx = np.rint((f - s.start_hz) / bin_hz).astype(np.int64)
            ok = (idx >= 0) & (idx < n)
            np.add.at(signal, idx[ok], p[ok])
        sigma_bins = s.rbw_hz / 2.355 / bin_hz
        if sigma_bins > 0.3 and signal.any():
            half = int(min(np.ceil(4 * sigma_bins), n))
            k = np.exp(-0.5 * (np.arange(-half, half + 1) / sigma_bins) ** 2)
            signal = np.convolve(signal, k, mode="same")

        if s.detector == Detector.AVERAGE:
            noise = noise_lin * self._rng.gamma(20.0, 1 / 20.0, n)
            tmax = 10 * np.log10(signal + noise)
            tmin = None
        else:
            noise_hi = noise_lin * self._rng.exponential(1.0, n) * 1.6
            noise_lo = noise_lin * self._rng.exponential(1.0, n) * 0.35
            tmax = 10 * np.log10(signal + noise_hi + 1e-30)
            tmin = 10 * np.log10(signal * 0.9 + noise_lo + 1e-30)
        overload = total_in > 0 and 10 * np.log10(total_in) > s.ref_level_dbm + 3
        if self.sweep_delay_s:
            time.sleep(self.sweep_delay_s)
        return Trace(
            start_hz=float(freqs[0]), bin_hz=bin_hz, max_dbm=tmax.astype(np.float32),
            min_dbm=None if tmin is None else tmin.astype(np.float32), rbw_hz=s.rbw_hz,
            vbw_hz=s.effective_vbw_hz, overload=bool(overload),
            source=self.info.title if self.info else "Sim Analyzer",
            warnings=["ADC overload: raise the reference level"] if overload else [],
        )

    def capture_iq(self, center_hz: float, sample_rate_hz: float, n_samples: int, *,
                   ref_level_dbm: float | None = None, bandwidth_hz: float | None = None) -> IQCapture:
        """Time-domain view of the simulated bench, like a BB60D IQ capture."""
        if not self._open:
            raise NotConnectedError("Simulated analyzer is not connected")
        dec = pick_decimation(40.0e6, sample_rate_hz, 8192)
        fs = 40.0e6 / dec
        bw = bandwidth_hz or 0.8 * fs
        n = int(max(16, n_samples))
        t = np.arange(n) / fs
        out = np.zeros(n, dtype=np.complex128)
        for e in BENCH.snapshot():
            offset = e.frequency_hz - center_hz
            if abs(offset) > bw / 2:
                continue
            amp = np.sqrt(10 ** (e.level_dbm / 10))
            if e.iq is not None and len(e.iq) and e.sample_rate_hz:
                t0 = self._rng.uniform(0, len(e.iq) / e.sample_rate_hz)
                idx = (np.floor((t + t0) * e.sample_rate_hz).astype(np.int64)) % len(e.iq)
                base = e.iq[idx].astype(np.complex128)
            else:
                base = np.ones(n, dtype=np.complex128)
            if e.pulse is not None:
                on, period = e.pulse
                t0 = self._rng.uniform(0, period)
                base = base * (((t + t0) % period) < on)
            out += amp * base * np.exp(1j * (2 * np.pi * offset * t + self._rng.uniform(0, 2 * np.pi)))
        ref = self.settings.ref_level_dbm if ref_level_dbm is None else ref_level_dbm
        atten = float(np.clip(ref + 20, 0, 30))
        noise_mw = 10 ** ((self.noise_density_dbm_hz + atten) / 10) * fs
        out += np.sqrt(noise_mw / 2) * (self._rng.standard_normal(n) + 1j * self._rng.standard_normal(n))
        if self.sweep_delay_s:
            time.sleep(min(self.sweep_delay_s, 0.05))
        return IQCapture(out.astype(np.complex64), fs, center_hz, bw, ref, time.time(),
                         self.info.title if self.info else "Sim Analyzer")

    def diagnostics(self) -> dict[str, float]:
        return {"temperature_c": 42.0 + self._rng.normal(0, 0.1)}


class SimGenerator(SignalGenerator):
    """Behaves like a VSG60A and publishes its output on :data:`BENCH`."""

    driver_name = "sim-generator"
    CAPS = SIM_GENERATOR_CAPS

    def __init__(self, address: DeviceAddress | None = None, *, bench: SimBench = BENCH):
        super().__init__(address or DeviceAddress("sim-generator", label="SG1"))
        self._bench = bench
        self._key: int | None = None
        self._lines = (np.zeros(1), np.ones(1))
        self._iq: np.ndarray | None = None

    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        return [DeviceInfo(DeviceAddress("sim-generator", label="SG1"), Kind.GENERATOR, "Simulated",
                           "Sim Generator", serial="SG1")]

    @property
    def is_open(self) -> bool:
        return self._key is not None

    @property
    def capabilities(self) -> GeneratorCapabilities:
        return self.CAPS

    def _publish(self) -> None:
        if self._key is not None:
            offsets, powers = self._lines
            if self.state.pulse_enabled and self.state.pulse_source == "hardware":
                offsets, powers = pulse_lines(offsets, powers, self.state.pulse_on_s, self.state.pulse_period_s)
            hw_pulse = self.state.pulse_enabled and self.state.pulse_source == "hardware"
            self._bench.update(self._key, frequency_hz=self.state.frequency_hz,
                               level_dbm=self.state.level_dbm, rf_on=self.state.rf_on,
                               offsets_hz=offsets, powers=powers, iq=self._iq,
                               sample_rate_hz=self.state.sample_rate_hz,
                               pulse=(self.state.pulse_on_s, self.state.pulse_period_s) if hw_pulse else None)

    def _check(self) -> None:
        if self._key is None:
            raise NotConnectedError("Simulated generator is not connected")

    def open(self) -> DeviceInfo:
        if self._key is None:
            self.state.rf_on = False
            self._key = self._bench.add(_Emitter(self.state.frequency_hz, self.state.level_dbm, False,
                                                 *self._lines))
        label = self.address.label or "SG1"
        self.info = DeviceInfo(self.address, Kind.GENERATOR, "Simulated", "Sim Generator", serial=label,
                               firmware="sim", api_version="sim")
        return self.info

    def close(self) -> None:
        if self._key is not None:
            self._bench.remove(self._key)
            self._key = None
        self.state.rf_on = False

    def set_frequency(self, hz: float) -> float:
        self._check()
        c = self.CAPS
        self.state.frequency_hz = float(np.clip(hz, c.min_freq_hz, c.max_freq_hz))
        self._publish()
        return self.state.frequency_hz

    def set_level(self, dbm: float) -> float:
        self._check()
        c = self.CAPS
        if c.level_step_db:
            dbm = round(dbm / c.level_step_db) * c.level_step_db
        self.state.level_dbm = float(np.clip(dbm, c.min_level_dbm, c.max_level_dbm))
        self._publish()
        return self.state.level_dbm

    def set_rf_output(self, on: bool) -> None:
        self._check()
        self.state.rf_on = bool(on)
        self._publish()

    def output_cw(self) -> None:
        self._check()
        self._lines = (np.zeros(1), np.ones(1))
        self._iq = None
        self.state.mode, self.state.waveform_name, self.state.waveform_samples = "cw", "", 0
        self._publish()

    def play_iq(self, iq: np.ndarray, sample_rate_hz: float, name: str = "") -> None:
        self._check()
        if not self.CAPS.has_iq:
            raise InstrumentError("this generator outputs CW only")
        iq = np.asarray(iq, dtype=np.complex64)
        peak = float(np.max(np.abs(iq))) if len(iq) else 0.0
        if len(iq) == 0 or peak > 1.0 + 1e-6:
            raise InstrumentError(f"IQ waveform must be non-empty with |IQ| <= 1.0 (peak {peak:.3f})")
        c = self.CAPS
        sr = float(np.clip(sample_rate_hz, c.min_sample_rate_hz, c.max_sample_rate_hz))
        self._lines = iq_to_lines(iq, sr)
        self._iq = iq.copy()
        self.state.mode, self.state.sample_rate_hz = "iq", sr
        self.state.waveform_name, self.state.waveform_samples = name, len(iq)
        self._publish()

    def stop(self) -> None:
        self._check()
        self.stop_hw_list()
        self.set_rf_output(False)

    def set_pulse(self, on_time_s: float, period_s: float, enabled: bool) -> None:
        self._check()
        if not self.CAPS.has_hw_pulse:
            raise InstrumentError("this simulated generator has no pulse modulator")
        if enabled and not (self.CAPS.pulse_min_s <= on_time_s < period_s <= self.CAPS.pulse_max_s):
            raise InstrumentError("pulse on time must be shorter than the period and within limits")
        self.state.pulse_on_s, self.state.pulse_period_s = float(on_time_s), float(period_s)
        self.state.pulse_enabled = bool(enabled)
        self.state.pulse_source = "hardware" if enabled else ""
        self._publish()

    def run_hw_list(self, steps, dwell_s: float, repeat: bool) -> None:
        self._check()
        if not self.CAPS.hw_list_max_steps or len(steps) > self.CAPS.hw_list_max_steps:
            raise InstrumentError("list too long for the instrument sequence")
        self.stop_hw_list()
        stop = threading.Event()
        self._list_stop = stop

        def run() -> None:
            while not stop.is_set():
                for freq, level in steps:
                    if stop.is_set():
                        return
                    self.state.frequency_hz = float(freq)
                    if level is not None:
                        self.state.level_dbm = float(level)
                    self._publish()
                    stop.wait(max(dwell_s, self.CAPS.hw_list_min_dwell_s))
                if not repeat:
                    return

        threading.Thread(target=run, name="sim-hw-list", daemon=True).start()

    def stop_hw_list(self) -> None:
        ev = getattr(self, "_list_stop", None)
        if ev is not None:
            ev.set()
            self._list_stop = None

    def diagnostics(self) -> dict[str, float]:
        return {"temperature_c": 38.0}


SIM_BLX_CAPS = GeneratorCapabilities(
    min_freq_hz=500e6, max_freq_hz=40e9, min_level_dbm=-60.0, max_level_dbm=20.0, has_iq=False,
    has_hw_pulse=True, pulse_min_s=100e-9, pulse_max_s=1000.0, level_step_db=0.5,
    hw_list_max_steps=50, hw_list_min_dwell_s=0.010, model="Sim BLX-403-20",
)


class SimBlxGenerator(SimGenerator):
    """Behaves like a Vaunix BLX-403-20: CW, hardware pulse modulation, 50-step sequences."""

    driver_name = "sim-blx"
    CAPS = SIM_BLX_CAPS

    def __init__(self, address: DeviceAddress | None = None, *, bench: SimBench = BENCH):
        super().__init__(address or DeviceAddress("sim-blx", label="BLX1"), bench=bench)

    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        return [DeviceInfo(DeviceAddress("sim-blx", label="BLX1"), Kind.GENERATOR, "Simulated",
                           "Sim BLX-403-20", serial="BLX1")]

    def open(self) -> DeviceInfo:
        info = super().open()
        self.info = DeviceInfo(self.address, Kind.GENERATOR, "Simulated", "Sim BLX-403-20",
                               serial=self.address.label or "BLX1", firmware="sim", api_version="sim")
        return self.info


def pulse_lines(offsets: np.ndarray, powers: np.ndarray, on_s: float, period_s: float,
                max_lines: int = 4001) -> tuple[np.ndarray, np.ndarray]:
    """Spectrum of a signal gated by a rectangular pulse train (lines at the PRF, sinc^2 envelope)."""
    duty = min(max(on_s / period_s, 1e-9), 1.0)
    prf = 1.0 / period_s
    k_max = int(min((max_lines - 1) // 2, max(20, 8 / duty)))
    k = np.arange(-k_max, k_max + 1)
    weights = duty ** 2 * np.sinc(k * duty) ** 2
    if len(offsets) > 8:  # a wideband waveform: keep its shape, scale to the average power
        return offsets, powers * duty
    out_f = (offsets[:, None] + k[None, :] * prf).ravel()
    out_p = (powers[:, None] * weights[None, :]).ravel()
    return out_f, out_p
