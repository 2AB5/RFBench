"""Trace processing: averaging/hold, peak search, markers, channel power, OBW."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np

from ..instruments.base import Trace


class TraceMode(str, Enum):
    CLEAR_WRITE = "clear_write"
    MAX_HOLD = "max_hold"
    MIN_HOLD = "min_hold"
    AVERAGE = "average"


class TraceProcessor:
    """Applies max/min hold or power averaging over successive sweeps.

    Resets automatically when the frequency axis changes.
    """

    def __init__(self, mode: TraceMode = TraceMode.CLEAR_WRITE, average_count: int = 10):
        self.mode = mode
        self.average_count = max(1, average_count)
        self._acc: np.ndarray | None = None
        self._n = 0
        self._axis: tuple[float, float, int] | None = None

    def reset(self) -> None:
        self._acc, self._n, self._axis = None, 0, None

    @property
    def count(self) -> int:
        return self._n

    def process(self, trace: Trace) -> Trace:
        axis = (trace.start_hz, trace.bin_hz, len(trace))
        if axis != self._axis:
            self.reset()
            self._axis = axis
        data = np.asarray(trace.max_dbm, dtype=np.float64)
        mode = self.mode
        if mode == TraceMode.CLEAR_WRITE or self._acc is None:
            self._acc = 10 ** (data / 10) if mode == TraceMode.AVERAGE else data.copy()
            self._n = 1
        elif mode == TraceMode.MAX_HOLD:
            np.maximum(self._acc, data, out=self._acc)
            self._n += 1
        elif mode == TraceMode.MIN_HOLD:
            src = trace.min_dbm if trace.min_dbm is not None else data
            np.minimum(self._acc, src, out=self._acc)
            self._n += 1
        else:  # exponential power average, equal weights until count is reached
            self._n = min(self._n + 1, self.average_count)
            self._acc += (10 ** (data / 10) - self._acc) / self._n
        out = 10 * np.log10(self._acc) if mode == TraceMode.AVERAGE else self._acc
        return trace.copy_with(max_dbm=out.astype(np.float32).copy())


@dataclass
class Peak:
    freq_hz: float
    level_dbm: float
    index: int


def interpolated_peak(trace: Trace, index: int) -> Peak:
    """Refine a peak with parabolic interpolation over its neighbours."""
    y = trace.max_dbm
    f = trace.start_hz + index * trace.bin_hz
    if 0 < index < len(y) - 1:
        a, b, c = float(y[index - 1]), float(y[index]), float(y[index + 1])
        denom = a - 2 * b + c
        if denom < 0:
            delta = 0.5 * (a - c) / denom
            return Peak(f + delta * trace.bin_hz, b - 0.25 * (a - c) * delta, index)
    return Peak(f, float(y[index]), index)


def find_peaks(trace: Trace, count: int = 1, min_separation_hz: float | None = None,
               threshold_dbm: float | None = None, excursion_db: float = 6.0) -> list[Peak]:
    """Highest local maxima, strongest first.

    A peak must rise ``excursion_db`` above the lower of its neighbouring
    minima (within ``min_separation_hz``) to count, which rejects noise bumps.
    """
    y = np.asarray(trace.max_dbm, dtype=np.float64)
    if len(y) == 0:
        return []
    sep_hz = min_separation_hz if min_separation_hz is not None else max(trace.rbw_hz * 2, trace.bin_hz * 3)
    sep = max(1, int(round(sep_hz / trace.bin_hz))) if trace.bin_hz > 0 else 1
    candidates = np.argsort(y)[::-1]
    chosen: list[int] = []
    taken = np.zeros(len(y), dtype=bool)
    for i in candidates:
        if len(chosen) >= count:
            break
        if taken[i]:
            continue
        if threshold_dbm is not None and y[i] < threshold_dbm:
            break
        lo, hi = max(0, i - sep), min(len(y), i + sep + 1)
        if y[i] < y[lo:hi].max():
            continue
        if chosen and excursion_db > 0:
            left = y[max(0, i - 4 * sep):i + 1].min()
            right = y[i:min(len(y), i + 4 * sep + 1)].min()
            if y[i] - max(left, right) < excursion_db:
                taken[lo:hi] = True
                continue
        chosen.append(int(i))
        taken[lo:hi] = True
    return [interpolated_peak(trace, i) for i in chosen]


def level_at(trace: Trace, freq_hz: float) -> float:
    """Trace level at a frequency (linear interpolation between bins)."""
    return float(np.interp(freq_hz, trace.freqs_hz, trace.max_dbm))


def channel_power_dbm(trace: Trace, center_hz: float, bandwidth_hz: float) -> float:
    """Integrated power in a channel.

    Each bin's power is scaled by ``bin / (RBW * ENBW)`` to convert RBW-filtered
    readings into power per bin (ENBW ~1 for flat-top-like RBW shapes).
    """
    f = trace.freqs_hz
    m = (f >= center_hz - bandwidth_hz / 2) & (f <= center_hz + bandwidth_hz / 2)
    if not m.any():
        raise ValueError("channel lies outside the trace")
    lin = 10 ** (np.asarray(trace.max_dbm, dtype=np.float64)[m] / 10)
    rbw = trace.rbw_hz or trace.bin_hz
    return float(10 * np.log10(lin.sum() * trace.bin_hz / rbw))


def occupied_bandwidth(trace: Trace, percent: float = 99.0) -> tuple[float, float, float]:
    """Bandwidth containing ``percent`` of the power: ``(obw_hz, low_hz, high_hz)``."""
    lin = 10 ** (np.asarray(trace.max_dbm, dtype=np.float64) / 10)
    cum = np.cumsum(lin)
    total = cum[-1]
    tail = (1 - percent / 100) / 2 * total
    f = trace.freqs_hz
    lo = float(np.interp(tail, cum, f))
    hi = float(np.interp(total - tail, cum, f))
    return hi - lo, lo, hi


def noise_floor_dbm(trace: Trace) -> float:
    """Median trace level, a robust noise-floor estimate."""
    return float(np.median(trace.max_dbm))


# ---- Limit lines -------------------------------------------------------------------------

@dataclass
class LimitLine:
    """A pass/fail line: ``points`` are (frequency Hz, level dBm), joined by straight lines.

    ``upper`` lines fail where the trace is above them; lower lines where it is below.
    Outside the line's frequency range nothing is checked.
    """

    points: list[tuple[float, float]]
    upper: bool = True
    name: str = ""

    def __post_init__(self) -> None:
        self.points = sorted((float(f), float(v)) for f, v in self.points)
        if not self.points:
            raise ValueError("a limit line needs at least one point")

    @classmethod
    def flat(cls, level_dbm: float, upper: bool = True, start_hz: float = 0.0, stop_hz: float = 1e12,
             name: str = "") -> "LimitLine":
        return cls([(start_hz, level_dbm), (stop_hz, level_dbm)], upper, name)

    @classmethod
    def parse(cls, text: str, upper: bool = True) -> "LimitLine":
        """Lines of ``frequency, level`` (e.g. ``900M, -30``); one value = a flat line."""
        from .sweep import parse_list_text
        try:
            return cls.flat(float(text.strip().lower().removesuffix("dbm")), upper)
        except ValueError:
            pass
        rows = parse_list_text(text)
        pts = [(f, lvl) for f, lvl, _ in rows if lvl is not None]
        if not pts:
            raise ValueError("enter one 'frequency, level' pair per line")
        return cls(pts, upper)

    def level_at(self, freqs_hz: np.ndarray) -> np.ndarray:
        f = np.array([p[0] for p in self.points])
        v = np.array([p[1] for p in self.points])
        if len(f) == 1:
            return np.full(len(freqs_hz), v[0])
        out = np.interp(freqs_hz, f, v)
        out[(freqs_hz < f[0]) | (freqs_hz > f[-1])] = np.nan
        return out

    def check(self, trace: Trace) -> "LimitResult":
        f = trace.freqs_hz
        lim = self.level_at(f)
        ok = ~np.isnan(lim)
        if not ok.any():
            return LimitResult(True, float("inf"), None, [])
        level = np.asarray(trace.max_dbm, dtype=np.float64)
        margin = (lim - level) if self.upper else (level - lim)
        margin = np.where(ok, margin, np.inf)
        worst = int(np.argmin(margin))
        fails = np.flatnonzero(margin < 0)
        return LimitResult(bool(len(fails) == 0), float(margin[worst]), float(f[worst]),
                           [float(f[i]) for i in fails[:: max(1, len(fails) // 50)]])


@dataclass
class LimitResult:
    passed: bool
    #: Smallest distance to the line in dB (negative = how far it fails by).
    margin_db: float
    worst_freq_hz: float | None
    #: Some of the failing frequencies (thinned to at most ~50).
    fail_freqs_hz: list[float]


# ---- Harmonics ---------------------------------------------------------------------------

@dataclass
class Harmonic:
    order: int
    freq_hz: float
    level_dbm: float
    dbc: float


def harmonics_from_trace(trace: Trace, fundamental_hz: float, count: int = 5,
                         search_hz: float | None = None) -> list[Harmonic]:
    """Levels of the fundamental and its harmonics found in one wide trace."""
    search = search_hz or max(5 * trace.rbw_hz, 3 * trace.bin_hz)
    f = trace.freqs_hz
    out: list[Harmonic] = []
    ref = None
    for n in range(1, count + 1):
        fn = n * fundamental_hz
        m = (f >= fn - search) & (f <= fn + search)
        if not m.any():
            break
        i = int(np.flatnonzero(m)[np.argmax(trace.max_dbm[m])])
        lvl = float(trace.max_dbm[i])
        ref = lvl if ref is None else ref
        out.append(Harmonic(n, float(f[i]), lvl, lvl - ref))
    return out
