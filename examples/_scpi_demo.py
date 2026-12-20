"""A small emulated SCPI instrument for running the SCPI examples with --sim.

It listens on 127.0.0.1 (a free port) and answers like a signal generator and a
Keysight-ENA-style VNA (the VNA's device under test is a band-pass filter). Real
instruments answer the same commands; this only exists so the examples run anywhere.
"""

from __future__ import annotations

import socket
import threading

import numpy as np

from rfbench.instruments.vna import SimVna


class DemoInstrument:
    def __init__(self, idn: str):
        self.idn = idn
        self.values = {"FREQ": 1e9, "POW": -20.0, "OUTP": 0.0, "PULM:INT:PER": 1e-4, "PULM:INT:PWID": 1e-5}
        self.vna = {"start": 1e6, "stop": 3e9, "points": 201, "params": {}, "sel": "S11"}
        self.errors: list[str] = []
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self.srv.getsockname()[1]}"

    def close(self) -> None:
        self.srv.close()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _client(self, conn: socket.socket) -> None:
        buf = b""
        with conn:
            while True:
                try:
                    data = conn.recv(4096)
                except OSError:
                    return
                if not data:
                    return
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    replies = [r for r in (self._handle(c.strip()) for c in line.decode().split(";") if c.strip())
                               if r is not None]
                    if replies:
                        conn.sendall(b";".join(r if isinstance(r, bytes) else r.encode() for r in replies) + b"\n")

    def _freqs(self) -> np.ndarray:
        v = self.vna
        return np.linspace(v["start"], v["stop"], v["points"])

    def _handle(self, cmd: str):  # noqa: C901
        u = cmd.upper().lstrip(":")
        if u == "*IDN?":
            return self.idn
        if u == "*OPC?":
            return "1"
        if u == "*OPT?":
            return "UNU,1EA"
        if u == "SYST:ERR?":
            return self.errors.pop(0) if self.errors else '+0,"No error"'
        if u.startswith("*"):
            return None
        for key in self.values:
            if u == f"{key}? MIN":
                return {"FREQ": "100000", "POW": "-130"}.get(key, "1e-08")
            if u == f"{key}? MAX":
                return {"FREQ": "20000000000", "POW": "20"}.get(key, "10")
            if u == f"{key}?":
                return f"{self.values[key]:.10g}"
            if u.startswith(key + " "):
                arg = cmd.split()[1].upper()
                self.values[key] = {"ON": 1.0, "OFF": 0.0}.get(arg) if arg in ("ON", "OFF") else float(arg)
                return None
        if u.startswith(("PULM", "OUTP:MOD")):
            return None
        for prefix, field, conv in (("SENS1:FREQ:STAR ", "start", float), ("SENS1:FREQ:STOP ", "stop", float),
                                    ("SENS1:SWE:POIN ", "points", int)):
            if u.startswith(prefix):
                self.vna[field] = conv(float(cmd.split()[-1]))
                return None
        if u.startswith("CALC1:PAR") and ":DEF " in u:
            self.vna["params"][int(u.split(":PAR")[1].split(":")[0])] = u.split()[-1]
            return None
        if u.startswith("CALC1:PAR") and u.endswith(":SEL"):
            self.vna["sel"] = self.vna["params"][int(u.split(":PAR")[1].split(":")[0])]
            return None
        if u == "SENS1:FREQ:DATA?":
            return ",".join(f"{f:.3f}" for f in self._freqs())
        if u == "CALC1:DATA:SDAT?":
            z = SimVna.model(self._freqs())[self.vna["sel"]]
            pairs = np.empty(2 * len(z))
            pairs[0::2], pairs[1::2] = z.real, z.imag
            return ",".join(f"{x:.9e}" for x in pairs)
        if u == "DEMO:BLOCK?":  # a binary block, as many instruments send traces
            payload = np.linspace(-10, 10, 8).astype("<f4").tobytes()
            return f"#2{len(payload):02d}".encode() + payload
        if u.endswith("?"):
            self.errors.append('-113,"Undefined header"')
            return "0"  # real instruments send nothing; answering keeps the demo quick
        return None


def demo_generator() -> DemoInstrument:
    return DemoInstrument("Keysight Technologies,N5183B,DEMO0001,B.01.86")


def demo_vna() -> DemoInstrument:
    return DemoInstrument("Keysight Technologies,E5071C,DEMO0002,B.13.10")
