"""Drive the TUI headlessly against the fake controller."""

import asyncio

import pytest
from textual.widgets import DataTable, Input, Select, Static

from xc_tool import manager as manager_mod
from xc_tool.app import ConfigScreen, DeviceScreen, DiscoverScreen, XCApp
from xc_tool.sim import FakeController
from xc_tool.store import Device, DeviceStore

from .test_manager import LOOPBACK, free_ports


@pytest.fixture(autouse=True)
def fast_timings(monkeypatch):
    monkeypatch.setattr(manager_mod, "COMMAND_GAP", 0.01)
    monkeypatch.setattr(manager_mod, "FOLLOWUP_DELAY", 0.05)


def text_of(screen, selector: str) -> str:
    return str(screen.query_one(selector, Static).render())


async def open_config(app, pilot) -> ConfigScreen:
    await pilot.press("enter")
    assert isinstance(app.screen, DeviceScreen)
    await pilot.click("#configure")
    assert isinstance(app.screen, ConfigScreen)
    return app.screen


async def test_discover_configure_and_reset(tmp_path):
    port_in, port_out, new_in, new_out = free_ports(4)
    sim = FakeController(
        mac="00:08:DC:75:79:8E",
        controller_id="LOBBY",
        ip=LOOPBACK,
        broadcast_addr=LOOPBACK,
        verbose=False,
        settings={"PORTIN": str(port_in), "PORTOUT": str(port_out)},
    )
    await sim.start()
    store = DeviceStore(tmp_path / "devices.json")
    app = XCApp(store)
    app.manager.accept_loopback = True
    app.manager.broadcast_targets = lambda: [LOOPBACK]
    try:
        async with app.run_test(size=(140, 40)) as pilot:
            # Discover with override ports.
            await pilot.press("o")
            assert isinstance(app.screen, DiscoverScreen)
            app.screen.query_one("#send", Input).value = str(port_in)
            app.screen.query_one("#listen", Input).value = str(port_out)
            await pilot.click("#ok")
            await app.workers.wait_for_complete()
            await pilot.pause(0.2)
            table = app.query_one(DataTable)
            assert table.row_count == 1
            [dev] = list(store)
            assert (dev.controller_id, dev.port_in, dev.port_out) == ("LOBBY", port_in, port_out)

            # The device screen shows the status queried after discovery.
            await pilot.press("enter")
            device_screen = app.screen
            assert isinstance(device_screen, DeviceScreen)
            await app.workers.wait_for_complete()
            await pilot.pause(0.3)
            assert text_of(device_screen, "#v-runtime").startswith("0 h")
            assert text_of(device_screen, "#v-configured") == "yes"

            # Change both ports and behaviour settings, and save.
            await pilot.click("#configure")
            config = app.screen
            assert isinstance(config, ConfigScreen)
            config.query_one("#PORTIN", Input).value = str(new_in)
            config.query_one("#PORTOUT", Input).value = str(new_out)
            config.query_one("#ID", Input).value = "HALL"
            config.query_one("#ACK", Select).value = "ON"
            await pilot.click("#save")
            await app.workers.wait_for_complete()
            assert app.screen is device_screen
            assert (dev.port_in, dev.port_out) == (new_in, new_out)
            assert dev.controller_id == "HALL" and dev.known["ACK"] == "ON"
            assert new_out in app.manager.listening_ports
            await pilot.pause(0.3)
            assert text_of(device_screen, "#v-controller_id") == "HALL"
            assert "Acknowledgement: On" in text_of(device_screen, "#known")

            await asyncio.sleep(1.0)
            assert (sim.port_in, sim.port_out) == (new_in, new_out) and sim.id == "HALL"
            assert await app.manager.ping(dev)

            # Factory reset, with confirmation.
            sim.reboot_time = 0.2
            await pilot.click("#factory-reset")
            await pilot.click("#yes")
            await app.workers.wait_for_complete()
            assert (dev.port_in, dev.port_out) == (5000, 5000)
            assert dev.controller_id == "00:08:DC:75:79:8E" and dev.known == {}
            await asyncio.sleep(1.0)
            assert sim.id == "00:08:DC:75:79:8E"

            # Clear the list.
            await pilot.press("escape")
            await pilot.press("C")
            await pilot.click("#yes")
            await pilot.pause(0.2)
            assert len(store) == 0 and table.row_count == 0
    finally:
        sim.stop()


async def test_discover_port_inputs_have_fixed_size(tmp_path):
    app = XCApp(DeviceStore(tmp_path / "devices.json"))
    app.manager.accept_loopback = True
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.press("o")
        send = app.screen.query_one("#send", Input)
        hint = app.screen.query("Label.hint").first()
        send.value = ""
        await pilot.pause()
        region, hint_region = send.region, hint.region
        for ch in "1234567":
            await pilot.press(ch)
            await pilot.pause()
            assert send.region == region
            assert hint.region == hint_region
        assert send.value == "12345"
        assert send.content_size.width == 6


async def test_config_validation_rejects_bad_input(tmp_path):
    store = DeviceStore(tmp_path / "devices.json")
    store.add(Device(ip=LOOPBACK, controller_id="X"))
    app = XCApp(store)
    app.manager.accept_loopback = True
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await open_config(app, pilot)
        await pilot.click("#save")
        assert "nothing to change" in str(screen.query_one("#error").render())
        screen.query_one("#FIXEDIP", Input).value = "300.1.1.1"
        await pilot.pause(0.5)  # two quick clicks would register as a double click
        await pilot.click("#save")
        await pilot.pause()
        assert "not a valid IPv4" in str(screen.query_one("#error").render())
        assert app.screen is screen


async def test_require_id_needs_a_known_controller_id(tmp_path):
    store = DeviceStore(tmp_path / "devices.json")
    store.add(Device(ip=LOOPBACK))  # outgoing prefix off: ID unknown
    app = XCApp(store)
    app.manager.accept_loopback = True
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await open_config(app, pilot)
        screen.query_one("#REQUIREID", Select).value = "YES"
        await pilot.click("#save")
        await pilot.pause()
        assert "controller ID is unknown" in str(screen.query_one("#error").render())
        screen.query_one("#ID", Input).value = "bad id"
        await pilot.pause(0.5)
        await pilot.click("#save")
        await pilot.pause()
        assert "Controller ID: unsupported character" in str(screen.query_one("#error").render())


async def test_destination_ip_input_is_usable(tmp_path, monkeypatch):
    # With the controller on a local network, the "This machine" button is shown too.
    monkeypatch.setattr("xc_tool.app.net.local_ip_for", lambda ip: "10.0.0.2")
    store = DeviceStore(tmp_path / "devices.json")
    store.add(Device(ip="10.0.0.5", controller_id="X"))
    app = XCApp(store)
    app.manager.accept_loopback = True
    async with app.run_test(size=(120, 40)) as pilot:
        screen = await open_config(app, pilot)
        dest = screen.query_one("#DESTIP", Input)
        assert dest.content_size.width >= 16  # "255.255.255.255" + cursor
        await pilot.click("#dest-me")
        assert dest.value == "10.0.0.2"
        dest.value = ""
        dest.focus()
        for ch in "192.168.100.200":
            await pilot.press(ch)
        assert dest.value == "192.168.100.200"
