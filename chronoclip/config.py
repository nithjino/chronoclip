"""Connection and export settings shared by the web app and the export engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

SPEED_TO_FPS = {"1x": None, "60x": 4, "120x": 8, "300x": 20, "600x": 40}
DEFAULT_REQUEST_TIMEOUT_SECONDS = 0
DEFAULT_MAX_DOWNLOAD_MIB = 10 * 1024
TRUE_VALUES = frozenset({"true", "1", "yes", "y", "on"})


@dataclass(frozen=True)
class ConnectionSettings:
    """Connection-owned facts, independent of export or automation policy."""

    instance_url: str
    token: str = field(repr=False)
    username: str
    password: str = field(repr=False)
    verify_ssl: bool
    request_timeout_seconds: int = DEFAULT_REQUEST_TIMEOUT_SECONDS
    max_download_mib: int = DEFAULT_MAX_DOWNLOAD_MIB


@dataclass(frozen=True, kw_only=True)
class Config(ConnectionSettings):
    """One export: a connection plus what to export."""

    speed: str
    start: datetime
    end: datetime
    full_day: bool = False

    @classmethod
    def from_connection(
        cls,
        connection: ConnectionSettings,
        *,
        speed: str,
        start: datetime,
        end: datetime,
        full_day: bool = False,
    ) -> Config:
        """Combine a resolved connection with one export's settings."""
        return cls(**vars(connection), speed=speed, start=start, end=end, full_day=full_day)


def is_truthy(value: str) -> bool:
    """Return whether an environment-style flag is enabled."""
    return value.strip().casefold() in TRUE_VALUES
