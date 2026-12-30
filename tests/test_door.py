"""The write door against a made-up logger. No real device is used."""

import asyncio
import struct

import pytest

from conftest import Client, write_pdu
from pysolarmanproxy_write import door as door_module

FULL = {128: range(1, 11), **{n: range(21, 101) for n in range(166, 172)}, **{n: range(2) for n in range(172, 178)}, 191: range(100, 501)}


@pytest.mark.parametrize("rtu", [False, True])
async def test_only_the_listed_registers_and_values_pass(make, monkeypatch, rtu):
    monkeypatch.setattr(door_module, "BURST_WRITES", 10**6)
    logger, _, _, port = await make(PROXY_WRITE_MAX_PER_DAY=2000)
    expected = []
    async with Client(port, rtu) as c:
        for register in range(0, 700):
            logger.registers[register] = 7777  # never equal to what is written
            values = FULL.get(register, ())
            tries = {0, 1, 2, 3, 20, 21, 100, 101, 650, 65535}
            if values:
                tries |= {values[0], values[0] - 1, values[-1], values[-1] + 1}
            for value in sorted(t for t in tries if t >= 0):
                answer = await c.set(register, value)
                if value in values:
                    assert answer == struct.pack(">BHH", 0x10, register, 1) and logger.registers[register] == value
                    expected.append((register, value))
                else:
                    assert answer[0] == 0x90 and answer[1] in (2, 3), (register, value)
    assert logger.writes == expected and {r for r, _ in expected} == set(FULL)


@pytest.mark.parametrize("rtu", [False, True])
async def test_no_other_function_passes_on_either_port(make, rtu):
    logger, _, read_port, write_port = await make()
    bodies = [b"", b"\x00\xbf\x01\x90", b"\x00\xbf\x00\x01\x02\x01\x90", b"\x00\xbf\x01\x90\x00\x01", bytes(9) + b"\x02\x01\x90", b"\x00"]
    few = asyncio.Semaphore(40)

    async def one(port, function, body):
        async with few, Client(port, rtu) as c:
            try:
                answer = await asyncio.wait_for(c.ask(bytes([function]) + body), 0.5)
            except TimeoutError:
                return  # the proxy waits for the rest of the frame
            assert answer == b"" or answer[0] == function | 0x80

    await asyncio.gather(*(
        one(port, function, body) for port in (read_port, write_port) for function in range(1, 256) for body in bodies
        if function not in (3, 4) and (port, function) != (write_port, 0x10)
    ))
    assert logger.requests == []


async def test_wrong_shapes_are_refused(make):
    logger, _, read_port, port = await make()
    async with Client(port) as c:
        assert (await c.ask(write_pdu(166, *[50] * 6)))[0] == 0x90  # six at once
        assert (await c.ask(struct.pack(">BHHBH", 0x10, 191, 2, 2, 400)))[0] == 0x90  # count and length differ
        assert (await c.ask(struct.pack(">BHHBH", 0x10, 191, 0, 2, 400)))[0] == 0x90
        assert (await c.ask(struct.pack(">BHH", 0x06, 191, 400))) == b"\x86\x01"
        for unit in (0, 2, 255):  # 0 is for all devices
            assert (await c.ask(write_pdu(191, 400), unit=unit))[0] == 0x90
    async with Client(read_port) as c:
        assert await c.set(191, 400) == b"\x90\x01"  # the read-only port stays read-only
    assert logger.requests == []


@pytest.mark.parametrize("env", [
    {"PROXY_WRITE_OPEN": None}, {"PROXY_WRITE_OPEN": "no"}, {"PROXY_WRITE_OPEN": "maybe"}, {"PROXY_WRITE_CLIENTS": None},
    {"PROXY_WRITE_CLIENTS": "home"}, {"PROXY_WRITE_CLIENTS": "10.0.0.9"}, {"PROXY_WRITE_MAX_GRID_W": "50000"},
    {"PROXY_WRITE_MAX_GRID_W": "5 kW"}, {"PROXY_WRITE_MIN_SOC": "5"}, {"PROXY_WRITE_MAX_CHARGE_A": "0"},
])
async def test_closed_unless_everything_is_right_and_reading_goes_on(make, env):
    logger, _, read_port, port = await make(**env)
    for p in (read_port, port):
        async with Client(p) as c:
            assert await c.set(191, 400) == b"\x90\x01"
            assert await c.ask(struct.pack(">BHH", 3, 191, 1)) == b"\x03\x02\x01\xf4"
    assert logger.writes == [] and logger.registers[191] == 500


@pytest.mark.parametrize("port", [None, "0", "nonsense", "99999", "same"])
async def test_without_a_good_port_there_is_no_door(make, port, monkeypatch, unused_tcp_port):
    env = {"PROXY_WRITE_PORT": port}
    if port == "same":
        env = {"PROXY_WRITE_PORT": unused_tcp_port, "PROXY_LISTEN_PORT": unused_tcp_port}
    logger, proxy, read_port, _ = await make(**env)
    assert "door" not in proxy.ports
    async with Client(unused_tcp_port if port == "same" else read_port) as c:
        assert await c.set(191, 400) == b"\x90\x01"
        assert await c.ask(struct.pack(">BHH", 3, 191, 1)) == b"\x03\x02\x01\xf4"
    assert logger.writes == []


async def test_same_value_is_not_written_again(make):
    logger, _, _, port = await make()
    async with Client(port) as c:
        assert (await c.set(191, 500))[0] == 0x10 and logger.writes == []
        assert (await c.set(191, 360))[0] == 0x10 and (await c.set(191, 360))[0] == 0x10
    assert logger.writes == [(191, 360)]


async def test_loggers_with_two_extra_bytes(make):
    logger, _, _, port = await make()
    logger.extra_bytes = True
    async with Client(port) as c:
        assert (await c.set(191, 360))[0] == 0x10
    assert logger.registers[191] == 360


@pytest.mark.parametrize("fault, code, tries", [("deaf", 4, 1), ("lost request", 4, 1), ("refuse", 3, 2)])
async def test_a_failed_write_is_reported_and_not_repeated(make, fault, code, tries):
    logger, proxy, _, port = await make()
    logger.on_write = fault
    async with Client(port) as c:
        assert await c.set(191, 360) == bytes([0x90, code])
        assert (await c.set(191, 360))[0] == 0x90  # Solarman tries once more by itself
        assert logger.writes == [(191, 360)] * tries  # after a clear refusal by the inverter there is no doubt
        logger.on_write = "ok"
        now = proxy.door.clock()
        proxy.door.clock = lambda: now + 61
        assert (await c.set(191, 360))[0] == 0x10


async def test_a_lost_answer_is_cleared_up_by_reading(make):
    logger, _, _, port = await make()
    logger.on_write = "lost answer"
    async with Client(port) as c:
        assert (await c.set(191, 360))[0] == 0x10
    await asyncio.sleep(0.3)  # time for a hidden second try
    assert logger.writes == [(191, 360)]


async def test_works_after_the_logger_hung_up(make):
    logger, _, _, port = await make()
    async with Client(port) as c:
        assert (await c.set(191, 360))[0] == 0x10
        logger.drop()
        assert (await c.set(191, 370))[0] == 0x10  # at once, before it could reconnect
        logger.drop()
        await asyncio.sleep(0.2)
        assert (await c.set(191, 380))[0] == 0x10
    assert logger.writes == [(191, 360), (191, 370), (191, 380)]


async def test_silent_logger(make, monkeypatch):
    monkeypatch.setattr(door_module, "STEP_TIMEOUT", 0.2)
    logger, _, _, port = await make()
    logger.silent = True
    async with Client(port) as c:
        assert await c.set(191, 360) == b"\x90\x0b"
        assert logger.writes == []
        logger.silent = False
        assert (await c.set(191, 360))[0] == 0x10


async def test_old_writes_from_the_queue_are_dropped(make, monkeypatch):
    monkeypatch.setattr(door_module, "LONGEST_WAIT", 0.2)
    logger, proxy, _, port = await make()
    async with Client(port) as c:
        async with proxy._link.alone():
            task = asyncio.create_task(c.set(191, 360))
            await asyncio.sleep(0.4)
        assert await task == b"\x90\x06"
    assert logger.writes == []


async def test_not_more_than_the_limits_per_ten_minutes_and_day(make):
    logger, proxy, _, port = await make(PROXY_WRITE_MAX_PER_DAY=60)
    now = 1000.0
    proxy.door.clock = lambda: now
    async with Client(port) as c:
        async def burst():
            before = len(logger.writes)
            for n in range(50):
                await c.set(191, 200 + n)
            return len(logger.writes) - before
        assert await burst() == 40
        now += 601
        assert await burst() == 20  # 60 in this day
        now += 12 * 3600
        assert await burst() == 0
        now += 12 * 3600
        assert await burst() == 40
    assert len(logger.writes) == 100


async def test_many_readers_and_a_writer_never_overlap(make):
    logger, _, read_port, port = await make()

    async def read(p):
        async with Client(p) as c:
            for n in range(20):
                assert await c.ask(struct.pack(">BHH", 3, 600 + n, 2)) == b"\x03\x04" + struct.pack(">HH", 600 + n, 601 + n)

    for n in range(600, 640):
        logger.registers[n] = n
    async with Client(port) as c:
        readers = asyncio.gather(*(read(p) for p in [read_port] * 8 + [port] * 4))
        for value in range(300, 330):
            assert (await c.set(191, value))[0] == 0x10
        await readers
    assert not logger.overlap and logger.connections == 1 and len(logger.writes) == 30
