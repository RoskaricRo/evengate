"""All settings come from environment variables. This table is the whole list for reading."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from ipaddress import ip_address


def number(lowest: float, highest: float, kind: type = int) -> Callable[[str], float]:
    def parse(text: str) -> float:
        try:
            value = kind(text)
        except ValueError:
            raise ValueError("is not a number") from None
        if not lowest <= value <= highest:
            raise ValueError(f"must be from {lowest} to {highest}")
        return value
    return parse


def one_of(*words: str) -> Callable[[str], str]:
    def parse(text: str) -> str:
        for word in words:
            if text.lower() == word.lower():
                return word
        raise ValueError(f"must be one of: {', '.join(words)}")
    return parse


def yes_no(text: str) -> bool:
    if text.lower() in ("yes", "true", "on", "1"):
        return True
    if text.lower() in ("no", "false", "off", "0"):
        return False
    raise ValueError("must be yes or no")


def addresses(text: str) -> frozenset[str]:
    try:
        return frozenset(str(ip_address(part.strip())) for part in text.split(",") if part.strip())
    except ValueError:
        raise ValueError("must be IP addresses with commas between them") from None


# field: (environment variable, default or None when it must be set, how to read it)
READING = {
    "solarman_host": ("SOLARMAN_HOST", None, str),
    "solarman_serial": ("SOLARMAN_SERIAL", None, number(1, 2**32 - 1)),
    "solarman_port": ("SOLARMAN_PORT", "8899", number(1, 65535)),
    "slave_id": ("SOLARMAN_MB_SLAVE_ID", "1", number(1, 247)),
    "socket_timeout": ("SOLARMAN_SOCKET_TIMEOUT", "15", number(1, 300, float)),
    "error_correction": ("SOLARMAN_V5_ERROR_CORRECTION", "no", yes_no),
    "listen_host": ("PROXY_LISTEN_HOST", "0.0.0.0", str),
    "listen_port": ("PROXY_LISTEN_PORT", "1502", number(1, 65535)),
    "protocol": ("PROXY_PROTOCOL_MODE", "auto", one_of("auto", "tcp", "rtu")),
    "request_timeout": ("PROXY_REQUEST_TIMEOUT", "20", number(1, 600, float)),
    "max_retries": ("PROXY_MAX_RETRIES", "2", number(0, 10)),
    "retry_backoff": ("PROXY_RETRY_BACKOFF_SECONDS", "1.5", number(0, 60, float)),
    "idle_timeout": ("PROXY_CLIENT_IDLE_TIMEOUT", "300", number(0, 86400, float)),
    "status_port": ("PROXY_STATUS_PORT", "0", number(0, 65535)),
    "log_level": ("PROXY_LOG_LEVEL", "INFO", one_of("DEBUG", "INFO", "WARNING", "ERROR")),
}
WRITING = {
    "port": ("PROXY_WRITE_PORT", "0", number(0, 65535)),
    "is_open": ("PROXY_WRITE_OPEN", "no", yes_no),
    "clients": ("PROXY_WRITE_CLIENTS", "", addresses),
    "max_grid_w": ("PROXY_WRITE_MAX_GRID_W", "5000", number(1000, 15000)),
    "min_soc": ("PROXY_WRITE_MIN_SOC", "21", number(15, 100)),
    "max_charge_a": ("PROXY_WRITE_MAX_CHARGE_A", "10", number(1, 20)),
    "watchdog_minutes": ("PROXY_WATCHDOG_MINUTES", "15", number(5, 120)),
    "watchdog_file": ("PROXY_WATCHDOG_FILE", "pysolarmanproxy-write-watchdog.json", str),
    "max_per_day": ("PROXY_WRITE_MAX_PER_DAY", "700", number(1, 2000)),
}


def _value(env: Mapping[str, str], row: tuple):
    name, default, parse = row
    text = env.get(name, "").strip() or default
    if text is None:
        raise ValueError(f"{name} is missing")
    try:
        return parse(text)
    except ValueError as mistake:
        raise ValueError(f"{name} {mistake}") from None


@dataclass(frozen=True)
class WriteSettings:
    """The write door. Without a port it does not exist, and unless it is open it only reads."""

    port: int = 0
    is_open: bool = False
    clients: frozenset[str] = frozenset()
    max_grid_w: int = 5000
    min_soc: int = 21
    max_charge_a: int = 10
    max_per_day: int = 700
    watchdog_minutes: int = 15
    watchdog_file: str = "pysolarmanproxy-write-watchdog.json"
    problem: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> WriteSettings:
        """A mistake closes the door, but never stops the reading."""
        port = 0
        try:
            port = _value(env, WRITING["port"])
            found = cls(**{field: _value(env, row) for field, row in WRITING.items()})
            if found.is_open and not found.clients:
                raise ValueError("PROXY_WRITE_CLIENTS is missing")
            return found
        except ValueError as mistake:
            return cls(port=port, problem=str(mistake))


@dataclass(frozen=True)
class Settings:
    solarman_host: str
    solarman_serial: int
    solarman_port: int
    slave_id: int
    socket_timeout: float
    error_correction: bool
    listen_host: str
    listen_port: int
    protocol: str
    request_timeout: float
    max_retries: int
    retry_backoff: float
    idle_timeout: float
    status_port: int
    log_level: str
    write: WriteSettings
    unknown: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Raises ValueError with the name of the variable that is wrong."""
        env = os.environ if env is None else env
        known = {row[0] for row in (*READING.values(), *WRITING.values())}
        unknown = sorted(n for n in env if n.startswith(("PROXY_", "SOLARMAN_")) and n not in known)
        values = {field: _value(env, row) for field, row in READING.items()}
        return cls(**values, write=WriteSettings.from_env(env), unknown=tuple(unknown))
