"""Save traces and state: CSV, PNG/JPG images, JSON."""

from __future__ import annotations

import csv
import datetime as dt
import json
from dataclasses import is_dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

from ..instruments.base import Trace

IMAGE_FORMATS = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg"}


def to_jsonable(obj: Any) -> Any:
    """Convert numpy values, enums, paths and dataclasses for ``json.dump``."""
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (dt.datetime, dt.date)):
        return obj.isoformat()
    if hasattr(obj, "to_dict"):
        return to_jsonable(obj.to_dict())
    if is_dataclass(obj) and not isinstance(obj, type):
        return to_jsonable(vars(obj))
    return obj


def save_json(obj: Any, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_jsonable(obj), indent=2), encoding="utf-8")
    return path


def _timestamp(t: float) -> str:
    return dt.datetime.fromtimestamp(t).isoformat(timespec="milliseconds")


def save_trace_csv(trace: Trace, path: str | Path, metadata: dict[str, Any] | None = None,
                   extra_columns: dict[str, np.ndarray] | None = None) -> Path:
    """Write ``frequency_hz, max_dbm[, min_dbm, ...]`` with ``#`` metadata lines on top."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {
        "source": trace.source, "timestamp": _timestamp(trace.timestamp), "start_hz": trace.start_hz,
        "bin_hz": trace.bin_hz, "points": len(trace), "rbw_hz": trace.rbw_hz, "vbw_hz": trace.vbw_hz,
        "overload": trace.overload,
    }
    meta.update(metadata or {})
    cols: dict[str, np.ndarray] = {"frequency_hz": trace.freqs_hz, "max_dbm": trace.max_dbm}
    if trace.min_dbm is not None:
        cols["min_dbm"] = trace.min_dbm
    for name, values in (extra_columns or {}).items():
        if len(values) != len(trace):
            raise ValueError(f"column {name} has {len(values)} values, trace has {len(trace)}")
        cols[name] = values
    with path.open("w", newline="", encoding="utf-8") as fh:
        for k, v in meta.items():
            fh.write(f"# {k}: {json.dumps(to_jsonable(v))}\n")
        w = csv.writer(fh)
        w.writerow(cols.keys())
        data = np.column_stack([np.asarray(c, dtype=np.float64) for c in cols.values()])
        fmts = ["%.3f"] + ["%.3f"] * (data.shape[1] - 1)
        for row in data:
            w.writerow([fmt % v for fmt, v in zip(fmts, row)])
    return path


def load_trace_csv(path: str | Path) -> tuple[Trace, dict[str, Any]]:
    """Read a CSV written by :func:`save_trace_csv`."""
    meta: dict[str, Any] = {}
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    body = []
    for line in lines:
        if line.startswith("#"):
            key, _, value = line[1:].partition(":")
            try:
                meta[key.strip()] = json.loads(value.strip())
            except json.JSONDecodeError:
                meta[key.strip()] = value.strip()
        elif line.strip():
            body.append(line)
    header = next(csv.reader([body[0]]))
    data = np.loadtxt(body[1:], delimiter=",", ndmin=2)
    col = {name: data[:, i] for i, name in enumerate(header)}
    f = col["frequency_hz"]
    trace = Trace(
        start_hz=float(f[0]), bin_hz=float(f[1] - f[0]) if len(f) > 1 else 0.0,
        max_dbm=col["max_dbm"].astype(np.float32),
        min_dbm=col["min_dbm"].astype(np.float32) if "min_dbm" in col else None,
        rbw_hz=float(meta.get("rbw_hz", 0) or 0), vbw_hz=float(meta.get("vbw_hz", 0) or 0),
        source=str(meta.get("source", "")), overload=bool(meta.get("overload", False)),
    )
    return trace, meta


def _fmt_hz(hz: float) -> str:
    scale, unit = _freq_unit(abs(hz))
    return f"{hz / scale:.6g} {unit}"


def _freq_unit(span_hz: float) -> tuple[float, str]:
    for scale, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if span_hz >= scale:
            return scale, unit
    return 1.0, "Hz"


def save_trace_image(traces: Trace | Sequence[Trace], path: str | Path, *, title: str | None = None,
                     labels: Iterable[str] | None = None, ref_level_dbm: float | None = None,
                     range_db: float = 100.0, markers: Sequence[tuple[float, float]] = (),
                     notes: Sequence[str] = (), dpi: int = 150, size_in: tuple[float, float] = (11, 6),
                     dark: bool = False) -> Path:
    """Save a report-quality spectrum plot. Format comes from the suffix (.png/.jpg)."""
    import matplotlib
    matplotlib.use("Agg", force=False)
    from matplotlib.figure import Figure

    path = Path(path)
    fmt = IMAGE_FORMATS.get(path.suffix.lower())
    if fmt is None:
        raise ValueError(f"unsupported image type '{path.suffix}'; use .png or .jpg")
    path.parent.mkdir(parents=True, exist_ok=True)
    traces = [traces] if isinstance(traces, Trace) else list(traces)
    if not traces:
        raise ValueError("no traces to plot")
    labels = list(labels) if labels is not None else [t.source or f"Trace {i + 1}" for i, t in enumerate(traces)]

    fg, bg, grid = ("#e8e8e8", "#16181d", "#3a3f4b") if dark else ("#1f2328", "#ffffff", "#d0d7de")
    fig = Figure(figsize=size_in, dpi=dpi, facecolor=bg)
    ax = fig.add_subplot(111, facecolor=bg)
    span = max(t.stop_hz for t in traces) - min(t.start_hz for t in traces)
    scale, unit = _freq_unit(span)
    colors = ["#2a7ab0", "#d9822b", "#3d9a50", "#b04a8e"]
    for i, (t, label) in enumerate(zip(traces, labels)):
        ax.plot(t.freqs_hz / scale, t.max_dbm, lw=0.9, color=colors[i % len(colors)], label=label)
    for j, (f, lvl) in enumerate(markers):
        ax.plot([f / scale], [lvl], marker="v", color="#c62828", ms=8)
        ax.annotate(f"M{j + 1}: {f / scale:.6g} {unit}, {lvl:.2f} dBm", (f / scale, lvl),
                    textcoords="offset points", xytext=(6, 8), color=fg, fontsize=8)
    top = ref_level_dbm if ref_level_dbm is not None else float(np.ceil(max(np.max(t.max_dbm) for t in traces) / 10) * 10 + 10)
    ax.set_ylim(top - range_db, top)
    ax.set_xlim(min(t.start_hz for t in traces) / scale, max(t.stop_hz for t in traces) / scale)
    ax.set_xlabel(f"Frequency ({unit})", color=fg)
    ax.set_ylabel("Level (dBm)", color=fg)
    ax.grid(True, color=grid, lw=0.6)
    ax.tick_params(colors=fg)
    for spine in ax.spines.values():
        spine.set_color(grid)
    t0 = traces[0]
    ax.set_title(title or f"{t0.source}  {_timestamp(t0.timestamp)}", color=fg, fontsize=11)
    info = [f"RBW {_fmt_hz(t0.rbw_hz)}", f"VBW {_fmt_hz(t0.vbw_hz)}", *notes]
    if any(t.overload for t in traces):
        info.append("ADC OVERLOAD")
    ax.text(0.995, 0.985, "\n".join(info), transform=ax.transAxes, ha="right", va="top",
            fontsize=8, color=fg, bbox={"boxstyle": "round", "fc": bg, "ec": grid, "alpha": 0.9})
    if len(traces) > 1:
        ax.legend(loc="lower right", fontsize=8, facecolor=bg, edgecolor=grid, labelcolor=fg)
    fig.tight_layout()
    kwargs = {"pil_kwargs": {"quality": 92}} if fmt == "jpeg" else {}
    fig.savefig(path, format=fmt, facecolor=bg, **kwargs)
    return path
