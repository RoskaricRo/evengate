"""The two ports: one that only reads, and the write door."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from functools import partial

from .door import Refused, WriteDoor
from .frames import ILLEGAL_FUNCTION, ILLEGAL_VALUE, NO_ANSWER, READS, BadFrame, Request, RequestReader
from .link import LoggerLink, NoAnswer
from .settings import Settings


class Proxy:
    def __init__(self, settings: Settings, log: logging.Logger) -> None:
        self._settings = settings
        self._log = log
        self._link = LoggerLink(settings, log)
        self.door = WriteDoor(settings.write, settings.slave_id, self._link, log)
        self.ports: dict[str, asyncio.Server] = {}
        self._talks: set[asyncio.Task] = set()

    async def start(self) -> None:
        s = self._settings
        self.ports["read"] = await self._listen(s.listen_port, None)
        self._log.info("Port %s only reads", s.listen_port)
        if s.write.problem:
            self._log.error("The write door stays closed: %s", s.write.problem)
        if not s.write.port:
            return
        try:
            self.ports["door"] = await self._listen(s.write.port, self.door)
        except OSError as fault:  # reading goes on without the door
            self._log.error("The write door has no port: %s", fault)
            return
        if s.write.is_open:
            self._log.warning(
                "The write door on port %s is OPEN for %s: grid limit up to %s W, level from %s %%, "
                "grid charging up to %s A, at most %s writes a day",
                s.write.port, ", ".join(sorted(s.write.clients)), s.write.max_grid_w, s.write.min_soc,
                s.write.max_charge_a, s.write.max_per_day,
            )
        else:
            self._log.info("The write door on port %s is closed: it only reads", s.write.port)

    async def stop(self) -> None:
        for port in self.ports.values():
            port.close()
        for talk in self._talks:
            talk.cancel()
        await asyncio.gather(*self._talks, return_exceptions=True)
        await self._link.close()

    async def _listen(self, port: int, door: WriteDoor | None) -> asyncio.Server:
        return await asyncio.start_server(partial(self._talk, door), self._settings.listen_host, port)

    async def _talk(self, door: WriteDoor | None, stream: asyncio.StreamReader, out: asyncio.StreamWriter) -> None:
        """One client, from its first byte until one side hangs up."""
        task = asyncio.current_task()
        self._talks.add(task)
        address = out.get_extra_info("peername")[0]
        self._log.info("%s connected", address)
        requests = RequestReader(stream, self._settings.protocol)
        try:
            while True:
                async with asyncio.timeout(self._settings.idle_timeout or None):
                    request = await requests.next()
                out.write(await self._answer(request, address, door))
                await out.drain()
        except BadFrame as fault:
            self._log.warning("%s sent something that is not understood: %s", address, fault)
        except (asyncio.IncompleteReadError, OSError):  # hung up, or silent for too long
            pass
        except asyncio.CancelledError:  # the proxy stops
            pass
        except Exception:
            self._log.exception("%s: unexpected fault", address)
        finally:
            self._talks.discard(task)
            out.close()
            with suppress(OSError):
                await out.wait_closed()
            self._log.info("%s disconnected", address)

    async def _answer(self, request: Request, address: str, door: WriteDoor | None) -> bytes:
        if request.function in READS:
            if not request.is_good_read:
                return request.error(ILLEGAL_VALUE)
            try:
                return request.reply(await self._link.read(request))
            except NoAnswer as fault:
                self._log.warning("%s gets no values: %s", address, fault)
                return request.error(NO_ANSWER)
        if door is None:
            self._log.warning("%s: function 0x%02X refused, this port only reads", address, request.function)
            return request.error(ILLEGAL_FUNCTION)
        try:
            return request.reply(await door.write(request, address))
        except Refused as refusal:
            self._log.warning("%s: write refused: %s", address, refusal)
            return request.error(refusal.code)
