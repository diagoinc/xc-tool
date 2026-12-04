"""Nexmosphere XC UDP controller message parsing and command building.

Incoming messages may carry an index prefix (``#00011:``), an ID prefix (``FROMID=<id>:``)
and a configurable termination after the closing bracket, e.g.::

    #00001:FROMID=00:08:DC:75:79:8E:N000B[IP=192.168.1.171]\r\n
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass

DEFAULT_PORT = 5000

# The controller ID may itself contain colons (it defaults to the MAC address), so the ID is
# matched lazily up to the colon that is followed by an API address such as ``N000B[``.
_MESSAGE_RE = re.compile(
    r"""
    ^\s*
    (?:\#(?P<index>\d+):)?
    (?:FROMID=(?P<from_id>.{1,24}?):)?
    (?P<address>[A-Z]\d{3}[A-Z])
    \[(?P<payload>.*)\]
    """,
    re.VERBOSE | re.DOTALL,
)

_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")


@dataclass(frozen=True)
class Message:
    """A parsed incoming API message."""

    raw: str
    address: str  # e.g. "N000B", "X001B"
    payload: str  # text between the brackets
    from_id: str | None = None
    index: int | None = None

    @property
    def is_controller(self) -> bool:
        return self.address == "N000B"

    def key_value(self) -> tuple[str, str | None]:
        """Split ``KEY=VALUE`` payloads; returns ``(payload, None)`` when there is no ``=``."""
        key, sep, value = self.payload.partition("=")
        return (key, value) if sep else (self.payload, None)


def decode(data: bytes) -> str:
    return data.decode("latin-1")


def parse(data: bytes | str) -> Message | None:
    """Parse one datagram. Anything after the final ``]`` (the termination) is ignored."""
    text = decode(data) if isinstance(data, bytes) else data
    end = text.rfind("]")
    if end < 0:
        return None
    m = _MESSAGE_RE.match(text[: end + 1])
    if not m:
        return None
    index = m.group("index")
    return Message(
        raw=text[: end + 1].strip(),
        address=m.group("address"),
        payload=m.group("payload"),
        from_id=m.group("from_id"),
        index=int(index) if index is not None else None,
    )


def looks_like_mac(value: str | None) -> bool:
    return bool(value and _MAC_RE.match(value))


def normalize_mac(value: str) -> str:
    return value.upper()


# --- Outgoing commands -----------------------------------------------------------------------


def command(body: str, to_id: str | None = None) -> str:
    """Wrap ``body`` (e.g. ``"MAC?"``) as a controller command, with optional TOID prefix."""
    cmd = f"N000B[{body}]"
    return f"TOID={to_id}:{cmd}" if to_id else cmd


IDENTIFY_SCOPES = ("ALL", "DEFAULT", "CONFIGURED")


def identify(scope: str = "ALL") -> str:
    if scope not in IDENTIFY_SCOPES:
        raise ValueError(f"invalid identify scope: {scope}")
    return command(f"IDENTIFY={scope}")


# --- Configuration values ----------------------------------------------------------------------


class ConfigError(ValueError):
    pass


def validate_ip(value: str) -> str:
    try:
        return str(ipaddress.IPv4Address(value.strip()))
    except ValueError:
        raise ConfigError(f"not a valid IPv4 address: {value!r}") from None


def validate_netmask(value: str) -> str:
    mask = validate_ip(value)
    try:
        ipaddress.IPv4Network(f"0.0.0.0/{mask}")
    except ValueError:
        raise ConfigError(f"not a valid subnet mask: {value!r}") from None
    return mask


def validate_port(value: str | int) -> int:
    try:
        port = int(str(value).strip())
    except ValueError:
        raise ConfigError(f"not a valid port: {value!r}") from None
    if not 1 <= port <= 65535:
        raise ConfigError(f"port must be between 1 and 65535: {port}")
    return port


def validate_controller_id(value: str) -> str:
    """1–24 printable ASCII characters. Brackets and whitespace would break message framing."""
    value = value.strip()
    if not 1 <= len(value) <= 24:
        raise ConfigError("controller ID must be 1–24 characters")
    for ch in value:
        if not (0x21 <= ord(ch) <= 0x7E) or ch in "[]":
            raise ConfigError(f"unsupported character in controller ID: {ch!r}")
    return value


_RUNTIME_RE = re.compile(r"^0*(\d+)HOUR$")


def runtime_hours(value: str | None) -> int | None:
    """Hours from a ``RUNTIME=00168HOUR`` reply value."""
    m = _RUNTIME_RE.match(value or "")
    return int(m.group(1)) if m else None


TERMINATION_PRESETS = {
    "NONE": "",
    "00": "00",
    "CR": "CR",
    "LF": "LF",
    "CRLF": "CRLF",
}


def validate_termination(value: str) -> str:
    """Return the ``TERMINATION=`` argument for a preset name or 1–2 custom ASCII characters.

    Custom double characters may be given as ``"@>"`` or ``"@|>"``.
    """
    if value.upper() in TERMINATION_PRESETS:
        return TERMINATION_PRESETS[value.upper()]
    chars = value.replace("|", "") if len(value) == 3 and value[1] == "|" else value
    if not 1 <= len(chars) <= 2:
        raise ConfigError("custom termination must be 1 or 2 characters")
    for ch in chars:
        if not (0x21 <= ord(ch) <= 0x7E) or ch in "[]":
            raise ConfigError(f"unsupported termination character: {ch!r}")
    return "|".join(chars)


def termination_bytes(arg: str) -> bytes:
    """The bytes appended by the controller for a given ``TERMINATION=`` argument."""
    return {
        "": b"",
        "00": b"\x00",
        "CR": b"\r",
        "LF": b"\n",
        "CRLF": b"\r\n",
    }.get(arg, arg.replace("|", "").encode("ascii"))
