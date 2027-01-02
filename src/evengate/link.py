"""The one connection to the Solarman logger. Requests go through it one after the other."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

from pysolarmanv5 import NoSocketAvailableError, PySolarmanV5Async, V5FrameError

from .frames import Request, matching_reply
from .settings import Settings
from .status import Counts

FAULTS = (OSError, TimeoutError, NoSocketAvailableError, V5FrameError)

Ask = Callable[[bytes, float], Awaitable[bytes]]


class NoAnswer(Exception):
    """The logger or the inverter gave no usable answer."""


class LoggerLink:
    def __init__(self, settings: Settings, log: logging.Logger, counts: Counts | None = None) -> None:
        self._settings = settings
        self._log = log.getChild("logger")
        self.counts = counts or Counts()
        self._turn = asyncio.Lock()
        self._session: PySolarmanV5Async | None = None

    @asynccontextmanager
    async def alone(self) -> AsyncIterator[Ask]:
        """While this is held, no other request reaches the logger."""
        async with self._turn:
            yield self._ask

    async def read(self, request: Request) -> bytes:
        """The RTU answer to a read. Reading changes nothing, so it is tried again after a fault."""
        tries = self._settings.max_retries + 1
        async with self.alone() as ask:
            for number in range(1, tries + 1):
                with suppress(NoAnswer):
                    return await ask(request.rtu, self._settings.request_timeout)
                if number < tries:
                    await asyncio.sleep(number * self._settings.retry_backoff)
        raise NoAnswer(f"no answer in {tries} tries")

    async def close(self) -> None:
        async with self._turn:
            await self._hang_up()

    async def _ask(self, question: bytes, timeout: float) -> bytes:
        """Sends the question once, never twice. After any fault the next question gets a new connection."""
        answered = False
        try:
            async with asyncio.timeout(timeout):
                raw = await self._exchange(await self._connected(), question)
            reply = matching_reply(raw, question)
            if reply is None:
                raise NoAnswer(f"the answer does not fit the question: {raw.hex(' ')}")
            answered = True
            return reply
        except FAULTS as fault:
            reason = str(fault) or ("no answer in time" if isinstance(fault, TimeoutError) else type(fault).__name__)
            self._log.warning("Request failed: %s", reason)
            raise NoAnswer(reason) from fault
        except NoAnswer as fault:
            self._log.warning("Request failed: %s", fault)
            raise
        finally:
            if not answered:
                self.counts.failed_tries += 1
                await self._hang_up()

    async def _connected(self) -> PySolarmanV5Async:
        if self._session is not None:
            if not self._session.reader_task.done():
                return self._session
            await self._hang_up()
        s = self._settings
        # auto_reconnect must stay off: with it the library repeats the last request, also a write.
        session = PySolarmanV5Async(
            s.solarman_host, s.solarman_serial, port=s.solarman_port, mb_slave_id=s.slave_id, logger=self._log,
            socket_timeout=s.socket_timeout, v5_error_correction=s.error_correction, auto_reconnect=False,
        )
        await session.connect()
        self._session = session
        self._log.info("Connected to the logger")
        return session

    @staticmethod
    async def _exchange(session: PySolarmanV5Async, question: bytes) -> bytes:
        """The library does not notice when the logger hangs up instead of answering, so that is watched here."""
        answer = asyncio.ensure_future(session.send_raw_modbus_frame(question))
        try:
            await asyncio.wait({answer, session.reader_task}, return_when=asyncio.FIRST_COMPLETED)
            if not answer.done():
                await asyncio.wait({answer}, timeout=0.1)  # the answer may have come just before the end
            if not answer.done():
                raise ConnectionError("the logger closed the connection")
            return bytes(answer.result())
        finally:
            if not answer.done():
                answer.cancel()
                await asyncio.wait({answer})

    async def _hang_up(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            with suppress(*FAULTS):
                await asyncio.wait_for(session.disconnect(), 2)
