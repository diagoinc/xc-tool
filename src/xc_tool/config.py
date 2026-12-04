"""User configuration, by default in ``$XDG_CONFIG_HOME/xc-tool/config.toml``."""

from __future__ import annotations

import json
import tomllib
from dataclasses import asdict, dataclass, fields
from pathlib import Path


@dataclass
class Config:
    theme: str | None = None  # Textual theme name, e.g. "nord"

    @classmethod
    def load(cls, path: Path) -> Config:
        """Read the config, ignoring a missing or unreadable file and unknown keys."""
        try:
            data = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            return cls()
        known = {f.name: f.type for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known and isinstance(v, str)})

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Values are strings so far. A JSON string literal is a valid TOML basic string.
        lines = ["# xc-tool configuration"]
        lines += [f"{k} = {json.dumps(v)}" for k, v in asdict(self).items() if v is not None]
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines) + "\n")
        tmp.replace(path)
