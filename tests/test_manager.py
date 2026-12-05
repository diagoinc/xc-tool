"""End-to-end tests against the fake controller over loopback."""

import asyncio
import socket

import pytest

from xc_tool import manager as manager_mod
from xc_tool.manager import XCManager
from xc_tool.sim import FakeController
from xc_tool.store import Device, DeviceStore

LOOPBACK = "127.0.0.1"


def free_ports(n: int) -> list[int]:
    socks = [socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(n)]
    for s in socks:
        s.bind(("", 0))
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


@pytest.fixture(autouse=True)
def fast_timings(monkeypatch):
    monkeypatch.setattr(manager_mod, "COMMAND_GAP", 0.01)
    monkeypatch.setattr(manager_mod, "FOLLOWUP_DELAY", 0.05)


@pytest.fixture
async def env(tmp_path):
    started: list = []

    async def make_sim(**kw) -> FakeController:
        sim = FakeController(broadcast_addr=LOOPBACK, ip=LOOPBACK, verbose=False, **kw)
        await sim.start()
        started.append(sim)
        return sim

    store = DeviceStore(tmp_path / "devices.json")
    mgr = XCManager(store, broadcast_targets=lambda: [LOOPBACK], accept_loopback=True)
    await mgr.start()
    yield mgr, make_sim
    await mgr.stop()
    for sim in started:
        sim.stop()


async def test_discover_configured_device(env):
    mgr, make_sim = env
    port_in, port_out = free_ports(2)
    await make_sim(
        mac="00:08:DC:75:79:8E",
        controller_id="LOBBY",
        settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)},
    )

    found = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)

    assert len(found) == 1
    dev = found[0]
    assert (dev.controller_id, dev.mac, dev.ip) == ("LOBBY", "00:08:DC:75:79:8E", LOOPBACK)
    assert (dev.port_in, dev.port_out) == (port_in, port_out)
    assert dev.reachable is True and dev.is_new and dev.seen_this_session
    assert port_out in mgr.listening_ports


async def test_discover_without_prefix_gets_mac_by_query(env):
    mgr, make_sim = env
    port_in, port_out = free_ports(2)
    await make_sim(
        mac="02:00:00:00:00:01",
        settings={"PORTIN": str(port_in), "PORTOUT": str(port_out), "PREFIX": "NO"},
    )

    [dev] = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)

    assert dev.controller_id is None
    assert dev.mac == "02:00:00:00:00:01"


async def test_rediscovery_merges_with_cached_entry(env):
    mgr, make_sim = env
    port_in, port_out = free_ports(2)
    cached = mgr.store.add(
        Device(
            mac="00:08:DC:75:79:8E", controller_id="OLDNAME", ip="10.9.9.9", port_in=1, port_out=2
        )
    )
    await make_sim(
        mac="00:08:DC:75:79:8E",
        controller_id="NEWNAME",
        settings={"PORTIN": str(port_in), "PORTOUT": str(port_out), "PREFIX": "NO"},
    )

    await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)

    assert list(mgr.store) == [cached]
    assert (cached.ip, cached.port_in, cached.port_out) == (LOOPBACK, port_in, port_out)
    assert not cached.is_new and cached.seen_this_session


async def test_config_port_change_updates_entry(env):
    mgr, make_sim = env
    port_in, port_out, new_in, new_out = free_ports(4)
    sim = await make_sim(
        mac="00:08:DC:75:79:8E",
        controller_id="LOBBY",
        settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)},
    )
    [dev] = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)

    result = await mgr.apply_config(
        dev, {"PORTIN": str(new_in), "PORTOUT": str(new_out), "TERMINATION": "00"}, save=True
    )

    assert result.nacks == 0 and result.acks == 4
    assert (dev.port_in, dev.port_out) == (new_in, new_out)
    assert new_out in mgr.listening_ports  # already when apply_config returns
    assert dev.known == {"PORTIN": str(new_in), "PORTOUT": str(new_out), "TERMINATION": "00"}
    assert not dev.unsaved
    await asyncio.sleep(1.0)  # the simulator applies settings shortly after SAVE!
    assert (sim.port_in, sim.port_out) == (new_in, new_out)
    # The device answers at the new ports.
    assert await mgr.ping(dev)
    assert dev.reachable is True
    # And the change was persisted.
    reloaded = DeviceStore(mgr.store.path)
    await asyncio.sleep(0.6)
    reloaded.load()
    assert reloaded.get(dev.uid).port_in == new_in


async def test_config_initiate_marks_unsaved_and_fixed_ip_moves_entry(env):
    mgr, make_sim = env
    port_in, port_out = free_ports(2)
    await make_sim(
        mac="00:08:DC:75:79:8E", settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)}
    )
    [dev] = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)

    result = await mgr.apply_config(dev, {"MODE": "FIXEDIP", "FIXEDIP": "10.1.2.3"}, save=False)

    assert dev.unsaved and dev.ip == "10.1.2.3"
    assert result.nacks == 0


async def test_dhcp_switch_needs_rediscovery(env):
    mgr, make_sim = env
    port_in, port_out = free_ports(2)
    await make_sim(
        mac="00:08:DC:75:79:8E", settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)}
    )
    [dev] = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)

    result = await mgr.apply_config(dev, {"MODE": "DHCP"}, save=True)

    assert dev.needs_rediscovery
    assert any("DHCP" in w for w in result.warnings)
    # The background verification rediscovers it (the simulator keeps its address).
    for _ in range(50):
        if not dev.needs_rediscovery:
            break
        await asyncio.sleep(0.1)
    assert not dev.needs_rediscovery and dev.ip == LOOPBACK


async def test_blink(env):
    mgr, make_sim = env
    port_in, port_out = free_ports(2)
    sim = await make_sim(
        mac="00:08:DC:75:79:8E", settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)}
    )
    [dev] = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)

    assert mgr.blink(dev)
    await asyncio.sleep(0.2)
    assert sim.received[-1] == "N000B[BLINK!]"


async def test_nack_is_reported(env):
    mgr, make_sim = env
    port_in, port_out = free_ports(2)
    sim = await make_sim(
        mac="00:08:DC:75:79:8E",
        controller_id="LOBBY",
        settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)},
    )
    [dev] = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)
    sim.handle = lambda body: False  # reject everything

    result = await mgr.apply_config(dev, {"DESTIP": "BROADCAST"}, save=False)

    assert result.nacks == 2
    assert any("NACK" in w for w in result.warnings)


async def test_discovery_queries_runtime_and_configured(env):
    mgr, make_sim = env
    port_in, port_out = free_ports(2)
    await make_sim(
        mac="00:08:DC:75:79:8E",
        controller_id="LOBBY",
        settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)},
    )

    [dev] = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)

    assert dev.configured is True
    assert dev.runtime == "00000HOUR" and dev.runtime_at is not None
    mgr._on_datagram(b"FROMID=LOBBY:N000B[CONFIGURED=NO]\r\n", (LOOPBACK, port_in), port_out)
    assert dev.configured is False


async def test_behaviour_settings_update_id_and_toid_prefix(env):
    mgr, make_sim = env
    port_in, port_out = free_ports(2)
    sim = await make_sim(
        mac="00:08:DC:75:79:8E",
        controller_id="LOBBY",
        settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)},
    )
    [dev] = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)

    result = await mgr.apply_config(
        dev, {"ID": "HALL", "REQUIREID": "YES", "ACK": "ON", "INDEXNR": "ON"}, save=True
    )

    assert result.nacks == 0 and result.acks == 5
    # The batch itself went out without a TOID prefix: REQUIREID only applies once saved.
    assert not any(r.startswith("TOID=") for r in sim.received)
    assert dev.controller_id == "HALL" and dev.require_id and dev.known["ACK"] == "ON"
    await asyncio.sleep(1.0)
    assert sim.id == "HALL" and sim.settings["REQUIREID"] == "YES"
    assert await mgr.ping(dev)
    assert sim.received[-1] == "TOID=HALL:N000B[MAC?]"


@pytest.mark.parametrize("factory", [False, True])
async def test_reset_returns_entry_to_defaults(env, factory):
    mgr, make_sim = env
    port_in, port_out = free_ports(2)
    sim = await make_sim(
        mac="00:08:DC:75:79:8E",
        controller_id="LOBBY",
        settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)},
    )
    sim.reboot_time = 0.2
    [dev] = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)
    dev.known = {"PORTIN": str(port_in), "ID": "LOBBY", "ACK": "ECHO"}
    dev.unsaved = True

    result = await mgr.reset(dev, factory=factory)

    assert result.nacks == 0 and result.acks == 1
    assert (dev.port_in, dev.port_out) == (5000, 5000)
    assert dev.needs_rediscovery and not dev.unsaved and not dev.require_id
    if factory:
        assert dev.controller_id == "00:08:DC:75:79:8E" and dev.known == {}
        assert dev.configured is False
    else:
        assert dev.controller_id == "LOBBY" and dev.known == {"ID": "LOBBY"}
        assert dev.configured is None
    await asyncio.sleep(1.0)  # let the simulator finish rebooting before teardown
    assert sim.id == ("00:08:DC:75:79:8E" if factory else "LOBBY")
    assert sim.port_in == 5000


async def test_ignores_loopback_by_default(tmp_path):
    port_in, port_out = free_ports(2)
    sim = FakeController(
        mac="00:08:DC:75:79:8E",
        broadcast_addr=LOOPBACK,
        ip=LOOPBACK,
        verbose=False,
        settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)},
    )
    await sim.start()
    mgr = XCManager(DeviceStore(tmp_path / "devices.json"), broadcast_targets=lambda: [LOOPBACK])
    await mgr.start()
    try:
        found = await mgr.discover(send_port=port_in, listen_port=port_out, duration=0.4)
    finally:
        await mgr.stop()
        sim.stop()
    assert sim.received  # the request went out, but the reply was ignored
    assert found == [] and len(mgr.store) == 0
