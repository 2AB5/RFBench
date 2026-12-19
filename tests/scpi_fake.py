"""A fake SCPI instrument on a real TCP socket, for driver tests.

It understands enough of a Keysight-style signal generator and of the ENA / PNA / ZNx /
LibreVNA command sets to exercise the drivers end to end, and records every command.
"""

from __future__ import annotations

import socket
import threading

import numpy as np

from rfbench.instruments.vna import SimVna


class FakeScpi:
    def __init__(self, idn: str, kind: str = "sg"):
        self.idn = idn
        self.kind = kind
        self.log: list[str] = []
        self.errors: list[str] = []
        self.state = {"FREQ": 1e9, "POW": -20.0, "OUTP": 0, "PULM:INT:PER": 1e-4, "PULM:INT:PWID": 1e-5,
                      "PULM:PER": 1e-4, "PULM:WIDT": 1e-5}
        self.vna = {"start": 1e6, "stop": 3e9, "points": 201, "ifbw": 1e3, "params": {}, "selected": None,
                    "fin": False}
        self.binary_freqs = False
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._serve, daemon=True).start()

    @property
    def target(self) -> str:
        return f"127.0.0.1:{self.port}"

    def close(self) -> None:
        self._stop = True
        self.srv.close()

    def _serve(self) -> None:
        while not self._stop:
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
                    replies = []
                    for cmd in line.decode().split(";"):
                        cmd = cmd.strip()
                        if cmd:
                            reply = self.handle(cmd)
                            if reply is not None:
                                replies.append(reply)
                    if len(replies) == 1 and isinstance(replies[0], bytes):
                        conn.sendall(replies[0])
                    elif replies:  # a compound query answers on one line, joined by ';'
                        conn.sendall(";".join(replies).encode() + b"\n")

    # ---- command handling -----------------------------------------------------------
    def _freqs(self) -> np.ndarray:
        v = self.vna
        return np.linspace(v["start"], v["stop"], v["points"])

    def _sdata(self, param: str) -> str:
        z = SimVna.model(self._freqs())[param]
        pairs = np.empty(2 * len(z))
        pairs[0::2], pairs[1::2] = z.real, z.imag
        return ",".join(f"{x:.9e}" for x in pairs)

    def handle(self, cmd: str):  # noqa: C901 - a switchboard
        self.log.append(cmd)
        u = cmd.upper()
        v = self.vna
        if u == "*IDN?":
            return self.idn
        if u in ("*OPC?",):
            v["fin"] = True
            return "1"
        if u == "SYST:ERR?":
            return self.errors.pop(0) if self.errors else '+0,"No error"'
        if u.startswith("*"):
            return None
        # signal generator
        if self.kind == "sg-nopulse" and u.startswith("PULM"):
            self.errors.append('-113,"Undefined header"')
            return None  # a rejected query gets no reply
        for key in ("FREQ", "POW", "PULM:INT:PER", "PULM:INT:PWID", "PULM:PER", "PULM:WIDT"):
            if u == f"{key}? MIN":
                return {"FREQ": "100000", "POW": "-135"}.get(key, "1e-08")
            if u == f"{key}? MAX":
                return {"FREQ": "20000000000", "POW": "25"}.get(key, "10")
            if u == f"{key}?":
                return f"{self.state[key]:.10g}"
            if u.startswith(key + " "):
                self.state[key] = float(cmd.split()[1])
                return None
        if u.startswith("OUTP "):
            self.state["OUTP"] = 1 if u.endswith("ON") else 0
            return None
        if u.startswith(("PULM", "OUTP:MOD")):
            if self.kind == "sg-nopulse":
                self.errors.append('-113,"Undefined header"')
            return None
        # HAROGIC VNStudio (no leading colon)
        harogic = {"DEV:INF:LIM:MINF?": "9000", "DEV:INF:LIM:MAXF?": "6.4e+09", "DEV:INF:LIM:MAXP?": "2048",
                   "DEV:INF:LIM:MINPOW?": "-40", "DEV:INF:LIM:MAXPOW?": "5", "DEV:INF:LIM:MINIFBW?": "15",
                   "DEV:INF:LIM:MAXIFBW?": "75000", "VNA:ACQ:SWE:TIME?": "0.02"}
        if u in harogic:
            return harogic[u]
        if u == "VNA:ACQ:SINGLE TRUE":
            v["running_polls"] = 2  # reports running for two polls, then done
            return None
        if u == "VNA:ACQ:RUN?":
            n = v.get("running_polls", 0)
            v["running_polls"] = max(0, n - 1)
            return "TRUE" if n else "FALSE"
        if u.startswith("VNA:TRAC:DATA? "):
            u = ":VNA:TRACE:DATA? " + u.split()[-1]
        if u.startswith("VNA:"):
            u = ":" + u
            cmd = ":" + cmd
        # VNA: frequency set-up (ENA / PNA / ZNx)
        for key, field, conv in ((":SENS1:FREQ:STAR ", "start", float), ("SENS1:FREQ:STAR ", "start", float),
                                 (":SENS1:FREQ:STOP ", "stop", float), ("SENS1:FREQ:STOP ", "stop", float),
                                 (":SENS1:SWE:POIN ", "points", int), ("SENS1:SWE:POIN ", "points", int),
                                 (":VNA:FREQ:START ", "start", float), (":VNA:FREQ:STOP ", "stop", float),
                                 (":VNA:ACQ:POINTS ", "points", int)):
            if u.startswith(key):
                v[field] = conv(float(cmd.split()[1]))
                return None
        if u == "SENS1:FREQ:STAR? MIN":
            return "300000"
        if u == "SENS1:FREQ:STOP? MAX":
            return "8500000000"
        if u.startswith(":CALC1:PAR") and ":DEF " in u:  # ENA :CALC1:PAR2:DEF S21
            idx = int(u.split(":PAR")[1].split(":")[0])
            v["params"][idx] = u.split()[-1]
            return None
        if u.startswith(":CALC1:PAR") and u.endswith(":SEL"):
            v["selected"] = v["params"][int(u.split(":PAR")[1].split(":")[0])]
            return None
        if u.startswith("CALC1:PAR:DEF:EXT "):  # PNA 'RFB_S21',S21
            name, param = cmd.split(" ", 1)[1].split(",")
            v["params"][name.strip("'")] = param.strip().upper()
            return None
        if u.startswith("CALC1:PAR:SDEF "):  # ZNx 'RFB_S21','S21'
            name, param = cmd.split(" ", 1)[1].split(",")
            v["params"][name.strip("'")] = param.strip("' ").upper()
            return None
        if u.startswith("CALC1:PAR:SEL "):
            v["selected"] = v["params"][cmd.split(" ", 1)[1].strip("'")]
            return None
        if u in (":SENS1:FREQ:DATA?", "SENS1:X?", "CALC1:DATA:STIM?"):
            return ",".join(f"{f:.6f}" for f in self._freqs())
        if u in (":CALC1:DATA:SDAT?", "CALC1:DATA? SDATA", "CALC1:DATA? SDAT"):
            return self._sdata(v["selected"])
        if u == ":VNA:ACQ:FIN?":
            return "TRUE" if v["fin"] else "FALSE"
        if u == ":VNA:ACQ:RUN":
            v["fin"] = True
            return None
        if u.startswith(":VNA:TRACE:DATA? "):
            p = u.split()[-1]
            f = self._freqs()
            z = SimVna.model(f)[p]
            return ",".join(f"[{a:.0f},{b.real:.9e},{b.imag:.9e}]" for a, b in zip(f, z))
        if u == "BLOCK?":  # binary block test hook
            payload = np.arange(5, dtype="<f8").tobytes()
            return f"#2{len(payload):02d}".encode() + payload + b"\n"
        return None  # everything else is accepted silently
