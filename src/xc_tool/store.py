"""Discovered devices and their persistence in the user's cache directory."""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .protocol import DEFAULT_PORT

SCHEMA_VERSION = 1


def default_cache_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "nexmosphere-xc" / "devices.json"


@dataclass
class Device:
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    mac: str | None = None
    controller_id: str | None = None
    ip: str | None = None
    port_in: int = DEFAULT_PORT  # controller's receive port: where we send
    port_out: int = DEFAULT_PORT  # controller's send port: where we listen
    first_seen: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    # Settings last written by this tool (the protocol has no way to read them back),
    # keyed by command name, e.g. {"PORTIN": "5071", "DESTIP": "BROADCAST"}.
    known: dict[str, str] = field(default_factory=dict)
    unsaved: bool = False  # applied with INITIATE! but not SAVE!: reverts on reboot
    needs_rediscovery: bool = False  # address unknown after a change (e.g. switch to DHCP)
    require_id: bool = False  # controller requires a TOID= prefix on incoming commands
    configured: bool | None = None  # CONFIGURED? reply: False = factory default settings
    runtime: str | None = None  # RUNTIME? reply value, e.g. "00168HOUR"
    runtime_at: float | None = None  # when the runtime was received

    # Runtime-only state, not persisted.
    seen_this_session: bool = field(default=False, compare=False)
    is_new: bool = field(default=False, compare=False)
    reachable: bool | None = field(default=None, compare=False)

    _RUNTIME = ("seen_this_session", "is_new", "reachable")

    @property
    def label(self) -> str:
        return self.controller_id or self.mac or self.ip or self.uid[:8]

    @property
    def to_id(self) -> str | None:
        return self.controller_id if self.require_id else None

    def to_dict(self) -> dict:
        d = asdict(self)
        for name in self._RUNTIME:
            d.pop(name, None)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Device:
        names = {f.name for f in fields(cls)} - set(cls._RUNTIME)
        return cls(**{k: v for k, v in d.items() if k in names})


class DeviceStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_cache_path()
        self.devices: dict[str, Device] = {}

    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            # A corrupt cache should not prevent the tool from starting.
            return
        for item in data.get("devices", []):
            try:
                dev = Device.from_dict(item)
            except TypeError:
                continue
            self.devices[dev.uid] = dev

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = {
            "version": SCHEMA_VERSION,
            "devices": [d.to_dict() for d in self.devices.values()],
        }
        tmp.write_text(json.dumps(payload, indent=2))
        tmp.replace(self.path)

    def __iter__(self):
        return iter(sorted(self.devices.values(), key=lambda d: (d.ip or "", d.label)))

    def __len__(self) -> int:
        return len(self.devices)

    def get(self, uid: str) -> Device | None:
        return self.devices.get(uid)

    def add(self, dev: Device) -> Device:
        self.devices[dev.uid] = dev
        return dev

    def remove(self, uid: str) -> None:
        self.devices.pop(uid, None)

    def clear(self) -> None:
        self.devices.clear()

    def find(
        self, *, mac: str | None = None, controller_id: str | None = None, ip: str | None = None
    ) -> Device | None:
        """Find the device matching the strongest identifier available.

        MAC is authoritative. Controller IDs and IPs only match devices whose MAC is unknown or
        equal, so a renamed controller or reassigned IP doesn't merge two distinct devices.
        """
        devs = list(self.devices.values())
        if mac:
            for d in devs:
                if d.mac == mac:
                    return d

        def compatible(d: Device) -> bool:
            return not mac or not d.mac or d.mac == mac

        if controller_id:
            for d in devs:
                if d.controller_id == controller_id and compatible(d):
                    return d
        if ip:
            for d in devs:
                if (
                    d.ip == ip
                    and compatible(d)
                    and (
                        not controller_id or not d.controller_id or d.controller_id == controller_id
                    )
                ):
                    return d
        return None

    def listen_ports(self) -> set[int]:
        return {d.port_out for d in self.devices.values()}
