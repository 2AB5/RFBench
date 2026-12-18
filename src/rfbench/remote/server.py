"""RF Bench instrument server: share the instruments attached to this computer (e.g. a
Raspberry Pi in the lab) with RF Bench running elsewhere on the network.

    rfbench-server                       # listen on all interfaces, port 52020
    rfbench-server --sim                 # also offer simulated instruments (testing)
    rfbench-server --show-token          # print the access token and exit

Clients must present the access token (created on first start, stored in the user's
config folder). Every instrument belongs to the connection that opened it; when that
connection ends, generators are switched to RF off and all its instruments are closed.

This is meant for a trusted lab network. Do not expose the port to the internet.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import os
import secrets
import signal
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import APP_NAME, __version__
from ..core.worker import NO_RETRY, InstrumentWorker
from ..instruments import registry
from ..instruments.base import SignalGenerator, SpectrumAnalyzer
from .protocol import DEFAULT_PORT, MAX_MESSAGE_BYTES, PROTOCOL_VERSION, RemoteError, dumps, loads

log = logging.getLogger("rfbench.server")

#: Methods a client may call on an instrument. Anything else is refused.
ANALYZER_METHODS = {"configure", "sweep", "capture_iq", "abort", "diagnostics", "capabilities", "info", "settings"}
GENERATOR_METHODS = {"set_frequency", "set_level", "set_rf_output", "output_cw", "play_iq", "stop", "set_pulse",
                     "run_hw_list", "stop_hw_list", "diagnostics", "capabilities", "info", "state"}
PROPERTIES = {"capabilities", "info", "settings", "state"}
TIMEOUTS = {"open": 90.0, "sweep": 60.0, "capture_iq": 120.0, "configure": 30.0, "play_iq": 60.0}


def config_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home()))
        return base / "RFBench"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "rfbench"


def load_or_create_token(path: Path | None = None) -> str:
    path = path or config_dir() / "server_token"
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(24)
    path.write_text(token + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return token


@dataclass
class Opened:
    id: str
    driver: Any
    worker: InstrumentWorker
    owner: int


@dataclass
class Server:
    token: str
    allow_sim: bool = False
    instruments: dict[str, Opened] = field(default_factory=dict)
    _next: int = 1
    _clients: int = 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._clients += 1
        client_id = self._clients
        peer = writer.get_extra_info("peername")
        log.info("client %d connected from %s", client_id, peer)
        authed = False
        try:
            while True:
                try:
                    line = await reader.readline()
                except (asyncio.LimitOverrunError, ValueError):
                    await self._send(writer, {"id": None, "ok": False, "error": "message too large"})
                    break
                if not line:
                    break
                try:
                    req = loads(line)
                except Exception:  # noqa: BLE001
                    await self._send(writer, {"id": None, "ok": False, "error": "malformed message"})
                    break
                rid = req.get("id")
                if not authed:
                    if req.get("op") == "hello" and hmac.compare_digest(str(req.get("token", "")), self.token):
                        authed = True
                        await self._send(writer, {"id": rid, "ok": True, "result": {
                            "server": APP_NAME, "version": __version__, "protocol": PROTOCOL_VERSION,
                            "host": socket.gethostname()}})
                        continue
                    log.warning("client %d from %s: bad or missing token", client_id, peer)
                    await self._send(writer, {"id": rid, "ok": False, "error": "access denied (wrong token)"})
                    break
                try:
                    result = await self.dispatch(client_id, req)
                    reply = {"id": rid, "ok": True, "result": result}
                except Exception as exc:  # noqa: BLE001 - reported to the client
                    reply = {"id": rid, "ok": False, "error": str(exc), "transient": bool(getattr(exc, "transient", False))}
                await self._send(writer, reply)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            await self.release(client_id)
            writer.close()
            log.info("client %d disconnected", client_id)

    async def _send(self, writer: asyncio.StreamWriter, message: dict) -> None:
        writer.write(dumps(message))
        await writer.drain()

    async def dispatch(self, client: int, req: dict) -> Any:
        op = req.get("op")
        if op == "discover":
            drivers = registry.HARDWARE_DRIVERS + (registry.SIM_DRIVERS if self.allow_sim else ())
            result = await asyncio.to_thread(registry.discover, False, drivers)
            busy = {str(o.driver.address) for o in self.instruments.values()}
            return {"devices": result.devices, "problems": result.problems, "busy": sorted(busy)}
        if op == "open":
            return await self.open(client, req["address"])
        if op == "close":
            await self.close(client, req["inst"])
            return None
        if op == "call":
            return await self.call(client, req["inst"], req["method"], req.get("args", []), req.get("kwargs", {}))
        if op == "ping":
            return "pong"
        raise RemoteError(f"unknown operation {op!r}")

    async def open(self, client: int, address: str) -> dict:
        driver = registry.create(address)
        if driver.address.driver.startswith("sim") and not self.allow_sim:
            raise RemoteError("simulated instruments are disabled on this server (start it with --sim)")
        key = str(driver.address)
        for o in self.instruments.values():
            if str(o.driver.address) == key:
                raise RemoteError(f"{key} is in use by another client")
        worker = InstrumentWorker(f"server:{key}", default_timeout_s=30.0)
        try:
            info = await worker.call(driver.open, timeout_s=TIMEOUTS["open"], retry=NO_RETRY, name="open")
        except BaseException:
            worker.shutdown()
            raise
        inst_id = f"i{self._next}"
        self._next += 1
        self.instruments[inst_id] = Opened(inst_id, driver, worker, client)
        kind = "analyzer" if isinstance(driver, SpectrumAnalyzer) else "generator"
        log.info("client %d opened %s as %s", client, key, inst_id)
        return {"inst": inst_id, "kind": kind, "info": info, "capabilities": driver.capabilities,
                "state": getattr(driver, "state", None), "settings": getattr(driver, "settings", None)}

    def _get(self, client: int, inst: str) -> Opened:
        o = self.instruments.get(inst)
        if o is None or o.owner != client:
            raise RemoteError(f"instrument {inst} is not open on this connection")
        return o

    async def call(self, client: int, inst: str, method: str, args: list, kwargs: dict) -> Any:
        o = self._get(client, inst)
        allowed = ANALYZER_METHODS if isinstance(o.driver, SpectrumAnalyzer) else GENERATOR_METHODS
        if method not in allowed:
            raise RemoteError(f"method {method!r} is not available remotely")
        if method in PROPERTIES:
            return getattr(o.driver, method)
        fn = getattr(o.driver, method)
        result = await o.worker.call(fn, *args, timeout_s=TIMEOUTS.get(method, 20.0), name=method, **kwargs)
        if isinstance(o.driver, SignalGenerator):
            return {"result": result, "state": o.driver.state}
        return result

    async def close(self, client: int, inst: str) -> None:
        o = self._get(client, inst)
        await self._shutdown(o)

    async def _shutdown(self, o: Opened) -> None:
        self.instruments.pop(o.id, None)
        try:
            if isinstance(o.driver, SignalGenerator) and o.driver.is_open:
                await o.worker.call(o.driver.set_rf_output, False, timeout_s=10.0, retry=NO_RETRY)
            await o.worker.call(o.driver.close, timeout_s=15.0, retry=NO_RETRY)
        except Exception:  # noqa: BLE001
            log.exception("closing %s", o.driver.address)
        finally:
            o.worker.shutdown()

    async def release(self, client: int) -> None:
        """A client went away: RF off and close everything it opened."""
        for o in [o for o in self.instruments.values() if o.owner == client]:
            log.info("releasing %s (client %d gone)", o.driver.address, client)
            await self._shutdown(o)

    async def release_all(self) -> None:
        for o in list(self.instruments.values()):
            await self._shutdown(o)


async def serve(host: str, port: int, token: str, allow_sim: bool = False,
                ready: asyncio.Event | None = None) -> None:
    server = Server(token, allow_sim)
    srv = await asyncio.start_server(server.handle, host, port, limit=MAX_MESSAGE_BYTES)
    addrs = ", ".join(str(s.getsockname()[:2]) for s in srv.sockets)
    log.info("%s server %s listening on %s", APP_NAME, __version__, addrs)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):
                pass
    if ready is not None:
        ready.set()
    try:
        async with srv:
            await stop.wait()
    finally:
        await server.release_all()
        log.info("server stopped; all RF off")


def local_addresses() -> list[str]:
    out = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            out.add(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent; picks the outward interface
            out.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(a for a in out if not a.startswith("127."))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="rfbench-server", description=f"{APP_NAME} instrument server {__version__}")
    p.add_argument("--host", default="0.0.0.0", help="interface to listen on (default: all)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--token-file", type=Path, help=f"default: {config_dir() / 'server_token'}")
    p.add_argument("--sim", action="store_true", help="also offer simulated instruments")
    p.add_argument("--show-token", action="store_true", help="print the access token and exit")
    p.add_argument("--new-token", action="store_true", help="replace the access token")
    p.add_argument("--debug", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token_path = args.token_file or config_dir() / "server_token"
    if args.new_token and token_path.exists():
        token_path.unlink()
    token = load_or_create_token(token_path)
    if args.show_token:
        print(token)
        return 0
    print(f"{APP_NAME} instrument server {__version__}")
    print(f"  port   {args.port}")
    for a in local_addresses():
        print(f"  reach  {a}:{args.port}")
    print(f"  token  {token}   (stored in {token_path})")
    print("  In RF Bench: Add instrument → Remote bench, enter the address and token.")
    try:
        asyncio.run(serve(args.host, args.port, token, args.sim))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
