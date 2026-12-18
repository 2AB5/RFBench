"""Baseband IQ waveform library for vector signal generators.

Every waveform is built to loop **seamlessly** (generators repeat the buffer):
tone frequencies are snapped to whole cycles, symbol streams are filtered
circularly, and FM/FSK phase is closed over the period.

All waveforms are scaled to a peak magnitude of 1.0. With the VSG60A the set
level is the power at |IQ| = 1, i.e. the **peak envelope power**; the average
power is ``level - papr_db``. :class:`~rfbench.core.controllers.GeneratorController`
can compensate for that automatically ("average" level reference).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Callable

import numpy as np

MAX_SAMPLES = 8_000_000  # 64 MB of complex64; keeps uploads quick


@dataclass
class WaveformSpec:
    """Serializable description of a waveform. ``params`` depend on ``kind``."""

    kind: str = "cw"
    sample_rate_hz: float = 10.0e6
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "WaveformSpec":
        return cls(kind=d.get("kind", "cw"), sample_rate_hz=float(d.get("sample_rate_hz", 10e6)),
                   params=dict(d.get("params", {})))


@dataclass
class Waveform:
    iq: np.ndarray            # complex64, peak |iq| == 1
    sample_rate_hz: float     # may differ from the spec (whole samples per symbol)
    name: str
    spec: WaveformSpec
    #: Peak-to-average power ratio in dB (0 for CW).
    papr_db: float
    #: Occupied bandwidth estimate in Hz (for display).
    bandwidth_hz: float = 0.0
    #: Ideal symbols (for constellation display), if any.
    symbols: np.ndarray | None = None

    @property
    def duration_s(self) -> float:
        return len(self.iq) / self.sample_rate_hz

    def __len__(self) -> int:
        return len(self.iq)


@dataclass(frozen=True)
class ParamInfo:
    name: str
    label: str
    default: Any
    unit: str = ""
    choices: tuple[Any, ...] = ()
    #: "freq" values are entered with unit parsing in the GUI.
    kind: str = "float"


#: Parameters per waveform kind, used to build GUI forms and fill defaults.
KINDS: dict[str, tuple[ParamInfo, ...]] = {
    "cw": (ParamInfo("offset_hz", "Offset", 0.0, "Hz", kind="freq"),),
    "multitone": (
        ParamInfo("tones", "Tones", 5, "", kind="int"),
        ParamInfo("spacing_hz", "Spacing", 1.0e6, "Hz", kind="freq"),
    ),
    "am": (
        ParamInfo("mod_freq_hz", "Mod. rate", 1.0e3, "Hz", kind="freq"),
        ParamInfo("depth", "Depth", 0.5, "0–1"),
    ),
    "fm": (
        ParamInfo("mod_freq_hz", "Mod. rate", 1.0e3, "Hz", kind="freq"),
        ParamInfo("deviation_hz", "Deviation", 5.0e3, "Hz", kind="freq"),
    ),
    "chirp": (
        ParamInfo("start_hz", "Start offset", -1.0e6, "Hz", kind="freq"),
        ParamInfo("stop_hz", "Stop offset", 1.0e6, "Hz", kind="freq"),
        ParamInfo("period_s", "Period", 1.0e-3, "s"),
    ),
    "fsk": (
        ParamInfo("order", "Order", 2, "", (2, 4), kind="int"),
        ParamInfo("symbol_rate", "Symbol rate", 100.0e3, "sym/s", kind="freq"),
        ParamInfo("deviation_hz", "Deviation", 50.0e3, "Hz", kind="freq"),
        ParamInfo("bt", "Gaussian BT (0 = off)", 0.5, ""),
        ParamInfo("symbols", "Symbols", 512, "", kind="int"),
    ),
    "psk": (
        ParamInfo("order", "Order", 4, "", (2, 4, 8), kind="int"),
        ParamInfo("symbol_rate", "Symbol rate", 1.0e6, "sym/s", kind="freq"),
        ParamInfo("rolloff", "RRC roll-off", 0.35, ""),
        ParamInfo("symbols", "Symbols", 1024, "", kind="int"),
    ),
    "qam": (
        ParamInfo("order", "Order", 16, "", (16, 64, 256), kind="int"),
        ParamInfo("symbol_rate", "Symbol rate", 1.0e6, "sym/s", kind="freq"),
        ParamInfo("rolloff", "RRC roll-off", 0.35, ""),
        ParamInfo("symbols", "Symbols", 1024, "", kind="int"),
    ),
    "noise": (
        ParamInfo("bandwidth_hz", "Bandwidth", 5.0e6, "Hz", kind="freq"),
        ParamInfo("duration_s", "Duration", 2.0e-3, "s"),
    ),
    "pulse": (
        ParamInfo("period_s", "Period", 1.0e-3, "s"),
        ParamInfo("width_s", "Width", 100.0e-6, "s"),
    ),
}

LABELS = {
    "cw": "CW / offset tone", "multitone": "Multitone", "am": "AM", "fm": "FM",
    "chirp": "Chirp (LFM)", "fsk": "FSK / GFSK", "psk": "PSK (BPSK/QPSK/8PSK)",
    "qam": "QAM", "noise": "Band-limited noise", "pulse": "Pulsed CW",
}


def default_params(kind: str) -> dict[str, Any]:
    return {p.name: p.default for p in KINDS[kind]}


def _param(spec: WaveformSpec, name: str) -> Any:
    if name in spec.params:
        return spec.params[name]
    return default_params(spec.kind)[name]


def _finish(iq: np.ndarray, fs: float, name: str, spec: WaveformSpec, bw: float,
            symbols: np.ndarray | None = None) -> Waveform:
    iq = np.asarray(iq, dtype=np.complex128)
    peak = float(np.max(np.abs(iq)))
    if peak <= 0:
        raise ValueError("waveform is all zeros")
    iq = iq / peak
    mean = float(np.mean(np.abs(iq) ** 2))
    papr = max(0.0, float(-10 * np.log10(mean)))
    if len(iq) > MAX_SAMPLES:
        raise ValueError(f"waveform too long ({len(iq)} samples > {MAX_SAMPLES})")
    return Waveform(iq.astype(np.complex64), fs, name, spec, papr, bw, symbols)


def _n_for(fs: float, duration_s: float) -> int:
    n = int(round(fs * duration_s))
    if not 1 <= n <= MAX_SAMPLES:
        raise ValueError(f"duration {duration_s:g} s at {fs:g} S/s gives {n} samples (max {MAX_SAMPLES})")
    return n


def _snap(freq: float, fs: float, n: int) -> float:
    """Nearest frequency with a whole number of cycles in n samples."""
    return round(freq * n / fs) * fs / n


def _tone_duration(*freqs: float, floor_s: float = 1e-4) -> float:
    """A period long enough to snap the given frequencies to within ~1 %."""
    fmin = min((abs(f) for f in freqs if f), default=0.0)
    if fmin == 0:
        return 1e-3
    return min(max(100.0 / fmin, floor_s, 1e-3), 1.0)


# -- symbol helpers ----------------------------------------------------------------------

def psk_constellation(order: int) -> np.ndarray:
    if order not in (2, 4, 8):
        raise ValueError("PSK order must be 2, 4 or 8")
    k = np.arange(order)
    offset = 0.0 if order == 2 else np.pi / order
    return np.exp(1j * (2 * np.pi * k / order + offset))


def qam_constellation(order: int) -> np.ndarray:
    m = int(round(np.sqrt(order)))
    if m * m != order or order < 4:
        raise ValueError("QAM order must be a square number (16, 64, 256)")
    levels = np.arange(-(m - 1), m, 2, dtype=float)
    i, q = np.meshgrid(levels, levels)
    pts = (i + 1j * q).ravel()
    return pts / np.sqrt(np.mean(np.abs(pts) ** 2))


def _rrc_response(n: int, sps: int, beta: float) -> np.ndarray:
    """Root-raised-cosine frequency response on an n-point FFT grid (T = sps samples)."""
    f = np.abs(np.fft.fftfreq(n)) * sps  # frequency in units of the symbol rate
    beta = float(np.clip(beta, 0.01, 1.0))
    h = np.zeros(n)
    f1, f2 = (1 - beta) / 2, (1 + beta) / 2
    h[f <= f1] = 1.0
    mid = (f > f1) & (f <= f2)
    h[mid] = np.sqrt(0.5 * (1 + np.cos(np.pi / beta * (f[mid] - f1))))
    return h


def _symbol_timing(spec: WaveformSpec) -> tuple[int, float, int]:
    rate = float(_param(spec, "symbol_rate"))
    if rate <= 0:
        raise ValueError("symbol rate must be positive")
    sps = max(2, int(round(spec.sample_rate_hz / rate)))
    count = int(_param(spec, "symbols"))
    if count < 4:
        raise ValueError("need at least 4 symbols")
    return sps, sps * rate, count


def _shaped(symbols: np.ndarray, sps: int, beta: float) -> np.ndarray:
    n = len(symbols) * sps
    train = np.zeros(n, dtype=np.complex128)
    train[::sps] = symbols
    return np.fft.ifft(np.fft.fft(train) * _rrc_response(n, sps, beta))


# -- builders ----------------------------------------------------------------------------

def _cw(spec: WaveformSpec, rng: np.random.Generator) -> Waveform:
    fs = spec.sample_rate_hz
    off = float(_param(spec, "offset_hz"))
    if off == 0:
        return _finish(np.ones(16), fs, "CW", spec, 0.0)
    n = _n_for(fs, _tone_duration(off))
    off = _snap(off, fs, n)
    t = np.arange(n) / fs
    return _finish(np.exp(2j * np.pi * off * t), fs, f"Tone {off:+.6g} Hz", spec, 0.0)


def _multitone(spec: WaveformSpec, rng: np.random.Generator) -> Waveform:
    fs = spec.sample_rate_hz
    count = int(_param(spec, "tones"))
    spacing = float(_param(spec, "spacing_hz"))
    if count < 1 or spacing <= 0:
        raise ValueError("need >= 1 tone and a positive spacing")
    n = _n_for(fs, _tone_duration(spacing))
    spacing = _snap(spacing, fs, n)
    offsets = (np.arange(count) - (count - 1) / 2) * spacing
    if (count - 1) % 2:  # even tone count: keep tones on whole cycles
        offsets = np.array([_snap(f, fs, n) for f in offsets])
    if np.max(np.abs(offsets)) >= fs / 2:
        raise ValueError("tones exceed the sample rate; raise the sample rate or reduce spacing")
    k = np.arange(count)
    phases = np.pi * k * k / count  # Schroeder phases keep the PAPR low
    t = np.arange(n) / fs
    iq = np.exp(2j * np.pi * np.outer(t, offsets) + 1j * phases).sum(axis=1)
    return _finish(iq, fs, f"{count}-tone, {spacing:.6g} Hz spacing", spec, spacing * count)


def _am(spec: WaveformSpec, rng: np.random.Generator) -> Waveform:
    fs = spec.sample_rate_hz
    fm = float(_param(spec, "mod_freq_hz"))
    depth = float(np.clip(_param(spec, "depth"), 0.0, 1.0))
    n = _n_for(fs, _tone_duration(fm))
    fm = _snap(fm, fs, n)
    t = np.arange(n) / fs
    return _finish(1 + depth * np.cos(2 * np.pi * fm * t), fs, f"AM {fm:.6g} Hz, {depth:.0%}",
                   spec, 2 * fm)


def _fm(spec: WaveformSpec, rng: np.random.Generator) -> Waveform:
    fs = spec.sample_rate_hz
    fm = float(_param(spec, "mod_freq_hz"))
    dev = float(_param(spec, "deviation_hz"))
    n = _n_for(fs, _tone_duration(fm))
    fm = _snap(fm, fs, n)
    t = np.arange(n) / fs
    phase = dev / fm * np.sin(2 * np.pi * fm * t)
    return _finish(np.exp(1j * phase), fs, f"FM {fm:.6g} Hz, dev {dev:.6g} Hz", spec, 2 * (dev + fm))


def _chirp(spec: WaveformSpec, rng: np.random.Generator) -> Waveform:
    fs = spec.sample_rate_hz
    f0, f1 = float(_param(spec, "start_hz")), float(_param(spec, "stop_hz"))
    period = float(_param(spec, "period_s"))
    if max(abs(f0), abs(f1)) >= fs / 2:
        raise ValueError("chirp exceeds the sample rate")
    n = _n_for(fs, period)
    t = np.arange(n) / fs
    k = (f1 - f0) / (n / fs)
    phase = 2 * np.pi * (f0 * t + 0.5 * k * t * t)
    # Close the phase over the period so the loop does not click.
    end = 2 * np.pi * (f0 + 0.5 * k * n / fs) * n / fs
    phase -= (end - 2 * np.pi * round(end / (2 * np.pi))) * t * fs / n
    return _finish(np.exp(1j * phase), fs, f"Chirp {f0:.6g} to {f1:.6g} Hz", spec, abs(f1 - f0))


def _fsk(spec: WaveformSpec, rng: np.random.Generator) -> Waveform:
    sps, fs, count = _symbol_timing(spec)
    order = int(_param(spec, "order"))
    if order not in (2, 4):
        raise ValueError("FSK order must be 2 or 4")
    dev = float(_param(spec, "deviation_hz"))
    bt = float(_param(spec, "bt"))
    levels = np.array([-1.0, 1.0]) if order == 2 else np.array([-1.0, -1 / 3, 1 / 3, 1.0])
    data = rng.integers(0, order, count)
    freq = np.repeat(levels[data], sps) * dev
    if bt > 0:  # Gaussian pulse shaping, applied circularly
        n = len(freq)
        f = np.fft.fftfreq(n) * sps  # in units of the symbol rate
        freq = np.real(np.fft.ifft(np.fft.fft(freq) * np.exp(-(f / bt) ** 2 * np.log(2) / 2)))
    phase = 2 * np.pi * np.cumsum(freq) / fs
    drift = phase[-1] - 2 * np.pi * round(phase[-1] / (2 * np.pi))
    phase -= drift * np.arange(1, len(phase) + 1) / len(phase)
    name = f"{'G' if bt > 0 else ''}{order}FSK {fs / sps:.6g} sym/s, dev {dev:.6g} Hz"
    return _finish(np.exp(1j * phase), fs, name, spec, 2 * dev + fs / sps)


def _linear_mod(spec: WaveformSpec, rng: np.random.Generator, constellation: np.ndarray,
                label: str) -> Waveform:
    sps, fs, count = _symbol_timing(spec)
    beta = float(_param(spec, "rolloff"))
    data = rng.integers(0, len(constellation), count)
    symbols = constellation[data]
    iq = _shaped(symbols, sps, beta)
    rate = fs / sps
    return _finish(iq, fs, f"{label} {rate:.6g} sym/s, rolloff {beta:g}", spec, rate * (1 + beta), symbols)


def _psk(spec: WaveformSpec, rng: np.random.Generator) -> Waveform:
    order = int(_param(spec, "order"))
    label = {2: "BPSK", 4: "QPSK", 8: "8PSK"}.get(order, f"{order}PSK")
    return _linear_mod(spec, rng, psk_constellation(order), label)


def _qam(spec: WaveformSpec, rng: np.random.Generator) -> Waveform:
    order = int(_param(spec, "order"))
    return _linear_mod(spec, rng, qam_constellation(order), f"{order}QAM")


def _noise(spec: WaveformSpec, rng: np.random.Generator) -> Waveform:
    fs = spec.sample_rate_hz
    bw = float(_param(spec, "bandwidth_hz"))
    n = _n_for(fs, float(_param(spec, "duration_s")))
    spectrum = rng.normal(size=n) + 1j * rng.normal(size=n)
    spectrum[np.abs(np.fft.fftfreq(n, 1 / fs)) > bw / 2] = 0
    iq = np.fft.ifft(spectrum)
    # Soft-limit rare peaks at 12 dB above the mean to keep usable average power.
    rms = np.sqrt(np.mean(np.abs(iq) ** 2))
    limit = rms * 10 ** (12 / 20)
    mag = np.abs(iq)
    iq = np.where(mag > limit, iq / np.maximum(mag, 1e-30) * limit, iq)
    return _finish(iq, fs, f"Noise {bw:.6g} Hz", spec, bw)


def _pulse(spec: WaveformSpec, rng: np.random.Generator) -> Waveform:
    fs = spec.sample_rate_hz
    period = float(_param(spec, "period_s"))
    width = float(_param(spec, "width_s"))
    n = _n_for(fs, period)
    on = int(np.clip(round(width * fs), 1, n))
    iq = np.zeros(n)
    iq[:on] = 1.0
    return _finish(iq, fs, f"Pulse {width * 1e6:.6g} us / {period * 1e3:.6g} ms", spec, 2 / width)


BUILDERS: dict[str, Callable[[WaveformSpec, np.random.Generator], Waveform]] = {
    "cw": _cw, "multitone": _multitone, "am": _am, "fm": _fm, "chirp": _chirp, "fsk": _fsk,
    "psk": _psk, "qam": _qam, "noise": _noise, "pulse": _pulse,
}


def build(spec: WaveformSpec, seed: int = 1) -> Waveform:
    """Generate the waveform described by ``spec`` (deterministic for a given seed)."""
    if spec.kind == "file":  # an IQ file loaded from disk (see rfbench.core.iqfile)
        from . import iqfile
        path = spec.params.get("path", "")
        if not path:
            raise ValueError("no IQ file selected")
        rec = iqfile.load(path, spec.params.get("file_rate_hz") or None)
        return iqfile.to_waveform(rec, min_rate_hz=spec.sample_rate_hz, max_rate_hz=spec.sample_rate_hz)
    try:
        builder = BUILDERS[spec.kind]
    except KeyError:
        raise ValueError(f"unknown waveform kind '{spec.kind}'; known: {', '.join(BUILDERS)}") from None
    if spec.sample_rate_hz <= 0:
        raise ValueError("sample rate must be positive")
    return builder(spec, np.random.default_rng(seed))


def spectrum_db(iq: np.ndarray, sample_rate_hz: float, points: int = 2048) -> tuple[np.ndarray, np.ndarray]:
    """Averaged power spectrum (dB, relative) for previews."""
    n = min(points, len(iq))
    if n < 16:
        n = len(iq)
    segs = max(1, len(iq) // n)
    window = np.hanning(n)
    acc = np.zeros(n)
    for k in range(min(segs, 64)):
        seg = iq[k * n:(k + 1) * n]
        acc += np.abs(np.fft.fft(seg * window)) ** 2
    acc = np.fft.fftshift(acc) / (min(segs, 64) * np.sum(window ** 2))
    f = np.fft.fftshift(np.fft.fftfreq(n, 1 / sample_rate_hz))
    return f, 10 * np.log10(acc + 1e-20)


def pulsed(base: Waveform | None, on_s: float, period_s: float, *, min_rate_hz: float = 12.5e3,
           max_rate_hz: float = 54e6, max_samples: int = 4_000_000) -> Waveform:
    """Gate ``base`` (or a CW carrier when None) with a rectangular pulse train.

    Used to pulse IQ generators (VSG60A) that have no pulse modulator. The loop is one
    pulse period long, so the pattern repeats exactly. Times are rounded to whole samples.
    """
    if not 0 < on_s < period_s:
        raise ValueError("pulse on time must be positive and shorter than the period")
    if base is None:
        sr = min(max_rate_hz, max_samples / period_s)
        if sr < min_rate_hz:
            raise ValueError(f"period {period_s:g} s is too long for an IQ pulse (max {max_samples / min_rate_hz:g} s)")
        n = int(round(period_s * sr))
        on = int(round(on_s * sr))
        if on < 1 or on >= n:
            raise ValueError(f"pulse on time {on_s:g} s is shorter than one sample at {sr:g} S/s")
        iq = np.zeros(n)
        iq[:on] = 1.0
        spec = WaveformSpec("pulse", sr, {"period_s": n / sr, "width_s": on / sr})
        return _finish(iq, sr, f"Pulsed CW {on / sr * 1e6:.6g} us / {n / sr * 1e3:.6g} ms", spec, 2 / (on / sr))
    sr = base.sample_rate_hz
    n = int(round(period_s * sr))
    on = int(round(on_s * sr))
    if n > MAX_SAMPLES:
        raise ValueError(f"pulse period {period_s:g} s is too long at {sr:g} S/s")
    if on < 1 or on >= n:
        raise ValueError(f"pulse on time {on_s:g} s is shorter than one sample at {sr:g} S/s")
    reps = -(-n // len(base.iq))
    iq = np.tile(base.iq.astype(np.complex128), reps)[:n]
    iq[on:] = 0
    spec = WaveformSpec(base.spec.kind, sr, dict(base.spec.params, pulse_on_s=on / sr, pulse_period_s=n / sr))
    return _finish(iq, sr, f"{base.name}, pulsed {on / sr * 1e6:.6g} us / {n / sr * 1e3:.6g} ms", spec,
                   base.bandwidth_hz, base.symbols)
