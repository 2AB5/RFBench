"""RF Bench's Vaunix driver. py-vaunix (the dependency) has its own tests for the bindings.

Set VAUNIX_TEST_LIB to a Vaunix USB library (liblmshid.so built from the Vaunix SDK, or
vnx_fmsynth64.dll) to run the driver against the library's test mode.
"""

import os
from pathlib import Path

import pytest

import vaunix
from rfbench.instruments import registry
from rfbench.instruments.vaunix import VaunixGenerator

REAL = os.environ.get("VAUNIX_TEST_LIB")
real = pytest.mark.skipif(not REAL, reason="set VAUNIX_TEST_LIB to a Vaunix USB library")


def test_dependency_and_registry():
    assert tuple(int(x) for x in vaunix.__version__.split(".")[:3]) >= (0, 1, 1)
    assert isinstance(registry.create("vaunix:test"), VaunixGenerator)


@real
async def test_rfbench_driver_with_real_library(monkeypatch):
    from rfbench.core import GeneratorController
    monkeypatch.setenv("RFBENCH_SDK_DIR", str(Path(REAL).parent))
    async with GeneratorController.from_address("vaunix:test") as sg:
        assert sg.info.vendor == "Vaunix" and sg.info.model.startswith("LMS")
        assert sg.driver.state.rf_on is False  # forced off on connect
        caps = sg.capabilities
        await sg.set_frequency((caps.min_freq_hz + caps.max_freq_hz) / 2)
        assert await sg.set_level(-7.3) == pytest.approx(-7.5)
        await sg.set_pulse(1e-6, 10e-6, True)
        assert sg.driver.state.pulse_enabled and sg.driver.state.duty_cycle == pytest.approx(0.1, rel=1e-3)
        await sg.set_rf(True)
        assert sg.driver.state.rf_on
