from xc_tool.paths import default_cache_path, default_config_path, migrate_legacy_cache


def test_paths_respect_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert default_cache_path() == tmp_path / "cache" / "xc-tool" / "devices.json"
    assert default_config_path() == tmp_path / "config" / "xc-tool" / "config.toml"


def test_paths_fall_back_to_home(monkeypatch):
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert default_cache_path().parts[-3:] == (".cache", "xc-tool", "devices.json")
    assert default_config_path().parts[-3:] == (".config", "xc-tool", "config.toml")


def test_migrates_legacy_cache(tmp_path):
    legacy = tmp_path / "nexmosphere-xc" / "devices.json"
    legacy.parent.mkdir()
    legacy.write_text('{"devices": []}')
    path = tmp_path / "xc-tool" / "devices.json"

    assert migrate_legacy_cache(path) == legacy
    assert path.read_text() == '{"devices": []}'
    assert not legacy.parent.exists()  # emptied directory removed
    assert migrate_legacy_cache(path) is None  # nothing left to do


def test_migration_keeps_existing_list_and_other_files(tmp_path):
    legacy = tmp_path / "nexmosphere-xc" / "devices.json"
    legacy.parent.mkdir()
    legacy.write_text("old")
    (legacy.parent / "other").write_text("x")
    path = tmp_path / "xc-tool" / "devices.json"
    path.parent.mkdir()
    path.write_text("new")

    assert migrate_legacy_cache(path) is None
    assert path.read_text() == "new" and legacy.exists()

    path.unlink()
    assert migrate_legacy_cache(path) == legacy
    assert (legacy.parent / "other").exists()  # directory not empty: kept
