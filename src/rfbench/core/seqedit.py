"""Field schema for editing test sequence steps in a form (the GUI step editor).

The sequence format stays the JSON documented in :mod:`rfbench.core.testseq`; this module
only says which fields each kind of step has, reads and writes them by path
(``"generator.frequency"``), and writes a one-line summary of a step. Keys the editor
does not know about are left untouched.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from .testseq import MEASUREMENTS, PULSE_METRICS, STEP_KINDS


@dataclass(frozen=True)
class Field:
    path: str
    label: str
    #: "text" (numbers, units allowed), "bool", "choice", "tristate" (unchanged / on / off), "pulse"
    kind: str = "text"
    choices: tuple[tuple[str, str], ...] = ()
    hint: str = ""
    #: For measure steps: only shown for these measurements (empty = all).
    only: tuple[str, ...] = ()


TITLES = {"generator": "Generator", "analyzer": "Analyzer", "measure": "Measure", "sweep": "Frequency sweep",
          "wait": "Wait", "prompt": "Operator prompt", "rf": "RF on / off"}

MEASURE_TITLES = {
    "peak": "Peak level", "peak_freq": "Peak frequency", "level_at": "Level at a frequency",
    "channel_power": "Channel power", "obw": "Occupied bandwidth", "noise_floor": "Noise floor",
    "harmonics": "Harmonics (worst, dBc)", "limit_line": "Limit line margin", "pulse": "Pulse metric",
}

DEFAULTS: dict[str, dict[str, Any]] = {
    "generator": {"generator": {"frequency": "1G", "level": -20, "rf": True}},
    "analyzer": {"analyzer": {"center": "1G", "span": "1M", "rbw": "10k", "ref": 0}},
    "measure": {"measure": "peak", "center": "1G", "span": "1M", "min": -21, "max": -19},
    "sweep": {"sweep": {"start": "900M", "stop": "1.1G", "points": 11, "level": -20}, "flatness_db": 1.5},
    "wait": {"wait": "200ms"},
    "prompt": {"prompt": "Connect the DUT and press Continue"},
    "rf": {"rf": False},
}

_ANALYZER = (
    Field("center", "Centre", hint="e.g. 1G (blank = unchanged)"), Field("span", "Span", hint="e.g. 1M"),
    Field("rbw", "RBW", hint="e.g. 10k"), Field("ref", "Reference", hint="dBm"),
)
_PULSE = ("pulse",)

FIELDS: dict[str, tuple[Field, ...]] = {
    "generator": (
        Field("generator.frequency", "Frequency", hint="e.g. 2.4G"),
        Field("generator.level", "Level", hint="dBm"),
        Field("generator.cw", "Unmodulated (CW)", "bool"),
        Field("generator.pulse", "Pulse", "pulse"),
        Field("generator.pulse.on", "Pulse width", hint="e.g. 10us"),
        Field("generator.pulse.period", "Pulse period", hint="e.g. 100us"),
        Field("generator.rf", "RF output", "tristate"),
    ),
    "analyzer": (
        Field("analyzer.center", "Centre", hint="e.g. 1G"), Field("analyzer.span", "Span", hint="e.g. 1M"),
        Field("analyzer.rbw", "RBW", hint="e.g. 10k"), Field("analyzer.vbw", "VBW", hint="blank = RBW"),
        Field("analyzer.ref", "Reference", hint="dBm"),
        Field("analyzer.detector", "Detector", "choice", (("", "Unchanged"), ("min_max", "Min / max (peak)"),
                                                          ("average", "Average (RMS)"))),
    ),
    "measure": (
        Field("measure", "Measurement", "choice", tuple((m, MEASURE_TITLES[m]) for m in MEASUREMENTS)),
        Field("metric", "Metric", "choice", tuple((m, m.replace("_", " ")) for m in PULSE_METRICS), only=_PULSE),
        *(Field(f.path, f.label, hint=f.hint, only=tuple(m for m in MEASUREMENTS if m != "pulse"))
          for f in _ANALYZER),
        Field("center", "Centre", hint="blank = generator frequency", only=_PULSE),
        Field("ref", "Reference", hint="dBm", only=_PULSE),
        Field("sample_rate", "Sample rate", hint="default 10M", only=_PULSE),
        Field("duration", "Capture length", hint="default 5ms", only=_PULSE),
        Field("threshold_db", "Threshold", hint="dB below peak, default -6", only=_PULSE),
        Field("frequency", "At frequency", hint="e.g. 915M", only=("level_at",)),
        Field("bandwidth", "Channel bandwidth", hint="e.g. 1M", only=("channel_power",)),
        Field("channel_center", "Channel centre", hint="blank = span centre", only=("channel_power",)),
        Field("percent", "Power percentage", hint="99", only=("obw",)),
        Field("fundamental", "Fundamental", hint="e.g. 1G", only=("harmonics",)),
        Field("count", "Harmonics", hint="5", only=("harmonics",)),
        Field("level", "Line level", hint="dBm", only=("limit_line",)),
        Field("upper", "Upper line (fail above)", "bool", only=("limit_line",)),
        Field("sweeps", "Sweeps", hint="1", only=tuple(m for m in MEASUREMENTS if m != "pulse")),
        Field("min", "Lower limit", hint="blank = none"),
        Field("max", "Upper limit", hint="blank = none"),
    ),
    "sweep": (
        Field("sweep.start", "Start", hint="e.g. 900M"), Field("sweep.stop", "Stop", hint="e.g. 1.1G"),
        Field("sweep.points", "Points", hint="11"), Field("sweep.level", "Level", hint="dBm"),
        Field("sweep.dwell", "Dwell", hint="50ms"), Field("sweep.span", "Analyzer span", hint="200k"),
        Field("sweep.rbw", "Analyzer RBW", hint="3k"),
        Field("min", "Lowest level", hint="dBm, blank = none"), Field("max", "Highest level", hint="dBm"),
        Field("flatness_db", "Flatness", hint="max spread, dB"),
    ),
    "wait": (Field("wait", "Time", hint="e.g. 200ms"),),
    "prompt": (Field("prompt", "Message"),),
    "rf": (Field("rf", "RF output", "choice", (("on", "On"), ("off", "Off"))),),
}


def kind_of(step: dict) -> str:
    for k in STEP_KINDS:
        if k in step:
            return k
    raise ValueError("unknown step")


def new_step(kind: str) -> dict:
    return copy.deepcopy(DEFAULTS[kind])


def fields_for(step: dict) -> list[Field]:
    kind = kind_of(step)
    fields = list(FIELDS[kind])
    if kind == "measure":
        m = step.get("measure")
        fields = [f for f in fields if not f.only or m in f.only]
    if kind == "generator":
        mode = get(step, "generator.pulse")
        if mode != "on":
            fields = [f for f in fields if not f.path.startswith("generator.pulse.")]
    return fields


# ---- reading and writing by path ------------------------------------------------------------

def get(step: dict, path: str) -> Any:
    """Value for a field (strings for text fields, "" when absent)."""
    if path == "generator.pulse":
        p = step.get("generator", {}).get("pulse")
        if p is None:
            return ""
        return "off" if p is False or (isinstance(p, dict) and p.get("enabled") is False) else "on"
    if path == "generator.rf":
        v = step.get("generator", {}).get("rf")
        return "" if v is None else ("on" if v else "off")
    if path == "rf":
        return "on" if step.get("rf") else "off"
    node: Any = step
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return ""
        node = node[part]
    if isinstance(node, bool):
        return node
    return "" if node is None else str(node)


def coerce(text: str) -> Any:
    """Plain numbers become numbers; anything with units stays a string."""
    t = text.strip()
    try:
        v = float(t)
    except ValueError:
        return t
    return int(v) if v.is_integer() and "." not in t and "e" not in t.lower() else v


def set_value(step: dict, path: str, value: Any) -> None:
    """Set a field; "" / None / False (for plain bools) removes the key."""
    if path == "generator.pulse":
        g = step.setdefault("generator", {})
        if value == "":
            g.pop("pulse", None)
        elif value == "off":
            g["pulse"] = False
        elif not isinstance(g.get("pulse"), dict):
            g["pulse"] = {"on": "10us", "period": "100us"}
        else:
            g["pulse"].pop("enabled", None)  # {"enabled": false} would keep it off
        return
    if path == "generator.rf":
        g = step.setdefault("generator", {})
        if value == "":
            g.pop("rf", None)
        else:
            g["rf"] = value == "on"
        return
    if path == "rf":
        step["rf"] = value == "on"
        return
    parts = path.split(".")
    node = step
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    key = parts[-1]
    if value is None or value == "" or (value is False and key not in ("upper",)):
        node.pop(key, None)
        return
    node[key] = coerce(value) if isinstance(value, str) and key not in ("prompt", "name", "measure",
                                                                        "metric", "detector") else value


# ---- summaries -----------------------------------------------------------------------------

def _limits(step: dict) -> str:
    lo, hi = step.get("min"), step.get("max")
    if lo is None and hi is None:
        return ""
    return f"  [{'' if lo is None else lo} … {'' if hi is None else hi}]"


def summary(step: dict) -> str:
    kind = kind_of(step)
    name = step.get("name")
    if kind == "generator":
        g = step["generator"]
        parts = [str(g[k]) for k in ("frequency",) if k in g]
        if "level" in g:
            parts.append(f"{g['level']} dBm")
        if g.get("cw"):
            parts.append("CW")
        if "waveform" in g:
            parts.append(str(g["waveform"].get("kind", "waveform")))
        p = g.get("pulse")
        if isinstance(p, dict) and p.get("enabled") is not False:
            parts.append(f"pulse {p.get('on')}/{p.get('period')}")
        elif p is False:
            parts.append("pulse off")
        if "rf" in g:
            parts.append("RF on" if g["rf"] else "RF off")
        text = "Generator · " + (", ".join(parts) or "no change")
    elif kind == "analyzer":
        a = step["analyzer"]
        text = "Analyzer · " + (", ".join(f"{k} {v}" for k, v in a.items()) or "no change")
    elif kind == "measure":
        title = MEASURE_TITLES.get(step["measure"], step["measure"])
        if step["measure"] == "pulse":
            title += f" ({step.get('metric', 'duty_cycle').replace('_', ' ')})"
        text = f"Measure · {title}{_limits(step)}"
    elif kind == "sweep":
        sw = step["sweep"]
        extra = f"  [flatness ≤ {step['flatness_db']} dB]" if "flatness_db" in step else _limits(step)
        text = f"Sweep · {sw.get('start')} → {sw.get('stop')}, {sw.get('points', 11)} points{extra}"
    elif kind == "wait":
        text = f"Wait {step['wait']}"
    elif kind == "prompt":
        text = f"Operator · {step['prompt']}"
    else:
        text = "RF on" if step["rf"] else "RF off"
    return f"{name} — {text}" if name else text
