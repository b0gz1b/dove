"""Work that must stay fast in a poll with many ballots."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_election_features import _election

import bot
from store import Store


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    return store


def test_ballot_order_of_a_large_poll(store):
    e = _election(store)
    e.ballots = {str(n): "Alpha" for n in range(50_000)}
    first = list(bot._ensure_ballot_order(e))
    del e.ballots["7"]
    e.ballots["new"] = "Beta"

    start = time.process_time()
    order = bot._ensure_ballot_order(e)
    # A few hundredths of a second, against more than 10 s if each ballot is looked up in a list
    assert time.process_time() - start < 3
    assert order == [key for key in first if key != "7"] + ["new"] == e.ballot_order


@pytest.mark.parametrize("dummy", [False, True])
@pytest.mark.parametrize("fields", [
    {},
    {"ballots": {"1": "Alpha", "2": "Beta"}},
    # Given with and without a ballot of their own, to someone who voted for them or not
    {"ballots": {"1": "Alpha", "2": "Beta"}, "procurations": {"1": "2", "3": "2", "4": "5"}},
    {"ballots": {"1": "Alpha", "2": "Beta"}, "procurations": {"1": "2", "3": "2", "4": "5"},
     "proxy_ballots": {"2": {"1": "Beta", "3": "Beta"}, "5": {"4": "Alpha"}}},
    # A ballot cast by a former holder doesn't count
    {"ballots": {"2": "Beta"}, "procurations": {"3": "5"}, "proxy_ballots": {"2": {"3": "Beta"}}},
    {"ballots": {"2": "Beta"}, "proxy_ballots": {"2": {"3": "Beta"}}},
    {"ballots": {"1": None, "2": "Beta"}, "procurations": {"1": "2"}},
    {"ballots": {"1": None, "2": "Beta"}},
    {"ballots": {"1": [], "2": ["Alpha", "Beta"]}, "procurations": {"1": "2"},
     "proxy_ballots": {"2": {"1": []}}},
])
def test_counting_ballots_without_reading_them(store, fields, dummy):
    e = _election(store, dummy=dummy)
    for name, value in fields.items():
        setattr(e, name, value)
    assert bot.count_effective_ballots(e) == len(bot.effective_ballots(e))


def test_updating_a_poll_message_is_one_request(store):
    e = _election(store, message_id=77)
    message = MagicMock(edit=AsyncMock())
    channel = MagicMock(fetch_message=AsyncMock())
    channel.get_partial_message.return_value = message
    asyncio.run(bot._refresh_poll_message(MagicMock(get_channel=lambda _: channel), e))
    channel.get_partial_message.assert_called_once_with(77)
    message.edit.assert_awaited_once()
    channel.fetch_message.assert_not_awaited()


@pytest.mark.parametrize("event", ["on_guild_join", "on_guild_remove"])
def test_a_server_joining_or_leaving_only_saves_the_settings(store, monkeypatch, event):
    e = _election(store)
    asyncio.run(store.set_guild_setting(5, "language", "fr"))
    store.guild_settings["5"]["left_at"] = 1.0
    if event == "on_guild_remove":
        del store.guild_settings["5"]["left_at"]
    read = MagicMock(side_effect=store._metadata)
    monkeypatch.setattr(store, "_metadata", read)
    asyncio.run(getattr(bot.BallotBot, event)(MagicMock(), SimpleNamespace(id=5)))
    read.assert_not_called()
    saved = Store(store.path)
    assert ("left_at" in saved.guild_settings["5"]) == (event == "on_guild_remove")
    assert list(saved.elections) == [e.id]
