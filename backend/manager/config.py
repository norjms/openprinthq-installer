"""Runtime settings, read from the environment."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# Decision 74: the manager listens on 18367, on the host or LAN only, never behind a public proxy.
DEFAULT_PORT = 18367

# TBD: product naming for the installer and manager UI is an open item in the decision log.
# Everything that shows the name reads it from here, so the decision lands in one place.
PRODUCT_NAME = "ArtisanHub installer"


@dataclass(frozen=True)
class Settings:
    bind: str
    port: int
    data_dir: Path

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        return cls(
            bind=env.get("AHI_BIND", "0.0.0.0"),
            port=int(env.get("AHI_PORT", str(DEFAULT_PORT))),
            data_dir=Path(env.get("AHI_DATA_DIR", "/data")),
        )
