import asyncio
import logging
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

import bot
import web

ADDRESS = "https://dove.example.org"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _visit(scenario, app=None):
    async def run():
        async with TestClient(TestServer(app or web.make_app())) as client:
            return await scenario(client)

    return asyncio.run(run())


def test_the_website_is_off_by_default():
    assert web.read_settings({}) is None
    assert web.read_settings({"WEB_BASE_URL": " ", "WEB_PORT": "wrong"}) is None


def test_settings():
    assert web.read_settings({"WEB_BASE_URL": f"{ADDRESS}/"}) == web.Settings(
        ADDRESS, "127.0.0.1", 8080
    )
    assert web.read_settings({"WEB_BASE_URL": "HTTPS://Dove.Example.org:443"}).base_url == ADDRESS
    assert web.read_settings(
        {"WEB_BASE_URL": "http://localhost:9000", "WEB_HOST": "0.0.0.0", "WEB_PORT": "9000"}
    ) == web.Settings("http://localhost:9000", "0.0.0.0", 9000)


@pytest.mark.parametrize("environ", [
    {"WEB_BASE_URL": "dove.example.org"},
    {"WEB_BASE_URL": "http://dove.example.org"},
    {"WEB_BASE_URL": "https://"},
    {"WEB_BASE_URL": "https://example.org/dove"},
    {"WEB_BASE_URL": "https://example.org?a=b"},
    {"WEB_BASE_URL": "https://name:password@example.org"},
    {"WEB_BASE_URL": "https://example.org:port"},
    {"WEB_BASE_URL": ADDRESS, "WEB_PORT": "0"},
    {"WEB_BASE_URL": ADDRESS, "WEB_PORT": "65536"},
    {"WEB_BASE_URL": ADDRESS, "WEB_PORT": "http"},
])
def test_wrong_settings_are_refused(environ):
    with pytest.raises(ValueError):
        web.read_settings(environ)


def test_home_page_follows_the_language():
    async def scenario(client):
        async def language(path="/", **headers):
            response = await client.get(path, headers=headers)
            assert response.status == 200
            text = await response.text()
            return text.partition('<html lang="')[2][:2]

        assert await language() == "en"
        assert await language(**{"Accept-Language": "fr-CA,fr;q=0.9,en;q=0.8"}) == "fr"
        assert await language(**{"Accept-Language": "de,FR;q=0.5"}) == "fr"
        assert await language("/?lang=fr", **{"Accept-Language": "en"}) == "fr"
        assert await language("/?lang=<script>", **{"Accept-Language": "en"}) == "en"

    _visit(scenario)


def test_every_answer_has_the_security_headers():
    async def scenario(client):
        for path, status in (("/", 200), ("/style.css", 200), ("/missing", 404)):
            response = await client.get(path)
            assert response.status == status
            assert {name: response.headers[name] for name in web.HEADERS} == web.HEADERS
        response = await client.post("/")
        assert response.status == 405
        assert "GET" in response.headers["Allow"]
        assert "Something went wrong" in await response.text()

    _visit(scenario)


def test_a_crash_shows_a_page_and_logs_nothing_typed(caplog):
    async def crash(request):
        raise RuntimeError(f"secret {request.query['q']}")

    app = web.make_app()
    app.router.add_get("/crash", crash)

    async def scenario(client):
        response = await client.get("/crash?q=ballot")
        assert response.status == 500
        text = await response.text()
        assert "Something went wrong" in text
        assert "ballot" not in text and "secret" not in text

    _visit(scenario, app)
    # The test server of aiohttp has its own log of visits. The real one is tested below.
    (record,) = [record for record in caplog.records if record.name == "ballotbot"]
    assert "RuntimeError" in record.getMessage() and "in crash" in record.getMessage()
    assert "secret ballot" not in record.getMessage()


def test_visits_are_not_logged(caplog):
    port = _free_port()

    async def scenario():
        site = web.Website()
        await site.start({"WEB_BASE_URL": ADDRESS, "WEB_PORT": str(port)})
        try:
            for request in (b"GET /visited HTTP/1.1\r\nHost: a\r\nConnection: close\r\n\r\n",
                            b"\x00 not HTTP\r\n\r\n"):
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(request)
                answer = await asyncio.wait_for(reader.read(), 5)
                assert answer.startswith(b"HTTP/1.")
                writer.close()
        finally:
            await site.stop()
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", port)

    with caplog.at_level(logging.INFO):
        asyncio.run(scenario())
    assert [record.getMessage() for record in caplog.records] == [
        f"The website is at {ADDRESS} (port {port})"
    ]


def test_connections_are_limited_in_number_and_time(monkeypatch):
    monkeypatch.setattr(web, "MAX_CONNECTIONS", 3)
    monkeypatch.setattr(web, "CONNECTION_TIMEOUT", 0.5)
    port = _free_port()

    async def closed(reader):
        try:
            return await asyncio.wait_for(reader.read(), 5) == b""
        except ConnectionResetError:
            return True

    async def scenario():
        site = web.Website()
        await site.start({"WEB_BASE_URL": ADDRESS, "WEB_PORT": str(port)})
        try:
            slow = []
            for _ in range(3):
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(b"GET / HTTP/1.1\r\nHost: a\r\n")  # the headers never end
                slow.append((reader, writer))
            await asyncio.sleep(0.05)
            reader, extra = await asyncio.open_connection("127.0.0.1", port)
            assert await closed(reader)
            assert not any(reader.at_eof() for reader, _ in slow)  # refused, not timed out
            assert all([await closed(reader) for reader, _ in slow])

            # There is room again, and each connection serves one request.
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET / HTTP/1.1\r\nHost: a\r\n\r\n")
            answer = await asyncio.wait_for(reader.read(), 5)
            assert answer.startswith(b"HTTP/1.1 200") and b"Connection: close" in answer
            for writer in (extra, writer, *(writer for _, writer in slow)):
                writer.close()
        finally:
            await site.stop()

    asyncio.run(scenario())


def _bot(monkeypatch):
    monkeypatch.delenv("DEV_GUILD_ID", raising=False)
    client = bot.BallotBot()
    client.tree.sync = AsyncMock(return_value=[])
    client.auto_close.start = MagicMock()
    return client


@pytest.mark.parametrize("problem", ["settings", "port", "pages"])
def test_a_website_that_cannot_start_leaves_the_bot_running(monkeypatch, caplog, problem):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1] if problem == "port" else _free_port()
        monkeypatch.setenv("WEB_BASE_URL", "ftp://wrong" if problem == "settings" else ADDRESS)
        monkeypatch.setenv("WEB_HOST", "127.0.0.1")
        monkeypatch.setenv("WEB_PORT", str(port))
        if problem == "pages":
            monkeypatch.setattr(web, "PAGES", web.PAGES / "missing")

        async def scenario():
            client = _bot(monkeypatch)
            await client.setup_hook()
            client.auto_close.start.assert_called_once()
            await client.website.stop()

        asyncio.run(scenario())
    assert "The website didn't start, but the bot works without it" in caplog.text


def test_the_website_stops_with_the_bot(monkeypatch):
    port = _free_port()
    monkeypatch.setenv("WEB_BASE_URL", ADDRESS)
    monkeypatch.setenv("WEB_PORT", str(port))
    monkeypatch.delenv("WEB_HOST", raising=False)

    async def scenario(stop):
        client = _bot(monkeypatch)
        await client.setup_hook()
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
        await stop(client)
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", port)

    asyncio.run(scenario(lambda client: client.close()))
    asyncio.run(scenario(lambda client: client._shutdown()))


def test_a_website_that_cannot_stop_does_not_block_the_bot(caplog):
    site = web.Website()
    site._runner = SimpleNamespace(cleanup=AsyncMock(side_effect=OSError("no")))

    asyncio.run(site.stop())
    asyncio.run(site.stop())  # already stopped

    assert "didn't stop properly: OSError" in caplog.text
