import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import bot


def test_shutdown_waits_for_closing_polls(monkeypatch):
    async def scenario():
        lock = asyncio.Lock()
        monkeypatch.setattr(bot, "_close_locks", {1: lock})
        client = bot.BallotBot()
        close = AsyncMock()
        monkeypatch.setattr(client, "close", close)

        async with lock:
            client._on_sigterm()
            await asyncio.sleep(0.25)
            close.assert_not_awaited()
        await client._shutdown_task
        close.assert_awaited_once()

    asyncio.run(scenario())


def test_shutdown_waits_for_a_scheduled_start(monkeypatch):
    async def scenario():
        election = SimpleNamespace(
            id=1, status="scheduled", starts_at=1, closes_at=None, procurations={}
        )
        fake_store = SimpleNamespace(open_elections=lambda: [election], save=AsyncMock())
        events = []

        async def refresh(*_):
            await asyncio.sleep(0.25)
            events.append("refreshed")

        async def close():
            events.append("closed")

        monkeypatch.setattr(bot, "_close_locks", {})
        monkeypatch.setattr(bot, "store", fake_store)
        monkeypatch.setattr(bot, "_refresh_poll_message", refresh)
        monkeypatch.setattr(bot.services, "start_election", lambda *_, **__: None)
        client = bot.BallotBot()
        monkeypatch.setattr(client, "close", close)

        starting = asyncio.create_task(bot.BallotBot.auto_close.coro(client))
        await asyncio.sleep(0)
        await client._shutdown()
        await starting
        assert events == ["refreshed", "closed"]

    asyncio.run(scenario())


def test_shutdown_waits_for_proxy_notices(monkeypatch):
    async def scenario():
        events = []

        async def notify(*_):
            await asyncio.sleep(0.25)
            events.append("notified")

        async def close():
            events.append("closed")

        monkeypatch.setattr(bot, "_close_locks", {})
        monkeypatch.setattr(bot, "_notify_proxy_holders", notify)
        client = bot.BallotBot()
        monkeypatch.setattr(client, "close", close)

        bot._schedule_proxy_notices(client, SimpleNamespace(id=1, procurations={"100": "200"}))
        await client._shutdown()
        assert events == ["notified", "closed"]

    asyncio.run(scenario())
