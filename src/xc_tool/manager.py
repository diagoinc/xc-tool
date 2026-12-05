"""Discovery, device tracking and configuration of Nexmosphere XC UDP controllers."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field

from . import net, protocol
from .protocol import DEFAULT_PORT, Message
from .store import Device, DeviceStore

Addr = tuple[str, int]
LogFn = Callable[[str, Addr, str], None]  # direction ("tx"/"rx"/"info"/"error"), addr, text

# Settings this tool can write, in the order they are sent: manual section 3.2 (UDP and network
# settings) and 3.3 (controller behaviour).
NETWORK_KEYS = ("MODE", "FIXEDIP", "SUBNETMASK", "PORTIN", "PORTOUT", "DESTIP", "TERMINATION")
BEHAVIOUR_KEYS = ("PREFIX", "REQUIREID", "ID", "ACK", "STARTUPMESSAGE", "INDEXNR")
CONFIG_KEYS = NETWORK_KEYS + BEHAVIOUR_KEYS

# Factory defaults per the manual. The controller ID defaults to the MAC address.
FACTORY_DEFAULTS = {
    "MODE": "DHCP",
    "FIXEDIP": "192.168.0.100",
    "SUBNETMASK": "255.255.255.0",
    "PORTIN": str(DEFAULT_PORT),
    "PORTOUT": str(DEFAULT_PORT),
    "DESTIP": "BROADCAST",
    "TERMINATION": "CRLF",
    "PREFIX": "ID",
    "REQUIREID": "NO",
    "ACK": "ECHO",
    "STARTUPMESSAGE": "ID",
    "INDEXNR": "OFF",
}
# NETWORKRESET! resets everything except the controller ID; FACTORYRESET! also resets the ID.
NETWORK_RESET_KEYS = tuple(k for k in CONFIG_KEYS if k != "ID")

SEND_TERMINATIONS = {"none": b"", "cr": b"\r", "lf": b"\n", "crlf": b"\r\n"}

COMMAND_GAP = 0.15  # seconds between consecutive configuration commands
FIXED_IP_VERIFY_TIMEOUT = 30.0  # manual: reconnect with a fixed IP takes 5–15 s
DHCP_REDISCOVER_TIMEOUT = 120.0  # manual: DHCP takes 45–90 s
FOLLOWUP_DELAY = 0.4  # wait for the PORTIN message before querying the MAC
STATUS_FRESH = 10.0  # seconds a runtime/configured reply counts as current after discovery
ECHO_WINDOW = 3.0  # seconds within which a reply matching a sent command counts as its echo


@dataclass
class ConfigResult:
    sent: list[str]
    acks: int = 0
    nacks: int = 0
    warnings: list[str] = field(default_factory=list)
    ack_mode: str | None = None  # ACK setting before the change, if known

    def count_replies(self, replies: list[Message]) -> None:
        for m in replies:
            key = m.key_value()[0]
            if key == "NACK":
                self.nacks += 1
            elif key == "ACK" or m.payload in self.sent:
                self.acks += 1
        if self.nacks:
            self.warnings.append(f"controller rejected {self.nacks} command(s) (NACK)")


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, manager: XCManager, port: int, listening: bool) -> None:
        self.manager = manager
        self.port = port
        self.listening = listening

    def datagram_received(self, data: bytes, addr: Addr) -> None:
        self.manager._on_datagram(data, addr, self.port if self.listening else None)

    def error_received(self, exc: Exception) -> None:
        self.manager._log("error", ("", self.port), f"socket error: {exc}")


class XCManager:
    def __init__(
        self,
        store: DeviceStore,
        *,
        on_log: LogFn | None = None,
        on_change: Callable[[], None] | None = None,
        send_termination: bytes = b"",
        broadcast_targets: Callable[[], list[str]] = net.broadcast_targets,
        accept_loopback: bool = False,
    ) -> None:
        self.store = store
        # Controllers are never on loopback; only the tests' fake controllers are. Ignoring it
        # keeps a running tool from picking up the devices of a concurrent test run.
        self.accept_loopback = accept_loopback
        self.on_log = on_log or (lambda *_: None)
        self.on_change = on_change or (lambda: None)
        self.send_termination = send_termination
        self.broadcast_targets = broadcast_targets
        self._listeners: dict[int, asyncio.DatagramTransport] = {}
        self._sender: asyncio.DatagramTransport | None = None
        self._sender_port: int | None = None
        self._local_ips: set[str] = set()
        self._discovery: tuple[int, int] | None = None  # (send_port, listen_port)
        self._collectors: list[Callable[[Addr, Message], None]] = []
        self._followups: dict[str, asyncio.TimerHandle] = {}
        self._save_handle: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task] = set()
        self._recent: dict[str, list[tuple[float, str]]] = {}  # ip -> [(sent at, payload)]

    # --- Lifecycle -----------------------------------------------------------------------------

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._local_ips = net.local_ips()
        sock = net.udp_socket(0)
        self._sender_port = sock.getsockname()[1]
        self._sender, _ = await loop.create_datagram_endpoint(
            lambda: _Protocol(self, self._sender_port, listening=False), sock=sock
        )
        for port in sorted({DEFAULT_PORT} | self.store.listen_ports()):
            await self.ensure_listening(port)

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for handle in self._followups.values():
            handle.cancel()
        if self._save_handle:
            self._save_handle.cancel()
            self.store.save()
        self._save_handle = None
        for t in self._listeners.values():
            t.close()
        self._listeners.clear()
        if self._sender:
            self._sender.close()
            self._sender = None

    async def ensure_listening(self, port: int) -> bool:
        if port in self._listeners:
            return True
        loop = asyncio.get_running_loop()
        try:
            sock = net.udp_socket(port)
        except OSError as exc:
            self._log("error", ("", port), f"cannot listen on port {port}: {exc}")
            return False
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _Protocol(self, port, listening=True), sock=sock
        )
        self._listeners[port] = transport
        self._log("info", ("", port), f"listening on UDP port {port}")
        return True

    @property
    def listening_ports(self) -> list[int]:
        return sorted(self._listeners)

    # --- Sending -------------------------------------------------------------------------------

    def send(self, text: str, addr: Addr) -> None:
        assert self._sender is not None, "manager not started"
        self._log("tx", addr, text)
        try:
            self._sender.sendto(text.encode("latin-1") + self.send_termination, addr)
        except OSError as exc:
            self._log("error", addr, f"send failed: {exc}")

    def send_to(self, dev: Device, body: str) -> bool:
        if not dev.ip:
            self._log("error", ("", dev.port_in), f"{dev.label}: address unknown, rediscover")
            return False
        self.send(protocol.command(body, dev.to_id), (dev.ip, dev.port_in))
        now = time.monotonic()
        recent = [(t, b) for t, b in self._recent.get(dev.ip, []) if now - t < ECHO_WINDOW]
        self._recent[dev.ip] = [*recent, (now, body)]
        return True

    def _is_echo(self, ip: str, payload: str) -> bool:
        """Whether ``payload`` echoes a command we just sent to ``ip`` (ACK=ECHO mode).

        Echoes of e.g. ``PORTIN=4999`` are indistinguishable from identification messages, so
        they must not be processed as such. Each sent command matches at most one echo.
        """
        now = time.monotonic()
        recent = self._recent.get(ip, [])
        for i, (t, body) in enumerate(recent):
            if body == payload and now - t < ECHO_WINDOW:
                del recent[i]
                return True
        return False

    def query_mac(self, dev: Device) -> bool:
        return self.send_to(dev, "MAC?")

    def blink(self, dev: Device) -> bool:
        """Blink the blue status LED until the controller receives its next command."""
        return self.send_to(dev, "BLINK!")

    async def query_status(self, dev: Device, mac: bool = True, status: bool = True) -> None:
        """Query MAC, runtime and configured state. Replies update the entry as they arrive."""
        queries = (["MAC?"] if mac else []) + (["RUNTIME?", "CONFIGURED?"] if status else [])
        for i, body in enumerate(queries):
            if i:
                await asyncio.sleep(COMMAND_GAP)
            if not self.send_to(dev, body):
                return

    # --- Discovery -----------------------------------------------------------------------------

    async def discover(
        self,
        send_port: int = DEFAULT_PORT,
        listen_port: int | None = None,
        scope: str = "ALL",
        duration: float = 3.0,
        repeat: int = 2,
    ) -> list[Device]:
        """Broadcast an identification request and collect replies for ``duration`` seconds."""
        listen_port = listen_port or send_port
        await self.ensure_listening(listen_port)
        self._local_ips = net.local_ips()
        started = time.time()
        self._discovery = (send_port, listen_port)
        try:
            for _ in range(repeat):
                for target in self.broadcast_targets():
                    self.send(protocol.identify(scope), (target, send_port))
                await asyncio.sleep(duration / repeat)
            # Let MAC follow-up queries complete.
            await asyncio.sleep(FOLLOWUP_DELAY + 0.5)
        finally:
            self._discovery = None
        return [d for d in self.store if d.last_seen >= started]

    # --- Receiving -----------------------------------------------------------------------------

    def _on_datagram(self, data: bytes, addr: Addr, local_port: int | None) -> None:
        if addr[0].startswith("127.") and not self.accept_loopback:
            return
        if addr[1] == self._sender_port and addr[0] in self._local_ips:
            return  # our own broadcast looped back
        msg = protocol.parse(data)
        if msg is None:
            self._log("rx", addr, f"(unparsed) {protocol.decode(data)!r}")
            return
        self._log("rx", addr, msg.raw)
        for collect in list(self._collectors):
            collect(addr, msg)
        if msg.is_controller and not self._is_echo(addr[0], msg.payload):
            key, value = msg.key_value()
            if key == "IP" and value:
                self._on_identify_ip(msg, value, addr, local_port)
                return
            if key == "PORTIN" and value:
                self._on_identify_portin(msg, value, addr, local_port)
                return
            if key == "MAC" and value and protocol.looks_like_mac(value):
                self._on_mac(msg, protocol.normalize_mac(value), addr, local_port)
                return
            if key in ("RUNTIME", "CONFIGURED") and value:
                self._on_status(msg, key, value, addr)
                return
        dev = self.store.find(controller_id=msg.from_id, ip=addr[0])
        if dev:
            self._touch(dev)
            self._changed()

    def _touch(self, dev: Device) -> None:
        dev.last_seen = time.time()
        dev.seen_this_session = True

    def _on_identify_ip(self, msg: Message, ip: str, addr: Addr, local_port: int | None) -> None:
        mac = protocol.normalize_mac(msg.from_id) if protocol.looks_like_mac(msg.from_id) else None
        dev = self.store.find(mac=mac, controller_id=msg.from_id, ip=ip)
        if dev is None:
            dev = self.store.add(Device(ip=ip, is_new=True))
        dev.ip = ip
        if msg.from_id:
            dev.controller_id = msg.from_id
        if mac and not dev.mac:
            dev.mac = mac
        if local_port is not None:
            dev.port_out = local_port
        if self._discovery and local_port == self._discovery[1]:
            # It heard our broadcast, so it listens on the port we sent to. PORTIN confirms.
            dev.port_in = self._discovery[0]
        dev.needs_rediscovery = False
        self._touch(dev)
        self._schedule_followup(dev)
        self._changed()

    def _on_identify_portin(
        self, msg: Message, value: str, addr: Addr, local_port: int | None
    ) -> None:
        dev = self.store.find(controller_id=msg.from_id, ip=addr[0])
        if dev is None:
            return
        try:
            dev.port_in = protocol.validate_port(value)
        except protocol.ConfigError:
            return
        if local_port is not None:
            dev.port_out = local_port
        self._touch(dev)
        self._schedule_followup(dev)
        self._changed()

    def _on_mac(self, msg: Message, mac: str, addr: Addr, local_port: int | None) -> None:
        holder = self.store.find(controller_id=msg.from_id, ip=addr[0])  # device at that address
        owner = self.store.find(mac=mac)  # device known by that MAC
        if owner is None:
            if holder is not None and holder.mac in (None, mac):
                owner = holder
            else:
                owner = self.store.add(Device(ip=addr[0], is_new=True))
                if local_port is not None:
                    owner.port_out = local_port
        if holder is not None and holder is not owner:
            # The address moved to a device we already knew by MAC: carry the fresh address info
            # over and drop the placeholder entry (or orphan the entry that used to hold the IP).
            owner.ip = holder.ip
            owner.port_in, owner.port_out = holder.port_in, holder.port_out
            owner.controller_id = msg.from_id or holder.controller_id or owner.controller_id
            owner.needs_rediscovery = False
            if holder.mac is None:
                self.store.remove(holder.uid)
            else:
                holder.ip = None
                holder.needs_rediscovery = True
                holder.reachable = None
        owner.mac = mac
        if msg.from_id:
            owner.controller_id = msg.from_id
        owner.reachable = True
        self._touch(owner)
        self._changed()

    def _on_status(self, msg: Message, key: str, value: str, addr: Addr) -> None:
        dev = self.store.find(controller_id=msg.from_id, ip=addr[0])
        if dev is None:
            return
        if key == "RUNTIME":
            dev.runtime, dev.runtime_at = value, time.time()
        elif value in ("YES", "NO"):
            dev.configured = value == "YES"
        dev.reachable = True
        self._touch(dev)
        self._changed()

    def _schedule_followup(self, dev: Device) -> None:
        """Query MAC, runtime and configured state shortly after identification.

        The MAC keys the device; any reply confirms that it is reachable at its incoming port.
        """
        loop = asyncio.get_running_loop()
        if handle := self._followups.pop(dev.uid, None):
            handle.cancel()

        def run() -> None:
            self._followups.pop(dev.uid, None)
            if self.store.get(dev.uid) is not dev:
                return
            # Discovery sends its request twice; don't repeat queries answered moments ago.
            need_mac = dev.reachable is not True or not dev.mac
            need_status = dev.runtime_at is None or time.time() - dev.runtime_at > STATUS_FRESH
            if need_mac or need_status:
                self._spawn(self.query_status(dev, mac=need_mac, status=need_status))

        self._followups[dev.uid] = loop.call_later(FOLLOWUP_DELAY, run)

    @contextmanager
    def collect(self, predicate: Callable[[Addr, Message], bool]):
        bucket: list[Message] = []

        def collector(addr: Addr, msg: Message) -> None:
            if predicate(addr, msg):
                bucket.append(msg)

        self._collectors.append(collector)
        try:
            yield bucket
        finally:
            self._collectors.remove(collector)

    # --- Device list ---------------------------------------------------------------------------

    def remove(self, uid: str) -> None:
        self.store.remove(uid)
        self._changed()

    def clear(self) -> None:
        self.store.clear()
        self._changed()

    async def ping(self, dev: Device, timeout: float = 2.0) -> bool:
        """Send ``MAC?`` and wait for the reply. Updates ``dev.reachable``."""
        if not dev.ip:
            return False
        ip = dev.ip
        with self.collect(lambda a, m: a[0] == ip and m.key_value()[0] == "MAC") as replies:
            self.query_mac(dev)
            deadline = time.monotonic() + timeout
            while not any(m.key_value()[1] for m in replies) and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
        ok = any(m.key_value()[1] for m in replies)
        if not ok and self.store.get(dev.uid) is dev:
            dev.reachable = False
            self._changed()
        return ok

    # --- Configuration -------------------------------------------------------------------------

    async def apply_config(self, dev: Device, changes: dict[str, str], save: bool) -> ConfigResult:
        """Send configuration commands followed by INITIATE! or SAVE!, then update the entry.

        ``changes`` maps keys from ``CONFIG_KEYS`` to already validated command arguments.
        """
        if not dev.ip:
            raise protocol.ConfigError("device address unknown; rediscover it first")
        unknown = set(changes) - set(CONFIG_KEYS)
        if unknown:
            raise protocol.ConfigError(f"unsupported settings: {', '.join(sorted(unknown))}")

        # All commands, including INITIATE!/SAVE!, go out with the current TOID prefix (if any):
        # new settings such as ID and REQUIREID only take effect once initiated.
        old_ip = dev.ip
        result = ConfigResult(sent=[], ack_mode=dev.known.get("ACK"))
        # Listen on a new outgoing port before the controller starts using it.
        if "PORTOUT" in changes and not await self.ensure_listening(int(changes["PORTOUT"])):
            result.warnings.append(
                f"cannot listen on port {changes['PORTOUT']}: replies will not reach us"
            )
        with self.collect(lambda a, m: a[0] == old_ip and m.is_controller) as replies:
            for key in CONFIG_KEYS:
                if key in changes:
                    body = f"{key}={changes[key]}"
                    self.send_to(dev, body)
                    result.sent.append(body)
                    await asyncio.sleep(COMMAND_GAP)
            final = "SAVE!" if save else "INITIATE!"
            self.send_to(dev, final)
            result.sent.append(final)
            await asyncio.sleep(0.5)
        result.count_replies(replies)

        self._update_entry(dev, changes, save, result)
        self._changed()
        self._spawn(self._verify(dev))
        return result

    def _update_entry(
        self, dev: Device, changes: dict[str, str], save: bool, result: ConfigResult
    ) -> None:
        dev.known.update(changes)
        dev.unsaved = not save
        if "PORTIN" in changes:
            dev.port_in = int(changes["PORTIN"])
        if "PORTOUT" in changes:
            dev.port_out = int(changes["PORTOUT"])
        if "ID" in changes:
            dev.controller_id = changes["ID"]
        if "REQUIREID" in changes:
            dev.require_id = changes["REQUIREID"] == "YES"
        defaults = {**FACTORY_DEFAULTS, "ID": dev.mac}
        if any(value != defaults.get(key) for key, value in changes.items()):
            dev.configured = True

        mode = changes.get("MODE") or dev.known.get("MODE")
        if changes.get("MODE") == "DHCP":
            dev.needs_rediscovery = True
            result.warnings.append("switched to DHCP: rediscovering, this can take 45–90 s")
        elif mode == "FIXEDIP" and ("MODE" in changes or "FIXEDIP" in changes):
            new_ip = dev.known.get("FIXEDIP")
            if new_ip:
                dev.ip = new_ip
            else:
                dev.needs_rediscovery = True
                result.warnings.append("fixed IP unknown: rediscovering")
        elif "FIXEDIP" in changes:
            result.warnings.append(
                "IP mode unknown: the address only changes if the controller is in fixed IP mode"
            )

        dest = changes.get("DESTIP")
        if dest and dest != "BROADCAST" and dest not in net.local_ips():
            result.warnings.append(
                f"destination IP {dest} is not this machine: replies will no longer reach us"
            )
        dev.reachable = None  # re-established by _verify()

    async def reset(self, dev: Device, factory: bool) -> ConfigResult:
        """Send NETWORKRESET! or FACTORYRESET!, reset the entry to factory defaults and rediscover.

        The controller reboots, which takes 45–90 s with DHCP.
        """
        if not dev.ip:
            raise protocol.ConfigError("device address unknown; rediscover it first")
        command = "FACTORYRESET!" if factory else "NETWORKRESET!"
        ip = dev.ip
        result = ConfigResult(sent=[command], ack_mode=dev.known.get("ACK"))
        with self.collect(lambda a, m: a[0] == ip and m.is_controller) as replies:
            self.send_to(dev, command)
            await asyncio.sleep(0.5)
        result.count_replies(replies)
        if result.nacks:
            return result

        for key in NETWORK_RESET_KEYS:
            dev.known.pop(key, None)
        dev.port_in = dev.port_out = DEFAULT_PORT
        dev.require_id = False
        dev.unsaved = False
        dev.needs_rediscovery = True
        dev.reachable = None
        dev.runtime = dev.runtime_at = None
        if factory:
            dev.known.clear()
            dev.controller_id = dev.mac  # the default ID; None (unknown) if the MAC is unknown
            dev.configured = False
        else:
            dev.configured = None
        result.warnings.append("the controller reboots: rediscovering, this can take 45–90 s")
        self._changed()
        self._spawn(self._verify(dev))
        return result

    async def _verify(self, dev: Device) -> None:
        """Confirm the device answers at its new address, or rediscover it."""
        await asyncio.sleep(1.0)
        if self.store.get(dev.uid) is not dev:
            return
        if dev.needs_rediscovery:
            deadline = time.monotonic() + DHCP_REDISCOVER_TIMEOUT
            while dev.needs_rediscovery and time.monotonic() < deadline:
                await self.discover(dev.port_in, dev.port_out, duration=2.0)
                if dev.needs_rediscovery:
                    await asyncio.sleep(8.0)
            if dev.needs_rediscovery:
                self._log("error", ("", dev.port_in), f"{dev.label}: not found after change")
            return
        deadline = time.monotonic() + FIXED_IP_VERIFY_TIMEOUT
        while time.monotonic() < deadline:
            if await self.ping(dev, timeout=2.0):
                self._log("info", (dev.ip or "", dev.port_in), f"{dev.label}: reachable")
                return
            await asyncio.sleep(1.0)
        self._log(
            "error",
            (dev.ip or "", dev.port_in),
            f"{dev.label}: no reply at new address; try rediscovering",
        )

    # --- Internals -----------------------------------------------------------------------------

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _log(self, direction: str, addr: Addr, text: str) -> None:
        self.on_log(direction, addr, text)

    def _changed(self) -> None:
        self.on_change()
        if self._save_handle is None:
            loop = asyncio.get_running_loop()
            self._save_handle = loop.call_later(0.5, self._save)

    def _save(self) -> None:
        self._save_handle = None
        try:
            self.store.save()
        except OSError as exc:
            self._log("error", ("", 0), f"cannot save device list: {exc}")
