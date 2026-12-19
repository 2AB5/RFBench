"""Path loss / gain corrections: refer readings and output levels to the DUT.

A correction is a *loss* in dB between the instrument and the device under test
(positive = loss, negative = gain). A 3 dB cable is ``3``, a 20 dB amplifier is ``-20``.

* Analyzer: level at the DUT = measured level + loss.
* Generator: level at the DUT = instrument level - loss, so the instrument is set
  ``loss`` dB higher than the requested level.

Tables are interpolated linearly in frequency and held flat beyond their ends.
Several tables (cable + attenuator + amplifier ...) and a flat offset add up.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

from ..units import parse_value

FILE_FILTER = "Loss tables (*.csv *.txt *.s2p);;All files (*)"


@dataclass
class CorrectionTable:
    name: str
    #: (frequency Hz, loss dB), sorted by frequency.
    points: list[tuple[float, float]]
    enabled: bool = True
    #: Where the table was loaded from (informational).
    source: str = ""

    def __post_init__(self) -> None:
        if not self.points:
            raise ValueError("a correction table needs at least one point")
        self.points = sorted((float(f), float(v)) for f, v in self.points)

    def loss_db(self, freqs_hz: np.ndarray | float) -> np.ndarray:
        f = np.array([p[0] for p in self.points])
        v = np.array([p[1] for p in self.points])
        return np.interp(np.asarray(freqs_hz, dtype=np.float64), f, v)

    @property
    def summary(self) -> str:
        lo, hi = self.points[0][0], self.points[-1][0]
        vals = [p[1] for p in self.points]
        from ..units import format_freq
        span = format_freq(lo) if lo == hi else f"{format_freq(lo)} – {format_freq(hi)}"
        rng = f"{vals[0]:+.2f} dB" if len(set(vals)) == 1 else f"{min(vals):+.2f} … {max(vals):+.2f} dB"
        return f"{len(self.points)} pts · {span} · {rng}"

    def to_text(self) -> str:
        return "\n".join(f"{f:.0f}, {v:g}" for f, v in self.points)

    # ---- parsing ---------------------------------------------------------------------
    @classmethod
    def parse(cls, text: str, name: str = "Table", source: str = "") -> "CorrectionTable":
        """``frequency, loss`` per line (``1G, 2.5``). Blank lines and ``#`` comments are
        ignored. If the header names the column ``gain`` or ``S21`` the values are path
        gain and are negated."""
        import re
        points: list[tuple[float, float]] = []
        sign = 1.0
        scale = 1.0  # unit for bare frequency numbers, from a header such as "Freq (GHz)"
        header_done = False
        for n, raw in enumerate(text.splitlines(), 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = [p.strip() for p in line.replace(";", ",").replace("\t", ",").split(",") if p.strip()]
            if len(parts) == 1 and " " in parts[0]:
                parts = parts[0].split()  # whitespace-separated: "1.5 GHz 2.1" or "1.5e9 2.1"
                if len(parts) == 3 and parts[1].isalpha():
                    parts = [parts[0] + parts[1], parts[2]]
            if not points and not header_done and not _numeric_row(parts):
                header_done = True  # the first line names the columns, e.g. "Freq (GHz), S21 (dB)"
                low = line.lower()
                if "gain" in low or "s21" in low or "s12" in low:
                    sign = -1.0
                unit = re.search(r"\b(ghz|mhz|khz|hz)\b", parts[0].lower())
                scale = {"ghz": 1e9, "mhz": 1e6, "khz": 1e3, "hz": 1.0}[unit.group(1)] if unit else 1.0
                continue
            if len(parts) < 2:
                raise ValueError(f"line {n}: expected 'frequency, loss'")
            try:
                f_text = parts[0].strip()
                freq = float(f_text) * scale if _plain_number(f_text) else parse_value(f_text, "Hz")
                val = float(parts[1].lower().removesuffix("db").strip())
            except ValueError as exc:
                raise ValueError(f"line {n}: {exc}") from None
            points.append((freq, sign * val))
        if not points:
            raise ValueError("no 'frequency, loss' points found")
        return cls(name, points, source=source)

    @classmethod
    def parse_touchstone(cls, text: str, name: str = "S2P", source: str = "") -> "CorrectionTable":
        """Touchstone v1 two-port file: the loss is -|S21| in dB."""
        scale = {"hz": 1.0, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}
        unit, fmt = 1e9, "ma"  # Touchstone defaults: GHz, magnitude-angle
        values: list[float] = []
        for raw in text.splitlines():
            line = raw.split("!", 1)[0].strip()
            if not line:
                continue
            if line.startswith("#"):
                opts = line[1:].lower().split()
                for o in opts:
                    if o in scale:
                        unit = scale[o]
                    elif o in ("ma", "db", "ri"):
                        fmt = o
                if "s" not in opts:
                    raise ValueError("only S-parameter Touchstone files are supported")
                continue
            values.extend(float(x) for x in line.split())
        if len(values) < 9 or len(values) % 9:
            raise ValueError("not a two-port (.s2p) Touchstone file")
        points = []
        for row in np.reshape(values, (-1, 9)):
            a, b = row[3], row[4]  # S21
            if fmt == "db":
                s21_db = a
            elif fmt == "ma":
                s21_db = 20 * math.log10(max(a, 1e-15))
            else:
                s21_db = 10 * math.log10(max(a * a + b * b, 1e-30))
            points.append((row[0] * unit, -s21_db))
        return cls(name, points, source=source)

    @classmethod
    def load(cls, path: str | Path) -> "CorrectionTable":
        p = Path(path)
        text = p.read_text(encoding="utf-8-sig")
        if p.suffix.lower() == ".s2p":
            return cls.parse_touchstone(text, p.stem, str(p))
        return cls.parse(text, p.stem, str(p))

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "enabled": self.enabled, "source": self.source,
                "points": [[f, v] for f, v in self.points]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CorrectionTable":
        return cls(d.get("name", "Table"), [tuple(p) for p in d["points"]], bool(d.get("enabled", True)),
                   d.get("source", ""))


def _plain_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def _numeric_row(parts: list[str]) -> bool:
    """True when the row starts with a frequency (a data row); a header starts with a name."""
    try:
        parse_value(parts[0], "Hz")
        return True
    except (ValueError, IndexError):
        return False


@dataclass
class Corrections:
    """Flat offset plus any number of loss tables. Positive = loss."""

    offset_db: float = 0.0
    tables: list[CorrectionTable] = field(default_factory=list)
    enabled: bool = True

    @property
    def active(self) -> bool:
        return self.enabled and (self.offset_db != 0 or any(t.enabled for t in self.tables))

    def loss_db(self, freqs_hz: np.ndarray | float) -> np.ndarray:
        f = np.asarray(freqs_hz, dtype=np.float64)
        total = np.full(f.shape, self.offset_db if self.enabled else 0.0)
        if self.enabled:
            for t in self.tables:
                if t.enabled:
                    total = total + t.loss_db(f)
        return total

    def at(self, freq_hz: float) -> float:
        return float(self.loss_db(freq_hz)) if self.active else 0.0

    # ---- application -----------------------------------------------------------------
    def apply_trace(self, trace):
        """Trace referred to the DUT (a new Trace; the input is unchanged)."""
        if not self.active:
            return trace
        loss = self.loss_db(trace.freqs_hz)
        return replace(trace, max_dbm=trace.max_dbm + loss,
                       min_dbm=None if trace.min_dbm is None else trace.min_dbm + loss)

    def apply_iq(self, capture):
        """IQ capture referred to the DUT, using the loss at the centre frequency."""
        if not self.active:
            return capture
        gain = 10 ** (self.at(capture.center_hz) / 20)
        return replace(capture, iq=(capture.iq * gain).astype(capture.iq.dtype, copy=False))

    def describe(self) -> str:
        if not self.active:
            return "off"
        parts = [f"offset {self.offset_db:+.2f} dB"] if self.offset_db else []
        parts += [t.name for t in self.tables if t.enabled]
        return " + ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "offset_db": self.offset_db,
                "tables": [t.to_dict() for t in self.tables]}

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "Corrections":
        if not d:
            return cls()
        return cls(float(d.get("offset_db", 0.0)), [CorrectionTable.from_dict(t) for t in d.get("tables", [])],
                   bool(d.get("enabled", True)))
