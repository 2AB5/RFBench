"""Describe what a generator is producing, for the signal view.

Works for any generator: IQ generators (the loaded waveform is known sample by
sample) and CW generators with a hardware pulse modulator (the envelope follows
from the pulse settings). Optionally overlays a frequency sweep / list plan.

The "RF" trace is illustrative: the real carrier (GHz) cannot be drawn against a
microsecond envelope, so a slower carrier with the same envelope and phase is used
and labelled as such.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ..instruments.base import GeneratorCapabilities, GeneratorState
from ..units import format_freq
from .waveforms import Waveform

MAX_POINTS = 6000
#: Waveform kinds whose instantaneous frequency is worth plotting.
FREQ_KINDS = {"fm", "fsk", "chirp", "cw", "multitone"}


@dataclass
class Metric:
    label: str
    value: str
    hint: str = ""


@dataclass
class OutputPreview:
    title: str
    t_s: np.ndarray
    envelope: np.ndarray                 # linear amplitude 0..1 (1 = set level)
    rf: np.ndarray                       # illustrative passband signal
    rf_carrier_hz: float
    i: np.ndarray | None = None
    q: np.ndarray | None = None
    #: Instantaneous frequency (absolute Hz) vs time; NaN where the output is off.
    freq_hz: np.ndarray | None = None
    #: Step plan (sweep / list): time and frequency/level per step.
    plan_t_s: np.ndarray | None = None
    plan_freq_hz: np.ndarray | None = None
    plan_level_dbm: np.ndarray | None = None
    metrics: list[Metric] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: Spans where the output is on (pulse gating), for shading: [(t0, t1), ...]
    on_spans: list[tuple[float, float]] = field(default_factory=list)


def _fmt_time(s: float) -> str:
    a = abs(s)
    for scale, unit in ((1.0, "s"), (1e-3, "ms"), (1e-6, "µs"), (1e-9, "ns")):
        if a >= scale or unit == "ns":
            return f"{s / scale:.4g} {unit}"
    return f"{s:g} s"


def _fmt_rate(hz: float) -> str:
    return format_freq(hz, 5).replace("Hz", "Hz")


def _decimate(t: np.ndarray, *ys: np.ndarray, n: int = MAX_POINTS):
    if len(t) <= n:
        return (t, *ys)
    step = int(math.ceil(len(t) / n))
    return (t[::step], *(y[::step] for y in ys))


def _spans(mask: np.ndarray, t: np.ndarray, dt: float) -> list[tuple[float, float]]:
    if not mask.any():
        return []
    m = mask.astype(np.int8)
    edges = np.flatnonzero(np.diff(np.concatenate([[0], m, [0]])))
    return [(t[a], t[min(b, len(t)) - 1] + dt) for a, b in zip(edges[::2], edges[1::2])][:200]


def describe(state: GeneratorState, caps: GeneratorCapabilities, waveform: Waveform | None = None,
             *, plan=None, loops: int = 2) -> OutputPreview:
    """Build the preview for the generator's current output."""
    level = state.level_dbm
    metrics = [Metric("Carrier", format_freq(state.frequency_hz)), Metric("Set level", f"{level:.2f} dBm",
                                                                         "Power while the output is on (peak envelope)")]
    notes: list[str] = []
    iq_wave = waveform if (waveform is not None and state.mode == "iq") else None

    if iq_wave is not None:
        sr = iq_wave.sample_rate_hz
        base = iq_wave.iq.astype(np.complex128)
        iq = np.tile(base, loops)
        # Show a readable stretch: ~40 symbols, 2.5 pulse periods, or the whole (short) loop.
        if state.pulse_enabled and state.pulse_period_s > 0:
            n_show = int(2.5 * state.pulse_period_s * sr)
        elif iq_wave.symbols is not None and len(iq_wave.symbols):
            n_show = int(40 * len(base) / len(iq_wave.symbols))
        else:
            n_show = max(len(base), 1) if len(base) <= 4000 else 2000
        iq = iq[:max(16, min(len(iq), n_show))]
        t = np.arange(len(iq)) / sr
        env = np.abs(iq)
        mean_p = float(np.mean(np.abs(base) ** 2))
        phase = np.unwrap(np.angle(iq))
        inst = np.gradient(phase) * sr / (2 * np.pi)
        on = env > 0.05
        inst = np.where(on, state.frequency_hz + inst, np.nan)
        if iq_wave.spec.kind not in FREQ_KINDS:
            inst = None  # instantaneous frequency of QAM/PSK/noise/AM is not informative
        window = t[-1] + 1 / sr
        title = iq_wave.name
        metrics += [
            Metric("Average power", f"{level + 10 * math.log10(max(mean_p, 1e-12)):.2f} dBm"),
            Metric("Peak-to-average", f"{iq_wave.papr_db:.2f} dB"),
            Metric("Sample rate", _fmt_rate(sr)),
            Metric("Loop length", f"{len(base):,} samples · {_fmt_time(len(base) / sr)}"),
        ]
        if iq_wave.bandwidth_hz:
            metrics.append(Metric("Bandwidth (approx.)", format_freq(iq_wave.bandwidth_hz)))
        if state.pulse_enabled:
            metrics += _pulse_metrics(state, level, mean_p_on=None)
            notes.append("Pulse made by gating the IQ waveform (the VSG60A has no pulse modulator).")
        t_d, env_d, i_d, q_d, f_d = _decimate(t, env, iq.real, iq.imag,
                                              inst if inst is not None else np.full_like(t, np.nan))
        if inst is None:
            f_d = None
        else:
            metrics.append(Metric("Shown", f"first {_fmt_time(len(iq) / sr)} of the loop"))
        spans = _spans(on, t, 1 / sr)
        rf_hz, rf = _illustrate(t_d, env_d, np.unwrap(np.angle(i_d + 1j * q_d)), window, state)
        preview = OutputPreview(title, t_d, env_d, rf, rf_hz, i_d, q_d, f_d, metrics=metrics, notes=notes,
                                on_spans=spans)
    else:
        if state.pulse_enabled:
            period, on_s = state.pulse_period_s, state.pulse_on_s
            window = loops * period if loops > 1 else period
            window = max(window, 3 * period)
            n = MAX_POINTS
            t = np.linspace(0, window, n, endpoint=False)
            env = ((t % period) < on_s).astype(float)
            title = f"Pulsed CW · {_fmt_time(on_s)} on / {_fmt_time(period)} period"
            metrics += _pulse_metrics(state, level, mean_p_on=1.0)
            src = "the instrument's pulse modulator" if state.pulse_source == "hardware" else "an IQ pulse waveform"
            notes.append(f"Pulse made by {src}.")
            spans = [(k * period, k * period + on_s) for k in range(int(window / period) + 1) if k * period < window]
        else:
            window = 1e-6
            t = np.linspace(0, window, 2000, endpoint=False)
            env = np.ones_like(t)
            title = "CW (unmodulated carrier)"
            metrics.append(Metric("Average power", f"{level:.2f} dBm"))
            spans = [(0.0, window)]
        rf_hz, rf = _illustrate(t, env, np.zeros_like(t), window, state)
        # A fixed carrier: no frequency-vs-time plot (it would be a flat line).
        preview = OutputPreview(title, t, env, rf, rf_hz, None, None, None, metrics=metrics, notes=notes,
                                on_spans=spans)

    if not state.rf_on:
        preview.notes.insert(0, "RF output is OFF: this is what the generator will produce when it is switched on.")
    if plan is not None:
        _add_plan(preview, plan)
    return preview


def _pulse_metrics(state: GeneratorState, level: float, mean_p_on: float | None) -> list[Metric]:
    duty = state.duty_cycle
    out = [
        Metric("Pulse width", _fmt_time(state.pulse_on_s)),
        Metric("Off time", _fmt_time(max(state.pulse_period_s - state.pulse_on_s, 0.0))),
        Metric("Period (PRI)", _fmt_time(state.pulse_period_s)),
        Metric("PRF", _fmt_rate(1.0 / state.pulse_period_s)),
        Metric("Duty cycle", f"{duty * 100:.3g} %", "Fraction of each period the RF is on"),
    ]
    if mean_p_on is not None:
        out.append(Metric("Average power", f"{level + 10 * math.log10(max(duty, 1e-12)):.2f} dBm",
                          "Set level + 10·log10(duty cycle)"))
        out.append(Metric("Peak power", f"{level:.2f} dBm"))
    return out


def _illustrate(t: np.ndarray, env: np.ndarray, phase: np.ndarray, window: float,
                state: GeneratorState) -> tuple[float, np.ndarray]:
    """A visible stand-in carrier: about 12 cycles across the shortest feature, at most 400 per view."""
    cycles = 12.0
    if state.pulse_enabled and state.pulse_on_s > 0:
        cycles = max(cycles, 10 * window / state.pulse_on_s)
    cycles = min(cycles, 160.0, len(t) / 6)
    f = cycles / window
    return f, env * np.cos(2 * np.pi * f * t + phase)


def _add_plan(preview: OutputPreview, plan) -> None:
    order = plan.pass_order()
    steps = [plan.steps[i] for i in order]
    dwell = np.array([s.dwell_s for s in steps])
    t = np.concatenate([[0.0], np.cumsum(dwell)])
    preview.plan_t_s = t
    preview.plan_freq_hz = np.array([s.frequency_hz for s in steps] + [steps[-1].frequency_hz])
    preview.plan_level_dbm = np.array([s.level_dbm for s in steps] + [steps[-1].level_dbm])
    reps = "until stopped" if plan.repeat == 0 else f"× {plan.repeat}"
    preview.metrics.append(Metric("Sweep / list", f"{len(order)} steps · {_fmt_time(t[-1])} per pass {reps}"))
