"""Modbus as it arrives from a client: Modbus TCP, or RTU frames sent over TCP."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

READS = (0x03, 0x04)
FIXED_SIZE = (0x01, 0x02, 0x03, 0x04, 0x05, 0x06)  # RTU requests that are always 8 bytes long
MOST_REGISTERS = 125

ILLEGAL_FUNCTION = 0x01
ILLEGAL_VALUE = 0x03
NO_ANSWER = 0x0B


class BadFrame(Exception):
    """The bytes make no sense. The place of the next frame is unknown, so the connection must end."""


def checksum(data: bytes) -> bytes:
    remainder = 0xFFFF
    for byte in data:
        remainder ^= byte
        for _ in range(8):
            carry = remainder & 1
            remainder >>= 1
            if carry:
                remainder ^= 0xA001
    return remainder.to_bytes(2, "little")


def sealed(data: bytes) -> bytes:
    """The data with its checksum behind it, as RTU wants it."""
    return data + checksum(data)


def is_sealed(frame: bytes) -> bool:
    return len(frame) > 3 and checksum(frame[:-2]) == frame[-2:]


@dataclass(frozen=True)
class Request:
    unit: int
    pdu: bytes  # function code and data
    number: bytes | None = None  # transaction number of Modbus TCP; None means RTU

    @property
    def function(self) -> int:
        return self.pdu[0]

    @property
    def rtu(self) -> bytes:
        return sealed(bytes([self.unit]) + self.pdu)

    @property
    def is_good_read(self) -> bool:
        count = int.from_bytes(self.pdu[3:5], "big")
        return self.function in READS and len(self.pdu) == 5 and 1 <= count <= MOST_REGISTERS

    def reply(self, rtu: bytes) -> bytes:
        """What to send to the client for an RTU answer of the inverter."""
        if self.number is None:
            return rtu
        body = rtu[:-2]
        return self.number + b"\x00\x00" + len(body).to_bytes(2, "big") + body

    def error(self, code: int) -> bytes:
        return self.reply(sealed(bytes([self.unit, self.function | 0x80, code])))


def matching_reply(raw: bytes, question: bytes) -> bytes | None:
    """The part of `raw` that answers the RTU `question`, or None.

    Some loggers put two more bytes behind the checksum; these are cut off.
    """
    unit, function = question[0], question[1]
    if len(raw) < 5 or raw[0] != unit:
        return None
    if raw[1] == function | 0x80:
        length = 5
    elif raw[1] != function:
        return None
    elif function in READS:
        size = 2 * int.from_bytes(question[4:6], "big")
        if raw[2] != size:
            return None
        length = 5 + size
    else:
        length = 8
        if raw[2:6] != question[2:6]:
            return None
    reply = raw[:length]
    return reply if len(raw) in (length, length + 2) and is_sealed(reply) else None


class RequestReader:
    """Takes requests from one connection. With mode "auto" the first request decides between tcp and rtu."""

    def __init__(self, stream: asyncio.StreamReader, mode: str = "auto") -> None:
        self._stream = stream
        self._mode = mode
        self._ahead = b""  # read, but not used yet

    async def next(self) -> Request:
        """Raises IncompleteReadError when the client hangs up, and BadFrame."""
        if self._mode == "auto":
            self._mode = self._guess(await self._look(8))
        return await (self._tcp() if self._mode == "tcp" else self._rtu())

    async def _look(self, size: int) -> bytes:
        missing = size - len(self._ahead)
        if missing > 0:
            self._ahead += await self._stream.readexactly(missing)
        return self._ahead[:size]

    async def _take(self, size: int) -> bytes:
        data = await self._look(size)
        self._ahead = self._ahead[size:]
        return data

    @staticmethod
    def _guess(start: bytes) -> str:
        # A read of register 0 also has two zeros where TCP has them, so the checksum is looked at first.
        if start[1] in FIXED_SIZE and is_sealed(start):
            return "rtu"
        if start[2:4] == b"\x00\x00" and 2 <= int.from_bytes(start[4:6], "big") <= 254:
            return "tcp"
        return "rtu"

    async def _tcp(self) -> Request:
        head = await self._take(6)
        length = int.from_bytes(head[4:6], "big")
        if head[2:4] != b"\x00\x00" or not 2 <= length <= 254:
            raise BadFrame("not a Modbus TCP header")
        body = await self._take(length)
        return Request(body[0], body[1:], head[:2])

    async def _rtu(self) -> Request:
        function = (await self._look(2))[1]
        if function in FIXED_SIZE:
            size = 8
        elif function in (0x0F, 0x10):
            size = 9 + (await self._look(7))[6]
        else:
            raise BadFrame(f"RTU function 0x{function:02X} has no known length")
        frame = await self._take(size)
        if not is_sealed(frame):
            raise BadFrame("wrong RTU checksum")
        return Request(frame[0], frame[1:-2])
