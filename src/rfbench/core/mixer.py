"""Mixer mode: two generators and an external mixer acting as one generator at RF.

::

    IF generator (e.g. VSG60A, modulated) ──► mixer IF port
    LO generator (e.g. Vaunix BLX, CW)    ──► mixer LO port  ──► RF = LO ± IF

* ``sideband="upper"``: RF = LO + IF. The RF spectrum is the IF spectrum shifted up.
* ``sideband="lower"``: RF = LO − IF. The spectrum is mirrored, so IQ waveforms are
  conjugated before playing and the RF signal comes out the right way round.
* ``tune="lo"`` keeps the IF fixed and moves the LO (the usual way: the IF filter stays put);
  ``tune="if"`` keeps the LO fixed and moves the IF generator.
* ``lo_multiplier`` for mixers with an internal LO doubler (×2) or harmonic mixers.
* ``conversion_loss`` (dB, positive = loss, per RF frequency) is added to the IF level so
  the level you set is the level at the RF port. Further loss to the DUT can go into the
  IF generator's own corrections.

The class duck-types :class:`~rfbench.core.controllers.GeneratorController` for test
sequences (``set_frequency``, ``set_level``, ``play``, ``cw``, ``set_pulse``, ``set_rf``).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from .corrections import Corrections
from .waveforms import Waveform, WaveformSpec, build


@dataclass
class MixerConfig:
    if_hz: float = 1.0e9
    #: LO frequency for tune="if" (at the mixer, i.e. after the multiplier).
    lo_hz: float = 10.0e9
    sideband: str = "upper"
    tune: str = "lo"
    lo_level_dbm: float = 10.0
    lo_multiplier: int = 1
    conversion_loss: Corrections = field(default_factory=lambda: Corrections(7.0))

    def to_dict(self) -> dict[str, Any]:
        return {"if_hz": self.if_hz, "lo_hz": self.lo_hz, "sideband": self.sideband, "tune": self.tune,
                "lo_level_dbm": self.lo_level_dbm, "lo_multiplier": self.lo_multiplier,
                "conversion_loss": self.conversion_loss.to_dict()}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "MixerConfig":
        return cls(float(d.get("if_hz", 1e9)), float(d.get("lo_hz", 10e9)), d.get("sideband", "upper"),
                   d.get("tune", "lo"), float(d.get("lo_level_dbm", 10.0)), int(d.get("lo_multiplier", 1)),
                   Corrections.from_dict(d.get("conversion_loss")) if d.get("conversion_loss") else Corrections(7.0))


@dataclass(frozen=True)
class MixerPlan:
    rf_hz: float
    if_hz: float
    #: At the mixer (after the multiplier).
    lo_hz: float
    #: What the LO generator is set to (lo_hz / multiplier).
    lo_set_hz: float
    #: The other sideband, which the RF filter has to remove.
    image_hz: float
    inverted: bool

    def describe(self) -> str:
        return (f"LO {self.lo_hz / 1e9:.6f} GHz · IF {self.if_hz / 1e6:.3f} MHz · image "
                f"{self.image_hz / 1e9:.6f} GHz{' · spectrum mirrored' if self.inverted else ''}")


def plan(cfg: MixerConfig, rf_hz: float) -> MixerPlan:
    """Frequencies for an RF output frequency. Raises ValueError if the plan is impossible."""
    if cfg.sideband not in ("upper", "lower") or cfg.tune not in ("lo", "if"):
        raise ValueError("sideband must be upper/lower and tune lo/if")
    if cfg.lo_multiplier < 1:
        raise ValueError("the LO multiplier must be 1 or more")
    upper = cfg.sideband == "upper"
    if cfg.tune == "lo":
        if_hz = cfg.if_hz
        lo = rf_hz - if_hz if upper else rf_hz + if_hz
    else:
        lo = cfg.lo_hz
        if_hz = rf_hz - lo if upper else lo - rf_hz
    if if_hz <= 0:
        side = "above" if upper else "below"
        raise ValueError(f"RF {rf_hz / 1e9:.6g} GHz is not {side} the LO ({lo / 1e9:.6g} GHz) for this sideband")
    if lo <= 0:
        raise ValueError("the LO frequency would be negative: use the other sideband or a lower IF")
    image = lo - if_hz if upper else lo + if_hz
    return MixerPlan(rf_hz, if_hz, lo, lo / cfg.lo_multiplier, image, not upper)


def mirror(waveform: Waveform) -> Waveform:
    """Conjugated waveform (mirrored spectrum) for a lower-sideband mixer."""
    return replace(waveform, iq=np.conj(waveform.iq).astype(np.complex64), name=f"{waveform.name} (mirrored)",
                   symbols=None if waveform.symbols is None else np.conj(waveform.symbols))


class _StateView:
    """A GeneratorState-like view at RF, for code that reads ``driver.state``."""

    def __init__(self, up: "Upconverter"):
        self._up = up

    @property
    def state(self):
        up = self._up
        src = up.pulse_gen.driver.state
        return replace(up.if_gen.driver.state, frequency_hz=up.rf_hz, level_dbm=up.rf_level_dbm,
                       rf_on=up.if_gen.driver.state.rf_on and up.lo_gen.driver.state.rf_on,
                       pulse_enabled=src.pulse_enabled, pulse_on_s=src.pulse_on_s,
                       pulse_period_s=src.pulse_period_s, pulse_source=src.pulse_source)


class Upconverter:
    def __init__(self, if_gen, lo_gen, config: MixerConfig | None = None):
        if if_gen is lo_gen:
            raise ValueError("the IF and LO generators must be different instruments")
        self.if_gen = if_gen
        self.lo_gen = lo_gen
        self.config = config or MixerConfig()
        self.rf_hz = 0.0
        self.rf_level_dbm = -30.0
        self.plan: MixerPlan | None = None
        self.waveform: Waveform | None = None
        self.driver = _StateView(self)

    @property
    def title(self) -> str:
        return f"Mixer ({self.if_gen.title} IF + {self.lo_gen.title} LO)"

    @property
    def address(self) -> str:
        return f"mixer:{self.if_gen.address}+{self.lo_gen.address}"

    @property
    def pulse_gen(self):
        """Pulse with the LO's hardware modulator when it has one (fast edges), else gate the IF."""
        return self.lo_gen if self.lo_gen.capabilities.has_hw_pulse else self.if_gen

    def _check(self, p: MixerPlan) -> None:
        for gen, f, what in ((self.if_gen, p.if_hz, "IF"), (self.lo_gen, p.lo_set_hz, "LO")):
            c = gen.capabilities
            if not c.min_freq_hz <= f <= c.max_freq_hz:
                raise ValueError(f"{what} {f / 1e9:.6g} GHz is outside {gen.title} "
                                 f"({c.min_freq_hz / 1e9:.6g}–{c.max_freq_hz / 1e9:.6g} GHz)")

    def preview(self, rf_hz: float) -> MixerPlan:
        p = plan(self.config, rf_hz)
        self._check(p)
        return p

    # ---- generator API ----------------------------------------------------------------
    async def set_frequency(self, rf_hz: float) -> float:
        p = self.preview(rf_hz)
        was_inverted = self.plan.inverted if self.plan else p.inverted
        await self.lo_gen.set_frequency(p.lo_set_hz)
        await self.lo_gen.set_level(self.config.lo_level_dbm)
        await self.if_gen.set_frequency(p.if_hz)
        self.plan, self.rf_hz = p, rf_hz
        if self.waveform is not None and was_inverted != p.inverted:
            await self.play(self.waveform)  # sideband flipped: re-mirror
        await self.set_level(self.rf_level_dbm)
        return rf_hz

    async def set_level(self, rf_dbm: float, reference: str | None = None) -> float:
        self.rf_level_dbm = rf_dbm
        loss = self.config.conversion_loss.at(self.rf_hz or self.config.if_hz)
        got = await self.if_gen.set_level(rf_dbm + loss, reference)
        return got - loss

    async def play(self, waveform: Waveform | WaveformSpec) -> Waveform:
        if isinstance(waveform, WaveformSpec):
            waveform = build(waveform)
        self.waveform = waveform
        inverted = self.plan.inverted if self.plan else self.config.sideband == "lower"
        await self.if_gen.play(mirror(waveform) if inverted else waveform)
        return waveform

    async def cw(self) -> None:
        self.waveform = None
        await self.if_gen.cw()

    async def set_pulse(self, on_time_s: float, period_s: float, enabled: bool = True) -> None:
        await self.pulse_gen.set_pulse(on_time_s, period_s, enabled)

    async def set_rf(self, on: bool) -> None:
        # LO first on, last off: the mixer never sees IF drive without its LO.
        if on:
            await self.lo_gen.set_rf(True)
            await self.if_gen.set_rf(True)
        else:
            await self.if_gen.set_rf(False)
            await self.lo_gen.set_rf(False)

    def state(self) -> dict[str, Any]:
        return {"rf_hz": self.rf_hz, "rf_level_dbm": self.rf_level_dbm, "config": self.config.to_dict(),
                "plan": None if self.plan is None else self.plan.__dict__, "if": self.if_gen.state(),
                "lo": self.lo_gen.state()}
