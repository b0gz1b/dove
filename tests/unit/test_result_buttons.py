"""Buttons under posted results: the rounds of a count, and counting again without options."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from test_count_details import EXAMPLE
from test_election_features import _election, _interaction

import bot
import i18n
from store import Store


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    return store


def _closed(store, ballots=EXAMPLE, **kwargs):
    defaults = {"rule_key": "irv", "ballot_kind": "ranking", "candidates": ["A", "B", "C"],
                "status": "closed"}
    e = _election(store, **{**defaults, **kwargs})
    e.ballots = {str(100 + i): ballot for i, ballot in enumerate(ballots)}
    e.tie_break_seed, e.rules_version = "seed", 1
    return e


def _click(user_id=100, **kwargs):
    interaction = _interaction(user_id, **kwargs)
    interaction.response.is_done = MagicMock(return_value=True)
    return interaction


def _labels(call):
    view = call.kwargs.get("view")
    return [item.item.label for item in view.children] if view else []


def _post(e):
    channel = MagicMock()
    channel.send = AsyncMock()
    client = MagicMock()
    client.get_channel.return_value = channel
    asyncio.run(bot._publish_results(client, e, bot.tally(e)))
    return channel.send.await_args_list


def _show_count(e, click):
    asyncio.run(bot.CountButton(e.id).callback(click))
    return click.followup.send.await_args


def _text(embed):
    return "\n".join([embed.title or "", embed.description or "",
                      *(f"{f.name}\n{f.value}" for f in embed.fields)])


@pytest.mark.parametrize("rule_key", ["irv", "coombs", "baldwin", "nanson", "kim_roush"])
def test_posted_results_have_the_count_button(store, rule_key):
    (call,) = _post(_closed(store, rule_key=rule_key))
    assert "Show the count" in _labels(call)


def test_other_methods_have_no_count_button(store):
    (call,) = _post(_closed(store, rule_key="borda"))
    assert "Show the count" not in _labels(call)


def test_buttons_go_on_the_last_page_and_resumed_pages_keep_them(store, monkeypatch):
    e = _closed(store)
    pages = [discord.Embed(title=str(n)) for n in range(3)]
    monkeypatch.setattr(bot, "_result_pages", lambda *_: pages)
    calls = _post(e)
    assert [bool(_labels(call)) for call in calls] == [False, False, True]
    assert [call.kwargs["nonce"] for call in calls] == [f"results-{e.id}-{n}" for n in (1, 2, 3)]
    e.pending_results_page = 2
    (call,) = _post(e)
    assert _labels(call) and call.kwargs["nonce"] == f"results-{e.id}-3"


def test_results_command_has_the_buttons_except_for_a_recount(store):
    e = _closed(store)
    for recompute in (False, True):
        click = _click()
        asyncio.run(bot.results.callback(click, e.id, recompute=recompute))
        assert bool(_labels(click.followup.send.await_args)) is not recompute


def test_count_is_shown_privately_round_by_round(store):
    e = _closed(store)
    click = _click()
    call = _show_count(e, click)
    assert call.kwargs["ephemeral"] is True
    first = _text(call.kwargs["embed"])
    assert "Round 1 of 2" in first and "✖ **C**: 2" in first and "**C** is eliminated." in first
    assert "100" not in first and "<@" not in first

    view = call.kwargs["view"]
    turn = _click()
    asyncio.run(view.next_button.callback(turn))
    second = _text(turn.edit_original_response.await_args.kwargs["embed"])
    assert "**B**: 5" in second and "**B** wins." in second
    assert view.next_button.disabled and not view.previous_button.disabled


def test_count_in_french(store):
    e = _closed(store)
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    text = _text(_show_count(e, _click()).kwargs["embed"])
    assert "Tour 1 sur 2" in text and "**C** est éliminée." in text


@pytest.mark.parametrize("seed", ["seed", None])
def test_settled_ties_are_said(store, seed):
    e = _closed(store, ballots=[[["A"], ["B"]], [["B"], ["A"]]], candidates=["A", "B"])
    e.tie_break_seed = seed
    text = _text(_show_count(e, _click()).kwargs["embed"])
    assert ("random draw (seed `seed`)" if seed else "alphabetical order") in text


@pytest.mark.parametrize("rule_key", ["irv", "coombs", "baldwin", "nanson", "kim_roush"])
def test_largest_rounds_fit_in_a_message(store, rule_key):
    candidates = [f"{n:02}" + "*" * 58 for n in range(25)]
    ballots = [[[c] for c in candidates[n:] + candidates[:n]] for n in range(0, 25, 3)]
    e = _closed(store, ballots=ballots, rule_key=rule_key, candidates=candidates, title="*" * 200)
    rounds = bot.v.count_rounds(rule_key, ballots, candidates, seed="seed")
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    for page in range(len(rounds)):
        embed = bot.round_embed(e, rounds, page)
        assert len(embed) <= 6000 and len(embed.title) <= 256 and len(embed.fields) <= 25
        assert all(len(f.value) <= 1024 for f in embed.fields)


def test_deleted_or_hidden_poll_gives_nothing_away(store):
    e = _closed(store)
    hidden = _click()
    hidden.channel_id = 11
    channel = MagicMock()
    channel.permissions_for.return_value = discord.Permissions.none()
    hidden.guild.get_channel_or_thread.return_value = channel
    call = _show_count(e, hidden)
    assert call.args[0] == f"There is no poll #{e.id} on this server."

    button = bot.CountButton(e.id)
    asyncio.run(store.delete(e))
    gone = _click()
    asyncio.run(button.callback(gone))
    assert gone.followup.send.await_args.args[0] == "Poll not found."


def test_new_buttons_are_registered_and_translated():
    assert bot.CountButton.__discord_ui_compiled_template__.fullmatch("results:count:12")
    assert "Show the count" in i18n._FR
