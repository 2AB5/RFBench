"""vaunix: function resolution against the real export tables, unit conversions, and
(optionally) the real vendor library in its test mode.

Set VAUNIX_TEST_LIB to a built liblmshid.so / vnx_fmsynth64.dll to run the library tests.
"""

import os
from pathlib import Path

import pytest

from vaunix import LMS, SequenceStep, VaunixError
from vaunix import _binding as b
from vaunix import device as dev

DATA = Path(__file__).parent / "data"
VARIANTS = {"windows_usb": b.Transport.USB, "linux_usb": b.Transport.USB,
            "windows_eth": b.Transport.ETHERNET, "linux_eth": b.Transport.ETHERNET}
ETH_ONLY = {"add_device", "remove_device", "check_ready", "ip_address", "ip_mode", "netmask", "gateway"}
USB_ONLY_OPTIONAL = {"has_chirp", "set_chirp_mode", "set_chirp_length", "set_chirp_repeat", "get_chirp_length",
                     "get_chirp_repeat", "set_sweep_time"}


@pytest.mark.parametrize("variant", VARIANTS)
def test_every_operation_resolves(variant):
    exports = set((DATA / f"vaunix_{variant}_exports.txt").read_text().split())
    transport = VARIANTS[variant]
    for name, op in b.OPS.items():
        found = [n for n in op.names if n in exports]
        if transport == b.Transport.USB and name in ETH_ONLY:
            continue
        if op.optional and not found:
            continue
        assert found, f"{variant}: no function for {name} ({op.names})"
    if transport == b.Transport.USB:
        # USB must use the unsigned 10 Hz "Ex" functions, not the signed plain ones.
        for op in ("set_frequency", "get_frequency", "min_freq", "max_freq", "set_start_freq"):
            assert b.OPS[op].names[0].endswith("Ex") and b.OPS[op].names[0] in exports
    else:
        assert "fnLMS_AddLMSDevice" in exports


def test_power_level_is_absolute_on_windows():
    # Windows GetPowerLevel is relative to max; GetAbsPowerLevel must come first.
    assert b.OPS["get_power"].names[0] == "fnLMS_GetAbsPowerLevel"
    assert "fnLMS_GetAbsPowerLevel" in (DATA / "vaunix_windows_usb_exports.txt").read_text()


def test_unit_conversions():
    assert dev._f10(40e9) == 4_000_000_000
    assert dev._f10(5.5e9) == 550_000_000
    with pytest.raises(ValueError):
        dev._f10(43e9)  # does not fit the Ex range
    assert dev._p4(-7.5) == -30
    assert dev._p4(-12.3) == -50  # 0.5 dB hardware resolution: -12.5 dBm
    assert dev._p4(5) == 20
    assert dev._ms(0.005, dev.MIN_DWELL_S) == 10


def test_pulse_settings_maths():
    p = dev.PulseSettings(10e-6, 100e-6, True)
    assert p.duty_cycle == pytest.approx(0.1) and p.prf_hz == pytest.approx(10e3)
    assert p.off_time_s == pytest.approx(90e-6)


def test_missing_library_message(tmp_path, monkeypatch):
    monkeypatch.setenv(b.LIB_DIR_ENV, str(tmp_path))
    with pytest.raises(b.LibraryNotFound) as e:
        b.Library(b.Transport.USB, path=str(tmp_path / "nope.so"))
    assert b.LIB_DIR_ENV in str(e.value)


REAL = os.environ.get("VAUNIX_TEST_LIB")
real = pytest.mark.skipif(not REAL, reason="set VAUNIX_TEST_LIB to a built Vaunix USB library")


@real
def test_real_library_test_mode():
    lib = dev.get_library(b.Transport.USB, REAL)
    lib.set_test_mode(True)
    devices = LMS.list_usb(REAL)
    assert {d.model for d in devices} >= {"LMS-103", "LMS-123"}
    with LMS.open_usb(200123, path=REAL, test_mode=True) as sg:
        assert sg.info.model == "LMS-123" and sg.info.max_frequency_hz == pytest.approx(12e9)
        sg.frequency_hz = 9.5e9
        assert sg.frequency_hz == pytest.approx(9.5e9)
        sg.power_dbm = -12.3
        assert sg.power_dbm == pytest.approx(-12.5)
        p = sg.set_pulse(20e-6, 200e-6)
        assert p.enabled and p.duty_cycle == pytest.approx(0.1, rel=1e-3)
        sg.pulse_off()
        assert not sg.pulse().enabled
        sg.rf_on = True
        assert sg.rf_on and sg.status().pll_locked
        sg.configure_sweep(8.5e9, 9.5e9, 100e6, dwell_s=0.02, repeat=True)
        assert not sg.info.stepped_sweep  # LMS-123: continuous sweep, no sequences
        with pytest.raises(VaunixError, match="BLX only"):
            sg.load_sequence([SequenceStep(9e9, -10), (10e9, None)], dwell_s=0.05)
        with pytest.raises(VaunixError) as e:
            sg.frequency_hz = 3e9
        assert e.value.name == "BAD_PARAMETER"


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
