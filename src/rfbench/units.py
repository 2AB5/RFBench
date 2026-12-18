"""Parse and format engineering values ("2.4 GHz", "433.92M", "10k")."""

from __future__ import annotations

import math
import re

_PREFIX = {"": 1.0, "k": 1e3, "K": 1e3, "m": 1e-3, "M": 1e6, "g": 1e9, "G": 1e9, "u": 1e-6, "µ": 1e-6,
           "n": 1e-9, "T": 1e12}
_RE = re.compile(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([kKmMgGuµnT]?)\s*([a-zA-Z/]*)\s*$")


def parse_value(text: str, unit: str = "Hz") -> float:
    """Parse '1.5 GHz', '1.5G', '1500e6', '-3 dBm'. For Hz, a lone 'm' means mega."""
    m = _RE.match(text.replace(",", ""))
    if not m:
        raise ValueError(f"cannot read '{text}'")
    number, prefix, suffix = m.groups()
    if suffix and suffix.lower() not in (unit.lower(), ""):
        # Allow "MHz"-style with the prefix glued to the unit, e.g. "mhz".
        if suffix.lower() == unit.lower()[: len(suffix)]:
            pass
        elif unit.lower() == "hz" and suffix.lower().endswith("hz") and not prefix:
            prefix = suffix[:-2]
        else:
            raise ValueError(f"unexpected unit '{suffix}' (expected {unit})")
    if unit.lower() == "hz" and prefix == "m":
        prefix = "M"  # nobody means millihertz
    return float(number) * _PREFIX.get(prefix, 1.0)


def format_freq(hz: float, digits: int = 9) -> str:
    """'2.4 GHz', '433.92 MHz', '10 kHz' (no trailing zeros)."""
    if hz is None or not math.isfinite(hz):
        return "—"
    a = abs(hz)
    for scale, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if a >= scale:
            return f"{hz / scale:.{digits}g} {unit}"
    return f"{hz:.{digits}g} Hz"


def nice_rbw(span_hz: float, points: float = 1000.0) -> float:
    """Automatic RBW: about span/points, snapped to a 1-3-10 sequence."""
    target = max(span_hz / points, 1.0)
    decade = 10 ** math.floor(math.log10(target))
    for step in (1, 3, 10):
        if decade * step >= target:
            return decade * step
    return decade * 10


def safe_console() -> None:
    """Never crash printing to a Windows console that cannot show some characters."""
    import sys
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
