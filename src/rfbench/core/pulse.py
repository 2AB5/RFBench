"""Pulse analysis of an IQ capture, following IEEE 181 definitions.

Detection
    A pulse is where the power is above the detection level: ``threshold_db`` below the
    capture's peak (default -6 dB), or an absolute ``threshold_dbm``. Gaps shorter than
    ``ignore_dropout_s`` do not end a pulse. Pulses narrower than ``min_width_s`` or wider
    than ``max_width_s`` are discarded. Pulses cut by the start or end of the capture are
    marked partial and left out of the statistics.

Levels (amplitude, i.e. voltage)
    *Top* is the median amplitude over the middle of the pulse (10 % of the width is
    trimmed at each end, so edges and overshoot do not bias it). *Base* is the median
    amplitude while no pulse is present. Reference levels are ``base + x % · (top - base)``.

Per-pulse measurements
    width (at ``width_pct``, default 50 %), rise and fall time (``rise_low_pct`` to
    ``rise_high_pct``, default 10-90 %), PRI (to the previous pulse), peak and top power,
    on power (mean between the width crossings), overshoot (peak amplitude just after the
    rising edge above the top, % of the amplitude), droop (decline of a straight line fitted
    to the top, % of the top), ripple (peak-to-peak about that line, % of the top), carrier
    frequency offset (from the phase slope) and intrapulse modulation: chirp rate and
    bandwidth for linear FM, or the chip count and code for phase coding (Barker codes are
    recognised).

Times are in seconds, powers in dBm, frequencies in Hz relative to the capture centre.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ..instruments.base import IQCapture

BARKER = {
    2: (1, -1), 3: (1, 1, -1), 4: (1, 1, -1, 1), 5: (1, 1, 1, -1, 1), 7: (1, 1, 1, -1, -1, 1, -1),
    11: (1, 1, 1, -1, -1, -1, 1, -1, -1, 1, -1), 13: (1, 1, 1, 1, 1, -1, -1, 1, 1, -1, 1, -1, 1),
}


@dataclass
class PulseSettings:
    #: Detection level relative to the capture's peak power.
    threshold_db: float = -6.0
    #: Absolute detection level; overrides ``threshold_db`` when set.
    threshold_dbm: float | None = None
    #: Width measured at this percentage of the amplitude (IEEE 181 mesial level: 50 %).
    width_pct: float = 50.0
    rise_low_pct: float = 10.0
    rise_high_pct: float = 90.0
    #: Gaps shorter than this do not end a pulse.
    ignore_dropout_s: float = 0.0
    min_width_s: float = 0.0
    max_width_s: float = math.inf
    #: Analyse intrapulse frequency and phase (needs a few samples per pulse).
    intrapulse: bool = True


@dataclass
class Pulse:
    index: int
    start_s: float
    width_s: float
    peak_dbm: float
    #: Mean power between the width crossings.
    on_power_dbm: float
    rise_s: float | None
    fall_s: float | None
    #: Cut by the start or end of the capture (left out of the statistics).
    partial: bool = False
    top_dbm: float | None = None
    pri_s: float | None = None
    overshoot_pct: float | None = None
    droop_pct: float | None = None
    ripple_pct: float | None = None
    freq_offset_hz: float | None = None
    chirp_rate_hz_s: float | None = None
    chirp_bw_hz: float | None = None
    #: "CW", "LFM", "Barker-13", "Phase coded (5 chips)", or "" when not analysed.
    modulation: str = ""

    @property
    def stop_s(self) -> float:
        return self.start_s + self.width_s


#: Statistics shown for a report: (attribute, label, unit).
METRICS = (
    ("width_s", "Width", "s"), ("pri_s", "PRI", "s"), ("rise_s", "Rise time", "s"), ("fall_s", "Fall time", "s"),
    ("peak_dbm", "Peak power", "dBm"), ("top_dbm", "Top power", "dBm"), ("on_power_dbm", "On power", "dBm"),
    ("overshoot_pct", "Overshoot", "%"), ("droop_pct", "Droop", "%"), ("ripple_pct", "Ripple", "%"),
    ("freq_offset_hz", "Frequency offset", "Hz"), ("chirp_bw_hz", "Chirp bandwidth", "Hz"),
)


@dataclass
class Stat:
    mean: float
    std: float
    minimum: float
    maximum: float
    count: int


@dataclass
class PulseReport:
    pulses: list[Pulse] = field(default_factory=list)
    threshold_dbm: float = 0.0
    peak_dbm: float = -200.0
    #: Mean power over the whole capture (what a power meter shows).
    average_dbm: float = -200.0
    base_dbm: float | None = None
    capture_s: float = 0.0
    sample_rate_hz: float = 0.0
    settings: PulseSettings = field(default_factory=PulseSettings)
    discarded: int = 0

    @property
    def count(self) -> int:
        return len(self.pulses)

    @property
    def complete(self) -> list[Pulse]:
        return [p for p in self.pulses if not p.partial]

    def _median(self, attr: str) -> float | None:
        v = [getattr(p, attr) for p in self.complete if getattr(p, attr) is not None]
        return float(np.median(v)) if v else None

    @property
    def width_s(self) -> float | None:
        return self._median("width_s")

    @property
    def period_s(self) -> float | None:
        v = [p.pri_s for p in self.pulses if p.pri_s is not None]
        return float(np.median(v)) if v else None

    @property
    def prf_hz(self) -> float | None:
        per = self.period_s
        return 1.0 / per if per else None

    @property
    def duty_cycle(self) -> float | None:
        w, per = self.width_s, self.period_s
        if w is None or not per:
            return None
        return min(w / per, 1.0)

    @property
    def on_power_dbm(self) -> float | None:
        p = self.complete
        if not p:
            return None
        return float(10 * np.log10(np.mean([10 ** (x.on_power_dbm / 10) for x in p])))

    @property
    def rise_s(self) -> float | None:
        return self._median("rise_s")

    @property
    def fall_s(self) -> float | None:
        return self._median("fall_s")

    @property
    def modulation(self) -> str:
        kinds = [p.modulation for p in self.complete if p.modulation]
        return max(set(kinds), key=kinds.count) if kinds else ""

    def stats(self) -> dict[str, Stat]:
        """Mean, standard deviation, minimum and maximum of each metric over the complete pulses
        (PRI over all pulses that have one)."""
        out: dict[str, Stat] = {}
        for attr, _label, _unit in METRICS:
            src = self.pulses if attr == "pri_s" else self.complete
            v = np.array([getattr(p, attr) for p in src if getattr(p, attr) is not None], dtype=float)
            if len(v):
                out[attr] = Stat(float(v.mean()), float(v.std(ddof=1)) if len(v) > 1 else 0.0,
                                 float(v.min()), float(v.max()), len(v))
        return out

    def summary(self) -> dict[str, float | int | str | None]:
        return {
            "pulses": self.count, "width_s": self.width_s, "period_s": self.period_s,
            "prf_hz": self.prf_hz, "duty_cycle": self.duty_cycle, "peak_dbm": self.peak_dbm,
            "on_power_dbm": self.on_power_dbm, "average_dbm": self.average_dbm,
            "rise_s": self.rise_s, "fall_s": self.fall_s, "modulation": self.modulation,
        }


# ---- helpers --------------------------------------------------------------------------------

def _dbm(p_mw: float) -> float:
    return float(10 * np.log10(p_mw + 1e-20))


def _cross_up(amp: np.ndarray, lo: int, hi: int, level: float) -> float | None:
    """Fractional index of the first rising crossing of ``level`` in amp[lo:hi]."""
    seg = amp[lo:hi]
    above = np.flatnonzero(seg >= level)
    if not len(above):
        return None
    i = lo + int(above[0])
    if i == 0 or amp[i - 1] >= level:
        return float(i)
    a, b = amp[i - 1], amp[i]
    return i - 1 + float((level - a) / (b - a))


def _cross_down(amp: np.ndarray, lo: int, hi: int, level: float) -> float | None:
    """Fractional index of the last falling crossing of ``level`` in amp[lo:hi]."""
    seg = amp[lo:hi]
    above = np.flatnonzero(seg >= level)
    if not len(above):
        return None
    i = lo + int(above[-1])  # last sample at or above the level
    if i + 1 >= len(amp) or amp[i + 1] >= level:
        return float(i + 1)
    a, b = amp[i], amp[i + 1]
    return i + float((a - level) / (a - b))


def _intrapulse(iq: np.ndarray, fs: float) -> tuple[float, float | None, str]:
    """Carrier offset, chirp rate and modulation from the phase over a pulse's top."""
    n = len(iq)
    t = np.arange(n) / fs
    ph = np.unwrap(np.angle(iq))
    # Phase-coded pulses show 180-degree steps: look for them in the sample-to-sample phase change.
    dph = np.angle(iq[1:] * np.conj(iq[:-1]))
    jumps = np.flatnonzero(np.abs(dph) > np.pi / 2)
    if 1 <= len(jumps) <= n // 3:
        # Remove the steps to measure the carrier from what is left.
        clean = dph.copy()
        clean[jumps] = np.angle(np.exp(1j * (dph[jumps] - np.pi)))
        f0 = float(np.median(clean) * fs / (2 * np.pi))
        edges = np.r_[0, jumps + 1, n]
        lengths = np.diff(edges)
        chip = float(np.median(lengths))
        chips = int(round(n / chip)) if chip > 0 else len(lengths)
        if chips <= 1:
            return f0, None, "CW"
        # Chip signs from the phase at the middle of each chip (relative to the carrier).
        base = np.exp(-2j * np.pi * f0 * t) * iq
        mids = np.clip(((np.arange(chips) + 0.5) * n / chips).astype(int), 0, n - 1)
        ref = base[mids[0]]
        signs = tuple(1 if np.real(base[m] * np.conj(ref)) >= 0 else -1 for m in mids)
        code = BARKER.get(chips)
        if code and signs in (code, tuple(-s for s in code), code[::-1], tuple(-s for s in code[::-1])):
            return f0, None, f"Barker-{chips}"
        return f0, None, f"Phase coded ({chips} chips)"
    # Frequency: linear phase = offset; quadratic phase = linear FM.
    tc = t - t.mean()
    c2, c1, _ = np.polyfit(tc, ph, 2)
    f0 = float(c1 / (2 * np.pi))
    rate = float(c2 / np.pi)  # d(freq)/dt in Hz/s
    bw = abs(rate) * (t[-1] - t[0])
    # Call it LFM when the sweep is many times the frequency resolution of the pulse.
    if bw > 4 * fs / n and bw > 3.0 / max(t[-1], 1e-12):
        return f0, rate, "LFM"
    return f0, None, "CW"


# ---- analysis -------------------------------------------------------------------------------

def analyze(capture: IQCapture, threshold_db: float = -6.0, min_width_samples: int = 2,
            settings: PulseSettings | None = None) -> PulseReport:
    """Find the pulses in ``capture`` and measure them."""
    cfg = settings or PulseSettings(threshold_db=threshold_db)
    fs = capture.sample_rate_hz
    iq = capture.iq.astype(np.complex128)
    p = np.abs(iq) ** 2
    report = PulseReport(capture_s=capture.duration_s, sample_rate_hz=fs, settings=cfg)
    if len(p) < 4 or fs <= 0:
        return report
    peak = float(np.percentile(p, 99.9)) if len(p) > 2000 else float(p.max())
    report.peak_dbm = _dbm(peak)
    report.average_dbm = _dbm(float(p.mean()))
    level = 10 ** (cfg.threshold_dbm / 10) if cfg.threshold_dbm is not None else peak * 10 ** (cfg.threshold_db / 10)
    report.threshold_dbm = _dbm(level)
    on = p >= level
    if on.all() or not on.any():
        return report

    # Runs of "on" samples, merging short dropouts.
    edges = np.diff(on.astype(np.int8))
    starts = list(np.flatnonzero(edges == 1) + 1)
    stops = list(np.flatnonzero(edges == -1) + 1)
    if on[0]:
        starts.insert(0, 0)
    if on[-1]:
        stops.append(len(p))
    gap = int(round(cfg.ignore_dropout_s * fs))
    runs: list[list[int]] = []
    for s, e in zip(starts, stops):
        if runs and s - runs[-1][1] <= gap:
            runs[-1][1] = e
        else:
            runs.append([s, e])
    runs = [r for r in runs if r[1] - r[0] >= min_width_samples]

    amp = np.sqrt(p)
    off_mask = np.ones(len(p), dtype=bool)
    for s, e in runs:
        off_mask[max(0, s - 2):e + 2] = False
    base = float(np.median(amp[off_mask])) if off_mask.any() else 0.0
    report.base_dbm = _dbm(base ** 2)

    prev_start: float | None = None
    for k, (s, e) in enumerate(runs):
        partial = s == 0 or e == len(p)
        w = e - s
        body = amp[s + w // 10:e - w // 10] if w >= 10 else amp[s:e]
        top = float(np.median(body))
        span = max(top - base, 1e-30)

        def lvl(pct: float) -> float:
            return base + pct / 100 * span

        lo = max(0, s - w // 2 - 2) if k == 0 else max((runs[k - 1][1] + s) // 2, s - w - 2)
        hi = min(len(p), e + w // 2 + 2) if k == len(runs) - 1 else min((e + runs[k + 1][0]) // 2 + 1, e + w + 2)
        mid = (s + e) // 2 + 1
        t_start = _cross_up(amp, lo, mid, lvl(cfg.width_pct)) if s > 0 else 0.0
        t_stop = _cross_down(amp, mid - 1, hi, lvl(cfg.width_pct)) if e < len(p) else float(e)
        if t_start is None or t_stop is None or t_stop <= t_start:
            continue
        width = (t_stop - t_start) / fs
        if not cfg.min_width_s <= width <= cfg.max_width_s:
            report.discarded += 1
            continue
        rise = fall = None
        if s > 0:
            a = _cross_up(amp, lo, mid, lvl(cfg.rise_low_pct))
            b = _cross_up(amp, lo, mid, lvl(cfg.rise_high_pct))
            if a is not None and b is not None and b >= a:
                rise = (b - a) / fs
        if e < len(p):
            a = _cross_down(amp, mid - 1, hi, lvl(cfg.rise_high_pct))
            b = _cross_down(amp, mid - 1, hi, lvl(cfg.rise_low_pct))
            if a is not None and b is not None and b >= a:
                fall = (b - a) / fs
        i0, i1 = int(math.ceil(t_start)), int(math.floor(t_stop))
        seg = p[i0:i1 + 1] if i1 >= i0 else p[s:e]
        pulse = Pulse(index=len(report.pulses) + 1, start_s=t_start / fs, width_s=width,
                      peak_dbm=_dbm(float(p[s:e].max())), on_power_dbm=_dbm(float(seg.mean())),
                      rise_s=rise, fall_s=fall, partial=partial, top_dbm=_dbm(top ** 2))
        if prev_start is not None and s > 0:
            pulse.pri_s = pulse.start_s - prev_start
        if s > 0:
            prev_start = pulse.start_s
        if not partial and len(body) >= 8:
            # Overshoot: highest amplitude in the first quarter of the pulse, above the top.
            first = amp[s:s + max(2, w // 4)]
            pulse.overshoot_pct = max(0.0, (float(first.max()) - top) / span * 100)
            # Droop and ripple from a straight line fitted over the top.
            x = np.arange(len(body))
            slope, icpt = np.polyfit(x, body, 1)
            fit = slope * x + icpt
            pulse.droop_pct = float((fit[0] - fit[-1]) / top * 100) if top > 0 else None
            resid = body - fit
            pulse.ripple_pct = float((resid.max() - resid.min()) / top * 100) if top > 0 else None
            if cfg.intrapulse:
                core = iq[s + w // 10:e - w // 10]
                f0, rate, mod = _intrapulse(core, fs)
                pulse.freq_offset_hz, pulse.chirp_rate_hz_s, pulse.modulation = f0, rate, mod
                if rate is not None:
                    pulse.chirp_bw_hz = abs(rate) * width
        report.pulses.append(pulse)
    return report
