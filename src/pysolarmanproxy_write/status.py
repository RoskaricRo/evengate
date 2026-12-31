"""Counts what goes wrong, and shows the numbers on a small page. It also hears that the controlling program is alive.

The page is JSON over HTTP: no address, no serial number and no register. Everybody may read it. The only thing it takes is
POST /alive for the watchdog, and only from the addresses that may write.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING

from . import __version__

if TYPE_CHECKING:
    from .watchdog import Watchdog

LONGEST_REQUEST = 4096  # bytes
PATIENCE = 5.0  # seconds for one request


@dataclass
class Counts:
    """Since the start of the proxy."""

    started: int = field(default_factory=lambda: int(time.time()))
    reads: int = 0  # reads that a client got an answer to
    failed_tries: int = 0  # single questions without a usable answer; a repeated read often repairs this
    read_errors: int = 0  # reads that failed after all tries, or that the inverter refused
    writes: int = 0  # writes that were sent and read back well
    write_errors: int = 0  # writes that were allowed but did not work, or that are in doubt
    writes_refused: int = 0  # everything the proxy did not let through
    last_error: int = 0  # time of the last read error or write error, 0 when there was none

    def error(self, kind: str) -> None:
        setattr(self, kind, getattr(self, kind) + 1)
        self.last_error = int(time.time())


async def _message(head: bytes, stream: asyncio.StreamReader) -> object:
    """The JSON of a POST. The content type is needed, because a web page can't send it from another address by itself."""
    fields = dict(line.lower().split(b":", 1) for line in head.split(b"\r\n")[1:] if b":" in line)
    try:
        length = int(fields.get(b"content-length", b"0"))
        if not 0 < length <= LONGEST_REQUEST or not fields.get(b"content-type", b"").strip().startswith(b"application/json"):
            return None
        return json.loads(await stream.readexactly(length))
    except (ValueError, RecursionError):
        return None


async def answer(counts: Counts, watchdog: Watchdog, stream: asyncio.StreamReader, out: asyncio.StreamWriter) -> None:
    """One request and one answer, then the connection ends."""
    try:
        async with asyncio.timeout(PATIENCE):
            head = await stream.readuntil(b"\r\n\r\n")
            ok, wrong = head.startswith((b"GET / ", b"GET /status ")), "only GET / and POST /alive"
            if head.startswith(b"POST /alive "):
                wrong = watchdog.hear(await _message(head, stream), out.get_extra_info("peername")[0])
                ok = not wrong
            now = {"version": __version__, **asdict(counts), "watchdog": watchdog.report()}
            body = json.dumps(now if ok else {"error": wrong, "watchdog": watchdog.report()}).encode()
            out.write(
                f"HTTP/1.1 {'200 OK' if ok else '400 Bad Request'}\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n".encode() + body
            )
            await out.drain()
    except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass
    finally:
        out.close()
        with suppress(OSError):
            await out.wait_closed()
