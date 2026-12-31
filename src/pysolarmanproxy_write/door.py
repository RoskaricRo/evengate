"""The write door: the only place where a write can pass to the inverter.

It lets through one function (0x10), one register at a time, and only the registers and values below.
Everything else is refused before anything is sent to the logger. See WRITE-DOOR.md.
"""

from __future__ import annotations

import logging
import struct
import time
from collections import deque

from .frames import ILLEGAL_FUNCTION, ILLEGAL_VALUE, NO_ANSWER, Request, sealed
from .link import LoggerLink, NoAnswer
from .settings import WriteSettings

WRITE_MULTIPLE = 0x10
READ_HOLDING = 0x03

ILLEGAL_ADDRESS = 0x02
DEVICE_FAILURE = 0x04
BUSY = 0x06

GRID_CURRENT = 128  # A
PROGRAM_SOC = range(166, 172)  # %
PROGRAM_CHARGING = range(172, 178)  # 0 off, 1 grid
GRID_LIMIT = 191  # x 10 W
LOWEST_GRID_LIMIT_W = 1000

DAY = 24 * 3600.0
BURST_SECONDS, BURST_WRITES = 600.0, 60  # one plan is at most 14 values, stopping 13, putting saved settings back 14, resuming 14
STEP_TIMEOUT = 5.0  # seconds for one question to the logger
LONGEST_WAIT = 10.0  # a write that had to wait longer in the queue is old, and is dropped
PAUSE_AFTER_DOUBT = 60.0  # Solarman repeats a failed write by itself; this stops the second try


class Refused(Exception):
    """`fault` is True when the write was allowed, but the logger or the inverter did not do it."""

    def __init__(self, code: int, reason: str, fault: bool = False) -> None:
        super().__init__(reason)
        self.code = code
        self.fault = fault


class WriteDoor:
    def __init__(self, settings: WriteSettings, slave_id: int, link: LoggerLink, logger: logging.Logger) -> None:
        self._settings = settings
        self._slave_id = slave_id
        self._link = link
        self._logger = logger.getChild("door")
        self._sent: deque[float] = deque()
        self._doubt_until = 0.0
        self.blocked = ""  # why no client may write now; set by the watchdog
        self.clock = time.monotonic

    def allowed(self, register: int) -> range | None:
        """The values a register may get, or None when it may not be written at all."""
        s = self._settings
        if register == GRID_LIMIT:
            return range(LOWEST_GRID_LIMIT_W // 10, s.max_grid_w // 10 + 1)
        if register == GRID_CURRENT:
            return range(1, s.max_charge_a + 1)
        if register in PROGRAM_SOC:
            return range(s.min_soc, 101)
        if register in PROGRAM_CHARGING:
            return range(0, 2)
        return None

    def check(self, request: Request, address: str) -> tuple[int, int]:
        """Register and value of a write that may pass. Sends nothing."""
        if not self._settings.is_open:
            raise Refused(ILLEGAL_FUNCTION, "the write door is closed")
        if request.function != WRITE_MULTIPLE:
            raise Refused(ILLEGAL_FUNCTION, f"function 0x{request.function:02X} is never allowed")
        if address not in self._settings.clients:
            raise Refused(ILLEGAL_FUNCTION, f"{address} is not in PROXY_WRITE_CLIENTS")
        if self.blocked:
            raise Refused(BUSY, self.blocked)
        if request.unit != self._slave_id:
            raise Refused(ILLEGAL_ADDRESS, f"unit {request.unit} is not the inverter")
        pdu = request.pdu
        if len(pdu) != 8 or pdu[3:6] != b"\x00\x01\x02":
            raise Refused(ILLEGAL_ADDRESS, "only one register at a time")
        register, value = struct.unpack(">H", pdu[1:3])[0], struct.unpack(">H", pdu[6:8])[0]
        values = self.allowed(register)
        if values is None:
            raise Refused(ILLEGAL_ADDRESS, f"register {register} is not on the list")
        if value not in values:
            raise Refused(ILLEGAL_VALUE, f"register {register}: {value} is outside {values[0]} to {values[-1]}")
        return register, value

    async def write(self, request: Request, address: str) -> bytes:
        """Writes once, reads back, and gives the RTU answer for the client. Raises Refused."""
        register, value = self.check(request, address)
        await self.change(register, value, address)
        return sealed(request.rtu[:6])

    async def change(self, register: int, value: int, who: str, own: bool = False) -> None:
        """`own` is for the watchdog: a few safe values, which the count of the other writes must not stop."""
        values = self.allowed(register)
        if values is None or value not in values:
            raise Refused(ILLEGAL_VALUE, f"register {register}: {value} is not allowed")
        question = sealed(struct.pack(">BBHHBH", self._slave_id, WRITE_MULTIPLE, register, 1, 2, value))
        arrived = self.clock()
        async with self._link.alone() as ask:
            if self.clock() - arrived > LONGEST_WAIT:
                raise Refused(BUSY, f"register {register}: waited too long for the logger, dropped", True)
            if self.blocked and not own:  # the watchdog began while this write waited
                raise Refused(BUSY, self.blocked)
            old = await self._read(ask, register)
            if old is None:
                raise Refused(NO_ANSWER, f"register {register}: no present value, so nothing was written", True)
            if old == value:
                self._logger.info("register %s already has %s, nothing written", register, value)
                return
            self._may_send(register, own)
            self._sent.append(self.clock())
            try:
                reply = await ask(question, STEP_TIMEOUT)
            except NoAnswer:
                reply = b""  # not repeated; the read back shows what happened
            if reply[1:2] == bytes([WRITE_MULTIPLE | 0x80]):
                raise Refused(reply[2], f"register {register}: the inverter refused {value} with code {reply[2]}", True)
            now = await self._read(ask, register, value)
            if now != value:
                self._doubt_until = self.clock() + PAUSE_AFTER_DOUBT
                raise Refused(DEVICE_FAILURE, f"register {register}: {value} was sent (before {old}), but it reads {now}", True)
            self._link.counts.writes += 1
            self._logger.info("register %s changed from %s to %s for %s", register, old, value, who)

    def _may_send(self, register: int, own: bool = False) -> None:
        now = self.clock()
        if now < self._doubt_until:
            raise Refused(BUSY, f"register {register}: the last write is in doubt, pause of {PAUSE_AFTER_DOUBT:.0f} s")
        if own:
            return
        while self._sent and now - self._sent[0] >= DAY:
            self._sent.popleft()
        if len(self._sent) >= self._settings.max_per_day:
            raise Refused(BUSY, f"register {register}: {len(self._sent)} writes in 24 hours, no more")
        if sum(now - t < BURST_SECONDS for t in self._sent) >= BURST_WRITES:
            raise Refused(BUSY, f"register {register}: {BURST_WRITES} writes in 10 minutes, no more")

    async def _read(self, ask, register: int, hoped: int | None = None) -> int | None:
        """The present value. Reading is harmless, so it may be tried a second time, also when it is not as hoped."""
        question = sealed(struct.pack(">BBHH", self._slave_id, READ_HOLDING, register, 1))
        value = None
        for _ in range(2):
            try:
                reply = await ask(question, STEP_TIMEOUT)
            except NoAnswer:
                continue
            if reply[1] == READ_HOLDING:
                value = int.from_bytes(reply[3:5], "big")
                if hoped is None or value == hoped:
                    break
        return value
