"""Where the tool keeps its files, following the XDG base directory specification."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

APP_DIR = "xc-tool"
# Earlier directory names, newest first, whose files are moved to APP_DIR on first use.
LEGACY_CACHE_DIRS = ("nexmosphere-xc",)


def _xdg(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / fallback)


def default_cache_path() -> Path:
    return _xdg("XDG_CACHE_HOME", ".cache") / APP_DIR / "devices.json"


def default_config_path() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / APP_DIR / "config.toml"


def migrate_legacy_cache(path: Path) -> Path | None:
    """Move a device list from a legacy cache directory to ``path`` if there is none there yet.

    Returns the legacy file that was moved, if any. Its directory is removed when left empty.
    """
    if path.exists():
        return None
    for name in LEGACY_CACHE_DIRS:
        legacy = path.parent.parent / name / path.name
        if legacy.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            legacy.replace(path)
            with contextlib.suppress(OSError):  # not empty: keep it
                legacy.parent.rmdir()
            return legacy
    return None
