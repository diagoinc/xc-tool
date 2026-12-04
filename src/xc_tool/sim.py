"""A fake Nexmosphere XC UDP controller for testing without hardware.

Implements identification, MAC?/CONFIGURED?/RUNTIME?, the network configuration commands and
INITIATE!/SAVE!. IP changes are recorded but the simulator keeps its local address.

    uv run python -m xc_tool.sim --id LOBBY --port-in 5071 --port-out 5171
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import random
import re
import time

from . import net, protocol

_COMMAND_RE = re.compile(r"^(?:TOID=(?P<to>.{1,24}?):)?N000B\[(?P<body>.*)\]$", re.DOTALL)

DEFAULTS = {
    "MODE": "DHCP",
    "FIXEDIP": "192.168.0.100",
    "SUBNETMASK": "255.255.255.0",
    "PORTIN": "5000",
    "PORTOUT": "5000",
    "DESTIP": "BROADCAST",
    "TERMINATION": "CRLF",
    "PREFIX": "ID",
    "REQUIREID": "NO",
    "ACK": "ECHO",
    "STARTUPMESSAGE": "ID",
    "INDEXNR": "OFF",
}
SETTABLE = set(DEFAULTS) | {"ID"}


def random_mac() -> str:
    return "02:" + ":".join(f"{random.randrange(256):02X}" for _ in range(5))


class FakeController(asyncio.DatagramProtocol):
    def __init__(
        self,
        mac: str,
        controller_id: str | None = None,
        settings: dict[str, str] | None = None,
        broadcast_addr: str = net.LIMITED_BROADCAST,
        ip: str | None = None,
        verbose: bool = True,
    ) -> None:
        self.mac = mac
        self.id = controller_id or mac
        self.settings = {**DEFAULTS, **(settings or {})}
        self.pending: dict[str, str] = {}
        self.broadcast_addr = broadcast_addr
        self.ip = ip
        self.verbose = verbose
        self.index = 0
        self.started = time.monotonic()
        self.transport: asyncio.DatagramTransport | None = None
        self.received: list[str] = []
        self.reboot_time = 1.0  # real controllers take 45–90 s with DHCP

    @property
    def configured(self) -> bool:
        return self.settings != DEFAULTS or self.id != self.mac

    @property
    def port_in(self) -> int:
        return int(self.settings["PORTIN"])

    @property
    def port_out(self) -> int:
        return int(self.settings["PORTOUT"])

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        sock = net.udp_socket(self.port_in)
        self.transport, _ = await loop.create_datagram_endpoint(lambda: self, sock=sock)
        if self.ip is None:
            self.ip = sorted(net.local_ips() - {"127.0.0.1"} or {"127.0.0.1"})[0]
        self._say(f"listening on {self.port_in}, sending to {self.port_out}")

    def stop(self) -> None:
        if self.transport:
            self.transport.close()

    def _say(self, text: str) -> None:
        if self.verbose:
            print(f"[sim {self.id}] {text}", flush=True)

    # --- Output --------------------------------------------------------------------------------

    def emit(self, body: str) -> None:
        self._emit_raw(f"N000B[{body}]")

    def _emit_raw(self, text: str) -> None:
        if self.settings["PREFIX"] == "ID":
            text = f"FROMID={self.id}:{text}"
        if self.settings["INDEXNR"] == "ON":
            self.index += 1
            text = f"#{self.index:05d}:{text}"
        data = text.encode("latin-1") + protocol.termination_bytes(self.settings["TERMINATION"])
        dest = self.settings["DESTIP"]
        addr = (self.broadcast_addr if dest == "BROADCAST" else dest, self.port_out)
        self._say(f"-> {addr[0]}:{addr[1]} {text}")
        assert self.transport is not None
        self.transport.sendto(data, addr)

    def identify(self) -> None:
        self.emit(f"IP={self.ip}")
        self.emit(f"PORTIN={self.port_in}")

    # --- Input ---------------------------------------------------------------------------------

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        text = data.decode("latin-1").rstrip("\r\n\x00")
        if text.startswith(("FROMID=", "#")):
            return  # another controller's output (or our own broadcast), not a command
        m = _COMMAND_RE.match(text)
        if not m:
            self._say(f"<- {addr[0]}:{addr[1]} {text!r} (not a controller command)")
            self._ack(text, ok=False)
            return
        if self.settings["REQUIREID"] == "YES" and m.group("to") != self.id:
            return
        if m.group("to") and m.group("to") != self.id:
            return
        self._say(f"<- {addr[0]}:{addr[1]} {text}")
        self.received.append(text)
        body = m.group("body")
        self._ack(text, self.handle(body))  # real controllers also echo IDENTIFY requests

    def _ack(self, text: str, ok: bool) -> None:
        mode = self.settings["ACK"]
        if mode == "OFF":
            return
        if not ok:
            self.emit("NACK")
        elif mode == "ON":
            self.emit("ACK")
        else:
            self._emit_raw(text)

    def handle(self, body: str) -> bool:
        key, sep, value = body.partition("=")
        if not sep:
            return self._action(body)
        if key == "IDENTIFY":
            if value == "ALL" or (value == "CONFIGURED") == self.configured:
                self.identify()
            return value in protocol.IDENTIFY_SCOPES
        if key not in SETTABLE:
            return False
        self.pending[key] = value
        return True

    def _action(self, body: str) -> bool:
        match body:
            case "MAC?":
                self.emit(f"MAC={self.mac}")
            case "CONFIGURED?":
                self.emit(f"CONFIGURED={'YES' if self.configured else 'NO'}")
            case "RUNTIME?":
                hours = int((time.monotonic() - self.started) // 3600)
                self.emit(f"RUNTIME={hours:05d}HOUR")
            case "BLINK!":
                self._say("*blink*")
            case "INITIATE!" | "SAVE!":
                asyncio.get_running_loop().call_later(0.6, self._apply)
            case "NETWORKRESET!" | "FACTORYRESET!":
                asyncio.get_running_loop().call_later(
                    0.6, self._reset, body == "FACTORYRESET!"
                )
            case _:
                return False
        return True

    def _apply(self) -> None:
        old_port_in = self.port_in
        for key, value in self.pending.items():
            if key == "ID":
                self.id = value
            else:
                self.settings[key] = value
        self.pending.clear()
        if self.settings["MODE"] == "FIXEDIP":
            self._say(f"(would now use fixed IP {self.settings['FIXEDIP']})")
        if self.port_in != old_port_in:
            self.stop()
            asyncio.get_running_loop().create_task(self.start())

    def _reset(self, factory: bool) -> None:
        """Reset settings (and for a factory reset the ID) and "reboot"."""
        self.settings = dict(DEFAULTS)
        self.pending.clear()
        if factory:
            self.id = self.mac
        self._say("factory reset" if factory else "network reset")
        self.stop()
        self.started = time.monotonic()

        async def reboot() -> None:
            await asyncio.sleep(self.reboot_time)
            await self.start()
            if self.settings["STARTUPMESSAGE"] == "ID":
                self.identify()

        asyncio.get_running_loop().create_task(reboot())


async def _main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--mac", default=None, help="MAC address (default: random)")
    p.add_argument("--id", default=None, help="controller ID (default: the MAC address)")
    p.add_argument("--port-in", type=int, default=5000)
    p.add_argument("--port-out", type=int, default=5000)
    p.add_argument("--dest", default="BROADCAST", help="destination IP or BROADCAST")
    p.add_argument("--broadcast-addr", default=net.LIMITED_BROADCAST)
    p.add_argument("--prefix", choices=["ID", "NO"], default="ID")
    p.add_argument("--ack", choices=["ON", "ECHO", "OFF"], default="ECHO")
    p.add_argument("--no-startup-message", action="store_true")
    args = p.parse_args()

    settings = {
        "PORTIN": str(args.port_in),
        "PORTOUT": str(args.port_out),
        "DESTIP": args.dest,
        "PREFIX": args.prefix,
        "ACK": args.ack,
    }
    sim = FakeController(args.mac or random_mac(), args.id, settings, args.broadcast_addr)
    await sim.start()
    if not args.no_startup_message:
        sim.identify()
    await asyncio.Event().wait()


def main() -> None:
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main())


if __name__ == "__main__":
    main()
