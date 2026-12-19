"""Save and load IQ recordings, and turn them into generator waveforms.

Formats:

* **SigMF** (``.sigmf-meta`` + ``.sigmf-data``, or a ``.sigmf`` archive): the default for
  recordings; keeps sample rate, centre frequency, level scaling and annotations (e.g.
  detected pulses). Readable by GNU Radio, inspectrum, IQEngine and other SDR tools.
  Reads cf32/cf64/ci32/ci16/ci8/cu8 (little or big endian); writes cf32_le.
* ``.cf32`` / ``.fc32`` / ``.iq`` / ``.bin``: raw interleaved float32 I/Q (needs the sample rate).
* ``.npy``: a complex NumPy array.
* ``.wav``: stereo, left = I, right = Q (16/32-bit integer or 32-bit float); the WAV rate is the
  IQ sample rate.
* ``.csv`` / ``.txt``: two columns I, Q (an optional header line; ``# sample_rate=...``).
"""

from __future__ import annotations

import datetime as _dt
import io
import json
import tarfile
import time
import wave
from dataclasses import dataclass, field
from typing import Any
from pathlib import Path

import numpy as np

from ..instruments.base import IQCapture
from .waveforms import MAX_SAMPLES, Waveform, WaveformSpec

RAW_SUFFIXES = (".cf32", ".fc32", ".iq", ".bin", ".raw")
SUFFIXES = (".sigmf-meta", ".sigmf-data", ".npy", ".wav", ".csv", ".txt") + RAW_SUFFIXES
FILE_FILTER = ("IQ recordings (*.sigmf-meta *.sigmf-data *.sigmf *.cf32 *.fc32 *.iq *.bin *.raw *.npy *.wav *.csv *.txt);;"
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
    #: SigMF ``global`` object as read (empty for other formats).
    meta: dict[str, Any] = field(default_factory=dict)
    #: SigMF ``captures`` and ``annotations`` lists.
    captures: list[dict[str, Any]] = field(default_factory=list)
    annotations: list[dict[str, Any]] = field(default_factory=list)
    #: SigMF datatype of the source file ("" for other formats).
    datatype: str = ""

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


def sigmf_meta(capture: IQCapture | IQRecording, description: str = "",
               annotations: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """SigMF metadata for a capture or recording (datatype cf32_le)."""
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
    g = meta["global"]
    if isinstance(capture, IQCapture):
        g["rfbench:ref_level_dbm"] = capture.ref_level_dbm
        g["rfbench:bandwidth_hz"] = capture.bandwidth_hz
        if capture.source:
            g["core:hw"] = capture.source
    else:
        # Keep what a loaded SigMF file said about itself (author, hw, license, extensions ...).
        for k, v in capture.meta.items():
            if k not in ("core:datatype", "core:sample_rate", "core:version", "core:offset", "core:sha512",
                         "core:dataset", "core:num_channels", "core:metadata_only") and k not in g:
                g[k] = v
        if description:
            g["core:description"] = description
        if capture.captures and capture.captures[0].get("core:datetime"):
            meta["captures"][0]["core:datetime"] = capture.captures[0]["core:datetime"]
    anns = capture.annotations if annotations is None and isinstance(capture, IQRecording) else annotations or []
    meta["annotations"] = sorted((dict(a) for a in anns), key=lambda a: int(a.get("core:sample_start", 0)))
    return meta


def save_sigmf(capture: IQCapture | IQRecording, path: str | Path, description: str = "",
               annotations: list[dict[str, Any]] | None = None, archive: bool = False) -> Path:
    """Write a SigMF recording; returns the ``.sigmf-meta`` path (or the ``.sigmf`` archive).
    ``annotations`` are SigMF annotation objects (see :func:`pulse_annotations`)."""
    meta = sigmf_meta(capture, description, annotations)
    data = np.ascontiguousarray(capture.iq, dtype="<c8")
    if archive or str(path).endswith(".sigmf"):
        return _save_archive(meta, data, Path(path))
    meta_path, data_path = _sigmf_paths(Path(path))
    data.tofile(data_path)
    meta_path.write_text(json.dumps(meta, indent=2))
    return meta_path


def _save_archive(meta: dict[str, Any], data: np.ndarray, path: Path) -> Path:
    """SigMF archive: an uncompressed tar holding ``<name>/<name>.sigmf-meta`` and ``-data``."""
    meta_path, _ = _sigmf_paths(path)
    name = meta_path.name[: -len(".sigmf-meta")]
    out = meta_path.with_name(name + ".sigmf")
    with tarfile.open(out, "w", format=tarfile.PAX_FORMAT) as tar:
        for suffix, payload in ((".sigmf-meta", json.dumps(meta, indent=2).encode()),
                                (".sigmf-data", data.tobytes())):
            info = tarfile.TarInfo(f"{name}/{name}{suffix}")
            info.size = len(payload)
            info.mtime = int(time.time())
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(payload))
    return out


def pulse_annotations(report, capture: IQCapture, label: str = "pulse") -> list[dict[str, Any]]:
    """SigMF annotations for the pulses of a :class:`~rfbench.core.pulse.PulseReport`."""
    fs = capture.sample_rate_hz
    bw = capture.bandwidth_hz or 0.8 * fs
    out = []
    for p in report.pulses:
        start = max(0, int(round(p.start_s * fs)))
        count = max(1, int(round(p.width_s * fs)))
        lo = hi = None
        if p.chirp_bw_hz:
            mid = capture.center_hz + (p.freq_offset_hz or 0.0)
            lo, hi = mid - p.chirp_bw_hz / 2, mid + p.chirp_bw_hz / 2
        elif p.freq_offset_hz is not None:
            mid = capture.center_hz + p.freq_offset_hz
            lo, hi = mid - min(bw, 2 / max(p.width_s, 1e-12)) / 2, mid + min(bw, 2 / max(p.width_s, 1e-12)) / 2
        comment = f"width {p.width_s * 1e6:.4g} us, peak {p.peak_dbm:.2f} dBm"
        if p.pri_s:
            comment += f", PRI {p.pri_s * 1e6:.4g} us"
        if p.modulation:
            comment += f", {p.modulation}"
        a: dict[str, Any] = {"core:sample_start": start, "core:sample_count": count,
                             "core:label": f"{label} {p.index}", "core:comment": comment,
                             "core:generator": "RF Bench pulse analysis"}
        if lo is not None:
            a["core:freq_lower_edge"], a["core:freq_upper_edge"] = lo, hi
        out.append(a)
    return out


def _load_sigmf(path: Path) -> IQRecording:
    if path.suffix == ".sigmf" and tarfile.is_tarfile(path):
        return _load_sigmf_archive(path)
    meta_path, data_path = _sigmf_paths(path)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    return _sigmf_recording(meta, data_path.read_bytes(), meta_path)


def _load_sigmf_archive(path: Path) -> IQRecording:
    with tarfile.open(path) as tar:
        members = {m.name: m for m in tar.getmembers() if m.isfile()}
        metas = sorted(n for n in members if n.endswith(".sigmf-meta"))
        if not metas:
            raise ValueError("the archive holds no .sigmf-meta file")
        meta_name = metas[0]
        data_name = meta_name[: -len("-meta")] + "-data"
        if data_name not in members:
            raise ValueError(f"the archive has no {Path(data_name).name}")
        meta = json.loads(tar.extractfile(members[meta_name]).read().decode("utf-8"))
        data = tar.extractfile(members[data_name]).read()
    rec = _sigmf_recording(meta, data, path)
    if len(metas) > 1:
        rec.description = (rec.description + f" (first of {len(metas)} recordings)").strip()
    return rec


def _sigmf_dtype(name: str) -> tuple[np.dtype, bool, float, float]:
    """numpy component dtype, is_complex, offset, scale for a SigMF datatype string."""
    import re
    m = re.fullmatch(r"([cr])([fiu])(8|16|32|64)(_le|_be)?", name)
    if not m:
        raise ValueError(f"unsupported SigMF datatype {name!r}")
    kind, num, bits, endian = m.group(1), m.group(2), int(m.group(3)), m.group(4) or ""
    if num == "f" and bits not in (32, 64):
        raise ValueError(f"unsupported SigMF datatype {name!r}")
    order = ">" if endian == "_be" else "<"
    dt = np.dtype(f"{order}{num}{bits // 8}")
    if num == "f":
        return dt, kind == "c", 0.0, 1.0
    full = 2.0 ** (bits - 1)
    return dt, kind == "c", (full if num == "u" else 0.0), full


def _sigmf_recording(meta: dict[str, Any], data: bytes, path: Path) -> IQRecording:
    g = meta.get("global", {})
    dtype = g.get("core:datatype", "cf32_le")
    if int(g.get("core:num_channels", 1) or 1) != 1:
        raise ValueError("multi-channel SigMF recordings are not supported")
    comp, is_complex, offset, scale = _sigmf_dtype(dtype)
    raw = np.frombuffer(data, dtype=comp)
    if is_complex:
        raw = raw[: len(raw) // 2 * 2].reshape(-1, 2)
        x = (raw.astype(np.float64) - offset) / scale
        iq = (x[:, 0] + 1j * x[:, 1]).astype(np.complex64)
    else:
        iq = ((raw.astype(np.float64) - offset) / scale).astype(np.complex64)
    captures = meta.get("captures") or [{}]
    if any(c.get("core:header_bytes") for c in captures):
        raise ValueError("SigMF files with core:header_bytes are not supported")
    return IQRecording(iq, float(g.get("core:sample_rate", 0.0) or 0.0),
                       float(captures[0].get("core:frequency", 0.0) or 0.0),
                       bool(g.get("rfbench:calibrated_mw", False)), g.get("core:description", ""), path,
                       meta=dict(g), captures=list(captures if meta.get("captures") else []),
                       annotations=list(meta.get("annotations") or []), datatype=dtype)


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
