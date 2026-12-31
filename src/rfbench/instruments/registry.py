"""Find instruments and create drivers from addresses."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ..sdk import SdkError, SdkNotFoundError
from .base import DeviceAddress, DeviceInfo, SignalGenerator, SpectrumAnalyzer
from .scpi_sg import ScpiGenerator
from .vna import ScpiVna, SimVna, VectorNetworkAnalyzer
from .bb60 import BB60Analyzer
from .harogic import HarogicAnalyzer
from .harogic_sg import HarogicGenerator
from .sim import SimAnalyzer, SimBlxGenerator, SimGenerator
from .sm import SMAnalyzer
from .vaunix import VaunixGenerator
from .vsg60 import VSG60Generator

log = logging.getLogger(__name__)

DRIVERS: dict[str, type[SpectrumAnalyzer] | type[SignalGenerator] | type[VectorNetworkAnalyzer]] = {
    "bb60": BB60Analyzer,
    "sm": SMAnalyzer,
    "harogic": HarogicAnalyzer,
    "vsg60": VSG60Generator,
    "harogic-sg": HarogicGenerator,
    "sim-analyzer": SimAnalyzer,
    "vaunix": VaunixGenerator,
    "sim-generator": SimGenerator,
    "sim-blx": SimBlxGenerator,
    "scpi-sg": ScpiGenerator,
    "vna": ScpiVna,
    "sim-vna": SimVna,
}

HARDWARE_DRIVERS = ("bb60", "sm", "harogic", "vsg60", "harogic-sg", "vaunix")
SIM_DRIVERS = ("sim-analyzer", "sim-generator", "sim-blx", "sim-vna")


@dataclass
class DiscoveryResult:
    devices: list[DeviceInfo] = field(default_factory=list)
    #: driver name -> problem (e.g. DLL not found); shown in the device dialog.
    problems: dict[str, str] = field(default_factory=dict)


def discover(include_sim: bool = True, drivers: tuple[str, ...] | None = None) -> DiscoveryResult:
    """List connected USB instruments (blocking: can take a few seconds).

    Networked SM units are not discoverable; add them by IP address.
    """
    result = DiscoveryResult()
    names = drivers or (HARDWARE_DRIVERS + (SIM_DRIVERS if include_sim else ()))
    for name in names:
        cls = DRIVERS[name]
        try:
            result.devices.extend(cls.discover())
        except SdkNotFoundError as exc:
            result.problems[name] = str(exc)
        except SdkError as exc:
            result.problems[name] = str(exc)
        except Exception as exc:  # noqa: BLE001 - one bad driver must not break the scan
            log.exception("Discovery failed for %s", name)
            result.problems[name] = f"{type(exc).__name__}: {exc}"
    return result


def create(address: DeviceAddress | str) -> SpectrumAnalyzer | SignalGenerator | VectorNetworkAnalyzer:
    """Driver instance for ``address`` (not opened yet)."""
    if isinstance(address, str):
        address = DeviceAddress.parse(address)
    aliases = {"sim": "sim-analyzer", "bb60d": "bb60", "sm435": "sm", "sm435b": "sm", "vsg60a": "vsg60", "blx": "vaunix",
               "lms": "vaunix", "blx403": "vaunix", "htra": "harogic", "h2": "harogic-sg", "scpi": "scpi-sg", "sg": "scpi-sg"}
    driver = aliases.get(address.driver, address.driver)
    if driver == "sim-analyzer" and address.label in ("generator", "sg"):
        driver = "sim-generator"
    if driver == "remote":
        from ..remote.client import RemoteAnalyzer, RemoteGenerator, inner_is_analyzer
        if not address.host or not address.label:
            raise ValueError("remote address must look like remote@HOST[:PORT]/INSTRUMENT")
        return (RemoteAnalyzer if inner_is_analyzer(address.label) else RemoteGenerator)(address)
    try:
        cls = DRIVERS[driver]
    except KeyError:
        raise ValueError(f"Unknown instrument driver '{address.driver}'. Known: {', '.join(DRIVERS)}") from None
    if address.driver != driver:
        label = None if address.label in ("analyzer", "generator", "sa", "sg") else address.label
        address = DeviceAddress(driver, address.serial, address.host, address.port, label)
    return cls(address)
