"""A client, and a proxy with a made-up logger behind it."""

import asyncio
import logging
import struct

import pytest

from fake_logger import SERIAL, FakeLogger
from pysolarmanproxy_write.frames import sealed
from pysolarmanproxy_write.server import Proxy
from pysolarmanproxy_write.settings import Settings


def write_pdu(register, *values):
    return struct.pack(">BHHB", 0x10, register, len(values), 2 * len(values)) + b"".join(struct.pack(">H", v) for v in values)


class Client:
    def __init__(self, port, rtu=False, unit=1):
        self.port, self.rtu, self.unit, self.number = port, rtu, unit, 0

    async def __aenter__(self):
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)
        return self

    async def __aexit__(self, *_):
        self.writer.close()

    async def ask(self, pdu, unit=None):
        """The answer without address and checksum; b"" when the proxy hangs up."""
        unit = self.unit if unit is None else unit
        self.number += 1
        frame = sealed(bytes([unit]) + pdu) if self.rtu else struct.pack(">HHHB", self.number, 0, len(pdu) + 1, unit) + pdu
        self.writer.write(frame)
        await self.writer.drain()
        try:
            data = await asyncio.wait_for(self.reader.read(1024), 30)
        except ConnectionError:
            return b""
        if not data:
            return b""
        if self.rtu:
            assert sealed(data[:-2]) == data
            return data[1:-2]
        assert data[:2] == struct.pack(">H", self.number)
        return data[7:]

    async def set(self, register, value):
        return await self.ask(write_pdu(register, value))


@pytest.fixture
async def make(monkeypatch, tmp_path, unused_tcp_port_factory):
    """Starts a logger and a proxy with the given environment."""
    started = []

    async def build(**env):
        logger = FakeLogger()
        port = await logger.start()
        read_port, write_port = unused_tcp_port_factory(), unused_tcp_port_factory()
        base = {
            "SOLARMAN_HOST": "127.0.0.1", "SOLARMAN_PORT": port, "SOLARMAN_SERIAL": SERIAL, "PROXY_LISTEN_HOST": "127.0.0.1",
            "PROXY_LISTEN_PORT": read_port, "PROXY_WRITE_PORT": write_port, "PROXY_WRITE_OPEN": "yes",
            "PROXY_WRITE_CLIENTS": "127.0.0.1", "PROXY_RETRY_BACKOFF_SECONDS": 0, "PROXY_WATCHDOG_FILE": tmp_path / "watchdog.json",
        }
        for name, value in {**base, **env}.items():
            monkeypatch.delenv(name, raising=False)
            if value is not None:
                monkeypatch.setenv(name, str(value))
        proxy = Proxy(Settings.from_env(), logging.getLogger("proxy"))
        await proxy.start()
        started.append((proxy, logger))
        return logger, proxy, read_port, write_port

    yield build
    for proxy, logger in started:
        await asyncio.wait_for(proxy.stop(), 10)
        await logger.stop()
