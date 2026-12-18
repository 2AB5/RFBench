"""Pulse calculator: what a spectrum analyzer will show for a pulsed carrier.

This is the "Pulse Calculator" workbook as code. Given the pulse power, on time and
repetition interval it predicts

* duty cycle, PRF and average power;
* the **spectrum peak** with a flat-top RBW filter (FFT-based analyzers such as the BB60):
  when the RBW is narrower than the PRF the analyzer resolves the line spectrum and the
  centre line sits at ``pulse + 20·log10(duty)``; otherwise only part of the FFT window is
  filled by the pulse and the peak drops by ``20·log10(R)``, where R is the share of the
  flat-top window's weight that the pulse covers;
* the **average power** a zero-span measurement reports over the whole sweep (auto interval)
  or over a gate inside one pulse (manual interval: from 10 % to 90 % of the on time);
* the smallest RBW that still captures the full pulse power (``ENBW / on time``).

Times are in seconds, frequencies in Hz, levels in dBm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

#: Flat-top window coefficients a0..a4 (MATLAB ``flattopwin``).
FLATTOP = (0.21557895, 0.41663158, 0.277263158, 0.083578947, 0.006947368)
#: Equivalent noise bandwidth of the flat-top window, in FFT bins.
FLATTOP_ENBW_BINS = 3.77


@dataclass
class PulseCalcInput:
    on_s: float
    pri_s: float
    rf_in_dbm: float = 0.0
    atten_db: float = 0.0
    sample_rate_hz: float = 40e6
    rbw_hz: float = 10e3
    #: Zero-span sweep time; None = 2 × PRI.
    sweep_s: float | None = None
    #: Trigger position as a percentage of the sweep.
    trigger_pct: float = 10.0
    enbw_bins: float = FLATTOP_ENBW_BINS
    window: tuple[float, ...] = FLATTOP

    @property
    def pulse_dbm(self) -> float:
        return self.rf_in_dbm - self.atten_db


@dataclass
class PulseCalcResult:
    duty: float
    prf_hz: float
    pulse_dbm: float
    average_dbm: float
    # Spectrum
    fft_size: int
    segment_s: float
    bin_hz: float
    half_width_ratio: float
    window_share: float
    spectrum_peak_dbm: float | None
    spectrum_note: str
    min_rbw_hz: float
    # Zero span
    sweep_s: float
    t_start_s: float
    gate_start_s: float
    gate_length_s: float
    on_time_gate_s: float
    gate_average_dbm: float | None
    on_time_sweep_s: float
    sweep_average_dbm: float | None
    notes: list[str] = field(default_factory=list)

    @property
    def peak_minus_pulse_db(self) -> float | None:
        return None if self.spectrum_peak_dbm is None else self.spectrum_peak_dbm - self.pulse_dbm


def window_share(h: float, window: tuple[float, ...] = FLATTOP) -> float:
    """Share of a cosine-sum window's weight inside ``±h`` of its centre (h in segment lengths).

    ``(2/a0)·[a0·h + Σ am·sin(2πmh)/(2πm)]``; 1 when the pulse fills the window (h >= 0.5).
    """
    if h >= 0.5:
        return 1.0
    a0 = window[0]
    s = a0 * h + sum(a * math.sin(2 * math.pi * m * h) / (2 * math.pi * m) for m, a in enumerate(window[1:], 1))
    return 2.0 / a0 * s


def on_time_until(t: float, on_s: float, pri_s: float) -> float:
    """Total on time from 0 to ``t`` for pulses starting at 0, PRI, 2·PRI ... (t may be negative)."""
    return math.floor(t / pri_s) * on_s + min(on_s, t % pri_s)


def calculate(inp: PulseCalcInput) -> PulseCalcResult:
    if inp.on_s <= 0 or inp.pri_s <= 0:
        raise ValueError("on time and PRI must be positive")
    if inp.on_s > inp.pri_s:
        raise ValueError("the on time cannot be longer than the PRI")
    if inp.rbw_hz <= 0 or inp.sample_rate_hz <= 0:
        raise ValueError("RBW and sample rate must be positive")
    on, pri = inp.on_s, inp.pri_s
    duty = on / pri
    prf = 1.0 / pri
    pulse = inp.pulse_dbm
    avg = pulse + 10 * math.log10(duty)

    # Spectrum: one flat-top FFT segment per RBW.
    segment = inp.enbw_bins / inp.rbw_hz
    n_fft = round(inp.enbw_bins * inp.sample_rate_hz / inp.rbw_hz)
    bin_hz = inp.sample_rate_hz / n_fft
    h = on / (2 * segment)
    share = window_share(h, inp.window)
    sweep = 2 * pri if inp.sweep_s in (None, 0) else float(inp.sweep_s)
    if sweep < segment:
        peak, note = None, "Blank: the sweep is shorter than one FFT segment"
    elif inp.rbw_hz < prf:
        peak, note = pulse + 20 * math.log10(duty), "RBW < PRF: the centre line of the line spectrum, pulse + 20·log10(duty)"
    elif segment > pri - on:
        peak, note = None, "Not modelled: more than one pulse per FFT segment"
    else:
        peak, note = pulse + 20 * math.log10(share), "One pulse per FFT segment: pulse + 20·log10(R)"

    # Zero span: pulses start at the trigger point and repeat every PRI.
    t_start = inp.trigger_pct / 100 * sweep
    gate_start = t_start + 0.1 * on
    gate_len = 0.8 * on

    def on_between(a: float, b: float) -> float:
        return on_time_until(b - t_start, on, pri) - on_time_until(a - t_start, on, pri)

    on_gate = on_between(gate_start, gate_start + gate_len)
    on_sweep = on_between(0.0, sweep)
    gate_avg = pulse + 10 * math.log10(on_gate / gate_len) if on_gate > 0 else None
    sweep_avg = pulse + 10 * math.log10(on_sweep / sweep) if on_sweep > 0 else None
    min_rbw = inp.enbw_bins / on

    notes = []
    if inp.rbw_hz < min_rbw and inp.rbw_hz >= prf:
        notes.append(f"RBW is below {min_rbw / 1e3:.1f} kHz (ENBW / on time): the spectrum peak reads "
                     f"{-20 * math.log10(share):.1f} dB under the pulse power.")
    if inp.rbw_hz < prf:
        notes.append("RBW is below the PRF: the analyzer shows the individual spectral lines.")
    if sweep_avg is not None and abs(sweep_avg - avg) > 0.5:
        notes.append("The sweep does not hold a whole number of PRIs, so the auto-interval average differs "
                     "from the duty-cycle average.")

    return PulseCalcResult(
        duty=duty, prf_hz=prf, pulse_dbm=pulse, average_dbm=avg, fft_size=int(n_fft), segment_s=segment,
        bin_hz=bin_hz, half_width_ratio=h, window_share=share, spectrum_peak_dbm=peak, spectrum_note=note,
        min_rbw_hz=min_rbw, sweep_s=sweep, t_start_s=t_start, gate_start_s=gate_start, gate_length_s=gate_len,
        on_time_gate_s=on_gate, gate_average_dbm=gate_avg, on_time_sweep_s=on_sweep, sweep_average_dbm=sweep_avg,
        notes=notes,
    )
