"""A made-up Solarman logger with an inverter behind it. Speaks Solarman V5 and remembers every request."""

import asyncio
import struct

from pysolarmanproxy_write.frames import is_sealed, sealed

SERIAL = 1234567890


class FakeLogger:
    def __init__(self) -> None:
        self.registers = {n: 0 for n in range(0x10000)}
        self.registers.update({128: 5, 191: 500, **{n: 21 for n in range(166, 172)}})
        self.requests: list[bytes] = []  # every Modbus request that reached the "inverter"
        self.on_write = "ok"  # ok, deaf, refuse, lost answer, lost request
        self.silent = False
        self.extra_bytes = False
        self.connections = 0
        self.busy = 0
        self.overlap = False
        self._writers: set = set()

    async def start(self, port: int = 0) -> int:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", port)
        return self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self._server.close()
        self.drop()

    def drop(self) -> None:
        for writer in self._writers:
            writer.close()

    @property
    def writes(self) -> list[tuple[int, int]]:
        """Register and value of each request that is not a read. A write that looks different is an error."""
        out = []
        for r in self.requests:
            if r[1] not in (3, 4):
                assert r[:2] == b"\x01\x10" and r[4:7] == b"\x00\x01\x02" and len(r) == 11, r.hex(" ")
                out.append((int.from_bytes(r[2:4], "big"), int.from_bytes(r[7:9], "big")))
        return out

    async def _client(self, reader, writer) -> None:
        self.connections += 1
        self._writers.add(writer)
        try:
            while True:
                head = await reader.readexactly(11)
                body = await reader.readexactly(int.from_bytes(head[1:3], "little") + 2)
                assert head[0] == 0xA5 and head[4] == 0x45 and int.from_bytes(head[7:11], "little") == SERIAL
                request = body[15:-2]
                assert is_sealed(request)
                self.requests.append(request)
                self.overlap |= self.busy > 0
                self.busy += 1
                await asyncio.sleep(0.002)
                self.busy -= 1
                answer = self._inverter(request)
                if answer is None:
                    if not self.silent:
                        writer.close()
                        return
                    continue
                payload = b"\x02\x01" + bytes(12) + answer + (b"\x00\x00" if self.extra_bytes else b"")
                frame = b"\xa5" + struct.pack("<H", len(payload)) + b"\x10\x15" + head[5:11] + payload
                writer.write(frame + bytes([sum(frame[1:]) & 0xFF, 0x15]))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    def _inverter(self, r: bytes) -> bytes | None:
        if self.silent:
            return None
        start, number = struct.unpack(">HH", r[2:6])
        if r[1] in (3, 4):
            values = b"".join(struct.pack(">H", self.registers[start + i]) for i in range(number))
            return sealed(r[:2] + bytes([len(values)]) + values)
        if self.on_write == "refuse":
            return sealed(bytes([r[0], r[1] | 0x80, 3]))
        if self.on_write == "lost request":
            return None
        if self.on_write != "deaf":
            for i in range(number):
                self.registers[start + i] = int.from_bytes(r[7 + 2 * i:9 + 2 * i], "big")
        return None if self.on_write == "lost answer" else sealed(r[:6])
