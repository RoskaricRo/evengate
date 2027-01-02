"""Reading, broken connections and odd input, against a made-up logger."""

import asyncio
import struct

import pytest

from conftest import Client
from evengate.frames import RequestReader, matching_reply, sealed
from evengate.settings import Settings

NEEDED = {"SOLARMAN_HOST": "192.0.2.10", "SOLARMAN_SERIAL": "123456789"}


def read_pdu(register, count=1, function=3):
    return struct.pack(">BHH", function, register, count)


def test_checksum_of_a_known_frame():
    assert sealed(bytes.fromhex("010300000001")) == bytes.fromhex("010300000001840a")


@pytest.mark.parametrize("rtu", [False, True])
async def test_values_come_through(make, rtu):
    logger, _, port, _ = await make()
    logger.registers.update({n: 1000 + n for n in range(125)})
    async with Client(port, rtu) as c:
        for function in (3, 4):
            for start, count in ((0, 1), (0, 2), (0, 125), (7, 3)):
                values = [1000 + start + n for n in range(count)]
                assert await c.ask(read_pdu(start, count, function)) == struct.pack(f">BB{count}H", function, 2 * count, *values)


async def test_the_way_of_talking_is_recognised():
    async def first(data):
        stream = asyncio.StreamReader()
        stream.feed_data(data)
        stream.feed_eof()
        return await RequestReader(stream).next()

    for unit in (1, 17, 247):
        for register in range(300):
            for count in (1, 2, 6, 125):
                pdu = read_pdu(register, count)
                got = await first(sealed(bytes([unit]) + pdu))
                assert (got.number, got.unit, got.pdu) == (None, unit, pdu)
    for number in range(0x10000):
        got = await first(struct.pack(">HHHB", number, 0, 6, 1) + read_pdu(500))
        assert got.number == struct.pack(">H", number) and got.pdu == read_pdu(500)


async def test_frames_in_pieces_and_two_at_once(make):
    _, _, port, _ = await make()
    frames = [struct.pack(">HHHB", n, 0, 6, 1) + read_pdu(191) for n in (1, 2, 3)]
    async with Client(port) as c:
        for byte in frames[0]:
            c.writer.write(bytes([byte]))
            await asyncio.sleep(0.002)
        c.writer.write(frames[1] + frames[2])
        got = await asyncio.wait_for(c.reader.readexactly(3 * 11), 5)
    assert [got[i * 11 + 1] for i in range(3)] == [1, 2, 3]


async def test_bad_counts_never_reach_the_logger(make):
    logger, _, port, _ = await make()
    async with Client(port) as c:
        for count in (0, 126, 65535):
            assert await c.ask(read_pdu(1, count)) == b"\x83\x03"
        assert await c.ask(b"\x03\x00") == b"\x83\x03"
    assert logger.requests == []


@pytest.mark.parametrize("junk", [b"GET / HTTP/1.1\r\n\r\n", bytes(20), b"\xff" * 300, b"\x01\x03\x00\x00\x00\x01\x00\x00"])
async def test_junk_ends_only_that_connection(make, junk):
    logger, _, port, _ = await make()
    async with Client(port) as good, Client(port) as bad:
        bad.writer.write(junk)
        try:
            assert await asyncio.wait_for(bad.reader.read(), 5) == b""
        except ConnectionError:
            pass
        assert await good.ask(read_pdu(191)) == b"\x03\x02\x01\xf4"
    assert len(logger.requests) == 1


async def test_reading_goes_on_after_the_logger_hung_up(make):
    logger, _, port, _ = await make()
    async with Client(port) as c:
        for pause in (0, 0.1):
            assert await c.ask(read_pdu(191)) == b"\x03\x02\x01\xf4"
            logger.drop()
            await asyncio.sleep(pause)
        assert await c.ask(read_pdu(191)) == b"\x03\x02\x01\xf4"


async def test_silent_logger_gives_an_error_and_no_old_values(make):
    logger, _, port, _ = await make(PROXY_REQUEST_TIMEOUT=1, PROXY_MAX_RETRIES=1)
    async with Client(port) as c:
        assert await c.ask(read_pdu(191)) == b"\x03\x02\x01\xf4"
        logger.silent = True
        assert await c.ask(read_pdu(191)) == b"\x83\x0b"
        assert len(logger.requests) == 3
        logger.silent = False
        assert await c.ask(read_pdu(191)) == b"\x03\x02\x01\xf4"


async def test_stop_does_not_wait_for_clients(make):
    _, proxy, port, _ = await make()
    async with Client(port) as c:
        await c.ask(read_pdu(191))
        await asyncio.wait_for(proxy.stop(), 3)
        assert await asyncio.wait_for(c.reader.read(), 3) == b""


async def test_silent_clients_are_let_go(make):
    _, _, port, _ = await make(PROXY_CLIENT_IDLE_TIMEOUT="0.2")
    async with Client(port) as c:
        assert await asyncio.wait_for(c.reader.read(), 3) == b""


def test_an_answer_must_fit_the_question():
    question = sealed(b"\x01" + read_pdu(191))
    good = sealed(b"\x01\x03\x02\x01\xf4")
    assert matching_reply(good, question) == good == matching_reply(good + b"\x00\x00", question)
    refusal = sealed(b"\x01\x83\x02")
    assert matching_reply(refusal, question) == refusal
    for wrong in (b"", good[:-1], good + b"\x00", sealed(b"\x02\x03\x02\x01\xf4"), sealed(b"\x01\x04\x02\x01\xf4"),
                  sealed(b"\x01\x03\x04\x01\xf4\x00\x00"), good[:-1] + b"\x00"):
        assert matching_reply(wrong, question) is None


@pytest.mark.parametrize("name, value", [
    ("SOLARMAN_HOST", ""), ("SOLARMAN_SERIAL", "abc"), ("SOLARMAN_SERIAL", "0"), ("PROXY_LISTEN_PORT", "70000"),
    ("PROXY_PROTOCOL_MODE", "udp"), ("PROXY_REQUEST_TIMEOUT", "nan"), ("PROXY_LOG_LEVEL", "LOUD"),
])
def test_a_wrong_setting_is_named(name, value):
    with pytest.raises(ValueError, match=name):
        Settings.from_env({**NEEDED, name: value})


def test_defaults_and_unknown_names():
    s = Settings.from_env({**NEEDED, "PROXY_SOMETHING": "1", "PATH": "x"})
    assert s.listen_port == 1502 and s.write.port == 0 and not s.write.is_open and s.unknown == ("PROXY_SOMETHING",)


async def test_a_lost_answer_has_a_reason_in_the_log(make, caplog):
    logger, _, port, _ = await make(SOLARMAN_SOCKET_TIMEOUT="1", PROXY_MAX_RETRIES="0")
    logger.silent = True
    async with Client(port) as c:
        assert await c.ask(struct.pack(">BHH", 3, 191, 1)) == b"\x83\x0b"
    assert "Request failed: no answer in time" in caplog.text
