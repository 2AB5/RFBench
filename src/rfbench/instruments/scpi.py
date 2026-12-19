"""SCPI over LAN (raw socket) or VISA, for instruments that come without an SDK.

Transports:

* **Raw socket** (built in): ``host[:port]``, port 5025 by default (Keysight, R&S, Copper
  Mountain, Siglent, Rigol ... ; LibreVNA uses 19542). Commands end with ``\\n``.
* **VISA** (needs ``pip install pyvisa pyvisa-py``, or NI-VISA / Keysight IO Libraries):
  any VISA resource string, e.g. ``USB0::0x0957::0x1F01::MY123::INSTR``,
  ``TCPIP0::192.168.1.20::inst0::INSTR``, ``GPIB0::19::INSTR``, ``ASRL3::INSTR``.

Binary transfers use IEEE 488.2 definite-length blocks (``#<n><len><data>``).
"""

from __future__ import annotations

import logging
import socket
import threading
from typing import Protocol

import numpy as np

from .base import InstrumentError

log = logging.getLogger(__name__)

DEFAULT_PORT = 5025


class Transport(Protocol):
    def write(self, text: str) -> None: ...
    def read_line(self) -> str: ...
    def read_block(self) -> bytes: ...
    def close(self) -> None: ...
    timeout_s: float


class SocketTransport:
    """Raw SCPI socket (``\\n`` terminated)."""

    def __init__(self, host: str, port: int = DEFAULT_PORT, timeout_s: float = 10.0):
        self.host, self.port = host, port
        self._timeout_s = timeout_s
        self._buf = bytearray()
        #: Set when a read timed out: a late reply may still arrive and must never be taken as
        #: the answer to the next query, so the next command goes over a fresh connection.
        self._stale = False
        self.sock = self._connect()

    def _connect(self) -> socket.socket:
        try:
            sock = socket.create_connection((self.host, self.port), timeout=min(self._timeout_s, 5.0))
        except OSError as exc:
            raise InstrumentError(f"cannot reach {self.host}:{self.port}: {exc}") from exc
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(self._timeout_s)
        return sock

    def reconnect(self) -> None:
        """New TCP connection: whatever the instrument still sends goes to the old one."""
        try:
            self.sock.close()
        except OSError:
            pass
        self._buf.clear()
        self._stale = False
        self.sock = self._connect()
        log.info("SCPI %s:%s: reconnected after a timeout", self.host, self.port)

    @property
    def timeout_s(self) -> float:
        return self._timeout_s

    @timeout_s.setter
    def timeout_s(self, value: float) -> None:
        self._timeout_s = value
        self.sock.settimeout(value)

    def write(self, text: str) -> None:
        if self._stale:
            self.reconnect()
        try:
            self.sock.sendall(text.encode("ascii", "replace") + b"\n")
        except OSError as exc:
            raise InstrumentError(f"write to {self.host} failed: {exc}", transient=True) from exc

    def _fill(self) -> None:
        try:
            chunk = self.sock.recv(1 << 16)
        except socket.timeout:
            self._stale = True
            raise InstrumentError(f"{self.host}: no answer within {self._timeout_s:g} s", transient=True) from None
        except OSError as exc:
            raise InstrumentError(f"read from {self.host} failed: {exc}", transient=True) from exc
        if not chunk:
            raise InstrumentError(f"{self.host} closed the connection")
        self._buf += chunk

    def _take(self, n: int) -> bytes:
        while len(self._buf) < n:
            self._fill()
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def read_line(self) -> str:
        while b"\n" not in self._buf:
            self._fill()
        i = self._buf.index(b"\n")
        line = bytes(self._buf[:i])
        del self._buf[:i + 1]
        return line.decode("ascii", "replace").rstrip("\r")

    def read_block(self) -> bytes:
        while True:  # skip whitespace before the block header
            first = self._take(1)
            if first not in b" \r\n":
                break
        if first != b"#":
            raise InstrumentError(f"expected a binary block, got {first + bytes(self._buf[:20])!r}")
        ndig = int(self._take(1))
        if ndig == 0:  # indefinite length: until the newline (IEEE 488.2 #0 blocks end with it)
            while b"\n" not in self._buf:
                self._fill()
            i = self._buf.index(b"\n")
            data = bytes(self._buf[:i])
            del self._buf[:i + 1]
            return data
        length = int(self._take(ndig))
        data = self._take(length)
        if not self._buf:  # the terminator may still be on its way
            self.sock.settimeout(0.05)
            try:
                self._fill()
            except InstrumentError:
                pass
            finally:
                self.sock.settimeout(self._timeout_s)
        if self._buf[:1] == b"\n":
            del self._buf[:1]
        return data

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class VisaTransport:
    """Any VISA resource through pyvisa (NI-VISA, Keysight VISA or the pure-Python pyvisa-py)."""

    def __init__(self, resource: str, timeout_s: float = 10.0):
        try:
            import pyvisa
        except ImportError:
            raise InstrumentError("VISA addresses need pyvisa: pip install pyvisa pyvisa-py "
                                  "(or use host:port for a LAN instrument)") from None
        try:
            try:
                rm = pyvisa.ResourceManager()
            except (OSError, ValueError):
                rm = pyvisa.ResourceManager("@py")  # no system VISA: pure-Python backend
            self.inst = rm.open_resource(resource)
        except Exception as exc:  # noqa: BLE001 - pyvisa raises many types
            raise InstrumentError(f"cannot open {resource}: {exc}") from exc
        self.inst.read_termination = "\n"
        self.inst.write_termination = "\n"
        self.timeout_s = timeout_s

    @property
    def timeout_s(self) -> float:
        return self.inst.timeout / 1000.0

    @timeout_s.setter
    def timeout_s(self, value: float) -> None:
        self.inst.timeout = int(value * 1000)

    def write(self, text: str) -> None:
        try:
            self.inst.write(text)
        except Exception as exc:  # noqa: BLE001
            raise InstrumentError(f"VISA write failed: {exc}", transient=True) from exc

    def _failed(self, exc: Exception) -> InstrumentError:
        try:
            self.inst.clear()  # device clear: drops a late reply so the next query stays in step
        except Exception:  # noqa: BLE001
            pass
        return InstrumentError(f"VISA read failed: {exc}", transient=True)

    def read_line(self) -> str:
        try:
            return self.inst.read().rstrip("\r\n")
        except Exception as exc:  # noqa: BLE001
            raise self._failed(exc) from exc

    def read_block(self) -> bytes:
        try:
            raw = self.inst.read_raw()
        except Exception as exc:  # noqa: BLE001
            raise self._failed(exc) from exc
        raw = raw.lstrip()
        if raw[:1] != b"#":
            raise InstrumentError(f"expected a binary block, got {raw[:20]!r}")
        ndig = int(raw[1:2])
        if ndig == 0:
            return raw[2:].rstrip(b"\r\n")
        length = int(raw[2:2 + ndig])
        start = 2 + ndig
        data = raw[start:start + length]
        while len(data) < length:  # long blocks can arrive in several reads
            data += self.inst.read_raw()
        return data[:length]

    def close(self) -> None:
        try:
            self.inst.close()
        except Exception:  # noqa: BLE001
            pass


def open_transport(target: str, timeout_s: float = 10.0) -> Transport:
    """``host``, ``host:port`` or a VISA resource string (contains ``::``)."""
    target = target.strip()
    if "::" in target:
        return VisaTransport(target, timeout_s)
    host, _, port = target.rpartition(":") if target.count(":") == 1 else (target, "", "")
    return SocketTransport(host or target, int(port) if port else DEFAULT_PORT, timeout_s)


class ScpiSession:
    """Thread-safe SCPI conversation on one transport."""

    def __init__(self, transport: Transport):
        self.t = transport
        self._lock = threading.RLock()
        #: Optional callback(direction, text) for a console log: direction is ">" or "<".
        self.trace = None

    @classmethod
    def open(cls, target: str, timeout_s: float = 10.0) -> "ScpiSession":
        return cls(open_transport(target, timeout_s))

    def _log(self, direction: str, text: str) -> None:
        log.debug("SCPI %s %s", direction, text)
        if self.trace is not None:
            self.trace(direction, text)

    def write(self, command: str) -> None:
        with self._lock:
            self._log(">", command)
            self.t.write(command)

    def query(self, command: str) -> str:
        with self._lock:
            self._log(">", command)
            self.t.write(command)
            reply = self.t.read_line()
            self._log("<", reply)
            return reply

    def try_query(self, command: str, timeout_s: float = 2.0) -> str | None:
        """Query that may legitimately get no reply (e.g. probing for an option): None on timeout."""
        with self._lock:
            old = self.t.timeout_s
            self.t.timeout_s = timeout_s
            try:
                return self.query(command)
            except InstrumentError:
                return None
            finally:
                self.t.timeout_s = old

    def query_float(self, command: str) -> float:
        text = self.query(command)
        try:
            return float(text.split(",")[0])
        except ValueError:
            raise InstrumentError(f"{command}: expected a number, got {text!r}") from None

    def query_block(self, command: str) -> bytes:
        with self._lock:
            self._log(">", command)
            self.t.write(command)
            data = self.t.read_block()
            self._log("<", f"<{len(data)} bytes>")
            return data

    def query_values(self, command: str, binary: str | None = None) -> np.ndarray:
        """Numbers from an ASCII (comma separated) or binary (``binary`` = numpy dtype) reply."""
        if binary:
            return np.frombuffer(self.query_block(command), dtype=binary).astype(np.float64)
        text = self.query(command).strip().strip("[]")
        if not text:
            return np.zeros(0)
        try:
            return np.array([float(v) for v in text.replace(";", ",").split(",") if v.strip()])
        except ValueError:
            raise InstrumentError(f"{command}: unexpected reply {text[:60]!r}") from None

    def wait(self, timeout_s: float = 60.0) -> None:
        """Block until pending operations finish (``*OPC?``)."""
        with self._lock:
            old = self.t.timeout_s
            self.t.timeout_s = timeout_s
            try:
                self.query("*OPC?")
            finally:
                self.t.timeout_s = old

    def errors(self, max_count: int = 20) -> list[str]:
        """Drain the error queue (``SYST:ERR?``)."""
        out = []
        for _ in range(max_count):
            reply = self.query("SYST:ERR?")
            code = reply.split(",", 1)[0].strip().lstrip("+")
            if code in ("0", "") or reply.lower().startswith(("0,", "+0,", '"no error')):
                break
            out.append(reply)
        return out

    def check(self, context: str = "") -> None:
        errs = self.errors()
        if errs:
            raise InstrumentError(f"{context + ': ' if context else ''}instrument reported {'; '.join(errs)}")

    def idn(self) -> dict[str, str]:
        parts = [p.strip() for p in self.query("*IDN?").split(",")] + ["", "", "", ""]
        return {"vendor": parts[0], "model": parts[1], "serial": parts[2], "firmware": parts[3]}

    def close(self) -> None:
        self.t.close()


def target_of(address) -> str:
    """Transport target from a DeviceAddress: ``drv@host:port`` or ``drv:VISA::RESOURCE``."""
    if address.host:
        return f"{address.host}:{address.port}" if address.port else address.host
    if address.label and "::" in address.label:
        return address.label
    raise ValueError(f"{address}: give host[:port] (e.g. {address.driver}@192.168.1.20) or a VISA resource "
                     f"(e.g. {address.driver}:USB0::0x0957::0x1F01::MY123::INSTR)")

