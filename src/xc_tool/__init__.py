"""Discover and configure Nexmosphere XC UDP controllers."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from .manager import SEND_TERMINATIONS, XCManager
from .paths import default_cache_path, default_config_path, migrate_legacy_cache
from .protocol import DEFAULT_PORT
from .store import DeviceStore


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="xc-tool", description=__doc__)
    p.add_argument(
        "--cache",
        type=Path,
        default=None,
        help=f"device list file (default: {default_cache_path()})",
    )
    p.add_argument(
        "--config",
        type=Path,
        default=default_config_path(),
        help=f"configuration file (default: {default_config_path()})",
    )
    p.add_argument(
        "--send-termination",
        choices=sorted(SEND_TERMINATIONS),
        default="none",
        help="termination appended to commands sent to controllers (default: none)",
    )
    sub = p.add_subparsers(dest="command")
    d = sub.add_parser("discover", help="discover controllers without the TUI and print them")
    d.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="port to send the identification request to (default: 5000)",
    )
    d.add_argument(
        "--listen",
        type=int,
        default=None,
        help="port to listen for replies on (default: same as --port)",
    )
    d.add_argument("--scope", choices=["ALL", "DEFAULT", "CONFIGURED"], default="ALL")
    d.add_argument("--duration", type=float, default=3.0)
    d.add_argument("-v", "--verbose", action="store_true", help="print all traffic")
    sub.add_parser("list", help="print the stored device list")
    return p


def _print_devices(store: DeviceStore) -> None:
    rows = [("ID", "MAC", "IP", "IN", "OUT", "STATE")]
    for d in store:
        state = (
            "rediscover"
            if d.needs_rediscovery
            else "new"
            if d.is_new
            else ("seen" if d.seen_this_session else "cached")
        )
        rows.append(
            (
                d.controller_id or "-",
                d.mac or "-",
                d.ip or "?",
                str(d.port_in),
                str(d.port_out),
                state,
            )
        )
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip())


async def _discover(store: DeviceStore, args: argparse.Namespace, termination: bytes) -> None:
    log = (lambda d, a, t: print(f"{d:5} {a[0]}:{a[1]}  {t}")) if args.verbose else None
    mgr = XCManager(store, on_log=log, send_termination=termination)
    await mgr.start()
    try:
        found = await mgr.discover(args.port, args.listen, args.scope, args.duration)
    finally:
        await mgr.stop()
    store.save()
    print(f"{len(found)} controller(s) replied.")
    _print_devices(store)


def main() -> None:
    args = _parser().parse_args()
    notes = []
    if args.cache is None and (moved := migrate_legacy_cache(default_cache_path())):
        notes.append(f"moved the device list from {moved} to {default_cache_path()}")
    store = DeviceStore(args.cache)
    store.load()
    termination = SEND_TERMINATIONS[args.send_termination]
    if args.command in ("discover", "list"):
        for note in notes:
            print(f"xc-tool: {note}", file=sys.stderr)
    if args.command == "discover":
        asyncio.run(_discover(store, args, termination))
    elif args.command == "list":
        _print_devices(store)
    else:
        from .app import XCApp

        app = XCApp(store, termination, args.config)
        app.startup_notes = notes
        app.run()
