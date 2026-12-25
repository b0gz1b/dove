"""Refusals that protect polls (#178)."""

import asyncio
import copy
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from test_election_features import _election, _interaction

import bot
from store import OptionSubmission, Store

NOT_MANAGER = "Only the poll creator or someone with **Manage Server** can do that."
PUBLISH = "Only the poll creator or someone with **Manage Server** can publish ballots."
PROXIES = "Only the poll creator or someone with **Manage Server** can see who gave a proxy."
PENDING = OptionSubmission(id=1, name="Gamma", user_id="201", description="")
SUGGESTION = {"status": "submitting", "pending_options": [PENDING], "option_submissions": [PENDING]}

# Each command, with a poll on which its creator could use it.
MANAGING_COMMANDS = {
    "close": ((), {}, NOT_MANAGER),
    "start": ((), {"status": "draft"}, NOT_MANAGER),
    "candidates": ((), {"option_submitters": {"Alpha": "201"}}, NOT_MANAGER),
    "approve_option": ((1,), SUGGESTION, NOT_MANAGER),
    "reject_option": ((1,), SUGGESTION, NOT_MANAGER),
    "describe_option": ((1, "Details"), {}, NOT_MANAGER),
    "edit": (("Renamed",), {"status": "draft"}, NOT_MANAGER),
    "cancel": ((), {}, NOT_MANAGER),
    "delete": ((), {"status": "closed"}, NOT_MANAGER),
    "proxies": ((), {"procurations": {"201": "202"}}, PROXIES),
    "ballots": ((), {"status": "closed", "ballots": {"201": "Alpha"}}, PUBLISH),
    "export": ((), {"status": "closed", "ballots": {"201": "Alpha"}}, PUBLISH),
}


@pytest.mark.parametrize("name", MANAGING_COMMANDS)
def test_managing_commands_refuse_an_ordinary_member(tmp_path, monkeypatch, name):
    arguments, poll, refusal = MANAGING_COMMANDS[name]
    store = Store(str(tmp_path / "elections.json"))
    # Copies: a command that gets through must not change the next case's poll.
    fields = copy.deepcopy(poll)
    ballots = fields.pop("ballots", {})
    election = _election(store, **fields)
    election.ballots = ballots  # only ballots set after creation are written
    asyncio.run(store.save(election))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    before = repr(election)  # every field, as saved
    channel = MagicMock()
    channel.send = AsyncMock()
    channel.fetch_message = AsyncMock()
    interaction = _interaction(200, channel)

    asyncio.run(getattr(bot, name).callback(interaction, election.id, *arguments))

    # approve_option acknowledges before it checks, so it refuses in a follow-up.
    reply, other = interaction.response.send_message, interaction.followup.send
    if name == "approve_option":
        reply, other = other, reply
    reply.assert_awaited_once_with(refusal, ephemeral=True)
    other.assert_not_awaited()
    channel.send.assert_not_awaited()
    assert repr(election) == before
    assert repr(Store(store.path).get(election.id)) == before


@pytest.mark.parametrize(
    ("status", "refusal"),
    [
        ("cancelled", "This poll was cancelled."),
        ("submitting", "This poll is still collecting options, so there are no results."),
        ("nominating", "This poll is still collecting options, so there are no results."),
        ("draft", "Voting isn't open yet, so there are no results."),
        ("scheduled", "Voting isn't open yet, so there are no results."),
        ("open", "Results appear when the poll closes."),
    ],
)
def test_results_are_only_sent_once_the_poll_is_closed(tmp_path, monkeypatch, status, refusal):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status=status, ballots={"201": "Alpha"})
    monkeypatch.setattr(bot, "store", store)
    # The creator: nobody gets a result early.
    interaction = _interaction(99)

    asyncio.run(bot.results.callback(interaction, election.id))

    interaction.response.send_message.assert_awaited_once_with(refusal, ephemeral=True)
    interaction.followup.send.assert_not_awaited()


@pytest.mark.parametrize(
    "error",
    [
        discord.HTTPException(MagicMock(status=500, reason="Server Error"), "Unavailable"),
        OSError("Connection reset"),
        TimeoutError(),
    ],
    ids=["http", "connection", "timeout"],
)
def test_poll_stays_hidden_when_discord_cannot_say_who_sees_it(tmp_path, monkeypatch, error):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="closed", ballots={"201": "Alpha"})
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(200)
    interaction.channel_id = 11  # elsewhere, with the poll's channel not cached
    interaction.guild.get_channel_or_thread.return_value = None
    interaction.guild.fetch_channel = AsyncMock(side_effect=error)

    asyncio.run(bot.results.callback(interaction, election.id))

    interaction.guild.fetch_channel.assert_awaited_once_with(election.channel_id)
    interaction.response.send_message.assert_awaited_once_with(
        f"There is no poll #{election.id} on this server.", ephemeral=True
    )
    interaction.followup.send.assert_not_awaited()


def test_changing_the_language_needs_manage_server(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(200)
    french = discord.app_commands.Choice(name="Français", value="fr")

    asyncio.run(bot.set_language.callback(interaction, french))

    interaction.response.send_message.assert_awaited_once_with(
        "Only someone with **Manage Server** can change this setting.", ephemeral=True
    )
    assert store.guild_setting(1, "language") is None
    assert Store(store.path).guild_setting(1, "language") is None
