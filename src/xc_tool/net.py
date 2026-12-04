"""Low-level UDP helpers: sockets and local interface enumeration."""

from __future__ import annotations

import ipaddress
import socket

import ifaddr

LIMITED_BROADCAST = "255.255.255.255"


def udp_socket(port: int = 0, host: str = "") -> socket.socket:
    """A non-blocking, broadcast-capable UDP socket that can share its port."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.setblocking(False)
    s.bind((host, port))
    return s


def ipv4_networks() -> list[ipaddress.IPv4Interface]:
    """IPv4 addresses (with their networks) of all non-loopback local interfaces."""
    result = []
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if not isinstance(ip.ip, str):
                continue  # IPv6
            iface = ipaddress.IPv4Interface(f"{ip.ip}/{ip.network_prefix}")
            if not iface.ip.is_loopback:
                result.append(iface)
    return result


def local_ips() -> set[str]:
    return {str(i.ip) for i in ipv4_networks()} | {"127.0.0.1"}


def broadcast_targets() -> list[str]:
    """The limited broadcast address plus each interface's directed broadcast address.

    On macOS, 255.255.255.255 only leaves through the primary interface, so directed
    broadcasts are needed to reach controllers on secondary networks.
    """
    targets = [LIMITED_BROADCAST]
    for iface in ipv4_networks():
        if iface.network.prefixlen < 31:
            addr = str(iface.network.broadcast_address)
            if addr not in targets:
                targets.append(addr)
    return targets


def local_ip_for(remote: str) -> str | None:
    """This machine's address on the same subnet as ``remote``, if any."""
    try:
        addr = ipaddress.IPv4Address(remote)
    except ValueError:
        return None
    for iface in ipv4_networks():
        if addr in iface.network:
            return str(iface.ip)
    return None
