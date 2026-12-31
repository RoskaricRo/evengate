"""Writes safe settings when the program that controls the inverter falls silent.

Without this the inverter would keep the last settings for ever, for example charging from the grid in the expensive hours.
The program says "I am alive" each minute, and sends the safe values with it. They go through the write door like any
other write, so the door's list of registers and its limits hold here too.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import suppress
from pathlib import Path

from .door import GRID_LIMIT, PROGRAM_CHARGING, PROGRAM_SOC, Refused, WriteDoor
from .settings import WriteSettings

IDLE = "idle"  # nobody is in control
WATCHING = "watching"
ACTING = "acting"  # it was silent for too long; the safe settings are being written
ACTED = "acted"  # they are written, and no other write passes until somebody resumes
LOOK = 5.0  # seconds between two looks at the clock
SAVE = 600.0  # seconds; how often the file learns that the program is still there
OLD = 24 * 3600.0  # after that somebody else may be in control, so nothing is written any more
PAUSES = (60.0, 60.0, 120.0, 300.0, 600.0)  # before the next try, when the logger does not answer


class Watchdog:
    def __init__(self, settings: WriteSettings, door: WriteDoor, log: logging.Logger) -> None:
        self._settings = settings
        self._door = door
        self._log = log.getChild("watchdog")
        self._file = Path(settings.watchdog_file)
        self.state = IDLE
        self.acted = 0  # Unix time when it began to write safe settings
        self.remembers = True  # False: after a restart of the proxy it would not know that it was watching
        self._safe: dict[int, int] = {}  # register: value, in the order in which they are written
        self._heard = self._saved = 0.0
        self.clock = time.monotonic
        self._load()

    # What it knows -------------------------------------------------------------------

    def report(self) -> dict:
        return {
            "state": self.state, "minutes": self._settings.watchdog_minutes, "acted": self.acted,
            "ready": self._settings.is_open and bool(self._settings.port), "remembers": self.remembers,
        }

    def _load(self) -> None:
        try:
            kept = json.loads(self._file.read_text())
            state, heard, safe = kept["state"], float(kept["heard"]), {int(k): int(v) for k, v in kept["safe"].items()}
            if state not in (IDLE, WATCHING, ACTING, ACTED) or not all(v in (self._door.allowed(k) or ()) for k, v in safe.items()):
                raise ValueError("it has a value that is not allowed")
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as fault:
            self._log.error("%s is not used: %s", self._file, fault)
            return
        if self._settings.problem:  # the door is closed by a mistake; after it is corrected the watch goes on
            return
        if state in (WATCHING, ACTING) and (not self._settings.is_open or time.time() - heard > OLD):
            self._log.warning("Before the restart it was %s, but the door is closed or that is long ago. Nobody is watched now", state)
            state = IDLE
        self.acted, self._safe, self._heard = int(kept.get("acted", 0)), safe, self.clock()
        self._set(state)
        if state != IDLE:
            self._log.warning("Before the restart it was %s, and it goes on", state)

    def _set(self, state: str) -> None:
        self.state, self._saved = state, self.clock()
        self._door.blocked = "" if state in (IDLE, WATCHING) else "the watchdog has written safe settings, resume first"
        draft = self._file.with_name(self._file.name + ".tmp")
        try:
            if state == IDLE and not self._file.exists():
                return  # nothing to remember
            draft.write_text(json.dumps({"state": state, "heard": time.time(), "acted": self.acted, "safe": self._safe}))
            os.replace(draft, self._file)
            self.remembers = True
        except OSError as fault:
            if self.remembers:
                self._log.error("%s can't be written, so a restart of the proxy ends the watch: %s", self._file, fault)
            self.remembers = False

    # What it hears -------------------------------------------------------------------

    def hear(self, message: object, address: str) -> str:
        """One message of the controlling program. Returns what is wrong with it, or ""."""
        if not (self._settings.is_open and self._settings.port):
            return "the write door is closed"
        if address not in self._settings.clients:
            return f"{address} is not in PROXY_WRITE_CLIENTS"
        if not isinstance(message, dict):
            return "not understood"
        if message.get("resume") is True:
            if self.state != IDLE:
                self._log.warning("%s resumes after the state %s", address, self.state)
                self._set(IDLE)
            return ""
        if message.get("control") is False:
            if self.state == WATCHING:
                self._log.warning("%s stopped controlling, so nobody is watched", address)
                self._set(IDLE)
            return ""
        if message.get("control") is not True:
            return "not understood"
        try:
            limit, level = int(message["safe_limit_w"]) // 10, int(message["safe_level"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return "the safe values are missing"
        # Charging from the grid stops first, as this can cost the most
        safe = {**{r: 0 for r in PROGRAM_CHARGING}, **{r: level for r in PROGRAM_SOC}, GRID_LIMIT: limit}
        for register, value in safe.items():
            values = self._door.allowed(register)
            if value not in values:
                return f"register {register}: {value} is outside {values[0]} to {values[-1]}"
        if self.state in (ACTING, ACTED):
            return ""  # the answer shows the state; only a person ends it
        self._heard = self.clock()
        if self.state != WATCHING or safe != self._safe or self._heard - self._saved >= SAVE:
            if self.state != WATCHING:
                self._log.warning("%s is in control. Safe settings follow after %s silent minutes", address, self._settings.watchdog_minutes)
            self._safe = safe
            self._set(WATCHING)
        return ""

    # What it does --------------------------------------------------------------------

    async def run(self) -> None:
        """For as long as the proxy runs."""
        while True:
            try:
                await self.look()
            except Exception:
                self._log.exception("Unexpected fault")
            await asyncio.sleep(LOOK)

    async def look(self) -> None:
        if self.state == WATCHING and self.clock() - self._heard >= self._settings.watchdog_minutes * 60:
            self._log.error("Nothing was heard for %s minutes: writing safe settings", self._settings.watchdog_minutes)
            self.acted = int(time.time())
            self._set(ACTING)
        tries = 0
        while self.state == ACTING:
            if await self._write_all():
                if self.state == ACTING:  # nobody resumed in the meantime
                    self._log.warning("The safe settings are in the inverter")
                    self._set(ACTED)
                return
            until = self.clock() + PAUSES[min(tries, len(PAUSES) - 1)]
            while self.state == ACTING and self.clock() < until:
                await asyncio.sleep(LOOK)
            tries += 1

    async def _write_all(self) -> bool:
        """Each value that is not right yet. A value that fails does not stop the others."""
        good = True
        for register, value in self._safe.items():
            if self.state != ACTING:
                return False
            try:
                await self._door.change(register, value, "the watchdog", own=True)
            except Refused as refusal:
                good = False
                self._log.error("Safe setting not written, it is tried again: %s", refusal)
        return good

    @staticmethod
    async def stop(task: asyncio.Task | None) -> None:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
