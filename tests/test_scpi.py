"""SCPI transport, the SCPI signal generator and the VNA dialects, against a fake instrument on TCP."""

import time

import numpy as np
import pytest

from rfbench.core import GeneratorController
from rfbench.core.controllers import VnaController
from rfbench.core.corrections import CorrectionTable
from rfbench.instruments import create
from rfbench.instruments.base import InstrumentError
from rfbench.instruments.scpi import ScpiSession, open_transport, target_of
from rfbench.instruments.vna import SimVna, SParams, VnaSettings, dialect_for

from scpi_fake import FakeScpi


@pytest.fixture
def fake():
    servers = []

    def make(idn, kind="sg"):
        f = FakeScpi(idn, kind)
        servers.append(f)
        return f

    yield make
    for f in servers:
        f.close()


def test_session_query_errors_and_blocks(fake):
    f = fake("Keysight Technologies,N5183B,MY123,B.01")
    s = ScpiSession.open(f.target)
    assert s.idn()["model"] == "N5183B"
    assert s.query_float("FREQ?") == 1e9
    f.errors.append('-222,"Data out of range"')
    with pytest.raises(InstrumentError, match="Data out of range"):
        s.check("set")
    assert s.errors() == []
    np.testing.assert_array_equal(s.query_values("BLOCK?", binary="<f8"), np.arange(5.0))
    assert s.query("*IDN?").startswith("Keysight")  # stream still in step after a block
    s.close()


def test_open_transport_targets():
    from rfbench.instruments.base import DeviceAddress
    assert target_of(DeviceAddress.parse("vna@10.0.0.5:5025/znx")) == "10.0.0.5:5025"
    assert target_of(DeviceAddress.parse("scpi-sg:USB0::0x0957::0x1F01::MY1::INSTR")) == "USB0::0x0957::0x1F01::MY1::INSTR"
    with pytest.raises(ValueError):
        target_of(DeviceAddress.parse("vna"))
    with pytest.raises(InstrumentError, match="cannot reach"):
        open_transport("127.0.0.1:1", timeout_s=1)


async def test_scpi_generator_keysight(fake):
    f = fake("Keysight Technologies,N5183B,MY123,B.01")
    sg = GeneratorController.from_address(f"scpi-sg@{f.target}")
    async with sg:
        c = sg.capabilities
        assert (c.min_freq_hz, c.max_freq_hz, c.max_level_dbm) == (1e5, 20e9, 25.0) and c.has_hw_pulse
        assert sg.info.extra["dialect"] == "keysight" and f.state["OUTP"] == 0
        assert await sg.set_frequency(2.4e9) == 2.4e9
        await sg.set_level(-15)
        await sg.set_rf(True)
        assert f.state["FREQ"] == 2.4e9 and f.state["POW"] == -15 and f.state["OUTP"] == 1
        await sg.set_pulse(2e-6, 20e-6)
        assert f.state["PULM:INT:PWID"] == 2e-6 and "PULM:STAT ON" in f.log
        assert sg.driver.state.pulse_enabled
    for _ in range(100):  # "OUTP OFF" is the last write before the socket closes
        if f.state["OUTP"] == 0:
            break
        time.sleep(0.01)
    assert f.state["OUTP"] == 0  # RF off on close


async def test_scpi_generator_rs_and_no_pulse_option(fake):
    f = fake("Rohde&Schwarz,SMB100A,1406.6000k03/123,3.1")
    async with GeneratorController.from_address(f"scpi-sg@{f.target}") as sg:
        await sg.set_pulse(1e-6, 1e-5)
        assert f.state["PULM:WIDT"] == 1e-6 and sg.info.extra["dialect"] == "rs"
    f2 = fake("Keysight Technologies,N5171B,MY9,B.01", kind="sg-nopulse")
    async with GeneratorController.from_address(f"scpi-sg@{f2.target}") as sg:
        assert not sg.capabilities.has_hw_pulse
        with pytest.raises(InstrumentError, match="cannot pulse"):
            await sg.set_pulse(1e-6, 1e-5)


@pytest.mark.parametrize("idn,dialect,hint", [
    ("Keysight Technologies,E5071C,MY46,B.13", "ena", ""),
    ("CMT,S5048,20123,21.1", "ena", ""),
    ("Keysight Technologies,N5222B,MY55,A.15", "pna", ""),
    ("Rohde-Schwarz,ZNB8-4Port,1311.6010k44/1,3.45", "znx", ""),
    ("LibreVNA,LibreVNA-GUI,206830535532,1.5.0", "librevna", ""),
    ("Harogic,VNB-60,335B37863435,1.6.5", "harogic", ""),
    ("Some Vendor,VNA9,1,1", "znx", "/znx"),
])
async def test_vna_dialects(fake, idn, dialect, hint):
    f = fake(idn, kind="vna")
    vna = VnaController.from_address(f"vna@{f.target}{hint}")
    async with vna:
        assert vna.info.extra["dialect"] == dialect
        if dialect == "harogic":  # limits read from DEV:INF:LIM:*?
            c = vna.capabilities
            assert (c.min_freq_hz, c.max_freq_hz, c.max_points, c.max_ifbw_hz) == (9e3, 6.4e9, 2048, 75e3)
        st = await vna.configure(VnaSettings(800e6, 1.2e9, 101, 1e3, -10, ("S11", "S21")))
        assert st.points == 101
        sp = await vna.measure()
        assert len(sp.freqs_hz) == 101 and sp.freqs_hz[0] == pytest.approx(800e6)
        truth = SimVna.model(sp.freqs_hz)
        np.testing.assert_allclose(sp.data["S21"], truth["S21"], rtol=1e-6, atol=1e-9)
        np.testing.assert_allclose(sp.data["S11"], truth["S11"], rtol=1e-6, atol=1e-9)
        assert sp.db("S21").max() == pytest.approx(-1.5, abs=0.2)  # filter passband


def test_dialect_detection():
    assert dialect_for("Keysight Technologies", "E5080B") == "pna"
    assert dialect_for("Agilent Technologies", "E5061B") == "ena"
    assert dialect_for("Siglent Technologies", "SNA5084A") == "ena"


async def test_sim_vna_and_touchstone_to_corrections(tmp_path):
    vna = VnaController.from_address("sim-vna")
    async with vna:
        await vna.configure(VnaSettings(500e6, 1.5e9, 201, 100, 0, ("S11", "S21", "S12", "S22")))
        sp = await vna.measure()
    path = sp.save_touchstone(tmp_path / "filter")
    assert path.suffix == ".s2p"
    table = CorrectionTable.load(path)  # straight into the loss corrections
    i = int(np.argmin(abs(sp.freqs_hz - 1e9)))
    assert table.loss_db(1e9) == pytest.approx(-sp.db("S21")[i], abs=0.05)
    one = SParams(sp.freqs_hz, {"S11": sp.data["S11"]}).save_touchstone(tmp_path / "ant")
    assert one.suffix == ".s1p" and one.read_text().count("\n") > 200
    assert sp.vswr("S11").min() >= 1.0 and np.all(np.isfinite(sp.group_delay_s("S21")))


def test_registry_creates_new_drivers():
    assert type(create("sim-vna")).__name__ == "SimVna"
    assert type(create("vna@1.2.3.4")).__name__ == "ScpiVna"
    assert type(create("scpi@1.2.3.4")).__name__ == "ScpiGenerator"


def test_late_reply_after_timeout_is_not_taken_for_the_next_answer():
    import socket
    import threading
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def client(conn):
        buf = b""
        with conn:
            while True:
                try:
                    data = conn.recv(1024)
                except OSError:
                    return
                if not data:
                    return
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    cmd = line.decode().strip()
                    try:
                        if cmd == "*TST?":
                            time.sleep(0.6)  # answers after the client gave up
                            conn.sendall(b"0\n")
                        elif cmd == "*IDN?":
                            conn.sendall(b"Vendor,Model,1,1\n")
                        elif cmd == "BLK0?":
                            conn.sendall(b"#0\x80\xff\x00abc\n")
                    except OSError:
                        return

    def serve():  # like an instrument: accepts a new connection whenever one comes
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=client, args=(conn,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    s = ScpiSession.open(f"127.0.0.1:{srv.getsockname()[1]}", timeout_s=0.3)
    with pytest.raises(InstrumentError, match="no answer"):
        s.query("*TST?")
    assert s.query("*IDN?") == "Vendor,Model,1,1"  # not the late "0"
    assert s.try_query("*TST?", timeout_s=0.2) is None
    assert s.query("*IDN?").startswith("Vendor")
    assert s.query_block("BLK0?") == b"\x80\xff\x00abc"  # #0 block with high bytes
    s.close()
    srv.close()
