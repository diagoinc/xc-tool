from xc_tool.app import XCApp
from xc_tool.config import Config
from xc_tool.store import DeviceStore


def test_roundtrip(tmp_path):
    path = tmp_path / "sub" / "config.toml"
    Config(theme='odd "name"').save(path)
    assert Config.load(path).theme == 'odd "name"'
    assert path.read_text().startswith("# xc-tool configuration\n")


def test_load_tolerates_missing_corrupt_and_unknown(tmp_path):
    path = tmp_path / "config.toml"
    assert Config.load(path) == Config()
    path.write_text("theme = [unclosed")
    assert Config.load(path) == Config()
    path.write_text('theme = "nord"\nfuture_option = "x"\n')
    assert Config.load(path) == Config(theme="nord")


async def test_app_applies_and_saves_theme(tmp_path):
    path = tmp_path / "config.toml"
    Config(theme="nord").save(path)
    app = XCApp(DeviceStore(tmp_path / "devices.json"), config_path=path)
    async with app.run_test() as pilot:
        assert app.theme == "nord"
        app.theme = "gruvbox"
        await pilot.pause()
    assert Config.load(path).theme == "gruvbox"


async def test_app_ignores_unknown_theme(tmp_path):
    path = tmp_path / "config.toml"
    Config(theme="no-such-theme").save(path)
    app = XCApp(DeviceStore(tmp_path / "devices.json"), config_path=path)
    async with app.run_test():
        assert app.theme != "no-such-theme"
    assert Config.load(path).theme == "no-such-theme"  # not overwritten without a change
