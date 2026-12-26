"""Servers removing the bot, old rules versions, double closing and retention (issue #180)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import bot
import services
import voting
from store import Store

DAY = 86400
NOW = 1_000_000_000.0


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    # A lock that was waited for is tied to its event loop, and poll numbers repeat across tests.
    monkeypatch.setattr(bot, "_close_locks", {})
    monkeypatch.setattr(bot, "_count_locks", {})
    monkeypatch.setattr(bot, "_publish_retry_at", {})
    monkeypatch.setattr(bot, "READY_FILE", None)
    return store


def _poll(store, guild_id=1, **kwargs):
    return asyncio.run(
        services.create_election(
            store,
            guild_id=guild_id,
            channel_id=10,
            creator_id=99,
            title="Lunch",
            **{"rule_key": "plurality", "candidates": "A, B, C", **kwargs},
        )
    )


def _clock(monkeypatch, now):
    monkeypatch.setattr(bot.time, "time", lambda: now)


# ---- servers that remove the bot


def _polls_per_server(store):
    """Give each of three servers an open and a closed poll."""
    polls = {}
    for guild_id in (1, 2, 3):
        running, finished = _poll(store, guild_id), _poll(store, guild_id)
        services.close_election(finished)
        asyncio.run(store.save(finished))
        polls[guild_id] = {running.id, finished.id}
    return polls


def _handle(handler, *args):
    asyncio.run(handler(*args))


def _expired(store, at):
    left = services.guilds_left_for_good(store, at, set())
    return {e.id for e in services.expired_elections(store, at, left_guilds=left)}


def _left_at(store):
    """Read the removal dates back from the database."""
    saved = Store(store.path)
    return {guild_id: saved.guild_setting(guild_id, "left_at") for guild_id in (1, 2, 3)}


def test_on_guild_join_keeps_the_polls_of_a_server_that_returns(store, monkeypatch):
    polls = _polls_per_server(store)
    client = SimpleNamespace()
    _clock(monkeypatch, NOW)
    for guild_id in (1, 2):
        _handle(bot.BallotBot.on_guild_remove, client, SimpleNamespace(id=guild_id))
    assert _left_at(store) == {1: NOW, 2: NOW, 3: None}

    _clock(monkeypatch, NOW + 10 * DAY)
    _handle(bot.BallotBot.on_guild_join, client, SimpleNamespace(id=1))

    assert _left_at(store) == {1: None, 2: NOW, 3: None}
    assert _expired(store, NOW + 29 * DAY) == set()
    assert _expired(store, NOW + 31 * DAY) == polls[2]


def test_on_ready_keeps_the_polls_of_a_server_that_returned_while_off(store, monkeypatch):
    polls = _polls_per_server(store)
    _clock(monkeypatch, NOW)
    _handle(bot.BallotBot.on_guild_remove, SimpleNamespace(), SimpleNamespace(id=1))

    # While the bot is off, server 1 invites it back and server 2 removes it.
    _clock(monkeypatch, NOW + 10 * DAY)
    client = SimpleNamespace(user="DOVE", guilds=[SimpleNamespace(id=1), SimpleNamespace(id=3)])
    _handle(bot.BallotBot.on_ready, client)

    assert _left_at(store) == {1: None, 2: NOW + 10 * DAY, 3: None}
    assert _expired(store, NOW + 39 * DAY) == set()
    assert _expired(store, NOW + 41 * DAY) == polls[2]


# ---- old rules versions


def test_a_poll_is_counted_and_exported_with_its_own_rules(store):
    # Version 0 eliminates B first and elects A; version 1 eliminates C first and elects B.
    ballots = {
        str(voter): voting.parse_ranking(text, ["A", "B", "C"])
        for voter, text in enumerate(["A=B>C"] * 5 + ["C>B>A"] * 2 + ["A>B>C"])
    }
    old, new = (_poll(store, rule_key="irv") for _ in range(2))
    old.rules_version = 0
    for election, version, winners in ((old, 0, ["A"]), (new, voting.CURRENT_RULES, ["B"])):
        election.ballots = dict(ballots)
        services.close_election(election)

        outcome = bot.tally(election)
        exported = bot.export_data(election, outcome, identified=False)

        assert outcome.winners == winners
        assert exported["results"]["winners"] == winners
        assert exported["poll"]["rules_version"] == version


# ---- a poll closes once


async def _yield(*_, **__):
    await asyncio.sleep(0)


def _client():
    """A client whose calls to Discord let other tasks run, as real ones do."""
    message = MagicMock()
    message.edit = AsyncMock(side_effect=_yield)
    channel = MagicMock()

    async def fetch_message(_):
        await _yield()
        return message

    channel.fetch_message = fetch_message
    channel.send = AsyncMock(side_effect=_yield)
    client = MagicMock()
    client.get_channel.return_value = channel
    return client, channel, message


def _open_poll(store):
    election = _poll(store)
    election.message_id = 123
    election.ballots = {"100": "A"}
    return election


def test_simultaneous_closings_draw_one_seed_and_post_once(store, monkeypatch):
    election = _open_poll(store)
    client, channel, message = _client()
    close = MagicMock(wraps=services.close_election)
    monkeypatch.setattr(services, "close_election", close)

    async def close_twice():
        await asyncio.gather(
            bot.close_election(client, election), bot.close_election(client, election)
        )

    asyncio.run(close_twice())

    close.assert_called_once()
    channel.send.assert_awaited_once()
    message.edit.assert_awaited_once()
    assert Store(store.path).get(election.id).tie_break_seed == election.tie_break_seed


@pytest.mark.parametrize("publisher", ["close", "retry"])
def test_retry_during_a_publication_does_not_post_again(store, publisher):
    election = _open_poll(store)
    client, channel, _ = _client()
    if publisher == "retry":
        services.close_election(election)

    async def publish_and_retry():
        publish = bot.close_election if publisher == "close" else bot._retry_results
        await asyncio.gather(publish(client, election), bot._retry_results(client, election))

    asyncio.run(publish_and_retry())

    channel.send.assert_awaited_once()
    assert election.pending_results_page is None


# ---- retention


def test_changing_retention_does_not_restart_the_clock_of_old_polls(store, monkeypatch):
    election = _poll(store)
    election.status = "closed"  # by an older version, which recorded no closing date
    asyncio.run(store.save(election))
    _clock(monkeypatch, NOW)
    asyncio.run(services.set_retention(store, 1, 10))

    for days, period in ((8, 20), (9, 10)):
        _clock(monkeypatch, NOW + days * DAY)
        asyncio.run(services.set_retention(store, 1, period))

    saved = Store(store.path)
    assert _expired(saved, NOW + 9 * DAY) == set()
    assert _expired(saved, NOW + 11 * DAY) == {election.id}


# ---- the last check before deleting


def _refusal(cls, status):
    return cls(SimpleNamespace(status=status, reason=""), "")


def _client_in(*guild_ids, ready=True, really_in=None, error=None):
    """`guild_ids` is what the client believes. Discord knows about `really_in` instead."""
    client, _, _ = _client()
    client.guilds = [SimpleNamespace(id=guild_id) for guild_id in guild_ids]
    client.is_ready = lambda: ready

    async def fetch_guild(guild_id, **_):
        await _yield()
        if error or guild_id not in (guild_ids if really_in is None else really_in):
            raise error or _refusal(discord.NotFound, 404)

    client.fetch_guild = fetch_guild
    return client


def _loop_at(monkeypatch, client, now):
    _clock(monkeypatch, now)
    _handle(bot.BallotBot.auto_close.coro, client)


def _settings_and_polls(store):
    saved = Store(store.path)
    return set(saved.guild_settings), {e.guild_id for e in saved.elections.values()}


@pytest.fixture
def removed(store, monkeypatch):
    """Servers 1 and 2 are recorded as removed. Server 3 never left. Server 4 has no polls."""
    _polls_per_server(store)
    for e in store.elections.values():
        e.pending_results_page = None
    for guild_id in (1, 2, 3, 4):
        asyncio.run(store.set_guild_setting(guild_id, "language", "fr"))
    _clock(monkeypatch, NOW)
    for guild_id in (1, 2, 4):
        _handle(bot.BallotBot.on_guild_remove, SimpleNamespace(), SimpleNamespace(id=guild_id))
    asyncio.run(store.save())
    return store


def test_only_servers_that_are_really_gone_lose_their_polls_and_settings(removed, monkeypatch):
    # Server 1 is there, whatever its recorded date says.
    _loop_at(monkeypatch, _client_in(1, 3), NOW + 31 * DAY)
    assert _settings_and_polls(removed) == ({"1", "3"}, {1, 3})
    assert Store(removed.path).guild_setting(1, "language") == "fr"


def test_nothing_is_deleted_during_the_grace_period(removed, monkeypatch):
    _loop_at(monkeypatch, _client_in(3), NOW + 29 * DAY)
    assert _settings_and_polls(removed) == ({"1", "2", "3", "4"}, {1, 2, 3})


def test_nothing_is_deleted_while_the_bot_is_not_connected(removed, monkeypatch):
    _loop_at(monkeypatch, _client_in(ready=False), NOW + 31 * DAY)
    assert _settings_and_polls(removed) == ({"1", "2", "3", "4"}, {1, 2, 3})


def test_server_that_invited_the_bot_back_during_an_outage_loses_nothing(removed, monkeypatch):
    # Without a connection, the client stays "ready" with its old list of servers.
    _loop_at(monkeypatch, _client_in(3, really_in={1, 3}), NOW + 31 * DAY)
    assert _settings_and_polls(removed) == ({"1", "3"}, {1, 3})
    assert removed.guild_setting(1, "left_at") is None


@pytest.mark.parametrize("error", [
    _refusal(discord.DiscordServerError, 503), OSError("no network"), TimeoutError(),
])
def test_nothing_is_deleted_if_discord_does_not_answer(removed, monkeypatch, error):
    _loop_at(monkeypatch, _client_in(3, error=error), NOW + 31 * DAY)
    assert _settings_and_polls(removed) == ({"1", "2", "3", "4"}, {1, 2, 3})


def test_server_that_invites_the_bot_back_during_the_deletion_loses_nothing(removed, monkeypatch):
    _clock(monkeypatch, NOW + 31 * DAY)
    poll = next(e for e in removed.elections.values() if e.guild_id == 1)

    async def run():
        lock = bot._publish_locks.setdefault(poll.id, asyncio.Lock())
        async with lock:  # its results are being posted
            loop = asyncio.create_task(bot.BallotBot.auto_close.coro(_client_in(3)))
            for _ in range(20):
                await _yield()
            await bot.BallotBot.on_guild_join(SimpleNamespace(), SimpleNamespace(id=1))
        await loop

    asyncio.run(run())
    assert _settings_and_polls(removed) == ({"1", "3"}, {1, 3})


def test_a_wrong_removal_date_does_not_shorten_the_next_grace_period(removed, monkeypatch):
    _loop_at(monkeypatch, _client_in(1, 2, 3, 4), NOW + 31 * DAY)
    _clock(monkeypatch, NOW + 40 * DAY)
    _handle(bot.BallotBot.on_guild_remove, SimpleNamespace(), SimpleNamespace(id=1))
    _loop_at(monkeypatch, _client_in(2, 3, 4), NOW + 69 * DAY)
    assert 1 in _settings_and_polls(removed)[1]
    _loop_at(monkeypatch, _client_in(2, 3, 4), NOW + 71 * DAY)
    assert _settings_and_polls(removed) == ({"2", "3", "4"}, {2, 3})


def test_settings_are_kept_while_the_polls_cannot_be_deleted(removed, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(removed, "_delete_rows", MagicMock(side_effect=OSError("disk full")))
        _loop_at(monkeypatch, _client_in(3), NOW + 31 * DAY)
    assert _settings_and_polls(removed) == ({"1", "2", "3", "4"}, {1, 2, 3})
    _loop_at(monkeypatch, _client_in(3), NOW + 31 * DAY)
    assert _settings_and_polls(removed) == ({"3"}, {3})


def test_servers_that_left_at_different_times_are_forgotten_in_turn(removed, monkeypatch):
    _clock(monkeypatch, NOW + 10 * DAY)
    _handle(bot.BallotBot.on_guild_remove, SimpleNamespace(), SimpleNamespace(id=3))
    _loop_at(monkeypatch, _client_in(), NOW + 31 * DAY)
    assert _settings_and_polls(removed) == ({"3"}, {3})
    _loop_at(monkeypatch, _client_in(), NOW + 41 * DAY)
    assert _settings_and_polls(removed) == (set(), set())
