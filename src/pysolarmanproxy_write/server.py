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
from .status import LONGEST_REQUEST, Counts, answer
from .watchdog import Watchdog


class Proxy:
    def __init__(self, settings: Settings, log: logging.Logger) -> None:
        self._settings = settings
        self._log = log
        self.counts = Counts()
        self._link = LoggerLink(settings, log, self.counts)
        self.door = WriteDoor(settings.write, settings.slave_id, self._link, log)
        self.watchdog = Watchdog(settings.write, self.door, log)
        self._watch: asyncio.Task | None = None
        self.ports: dict[str, asyncio.Server] = {}
        self._talks: set[asyncio.Task] = set()

    async def start(self) -> None:
        s = self._settings
        self.ports["read"] = await self._listen(s.listen_port, None)
        self._log.info("Port %s only reads", s.listen_port)
        if s.status_port:
            try:
                self.ports["status"] = await asyncio.start_server(
                    partial(answer, self.counts, self.watchdog), s.listen_host, s.status_port, limit=LONGEST_REQUEST)
                self._log.info("Port %s shows the numbers of errors, and hears that the controlling program is alive", s.status_port)
            except OSError as fault:  # it is only for counting
                self._log.error("The status page has no port: %s", fault)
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
            self._watch = asyncio.create_task(self.watchdog.run())
            if "status" not in self.ports:
                self._log.warning("Without PROXY_STATUS_PORT the watchdog hears nobody, so it watches nobody")
            self._log.warning(
                "The write door on port %s is OPEN for %s: grid limit up to %s W, level from %s %%, "
                "grid charging up to %s A, at most %s writes a day",
                s.write.port, ", ".join(sorted(s.write.clients)), s.write.max_grid_w, s.write.min_soc,
                s.write.max_charge_a, s.write.max_per_day,
            )
        else:
            self._log.info("The write door on port %s is closed: it only reads", s.write.port)

    async def stop(self) -> None:
        await self.watchdog.stop(self._watch)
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
                reply = await self._link.read(request)
                if reply[1] & 0x80:
                    self.counts.error("read_errors")
                else:
                    self.counts.reads += 1
                return request.reply(reply)
            except NoAnswer as fault:
                self.counts.error("read_errors")
                self._log.warning("%s gets no values: %s", address, fault)
                return request.error(NO_ANSWER)
        if door is None:
            self.counts.writes_refused += 1
            self._log.warning("%s: function 0x%02X refused, this port only reads", address, request.function)
            return request.error(ILLEGAL_FUNCTION)
        try:
            return request.reply(await door.write(request, address))
        except Refused as refusal:
            if refusal.fault:
                self.counts.error("write_errors")
            else:
                self.counts.writes_refused += 1
            self._log.warning("%s: write refused: %s", address, refusal)
            return request.error(refusal.code)
