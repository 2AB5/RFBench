"""Save and load IQ recordings, and turn them into generator waveforms.

Formats:

* **SigMF** (``.sigmf-meta`` + ``.sigmf-data``, complex float32): the default for
  recordings; keeps sample rate, centre frequency and level scaling. Readable by GNU Radio,
  inspectrum, SDR tools.
* ``.cf32`` / ``.fc32`` / ``.iq`` / ``.bin``: raw interleaved float32 I/Q (needs the sample rate).
* ``.npy``: a complex NumPy array.
* ``.wav``: stereo, left = I, right = Q (16/32-bit integer or 32-bit float); the WAV rate is the
  IQ sample rate.
* ``.csv`` / ``.txt``: two columns I, Q (an optional header line; ``# sample_rate=...``).
"""

from __future__ import annotations

import datetime as _dt
import json
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..instruments.base import IQCapture
from .waveforms import MAX_SAMPLES, Waveform, WaveformSpec

RAW_SUFFIXES = (".cf32", ".fc32", ".iq", ".bin", ".raw")
SUFFIXES = (".sigmf-meta", ".sigmf-data", ".npy", ".wav", ".csv", ".txt") + RAW_SUFFIXES
FILE_FILTER = ("IQ recordings (*.sigmf-meta *.sigmf-data *.cf32 *.fc32 *.iq *.bin *.raw *.npy *.wav *.csv *.txt);;"
               "All files (*)")


@dataclass
class IQRecording:
    iq: np.ndarray
    sample_rate_hz: float
    center_hz: float = 0.0
    #: True when |iq|^2 is power in mW (analyzer recordings); False for arbitrary scaling.
    calibrated: bool = False
    description: str = ""
    path: Path | None = None

    @property
    def duration_s(self) -> float:
        return len(self.iq) / self.sample_rate_hz if self.sample_rate_hz else 0.0

    def to_capture(self) -> IQCapture:
        return IQCapture(self.iq.astype(np.complex64), self.sample_rate_hz, self.center_hz,
                         source=self.description or (self.path.name if self.path else ""))


def _sigmf_paths(path: Path) -> tuple[Path, Path]:
    base = str(path)
    for suffix in (".sigmf-meta", ".sigmf-data", ".sigmf"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return Path(base + ".sigmf-meta"), Path(base + ".sigmf-data")


def save_sigmf(capture: IQCapture | IQRecording, path: str | Path, description: str = "") -> Path:
    """Write a SigMF recording; returns the ``.sigmf-meta`` path."""
    meta_path, data_path = _sigmf_paths(Path(path))
    iq = np.ascontiguousarray(capture.iq, dtype=np.complex64)
    iq.tofile(data_path)
    center = float(capture.center_hz)
    stamp = getattr(capture, "timestamp", time.time())
    calibrated = isinstance(capture, IQCapture) or getattr(capture, "calibrated", False)
    meta = {
        "global": {
            "core:datatype": "cf32_le",
            "core:sample_rate": float(capture.sample_rate_hz),
            "core:version": "1.0.0",
            "core:description": description or getattr(capture, "source", "") or "RF Bench recording",
            "core:recorder": "RF Bench",
            "rfbench:calibrated_mw": bool(calibrated),
        },
        "captures": [{
            "core:sample_start": 0,
            "core:frequency": center,
            "core:datetime": _dt.datetime.fromtimestamp(stamp, _dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        }],
        "annotations": [],
    }
    if isinstance(capture, IQCapture):
        meta["global"]["rfbench:ref_level_dbm"] = capture.ref_level_dbm
        meta["global"]["rfbench:bandwidth_hz"] = capture.bandwidth_hz
    meta_path.write_text(json.dumps(meta, indent=2))
    return meta_path


_SIGMF_TYPES = {
    "cf32_le": np.dtype("<c8"), "cf64_le": np.dtype("<c16"),
    "ci16_le": np.dtype("<i2"), "ci8": np.dtype("i1"), "cu8": np.dtype("u1"),
}


def _load_sigmf(path: Path) -> IQRecording:
    meta_path, data_path = _sigmf_paths(path)
    meta = json.loads(meta_path.read_text())
    g = meta.get("global", {})
    dtype = g.get("core:datatype", "cf32_le")
    if dtype not in _SIGMF_TYPES:
        raise ValueError(f"unsupported SigMF datatype {dtype!r} (use cf32_le, cf64_le, ci16_le, ci8 or cu8)")
    raw = np.fromfile(data_path, dtype=_SIGMF_TYPES[dtype])
    if dtype.startswith("cf"):
        iq = raw.astype(np.complex64)
    else:
        pairs = raw.astype(np.float32).reshape(-1, 2)
        if dtype == "cu8":
            pairs = (pairs - 127.5) / 127.5
        elif dtype == "ci8":
            pairs /= 128.0
        else:
            pairs /= 32768.0
        iq = (pairs[:, 0] + 1j * pairs[:, 1]).astype(np.complex64)
    captures = meta.get("captures") or [{}]
    return IQRecording(iq, float(g.get("core:sample_rate", 0.0)), float(captures[0].get("core:frequency", 0.0)),
                       bool(g.get("rfbench:calibrated_mw", False)), g.get("core:description", ""), meta_path)


def _load_wav(path: Path) -> IQRecording:
    with wave.open(str(path), "rb") as w:
        channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        data = w.readframes(frames)
    if channels != 2:
        raise ValueError("WAV IQ files must be stereo (left = I, right = Q)")
    if width == 2:
        x = np.frombuffer(data, "<i2").astype(np.float32) / 32768.0
    elif width == 4:
        x = np.frombuffer(data, "<i4").astype(np.float32) / 2147483648.0
    elif width == 1:
        x = (np.frombuffer(data, "u1").astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"unsupported WAV sample width ({width * 8} bit)")
    x = x.reshape(-1, 2)
    return IQRecording((x[:, 0] + 1j * x[:, 1]).astype(np.complex64), float(rate), path=path)


def _load_float_wav(path: Path) -> IQRecording | None:
    """32-bit float WAV (format 3), which the ``wave`` module cannot read."""
    data = path.read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    pos, fmt, rate, channels = 12, None, 0, 0
    while pos + 8 <= len(data):
        cid, size = data[pos:pos + 4], int.from_bytes(data[pos + 4:pos + 8], "little")
        body = data[pos + 8:pos + 8 + size]
        if cid == b"fmt ":
            fmt = int.from_bytes(body[0:2], "little")
            channels = int.from_bytes(body[2:4], "little")
            rate = int.from_bytes(body[4:8], "little")
            bits = int.from_bytes(body[14:16], "little")
            if fmt == 0xFFFE and len(body) >= 26:  # WAVE_FORMAT_EXTENSIBLE
                fmt = int.from_bytes(body[24:26], "little")
            if not (fmt == 3 and bits == 32):
                return None
        elif cid == b"data" and fmt == 3:
            if channels != 2:
                raise ValueError("WAV IQ files must be stereo (left = I, right = Q)")
            x = np.frombuffer(body, "<f4").reshape(-1, 2)
            return IQRecording((x[:, 0] + 1j * x[:, 1]).astype(np.complex64), float(rate), path=path)
        pos += 8 + size + (size & 1)
    return None


def _load_csv(path: Path, sample_rate_hz: float | None) -> IQRecording:
    rate = sample_rate_hz or 0.0
    rows: list[tuple[float, float]] = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            key, _, value = line[1:].partition("=")
            if key.strip().lower() in ("sample_rate", "sample_rate_hz", "fs") and not sample_rate_hz:
                rate = float(value)
            continue
        parts = [p for p in line.replace(";", ",").replace("\t", ",").split(",") if p.strip()]
        if len(parts) == 1:
            parts = line.split()
        try:
            rows.append((float(parts[0]), float(parts[1])))
        except (ValueError, IndexError):
            if rows:
                raise ValueError(f"cannot read line {line!r}: expected two numbers (I, Q)") from None
            continue  # header
    if not rows:
        raise ValueError("no I, Q rows found")
    a = np.asarray(rows, dtype=np.float32)
    return IQRecording((a[:, 0] + 1j * a[:, 1]).astype(np.complex64), rate, path=path)


def load(path: str | Path, sample_rate_hz: float | None = None) -> IQRecording:
    """Load an IQ file. ``sample_rate_hz`` is needed for raw files and overrides others."""
    path = Path(path)
    name = path.name.lower()
    if name.endswith((".sigmf-meta", ".sigmf-data", ".sigmf")):
        rec = _load_sigmf(path)
    elif name.endswith(".npy"):
        arr = np.load(path, allow_pickle=False)
        if not np.iscomplexobj(arr):
            if arr.ndim == 2 and arr.shape[1] == 2:
                arr = arr[:, 0] + 1j * arr[:, 1]
            else:
                raise ValueError(".npy file must hold a complex array or an N x 2 (I, Q) array")
        rec = IQRecording(np.asarray(arr, dtype=np.complex64).ravel(), 0.0, path=path)
    elif name.endswith(".wav"):
        rec = _load_float_wav(path) or _load_wav(path)
    elif name.endswith((".csv", ".txt")):
        rec = _load_csv(path, sample_rate_hz)
    elif name.endswith(RAW_SUFFIXES):
        rec = IQRecording(np.fromfile(path, dtype="<c8"), 0.0, path=path)
    else:
        raise ValueError(f"unknown IQ file type: {path.suffix or path.name}")
    if sample_rate_hz:
        rec.sample_rate_hz = float(sample_rate_hz)
    rec.path = rec.path or path
    if not len(rec.iq):
        raise ValueError("the file contains no samples")
    if not np.all(np.isfinite(rec.iq)):
        raise ValueError("the file contains NaN or infinite samples")
    return rec


def resample(iq: np.ndarray, rate_in: float, rate_out: float) -> np.ndarray:
    """Band-limited resampling by FFT (fine for looping playback waveforms)."""
    if abs(rate_in - rate_out) < 1e-9 * rate_in:
        return iq
    n_out = max(2, int(round(len(iq) * rate_out / rate_in)))
    spec = np.fft.fft(iq.astype(np.complex128))
    n_in = len(iq)
    out = np.zeros(n_out, dtype=np.complex128)
    keep = min(n_in, n_out)
    half = keep // 2
    out[:half] = spec[:half]
    out[n_out - (keep - half):] = spec[n_in - (keep - half):]
    return (np.fft.ifft(out) * (n_out / n_in)).astype(np.complex64)


def to_waveform(rec: IQRecording, *, min_rate_hz: float = 0.0, max_rate_hz: float = 0.0,
                max_samples: int = MAX_SAMPLES) -> Waveform:
    """A playable waveform: resampled into the generator's rate range and peak-normalised."""
    if rec.sample_rate_hz <= 0:
        raise ValueError("the sample rate is unknown: enter it before loading this file")
    iq, rate = rec.iq, rec.sample_rate_hz
    target = rate
    if max_rate_hz and rate > max_rate_hz:
        target = max_rate_hz
    if min_rate_hz and rate < min_rate_hz:
        target = min_rate_hz
    if target != rate:
        iq = resample(iq, rate, target)
    if len(iq) > max_samples:
        raise ValueError(f"recording too long for playback: {len(iq):,} samples (max {max_samples:,}); "
                         "record a shorter capture or trim the file")
    iq = iq.astype(np.complex128)
    peak = float(np.max(np.abs(iq)))
    if peak <= 0:
        raise ValueError("the recording is all zeros")
    iq = iq / peak
    papr = max(0.0, float(-10 * np.log10(np.mean(np.abs(iq) ** 2))))
    name = rec.path.name if rec.path else "IQ file"
    spec = WaveformSpec("file", target, {"path": str(rec.path) if rec.path else "",
                                         "file_rate_hz": rec.sample_rate_hz})
    return Waveform(iq.astype(np.complex64), target, name, spec, papr, 0.8 * target)


def save_wav(capture: IQCapture | IQRecording, path: str | Path) -> Path:
    """Stereo 16-bit WAV (I left, Q right), normalised to full scale."""
    path = Path(path)
    iq = np.asarray(capture.iq, dtype=np.complex64)
    peak = float(np.max(np.abs(np.concatenate([iq.real, iq.imag])))) or 1.0
    x = np.empty((len(iq), 2), dtype="<i2")
    x[:, 0] = np.round(iq.real / peak * 32767)
    x[:, 1] = np.round(iq.imag / peak * 32767)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(int(round(capture.sample_rate_hz)))
        w.writeframes(x.tobytes())
    return path
