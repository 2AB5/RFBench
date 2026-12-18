"""Client side of the remote protocol: instruments on another computer, used like local ones.

Address form: ``remote@HOST[:PORT]/INNER`` where INNER is the instrument's address on the
server, e.g. ``remote@labpi.local/bb60:12345`` or ``remote@192.168.1.40:52020/vaunix@192.168.100.10``.
Tokens are looked up per host (see :func:`get_token`).
"""

from __future__ import annotations

import itertools
import json
import os
import socket
import sys
import threading
from pathlib import Path
from typing import Any

import numpy as np

from ..instruments import registry
from ..instruments.base import (
    AnalyzerCapabilities, AnalyzerSettings, DeviceAddress, DeviceInfo, GeneratorCapabilities, InstrumentError,
    NotConnectedError, SignalGenerator, SpectrumAnalyzer, Trace,
)
from .protocol import DEFAULT_PORT, PROTOCOL_VERSION, RemoteError, dumps, loads

TOKEN_ENV = "RFBENCH_TOKEN"


def _config_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "RFBench"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "rfbench"


def _tokens_file() -> Path:
    return _config_dir() / "remotes.json"


def get_token(host: str, port: int = DEFAULT_PORT) -> str | None:
    env = os.environ.get(TOKEN_ENV)
    if env:
        return env
    try:
        data = json.loads(_tokens_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get(f"{host}:{port}") or data.get(host)


def save_token(host: str, port: int, token: str) -> None:
    path = _tokens_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[f"{host}:{port}"] = token
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


class Session:
    """One authenticated connection to a server. Thread-safe (one request at a time)."""

    def __init__(self, host: str, port: int = DEFAULT_PORT, token: str | None = None, timeout_s: float = 10.0):
        self.host, self.port = host, port
        token = token or get_token(host, port)
        if not token:
            raise InstrumentError(f"no access token for {host}:{port}. Run 'rfbench-server --show-token' on that "
                                  f"computer and add the bench in RF Bench (Add instrument → Remote bench).")
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        try:
            self._sock = socket.create_connection((host, port), timeout=timeout_s)
        except OSError as exc:
            raise InstrumentError(f"cannot reach RF Bench server at {host}:{port}: {exc}", transient=True) from exc
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._file = self._sock.makefile("rb")
        hello = self.request("hello", timeout_s=timeout_s, token=token, client="rfbench")
        if int(hello.get("protocol", 0)) != PROTOCOL_VERSION:
            raise InstrumentError(f"server protocol {hello.get('protocol')} does not match this app "
                                  f"({PROTOCOL_VERSION}); update RF Bench on both computers")
        self.server_info = hello

    def request(self, op: str, *, timeout_s: float = 30.0, **fields: Any) -> Any:
        with self._lock:
            rid = next(self._ids)
            try:
                self._sock.settimeout(timeout_s)
                self._sock.sendall(dumps({"id": rid, "op": op, **fields}))
                line = self._file.readline()
            except socket.timeout as exc:
                raise InstrumentError(f"{self.host}: no answer to {op} within {timeout_s:g} s", transient=True) from exc
            except OSError as exc:
                raise InstrumentError(f"{self.host}: connection lost ({exc})", transient=True) from exc
            if not line:
                raise InstrumentError(f"{self.host}: the server closed the connection", transient=True)
            reply = loads(line)
        if not reply.get("ok"):
            raise InstrumentError(f"{self.host}: {reply.get('error', 'error')}", transient=bool(reply.get("transient")))
        return reply.get("result")

    def close(self) -> None:
        try:
            self._file.close()
            self._sock.close()
        except OSError:
            pass


def discover(host: str, port: int = DEFAULT_PORT, token: str | None = None) -> dict:
    """Instruments attached to the server: {"devices": [DeviceInfo], "problems": {...}, "busy": [...]}."""
    s = Session(host, port, token)
    try:
        result = s.request("discover", timeout_s=60.0)
        result["server"] = s.server_info
        return result
    finally:
        s.close()


def remote_address(host: str, port: int, inner: DeviceAddress | str) -> DeviceAddress:
    return DeviceAddress("remote", host=host, port=port, label=str(inner))


def inner_is_analyzer(inner: str) -> bool:
    driver = registry.create(inner)
    return isinstance(driver, SpectrumAnalyzer)


class _RemoteMixin:
    address: DeviceAddress

    def _connect(self) -> dict:
        a = self.address
        if not a.host or not a.label:
            raise InstrumentError(f"bad remote address {a}; expected remote@HOST[:PORT]/INSTRUMENT")
        self._session = Session(a.host, a.port or DEFAULT_PORT)
        try:
            opened = self._session.request("open", timeout_s=120.0, address=a.label)
        except BaseException:
            self._session.close()
            self._session = None
            raise
        self._inst = opened["inst"]
        info: DeviceInfo = opened["info"]
        host = self._session.server_info.get("host", a.host)
        info.extra = dict(info.extra or {}, connection=f"{a.label} on {host}", remote_host=a.host)
        info.address = self.address
        return opened

    def _call(self, method: str, *args: Any, timeout_s: float = 60.0, **kwargs: Any) -> Any:
        if getattr(self, "_session", None) is None:
            raise NotConnectedError(f"{self.address} is not connected")
        return self._session.request("call", timeout_s=timeout_s, inst=self._inst, method=method, args=list(args),
                                     kwargs=kwargs)

    def _disconnect(self) -> None:
        s = getattr(self, "_session", None)
        if s is None:
            return
        try:
            s.request("close", timeout_s=20.0, inst=self._inst)
        except InstrumentError:
            pass
        finally:
            s.close()
            self._session = None


class RemoteAnalyzer(_RemoteMixin, SpectrumAnalyzer):
    driver_name = "remote"

    def __init__(self, address: DeviceAddress):
        super().__init__(address)
        self._session: Session | None = None
        self._caps = AnalyzerCapabilities(9e3, 6.4e9, 10.0, 1.0, 10e6)

    @property
    def is_open(self) -> bool:
        return self._session is not None

    @property
    def capabilities(self) -> AnalyzerCapabilities:
        return self._caps

    def open(self) -> DeviceInfo:
        if self._session is not None:
            return self.info  # type: ignore[return-value]
        opened = self._connect()
        self._caps = opened["capabilities"]
        if opened.get("settings") is not None:
            self.settings = opened["settings"]
        self.info = opened["info"]
        return self.info

    def close(self) -> None:
        self._disconnect()

    def configure(self, settings: AnalyzerSettings) -> AnalyzerSettings:
        self.settings = self._call("configure", settings)
        return self.settings

    def sweep(self) -> Trace:
        trace: Trace = self._call("sweep", timeout_s=90.0)
        trace.source = self.info.title if self.info else trace.source
        return trace

    def capture_iq(self, center_hz: float, sample_rate_hz: float, n_samples: int, **kwargs: Any):
        cap = self._call("capture_iq", center_hz, sample_rate_hz, n_samples, timeout_s=150.0, **kwargs)
        cap.source = self.info.title if self.info else cap.source
        return cap

    def abort(self) -> None:
        if self._session is not None:
            self._call("abort")

    def diagnostics(self) -> dict[str, float]:
        return self._call("diagnostics")


class RemoteGenerator(_RemoteMixin, SignalGenerator):
    driver_name = "remote"

    def __init__(self, address: DeviceAddress):
        super().__init__(address)
        self._session: Session | None = None
        self._caps = GeneratorCapabilities(10e6, 6e9, -120.0, 10.0)

    @property
    def is_open(self) -> bool:
        return self._session is not None

    @property
    def capabilities(self) -> GeneratorCapabilities:
        return self._caps

    def open(self) -> DeviceInfo:
        if self._session is not None:
            return self.info  # type: ignore[return-value]
        opened = self._connect()
        self._caps = opened["capabilities"]
        if opened.get("state") is not None:
            self.state = opened["state"]
        self.info = opened["info"]
        return self.info

    def close(self) -> None:
        self._disconnect()
        self.state.rf_on = False

    def _gcall(self, method: str, *args: Any, timeout_s: float = 60.0) -> Any:
        reply = self._call(method, *args, timeout_s=timeout_s)
        local = self.state
        self.state = reply["state"]
        if local.pulse_source == "iq":
            # IQ pulsing is done by this computer's controller; the server only sees a waveform.
            for name in ("pulse_enabled", "pulse_on_s", "pulse_period_s", "pulse_source"):
                setattr(self.state, name, getattr(local, name))
        return reply["result"]

    def set_frequency(self, hz: float) -> float:
        return self._gcall("set_frequency", float(hz))

    def set_level(self, dbm: float) -> float:
        return self._gcall("set_level", float(dbm))

    def set_rf_output(self, on: bool) -> None:
        self._gcall("set_rf_output", bool(on))

    def output_cw(self) -> None:
        self._gcall("output_cw")

    def play_iq(self, iq: np.ndarray, sample_rate_hz: float, name: str = "") -> None:
        self._gcall("play_iq", np.ascontiguousarray(iq, dtype=np.complex64), float(sample_rate_hz), name,
                    timeout_s=120.0)

    def stop(self) -> None:
        self._gcall("stop")

    def set_pulse(self, on_time_s: float, period_s: float, enabled: bool) -> None:
        self._gcall("set_pulse", float(on_time_s), float(period_s), bool(enabled))

    def run_hw_list(self, steps, dwell_s: float, repeat: bool) -> None:
        self._gcall("run_hw_list", [[float(f), None if lv is None else float(lv)] for f, lv in steps],
                    float(dwell_s), bool(repeat))

    def stop_hw_list(self) -> None:
        if self._session is not None:
            self._gcall("stop_hw_list")

    def diagnostics(self) -> dict[str, float]:
        return self._gcall("diagnostics")
