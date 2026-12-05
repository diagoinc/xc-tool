import pytest


@pytest.fixture(autouse=True)
def isolated_user_files(monkeypatch, tmp_path_factory):
    """Keep every test away from the real device list and configuration file."""
    home = tmp_path_factory.mktemp("xdg")
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
