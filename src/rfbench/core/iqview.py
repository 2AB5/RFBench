"""Display products for IQ recordings: spectrogram, averaged spectrum, power envelope.

All levels are 10*log10 of power in the recording's units: dBm when ``|iq|**2`` is mW
(analyzer recordings), otherwise dB relative to full scale (dBFS). A tone's power
reads correctly in the spectrum and spectrogram (window coherent gain is removed).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

#: Samples processed per block (bounds memory on long recordings).
BLOCK = 1 << 20


@dataclass
class Spectrogram:
    #: (columns, nfft) power in dB, frequency fft-shifted (lowest first).
    db: np.ndarray
    #: Start time (s) of each column.
    times_s: np.ndarray
    #: Time covered by one column (s).
    column_s: float
    #: Frequency of each bin relative to the centre (Hz).
    offsets_hz: np.ndarray
    #: Time of the left edge of the first column (s). Overlapped short recordings put each
    #: column at its frame's centre, so the image starts a little after 0.
    t0_s: float = 0.0


def _window(nfft: int) -> tuple[np.ndarray, float]:
    w = np.hanning(nfft).astype(np.float32)
    return w, float(np.sum(w)) ** 2


def _frame_power(frames: np.ndarray, w: np.ndarray, norm: float) -> np.ndarray:
    spec = np.fft.fftshift(np.fft.fft(frames * w, axis=1), axes=1)
    return (spec.real ** 2 + spec.imag ** 2) / norm


def spectrogram(iq: np.ndarray, sample_rate_hz: float, nfft: int = 1024, columns: int = 600,
                mode: str = "peak") -> Spectrogram:
    """Spectrogram of the whole recording with at most ``columns`` time columns.

    Long recordings put several FFT frames in each column; ``mode`` combines them:
    ``"peak"`` keeps short bursts visible, ``"mean"`` shows the average occupancy.
    Short recordings overlap frames so the image still has enough columns.
    """
    if mode not in ("peak", "mean"):
        raise ValueError("mode must be 'peak' or 'mean'")
    n = len(iq)
    nfft = int(max(16, min(nfft, n)))
    w, norm = _window(nfft)
    offsets = (np.arange(nfft) - nfft // 2) * (sample_rate_hz / nfft)
    frames_total = n // nfft
    if frames_total <= columns:
        # Few frames: one frame per column, overlapped to fill the columns.
        cols = max(1, min(columns, n - nfft + 1))
        hop = (n - nfft) / (cols - 1) if cols > 1 else float(nfft)  # exact (fractional) spacing
        starts = np.round(np.arange(cols) * hop).astype(np.int64) if cols > 1 else np.zeros(1, np.int64)
        idx = starts[:, None] + np.arange(nfft)[None, :]
        p = _frame_power(iq[idx].astype(np.complex64), w, norm)
        # Column i is centred on frame i's centre (start_i + nfft/2).
        t0 = (nfft / 2 - hop / 2) / sample_rate_hz
        return Spectrogram(10 * np.log10(p + 1e-30).astype(np.float32), starts / sample_rate_hz,
                           hop / sample_rate_hz, offsets, t0)
    per_col = frames_total // columns
    cols = frames_total // per_col
    out = np.empty((cols, nfft), dtype=np.float64)
    col_samples = per_col * nfft
    cols_per_block = max(1, BLOCK // col_samples)
    for c0 in range(0, cols, cols_per_block):
        c1 = min(cols, c0 + cols_per_block)
        block = iq[c0 * col_samples:c1 * col_samples].astype(np.complex64)
        p = _frame_power(block.reshape(-1, nfft), w, norm).reshape(c1 - c0, per_col, nfft)
        out[c0:c1] = p.max(axis=1) if mode == "peak" else p.mean(axis=1)
    times = np.arange(cols) * col_samples / sample_rate_hz
    return Spectrogram(10 * np.log10(out + 1e-30).astype(np.float32), times, col_samples / sample_rate_hz, offsets)


def spectrum(iq: np.ndarray, sample_rate_hz: float, nfft: int = 4096,
             start: int = 0, stop: int | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Average and peak-hold spectrum of ``iq[start:stop]`` (Welch, Hann, no overlap).
    Returns (offsets Hz, average dB, peak dB)."""
    seg = iq[start:stop]
    nfft = int(max(16, min(nfft, len(seg))))
    w, norm = _window(nfft)
    frames = len(seg) // nfft
    total = np.zeros(nfft)
    peak = np.zeros(nfft)
    per_block = max(1, BLOCK // nfft)
    for f0 in range(0, frames, per_block):
        f1 = min(frames, f0 + per_block)
        p = _frame_power(seg[f0 * nfft:f1 * nfft].astype(np.complex64).reshape(-1, nfft), w, norm)
        total += p.sum(axis=0)
        np.maximum(peak, p.max(axis=0), out=peak)
    avg = total / max(frames, 1)
    offsets = (np.arange(nfft) - nfft // 2) * (sample_rate_hz / nfft)
    return offsets, 10 * np.log10(avg + 1e-30), 10 * np.log10(peak + 1e-30)


def envelope(iq: np.ndarray, sample_rate_hz: float, points: int = 4000,
             start: int = 0, stop: int | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Instantaneous power of ``iq[start:stop]`` reduced to about ``points`` buckets.
    Returns (time s, peak dB, mean dB) per bucket, so short pulses stay visible."""
    stop = len(iq) if stop is None else min(stop, len(iq))
    n = max(0, stop - start)
    k = max(1, n // points)
    m = (n // k) * k
    out_max = np.empty(m // k)
    out_mean = np.empty(m // k)
    rows_per_block = max(1, BLOCK // k)
    for r0 in range(0, m // k, rows_per_block):
        r1 = min(m // k, r0 + rows_per_block)
        seg = iq[start + r0 * k:start + r1 * k].astype(np.complex64)
        p = (seg.real ** 2 + seg.imag ** 2).reshape(-1, k)
        out_max[r0:r1] = p.max(axis=1)
        out_mean[r0:r1] = p.mean(axis=1)
    t = (start + np.arange(m // k) * k) / sample_rate_hz
    return t, 10 * np.log10(out_max + 1e-30), 10 * np.log10(out_mean + 1e-30)
