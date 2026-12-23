"""Provisional test deadlines, never production service policies."""

import os
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class Watchdogs:
    barrier: float = 5
    local: float = 10
    multiprocess: float = 20
    network: float = 30
    startup: float = 60
    distributed: float = 60
    cleanup: float = 5
    routine: float = 120
    extended: float = 180

    def __post_init__(self) -> None:
        for field in fields(self):
            limit = 900 if field.name in ("routine", "extended") else 120
            value = getattr(self, field.name)
            if not 0 < value <= limit:
                raise ValueError(f"{field.name} watchdog must be in (0, {limit}] seconds")

    @classmethod
    def from_environment(cls) -> "Watchdogs":
        overrides = {
            field.name: float(os.environ[f"TELEMETRY_TEST_{field.name.upper()}_TIMEOUT"])
            for field in fields(cls)
            if f"TELEMETRY_TEST_{field.name.upper()}_TIMEOUT" in os.environ
        }
        return cls(**overrides)


def validate_overall(seconds: float) -> float:
    if not 0 < seconds <= 3600:
        raise ValueError("Overall execution deadline must be in (0, 3600] seconds")
    return seconds
