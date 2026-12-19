"""Save and restore the whole bench (instruments + settings) as JSON."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..instruments.base import AnalyzerSettings, DeviceAddress
from .corrections import Corrections
from .export import save_json
from .waveforms import WaveformSpec

SESSION_VERSION = 2


@dataclass
class AnalyzerEntry:
    address: DeviceAddress
    settings: AnalyzerSettings = field(default_factory=AnalyzerSettings)
    trace_mode: str = "clear_write"
    average_count: int = 10
    corrections: Corrections = field(default_factory=Corrections)
    #: Display, markers, measurement, limit line and Time-tab settings (GUI only).
    view: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"address": str(self.address), "settings": self.settings.to_dict(),
                "trace_mode": self.trace_mode, "average_count": self.average_count,
                "corrections": self.corrections.to_dict(), "view": self.view}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AnalyzerEntry":
        return cls(DeviceAddress.parse(d["address"]), AnalyzerSettings.from_dict(d.get("settings", {})),
                   d.get("trace_mode", "clear_write"), int(d.get("average_count", 10)),
                   Corrections.from_dict(d.get("corrections")), dict(d.get("view") or {}))


@dataclass
class GeneratorEntry:
    address: DeviceAddress
    frequency_hz: float = 1.0e9
    level_dbm: float = -30.0
    #: "peak" (|IQ| = 1 power, the instrument's native meaning) or "average".
    level_reference: str = "peak"
    #: None = CW.
    waveform: WaveformSpec | None = None
    #: Sweep panel settings (restored, never started automatically).
    sweep: dict[str, Any] | None = None
    #: {"on_s", "period_s", "enabled"}; None = not saved.
    pulse: dict[str, Any] | None = None
    corrections: Corrections = field(default_factory=Corrections)

    def to_dict(self) -> dict[str, Any]:
        return {"address": str(self.address), "frequency_hz": self.frequency_hz,
                "level_dbm": self.level_dbm, "level_reference": self.level_reference,
                "waveform": self.waveform.to_dict() if self.waveform else None, "sweep": self.sweep,
                "pulse": self.pulse, "corrections": self.corrections.to_dict()}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "GeneratorEntry":
        wf = d.get("waveform")
        return cls(DeviceAddress.parse(d["address"]), float(d.get("frequency_hz", 1e9)),
                   float(d.get("level_dbm", -30)), d.get("level_reference", "peak"),
                   WaveformSpec.from_dict(wf) if wf else None, d.get("sweep"), d.get("pulse"),
                   Corrections.from_dict(d.get("corrections")))


@dataclass
class Session:
    """Instruments and their settings. RF output state is deliberately not saved:
    loading a session never switches a generator on."""

    analyzers: list[AnalyzerEntry] = field(default_factory=list)
    generators: list[GeneratorEntry] = field(default_factory=list)
    notes: str = ""
    #: Mixer page: {"config", "rf_hz", "level_dbm", "if": address, "lo": address}; None = unused.
    mixer: dict[str, Any] | None = None
    #: VNAs: [{"address", "settings"}].
    vnas: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"version": SESSION_VERSION, "app": "rfbench", "notes": self.notes,
                "analyzers": [a.to_dict() for a in self.analyzers],
                "generators": [g.to_dict() for g in self.generators], "mixer": self.mixer, "vnas": self.vnas}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Session":
        version = int(d.get("version", 0))
        if version > SESSION_VERSION:
            raise ValueError(f"session file version {version} is newer than this app ({SESSION_VERSION})")
        return cls([AnalyzerEntry.from_dict(a) for a in d.get("analyzers", [])],
                   [GeneratorEntry.from_dict(g) for g in d.get("generators", [])], d.get("notes", ""),
                   d.get("mixer"), list(d.get("vnas") or []))

    def save(self, path: str | Path) -> Path:
        return save_json(self.to_dict(), path)

    @classmethod
    def load(cls, path: str | Path) -> "Session":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
