"""Wire format for the RF Bench remote protocol.

One JSON object per line over TCP. Requests::

    {"id": 7, "op": "call", "inst": "i1", "method": "sweep", "args": [], "kwargs": {}}

Responses::

    {"id": 7, "ok": true, "result": ...}
    {"id": 7, "ok": false, "error": "message", "transient": false}

NumPy arrays travel as ``{"__nd__": dtype, "shape": [...], "b64": ...}``; instrument
data classes (traces, settings, capabilities, state) as plain dicts with a ``__type__``.
"""

from __future__ import annotations

import base64
import json
from dataclasses import asdict, fields, is_dataclass
from enum import Enum
from typing import Any

import numpy as np

from ..instruments.base import (
    AnalyzerCapabilities, AnalyzerSettings, DeviceAddress, DeviceInfo, GeneratorCapabilities, GeneratorState,
    IQCapture, Kind, Trace,
)

PROTOCOL_VERSION = 1
DEFAULT_PORT = 52020
#: Largest message accepted (an 8 M-sample IQ waveform is ~85 MB in base64).
MAX_MESSAGE_BYTES = 160 * 1024 * 1024

_TYPES = {cls.__name__: cls for cls in (AnalyzerSettings, AnalyzerCapabilities, GeneratorCapabilities,
                                        GeneratorState, Trace, IQCapture)}


def encode(obj: Any) -> Any:
    if isinstance(obj, np.ndarray):
        arr = np.ascontiguousarray(obj)
        return {"__nd__": arr.dtype.str, "shape": list(arr.shape), "b64": base64.b64encode(arr.tobytes()).decode()}
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, DeviceAddress):
        return {"__type__": "DeviceAddress", "value": str(obj)}
    if isinstance(obj, DeviceInfo):
        d = obj.to_dict()
        d["__type__"] = "DeviceInfo"
        d["extra"] = encode(obj.extra)
        return d
    if is_dataclass(obj) and not isinstance(obj, type):
        d = {f.name: encode(getattr(obj, f.name)) for f in fields(obj)}
        d["__type__"] = type(obj).__name__
        return d
    if isinstance(obj, dict):
        return {str(k): encode(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [encode(v) for v in obj]
    return obj


def decode(obj: Any) -> Any:
    if isinstance(obj, list):
        return [decode(v) for v in obj]
    if not isinstance(obj, dict):
        return obj
    if "__nd__" in obj:
        arr = np.frombuffer(base64.b64decode(obj["b64"]), dtype=np.dtype(obj["__nd__"]))
        return arr.reshape(obj["shape"]).copy()
    kind = obj.get("__type__")
    if kind == "DeviceAddress":
        return DeviceAddress.parse(obj["value"])
    if kind == "DeviceInfo":
        return DeviceInfo(DeviceAddress.parse(obj["address"]), Kind(obj["kind"]), obj["vendor"], obj["model"],
                          obj.get("serial", ""), obj.get("firmware", ""), obj.get("api_version", ""),
                          decode(obj.get("extra", {})))
    if kind in _TYPES:
        cls = _TYPES[kind]
        values = {k: decode(v) for k, v in obj.items() if k != "__type__"}
        if cls is AnalyzerSettings:
            return AnalyzerSettings.from_dict(values)
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in values.items() if k in names})
    return {k: decode(v) for k, v in obj.items()}


def dumps(message: dict) -> bytes:
    return (json.dumps(encode(message), separators=(",", ":")) + "\n").encode()


def loads(line: bytes) -> dict:
    return decode(json.loads(line))


class RemoteError(RuntimeError):
    def __init__(self, message: str, transient: bool = False):
        super().__init__(message)
        self.transient = transient


__all__ = ["PROTOCOL_VERSION", "DEFAULT_PORT", "MAX_MESSAGE_BYTES", "encode", "decode", "dumps", "loads",
           "RemoteError", "asdict"]
