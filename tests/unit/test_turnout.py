"""The turnout of polls limited to a role (issue #218)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import bot
import services
from store import Store

ROLE = 5


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())
    monkeypatch.setattr(bot, "_close_locks", {})
    monkeypatch.setattr(bot, "_role_counts", {})
    return store


def _poll(store, role=ROLE, voters=2, **settings):
    e = asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Lunch", rule_key="plurality",
        candidates="A, B", eligible_role_id=role, **settings,
    ))
    e.message_id = 500
    e.ballots = {str(n): ["A"] if e.dummy else "A" for n in range(voters)}
    return e


def _close(e, counts):
    """Close a poll. `counts` is what Discord answers: a dict, an error or a function."""
    ask = AsyncMock(side_effect=counts if callable(counts) else [counts])
    channel = MagicMock(send=AsyncMock())
    client = MagicMock()
    client.get_channel.return_value = channel
    client.get_guild.return_value = SimpleNamespace(id=1, role_member_counts=ask)
    asyncio.run(bot.close_election(client, e))
    channel.send.assert_awaited_once()
    fields = {f.name: f.value for f in channel.send.await_args.kwargs["embed"].fields}
    return fields.get("Turnout"), ask


def _members(number):
    return {discord.Object(7): 100, discord.Object(ROLE): number}


@pytest.mark.parametrize(
    ("voters", "members", "text"),
    [
        (12, 30, "12 ballots for 30 members with <@&5> (40%)"),
        (1, 3, "1 ballot for 3 members with <@&5> (33%)"),
        (4, 4, "4 ballots for 4 members with <@&5> (100%)"),
        (3, 2, "3 ballots for 2 members with <@&5>"),  # some lost the role after voting
    ],
)
def test_a_poll_limited_to_a_role(store, voters, members, text):
    e = _poll(store, voters=voters)
    assert _close(e, _members(members))[0] == text
    saved = Store(store.path).get(e.id)
    assert (saved.status, saved.role_members) == ("closed", members)
    data = bot.export_data(e, bot.tally(e), identified=False)
    assert data["poll"]["role_members_at_closing"] == members


@pytest.mark.parametrize("settings", [{"role": None}, {"dummy": True}])
def test_polls_without_a_turnout_do_not_ask_discord(store, settings):
    turnout, ask = _close(_poll(store, **settings), _members(3))
    assert turnout is None
    ask.assert_not_awaited()


async def _never():
    await asyncio.sleep(60)


@pytest.mark.parametrize(
    "answer",
    [
        discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Missing Permissions"),
        discord.HTTPException(MagicMock(status=500, reason="Error"), "Unavailable"),
        OSError("offline"), _never, {}, {discord.Object(7): 3}, _members(0),
    ],
)
def test_results_are_posted_when_discord_does_not_say(store, monkeypatch, answer):
    monkeypatch.setattr(bot, "ROLE_COUNT_TIMEOUT", 0.05)
    e = _poll(store)
    turnout, ask = _close(e, answer)
    ask.assert_awaited_once()
    assert (turnout, e.status, e.role_members) == (None, "closed", None)
    assert e.pending_results_page is None


def test_a_failed_closure_does_not_count_the_members(store, monkeypatch):
    e = _poll(store)
    monkeypatch.setattr(store, "save", AsyncMock(side_effect=OSError("disk full")))
    client = MagicMock()
    with pytest.raises(OSError):
        asyncio.run(bot.close_election(client, e))
    client.get_guild.assert_not_called()


def test_a_copy_starts_without_a_number_of_members(store):
    e = _poll(store)
    _close(e, _members(9))
    assert "role_members" not in services.copy_poll(e)[0]


def test_polls_that_close_together_ask_discord_once(store, monkeypatch):
    polls = [_poll(store) for _ in range(6)]
    ask = AsyncMock(return_value=_members(4))
    client = MagicMock()
    client.get_channel.return_value = MagicMock(send=AsyncMock())
    client.get_guild.return_value = SimpleNamespace(id=1, role_member_counts=ask)

    async def close_all():
        await asyncio.gather(*(bot.close_election(client, e) for e in polls))

    asyncio.run(close_all())
    ask.assert_awaited_once()
    assert [e.role_members for e in polls] == [4] * 6

    later = bot.time.monotonic() + 61
    monkeypatch.setattr(bot.time, "monotonic", lambda: later)
    asyncio.run(bot.close_election(client, _poll(store)))
    assert ask.await_count == 2
