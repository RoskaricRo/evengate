"""The numbers of errors, and the page that shows them."""

import asyncio
import json

from conftest import Client

READ = b"\x03\x00\xbf\x00\x01"


async def page(port, request=b"GET / HTTP/1.1\r\nHost: x\r\n\r\n"):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    data = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    head, _, body = data.partition(b"\r\n\r\n")
    return head.split(b"\r\n")[0], json.loads(body) if body else None


async def numbers(port):
    return (await page(port))[1]


async def test_reads_and_repaired_reads(make, unused_tcp_port_factory):
    status = unused_tcp_port_factory()
    logger, _, port, _ = await make(PROXY_STATUS_PORT=status, PROXY_REQUEST_TIMEOUT=1, PROXY_MAX_RETRIES=1)
    async with Client(port) as c:
        assert (await c.ask(READ))[0] == 3
        logger.silent = True
        waiting = asyncio.create_task(c.ask(READ))
        await asyncio.sleep(0.5)
        logger.silent = False  # the second try works
        assert (await waiting)[0] == 3
        n = await numbers(status)
        assert (n["reads"], n["failed_tries"], n["read_errors"], n["last_error"]) == (2, 1, 0, 0)
        logger.silent = True
        assert (await c.ask(READ))[0] == 0x83
        n = await numbers(status)
        assert (n["reads"], n["failed_tries"], n["read_errors"]) == (2, 3, 1) and n["last_error"] >= n["started"]


async def test_writes_failed_and_refused(make, unused_tcp_port_factory):
    status = unused_tcp_port_factory()
    logger, _, read_port, port = await make(PROXY_STATUS_PORT=status)
    async with Client(read_port) as c:
        await c.set(191, 400)  # this port only reads
    async with Client(port) as c:
        assert (await c.set(191, 400))[0] == 0x10
        assert (await c.set(191, 400))[0] == 0x10  # already there, so nothing is written
        assert (await c.set(108, 5))[0] == 0x90
        n = await numbers(status)
        assert (n["writes"], n["write_errors"], n["writes_refused"]) == (1, 0, 2)
        logger.on_write = "refuse"
        assert (await c.set(191, 300))[0] == 0x90
        logger.on_write = "deaf"
        assert (await c.set(191, 300))[0] == 0x90
        n = await numbers(status)
        assert (n["writes"], n["write_errors"], n["writes_refused"]) == (1, 2, 2)


async def test_the_page_shows_numbers_only_and_takes_nothing(make, unused_tcp_port_factory):
    status = unused_tcp_port_factory()
    logger, _, port, _ = await make(PROXY_STATUS_PORT=status)
    first, n = await page(status)
    assert first == b"HTTP/1.1 200 OK" and all(isinstance(v, int) for k, v in n.items() if k not in ("version", "watchdog"))
    assert (await page(status, b"POST / HTTP/1.1\r\n\r\n"))[0].startswith(b"HTTP/1.1 400")
    assert (await page(status, b"GET /etc HTTP/1.1\r\n\r\n"))[0].startswith(b"HTTP/1.1 400")
    try:
        assert (await page(status, b"x" * 20000))[1] is None
    except ConnectionError:
        pass
    async with Client(port) as c:  # and everything still works
        assert (await c.ask(READ))[0] == 3
    assert len(logger.requests) == 1


async def test_without_a_port_there_is_no_page(make):
    _, proxy, _, _ = await make()
    assert "status" not in proxy.ports


async def test_a_taken_port_does_not_stop_the_reading(make):
    async with await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0) as other:
        _, proxy, port, _ = await make(PROXY_STATUS_PORT=other.sockets[0].getsockname()[1])
        assert "status" not in proxy.ports
        async with Client(port) as c:
            assert (await c.ask(READ))[0] == 3
