"""The limit on ballots per person in test polls, which keep every ballot someone casts."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
from store import Store

LIMIT_TEXT = "You can cast at most 100 ballots in a test poll, proxies included."


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    return store


def _poll(store, *, ballots=None, **kwargs):
    defaults = {
        "guild_id": 1, "channel_id": 10, "creator_id": 99, "title": "Trial",
        "rule_key": "plurality", "ballot_kind": "single", "candidates": ["Alpha", "Beta"],
        "dummy": True,
    }
    election = asyncio.run(store.create(**defaults | kwargs))
    election.ballots = ballots or {}  # a new poll's own ballots would not be saved
    asyncio.run(store.save(election))
    return election


def _interaction(user_id=100):
    interaction = MagicMock(guild_id=1, channel_id=10)
    interaction.user = SimpleNamespace(id=user_id)
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    interaction.guild.get_member = lambda member_id: SimpleNamespace(id=member_id, bot=False)
    return interaction


def _vote(election, ballot="Beta", *, owner=None, user_id=100):
    """Cast a ballot. Return whether it was saved, and the reply if there was one."""
    interaction = _interaction(user_id)
    saved = asyncio.run(bot._save_ballot(interaction, election, ballot, owner))
    reply = interaction.response.send_message.await_args
    return saved, reply and reply.args[0]


def _saved(store, election):
    copy = Store(store.path).get(election.id)
    return copy.ballots, copy.proxy_ballots


def test_the_hundredth_ballot_is_the_last_one(store):
    election = _poll(store, ballots={"100": ["Alpha"] * 99})

    assert _vote(election) == (True, None)
    assert _vote(election) == (False, LIMIT_TEXT)
    assert election.ballots["100"] == ["Alpha"] * 99 + ["Beta"]
    assert _saved(store, election) == ({"100": ["Alpha"] * 99 + ["Beta"]}, {})
    assert _vote(election, user_id=101) == (True, None)  # each person has their own limit


def test_a_refused_ballot_is_not_saved_later_either(store):
    election = _poll(store, ballots={"100": ["Alpha"] * 100})
    store.save = AsyncMock()

    assert _vote(election) == (False, LIMIT_TEXT)
    store.save.assert_not_awaited()
    assert not election._dirty_ballots


def test_proxy_ballots_count_towards_the_limit(store):
    election = _poll(
        store,
        ballots={"100": ["Alpha"] * 98},
        procurations={"200": "100", "201": "100", "202": "100"},
        proxy_ballots={"100": {"200": "Alpha"}},
    )

    assert _vote(election, owner="201") == (True, None)
    assert _vote(election, owner="202") == (False, LIMIT_TEXT)
    assert _vote(election) == (False, LIMIT_TEXT)
    # Casting a proxy ballot again replaces it.
    assert _vote(election, owner="200") == (True, None)
    assert _saved(store, election) == (
        {"100": ["Alpha"] * 98}, {"100": {"200": "Beta", "201": "Beta"}},
    )


def test_other_polls_have_no_limit(store):
    givers = [str(giver) for giver in range(200, 301)]
    election = _poll(
        store,
        dummy=False,
        procurations=dict.fromkeys(givers, "100"),
        proxy_ballots={"100": dict.fromkeys(givers[:-1], "Alpha")},
    )

    assert _vote(election, owner=givers[-1]) == (True, None)
    assert _vote(election) == (True, None)
    assert _vote(election, "Alpha") == (True, None)


def test_the_limit_is_explained_in_french(store):
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    election = _poll(store, ballots={"100": ["Alpha"] * 100})

    assert _vote(election) == (
        False,
        "Vous pouvez déposer au plus 100 bulletins dans un sondage de test, "
        "procurations comprises.",
    )


def test_a_poll_already_above_the_limit_keeps_every_ballot(store, monkeypatch):
    election = _poll(
        store,
        ballots={"100": ["Alpha"] * 150, "101": ["Beta"]},
        procurations={"200": "100"},
        proxy_ballots={"100": {"200": "Beta"}},
        public_ballots=True,
    )
    store = Store(store.path)
    monkeypatch.setattr(bot, "store", store)
    election = store.get(election.id)

    assert _vote(election) == (False, LIMIT_TEXT)
    assert _vote(election, "Alpha", owner="200") == (True, None)
    assert len(election.ballots["100"]) == 150

    channel = MagicMock(send=AsyncMock())
    channel.get_partial_message = MagicMock(return_value=MagicMock(edit=AsyncMock()))
    client = MagicMock()
    client.get_channel.return_value = channel
    asyncio.run(bot.close_election(client, election))
    assert election.status == "closed" and election.pending_results_page is None
    outcome = asyncio.run(bot.count_closed(election))
    assert outcome.winners == ["Alpha"]
    assert "151" in str(channel.send.await_args.kwargs["embed"].to_dict())

    interaction = _interaction(99)
    asyncio.run(bot.ballots.callback(interaction, election.id))
    replies = [*interaction.response.send_message.await_args_list,
               *interaction.followup.send.await_args_list]
    lines = [line for reply in replies for line in reply.args[0].splitlines()]
    assert sum("Vote: **" in line for line in lines) == 152

    interaction = _interaction(99)
    asyncio.run(bot.export.callback(interaction, election.id))
    file = interaction.followup.send.await_args.kwargs["files"][0]
    assert len(json.load(file.fp)["ballots"]) == 152
