from xc_tool.store import Device, DeviceStore, default_cache_path


def test_cache_path_respects_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert default_cache_path() == tmp_path / "nexmosphere-xc" / "devices.json"
    monkeypatch.delenv("XDG_CACHE_HOME")
    assert default_cache_path().parts[-3:] == (".cache", "nexmosphere-xc", "devices.json")


def test_roundtrip_excludes_runtime_state(tmp_path):
    path = tmp_path / "sub" / "devices.json"
    store = DeviceStore(path)
    dev = store.add(
        Device(
            mac="00:08:DC:75:79:8E",
            controller_id="LOBBY",
            ip="10.0.0.5",
            port_in=5071,
            port_out=5171,
            known={"PORTIN": "5071"},
        )
    )
    dev.seen_this_session = dev.is_new = True
    store.save()

    loaded = DeviceStore(path)
    loaded.load()
    got = loaded.get(dev.uid)
    assert got == dev
    assert (got.seen_this_session, got.is_new, got.reachable) == (False, False, None)


def test_load_tolerates_missing_and_corrupt(tmp_path):
    store = DeviceStore(tmp_path / "devices.json")
    store.load()
    assert len(store) == 0
    store.path.write_text("{nope")
    store.load()
    assert len(store) == 0


def test_find_prefers_mac_and_avoids_conflicting_merges():
    store = DeviceStore()
    a = store.add(Device(mac="AA:AA:AA:AA:AA:AA", controller_id="LOBBY", ip="10.0.0.5"))
    b = store.add(Device(controller_id="HALL", ip="10.0.0.6"))
    assert store.find(mac="AA:AA:AA:AA:AA:AA", ip="10.0.0.6") is a
    assert store.find(controller_id="HALL") is b
    assert store.find(ip="10.0.0.5") is a
    # Same IP but a different MAC is a different device.
    assert store.find(mac="BB:BB:BB:BB:BB:BB", ip="10.0.0.5") is None
    # Same IP but a different controller ID is a different device.
    assert store.find(controller_id="OTHER", ip="10.0.0.5") is None
