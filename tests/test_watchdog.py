"""The watchdog against a made-up logger: safe settings when the controlling program is silent."""

import asyncio
import json
import time

import pytest

from conftest import Client
from pysolarmanproxy_write import watchdog as module
from test_status import numbers, page

SAFE = {"control": True, "safe_limit_w": 4000, "safe_level": 30}
WRITTEN = [*((r, 0) for r in range(172, 178)), *((r, 30) for r in range(166, 172)), (191, 400)]


def post(message, kind="application/json", path="/alive"):
    body = message if isinstance(message, bytes) else json.dumps(message).encode()
    return f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Type: {kind}\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body


@pytest.fixture
def build(make, monkeypatch, unused_tcp_port_factory):
    """A proxy with a clock that is moved by hand. Its inverter charges from the grid now."""
    monkeypatch.setattr(module, "LOOK", 0.01)

    async def build(**env):
        status = unused_tcp_port_factory()
        logger, proxy, _, port = await make(PROXY_STATUS_PORT=status, **env)
        logger.registers.update({128: 8, 191: 350, **{r: 90 for r in range(166, 172)}, **{r: 1 for r in range(172, 178)}})
        later = [0.0]
        proxy.watchdog.clock = lambda: time.monotonic() + later[0]

        async def say(message, **how):
            first, answer = await page(status, post(message, **how))
            return first.split()[1].decode(), answer.get("error", ""), answer["watchdog"]["state"]

        async def wait(minutes):
            later[0] += minutes * 60
            await asyncio.sleep(0.25)
            return (await numbers(status))["watchdog"]["state"]
        return logger, proxy, port, say, wait
    return build


async def test_it_writes_safe_settings_after_the_silence(build):
    logger, proxy, port, say, wait = await build()
    assert await say(SAFE) == ("200", "", "watching")
    for _ in range(30):  # a program that is alive is left alone, for as long as it likes
        assert await wait(1) == "watching" and (await say(SAFE))[2] == "watching"
    assert await wait(14) == "watching" and logger.writes == []  # a normal restart of Home Assistant
    assert await wait(1.1) == "acted" and logger.writes == WRITTEN
    assert abs(proxy.watchdog.acted - time.time()) < 10 and logger.registers[128] == 8
    # The program is back. It is told, and it can't write until somebody resumes
    assert await say(SAFE) == ("200", "", "acted")
    assert (await say({"control": False}))[2] == "acted"
    async with Client(port) as c:
        assert (await c.set(191, 300))[0] == 0x90 and (await c.ask(b"\x03\x00\xbf\x00\x01"))[0] == 3
        assert len(logger.writes) == 13
        assert (await say({"resume": True}))[2] == "idle"
        assert (await c.set(191, 300))[0] == 0x10
    assert await wait(60) == "idle" and len(logger.writes) == 14


async def test_nobody_is_watched_without_control_or_after_a_clean_stop(build):
    logger, _, _, say, wait = await build()
    assert await wait(60) == "idle"
    assert (await say({"control": False}))[2] == "idle"
    await say(SAFE)
    assert (await say({"control": False}))[2] == "idle"
    assert await wait(60) == "idle" and logger.writes == []


@pytest.mark.parametrize("message, how, why", [
    ({**SAFE, "safe_limit_w": 9000}, {}, "register 191"), ({**SAFE, "safe_level": 5}, {}, "register 166"), ({**SAFE, "safe_limit_w": 0}, {}, "register 191"),
    ({"control": True}, {}, "missing"), ({"control": "yes"}, {}, "not understood"), ([1], {}, "not understood"), (b"{", {}, "not understood"),
    (b'{"control": true, "safe_limit_w": Infinity, "safe_level": 30}', {}, "missing"), (b"[" * 4000, {}, "not understood"),
    (SAFE, {"kind": "text/plain"}, "not understood"), (SAFE, {"path": "/other"}, "only GET"),
])
async def test_wrong_messages_change_nothing(build, message, how, why):
    logger, proxy, _, say, wait = await build()
    code, error, state = await say(message, **how)
    assert (code, state) == ("400", "idle") and why in error
    assert await wait(60) == "idle" and logger.writes == [] and not proxy.watchdog._file.exists()


@pytest.mark.parametrize("env, why", [
    ({"PROXY_WRITE_OPEN": "no"}, "closed"), ({"PROXY_WRITE_CLIENTS": "192.0.2.1"}, "not in PROXY_WRITE_CLIENTS"), ({"PROXY_WRITE_PORT": 0}, "closed"),
])
async def test_only_who_may_write_is_heard(build, env, why):
    _, _, _, say, _ = await build(**env)
    code, error, state = await say(SAFE)
    assert (code, state) == ("400", "idle") and why in error


async def test_it_tries_again_until_the_inverter_has_them(build, monkeypatch):
    monkeypatch.setattr(module, "PAUSES", (70.0,))
    logger, _, _, say, wait = await build()
    await say(SAFE)
    logger.on_write = "refuse"
    assert await wait(16) == "acting"
    logger.on_write = "ok"
    assert await wait(0.5) == "acting" and logger.registers[172] == 1
    assert await wait(1) == "acted"
    assert all(logger.registers[r] == v for r, v in WRITTEN)


async def test_a_person_can_stop_it_while_it_tries(build):
    logger, _, _, say, wait = await build()
    await say(SAFE)
    logger.on_write = "refuse"
    assert await wait(16) == "acting"
    assert (await say({"resume": True}))[2] == "idle"
    logger.on_write = "ok"
    before = len(logger.writes)
    assert await wait(30) == "idle" and len(logger.writes) == before
    assert (await say(SAFE))[2] == "watching"
    assert await wait(16) == "acted"  # and it watches again


async def test_the_count_of_other_writes_does_not_stop_it(build):
    logger, _, port, say, wait = await build(PROXY_WRITE_MAX_PER_DAY=1)
    async with Client(port) as c:
        assert (await c.set(191, 300))[0] == 0x10 and (await c.set(191, 310))[0] == 0x90
    await say(SAFE)
    assert await wait(16) == "acted" and logger.registers[172] == 0


async def test_it_knows_after_a_restart(build, tmp_path):
    logger, first, _, say, wait = await build()
    await say(SAFE)
    await first.stop()
    logger, second, _, say, wait = await build()
    assert second.watchdog.state == "watching" and logger.writes == []
    assert await wait(14) == "watching" and await wait(1.1) == "acted" and logger.writes == WRITTEN
    await second.stop()
    logger, third, port, say, wait = await build()
    assert third.watchdog.state == "acted" and logger.writes == []
    async with Client(port) as c:
        assert (await c.set(191, 300))[0] == 0x90
    await say({"resume": True})
    await third.stop()
    _, fourth, _, _, _ = await build()
    assert fourth.watchdog.state == "idle"


@pytest.mark.parametrize("change, env, state", [
    ({"heard": time.time() - 90000}, {}, "idle"), ({}, {"PROXY_WRITE_OPEN": "no"}, "idle"), ({"safe": {"108": 1}}, {}, "idle"), ({"safe": {"191": 9999}}, {}, "idle"),
    ({"state": "other"}, {}, "idle"), ({}, {}, "watching"),
])
async def test_an_old_or_wrong_file_is_not_used(build, tmp_path, change, env, state):
    kept = {"state": "watching", "heard": time.time(), "acted": 0, "safe": {"191": 400}}
    (tmp_path / "watchdog.json").write_text(json.dumps({**kept, **change}))
    _, proxy, _, _, _ = await build(**env)
    assert proxy.watchdog.state == state


async def test_without_a_place_for_the_file_it_still_works_and_says_so(build, tmp_path):
    logger, proxy, _, say, wait = await build(PROXY_WATCHDOG_FILE=tmp_path / "missing" / "file.json")
    assert (await say(SAFE))[2] == "watching" and proxy.watchdog.report()["remembers"] is False
    assert await wait(16) == "acted" and logger.writes == WRITTEN
