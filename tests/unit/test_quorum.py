"""A minimum number of ballots for a poll to be valid (issue #185)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_election_features import _interaction

import bot
import services
import voting as v
from store import Store


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    return store


def _poll(store, quorum=3, **settings):
    return asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Lunch", rule_key="approval",
        candidates="A, B, C", quorum=quorum, blank_ballots=True, **settings,
    ))


def _fields(embed):
    return {field.name: field.value for field in embed.fields}


def _results(e):
    if e.is_open:
        services.close_election(e)
    return bot.results_embed(e, bot.tally(e))


@pytest.mark.parametrize(
    ("ballots", "reached"),
    [
        ({"1": ["A"], "2": ["A"]}, False),
        ({"1": ["A"], "2": ["A"], "3": ["B"]}, True),
        ({"1": ["A"], "2": ["A"], "3": v.blank_ballot()}, True),
    ],
)
def test_results_say_when_the_quorum_is_missed(store, ballots, reached):
    e = _poll(store)
    assert _fields(bot.poll_embed(e))["Quorum"] == "Needs 3 ballots to be valid"
    e.ballots = ballots
    embed = _results(e)
    notice = "**Quorum not reached: 2 of 3.** This result is only indicative.\n"
    assert embed.description.startswith(notice) is not reached
    assert "**A**" in embed.description
    assert ("Full ranking (indicative)" in _fields(embed)) is not reached
    assert ("Full ranking" in _fields(embed)) is reached
    assert "Quorum: 3" in _fields(embed)["Ballots"]


def test_proxy_ballots_are_included(store):
    e = _poll(store, 2)
    e.ballots, e.procurations = {"1": ["A"]}, {"2": "1"}
    e.proxy_ballots = {"1": {"2": ["A"]}}
    assert "Quorum not" not in _results(e).description


@pytest.mark.parametrize("ballots", [{}, {"1": v.blank_ballot()}])
def test_without_a_result(store, ballots):
    e = _poll(store)
    e.ballots = ballots
    text = _results(e).description
    assert f"Quorum not reached: {len(ballots)} of 3" in text and "indicative" not in text


def test_a_new_count_without_an_option_says_so_too(store):
    e = _poll(store)
    e.ballots = {"1": ["A"], "2": ["B"]}
    services.close_election(e)
    outcome = asyncio.run(bot._count_without(e, ["A"]))
    assert "Quorum not reached" in bot.withdrawal_embed(e, ["A"], outcome).description


def test_polls_without_a_quorum_do_not_mention_it(store):
    e = _poll(store, None)
    e.ballots = {"1": ["A"]}
    assert "uorum" not in str(bot.poll_embed(e).to_dict()) + str(_results(e).to_dict())


@pytest.mark.parametrize(
    ("typed", "value"),
    [(None, None), ("", None), ("  ", None), ("15", 15), (" 1 000 ", 1000), (7, 7), (100000, 100000)],
)
def test_reading_the_quorum(typed, value):
    assert services.parse_quorum(typed) == value


@pytest.mark.parametrize("typed", ["0", 0, "-3", "many", "2.5", "100001", "9" * 20, "²"])
def test_refused_quorums(typed):
    with pytest.raises(v.BallotError, match="whole number of ballots"):
        services.parse_quorum(typed)


def test_a_refused_quorum_is_given_back_with_the_form(store):
    interaction = _interaction(99)
    interaction.response.send_modal = AsyncMock()
    interaction.response.send_message.return_value = SimpleNamespace(message_id=5)
    asyncio.run(bot.create.callback(
        interaction, title="Lunch", rule=SimpleNamespace(value="borda"), more_settings=True
    ))
    form = interaction.response.send_modal.await_args.args[0]
    assert len(form.to_dict()["components"]) <= 5
    form.field._value, form.quorum._value = "A\nB", "half"
    form.switches._values = ["blank_ballots"]
    asyncio.run(form.on_submit(interaction))
    reply = interaction.response.send_message.await_args
    assert "whole number of ballots" in reply.args[0] and not store.elections

    asyncio.run(reply.kwargs["view"].on_edit(interaction))
    form = interaction.response.send_modal.await_args.args[0]
    assert (form.field.default, form.quorum.default) == ("A\nB", "half")
    form.field._value, form.quorum._value = "A\nB", "15"
    form.switches._values = ["blank_ballots"]
    asyncio.run(form.on_submit(interaction))
    (e,) = store.elections.values()
    assert e.quorum == 15 and e.blank_ballots
    assert services.copy_poll(e)[0]["quorum"] == 15
    services.close_election(e)
    assert bot.export_data(e, bot.tally(e), identified=False)["poll"]["quorum"] == 15
