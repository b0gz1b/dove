import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import bot
import services
from store import OptionSubmission, Store


def test_importing_bot_does_not_open_the_real_database():
    path = os.path.realpath(bot.store.path)

    assert path.startswith(os.path.realpath(tempfile.gettempdir()) + os.sep)


def _interaction(user_id, channel=None, *, manage_guild=False):
    interaction = MagicMock()
    interaction.guild_id = 1
    interaction.channel_id = 10
    interaction.user = SimpleNamespace(id=user_id, display_name=f"User {user_id}")
    interaction.permissions = SimpleNamespace(
        manage_guild=manage_guild, read_message_history=True
    )
    interaction.response.send_message = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    interaction.followup.send = AsyncMock()
    interaction.client.get_channel.return_value = channel
    interaction.client.fetch_channel = AsyncMock(return_value=channel)
    interaction.guild.get_member = lambda member_id: SimpleNamespace(
        id=member_id, display_name=f"User {member_id}", bot=False
    )
    interaction.guild.fetch_member = AsyncMock(side_effect=interaction.guild.get_member)
    interaction.client.get_guild.return_value = interaction.guild
    interaction.direct_messages = {}
    interaction.refusing_direct_messages = set()

    async def create_dm(user):
        async def send(text, **_):
            if user.id in interaction.refusing_direct_messages:
                raise discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Blocked")
            interaction.direct_messages.setdefault(user.id, []).append(text)

        return SimpleNamespace(send=send)

    interaction.client.create_dm = create_dm
    return interaction


def _member(user_id, *, bot=False):
    member = MagicMock(spec=discord.Member)
    member.id = user_id
    member.display_name = f"User {user_id}"
    member.bot = bot
    return member


def _election(store, **kwargs):
    defaults = {
        "guild_id": 1,
        "channel_id": 10,
        "creator_id": 99,
        "title": "Feature test",
        "rule_key": "plurality",
        "ballot_kind": "single",
        "candidates": ["Alpha", "Beta"],
        "options": {},
        "status": "open",
    }
    defaults.update(kwargs)
    return asyncio.run(store.create(**defaults))


async def _suggest_option(store, election, channel, name, description=None):
    message = MagicMock()
    message.id = 700 + len(election.pending_options)
    message.edit = AsyncMock()
    message.embeds = [discord.Embed(title="Option submission")]
    channel.send = AsyncMock(return_value=message)
    channel.fetch_message = AsyncMock(return_value=message)
    await bot.suggest.callback(_interaction(201, channel), election.id, name, description)
    return channel.send.await_args.kwargs["view"].children[0].callback


def _button_interaction(user_id, channel):
    return _interaction(user_id, channel)


def test_proxy_commands_have_valid_descriptions():
    for command in (bot.proxy, bot.revoke_proxy, bot.proxies):
        assert 1 <= len(command.description) <= 100


def test_proxy_delegation_counts_proxy_ballot_and_reverts_after_revocation(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    election.ballots = {"100": "Alpha", "200": "Beta", "300": "Beta"}
    election.procurations = {"200": "100"}
    monkeypatch.setattr(bot, "store", store)

    assert sorted(bot.counted_ballots(election)) == ["Alpha", "Beta", "Beta"]

    interaction = _interaction(200)
    asyncio.run(bot.revoke_proxy.callback(interaction, election.id))

    assert "200" not in election.procurations
    assert sorted(bot.counted_ballots(election)) == ["Alpha", "Beta", "Beta"]
    assert Store(store.path).get(election.id).procurations == {}


def test_effective_ballots_preserve_voter_identity_and_dummy_ballots(tmp_path):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    election.ballots = {"100": "Alpha", "200": "Beta"}

    assert bot.effective_ballots(election) == [("100", "Alpha"), ("200", "Beta")]

    election.dummy = True
    election.ballots["100"] = ["Alpha", "Beta"]
    assert bot.effective_ballots(election) == [
        ("100", "Alpha"),
        ("100", "Beta"),
        ("200", "Beta"),
    ]


def test_effective_proxy_ballots_use_delegator_identity_and_ignore_obsolete_data(tmp_path):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    election.ballots = {
        "100": "Alpha",
        "200": "Beta",
        "300": "Alpha",
        "400": "Beta",
    }
    election.procurations = {"200": "100", "300": "100"}
    election.proxy_ballots = {"100": {"200": "Beta", "999": "Alpha"}}

    assert bot.effective_ballots(election) == [
        ("100", "Alpha"),
        ("400", "Beta"),
        ("200", "Beta"),
        ("300", "Alpha"),
    ]


def test_ballot_publication_and_counts_use_effective_proxy_ballots(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, public_ballots=True, status="closed")
    election.ballots = {"100": "Alpha", "200": "Beta", "300": "Beta", "400": "Alpha"}
    election.procurations = {"200": "100", "300": "100"}
    election.proxy_ballots = {"100": {"200": "Beta", "300": "Alpha"}}
    monkeypatch.setattr(bot, "store", store)

    assert "Ballots: 4" in bot.poll_embed(election).footer.text
    outcome = bot.tally(election)
    assert outcome.winners == ["Alpha"]
    results = bot.results_embed(election, outcome)
    assert next(field.value for field in results.fields if field.name == "Ballots") == "4"

    anonymous = _interaction(99)
    asyncio.run(bot.ballots.callback(anonymous, election.id))
    anonymous_text = anonymous.response.send_message.await_args.args[0]
    assert anonymous_text.count("**Ballot ") == 4
    assert "Vote: **Alpha**" in anonymous_text and "Vote: **Beta**" in anonymous_text
    assert "<@200>" not in anonymous_text and "<@300>" not in anonymous_text

    identified = _interaction(99)
    asyncio.run(bot.ballots.callback(identified, election.id, identified=True))
    identified_text = identified.response.send_message.await_args.args[0]
    assert "<@200>" in identified_text and "<@300>" in identified_text
    assert "Beta" in identified_text.split("<@200> (by proxy): ", 1)[1].splitlines()[0]
    assert "Alpha" in identified_text.split("<@300> (by proxy): ", 1)[1].splitlines()[0]


def test_raw_but_ineffective_ballots_are_not_published_or_counted(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, dummy=True, status="closed")
    election.ballots = {"200": ["Alpha"]}
    election.procurations = {"200": "100"}
    election.proxy_ballots = {"100": {"200": []}}
    monkeypatch.setattr(bot, "store", store)

    assert bot.effective_ballots(election) == []
    assert "Ballots: 0" in bot.poll_embed(election).footer.text

    interaction = _interaction(99)
    asyncio.run(bot.ballots.callback(interaction, election.id))
    assert "Nobody voted." in interaction.response.send_message.await_args.args[0]

    list_interaction = _interaction(99)
    asyncio.run(bot.list_.callback(list_interaction))
    assert "0 ballots" in list_interaction.response.send_message.await_args.args[0]

    election.status = "open"
    description_interaction = _interaction(99)
    asyncio.run(bot.describe_option.callback(description_interaction, election.id, 1, "Details"))
    assert election.option_descriptions == {"Alpha": "Details"}


@pytest.mark.parametrize("revoke", [True, False])
def test_proxy_rejects_changes_after_election_is_closed(tmp_path, monkeypatch, revoke):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="closed")
    election.ballots = {"100": "Alpha", "200": "Alpha"}
    election.procurations = {"200": "100"}
    election.proxy_ballots = {"100": {"200": "Beta"}}
    asyncio.run(store.save())
    monkeypatch.setattr(bot, "store", store)

    tally_before = bot.tally(election)
    interaction = _interaction(200)
    if revoke:
        asyncio.run(bot.revoke_proxy.callback(interaction, election.id))
    else:
        asyncio.run(bot.proxy.callback(interaction, election.id, _member(300)))

    interaction.response.send_message.assert_awaited_once_with(
        "This poll is closed.", ephemeral=True
    )
    assert election.ballots == {"100": "Alpha", "200": "Alpha"}
    assert election.procurations == {"200": "100"}
    assert election.proxy_ballots == {"100": {"200": "Beta"}}
    assert bot.tally(election) == tally_before

    persisted = Store(store.path).get(election.id)
    assert persisted.ballots == {"100": "Alpha", "200": "Alpha"}
    assert persisted.procurations == {"200": "100"}
    assert persisted.proxy_ballots == {"100": {"200": "Beta"}}
    assert bot.tally(persisted) == tally_before


def test_proxy_holder_can_cast_different_ballots_for_multiple_delegators(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    election.ballots = {"100": "Alpha"}
    election.procurations = {"200": "100", "300": "100"}
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    assert asyncio.run(bot._save_ballot(_interaction(100), election, "Beta", ballot_owner="200"))
    assert asyncio.run(bot._save_ballot(_interaction(100), election, "Alpha", ballot_owner="300"))

    assert sorted(bot.counted_ballots(election)) == ["Alpha", "Alpha", "Beta"]
    persisted = Store(store.path).get(election.id)
    assert persisted.proxy_ballots == {"100": {"200": "Beta", "300": "Alpha"}}


def test_changing_a_proxy_approval_ballot_keeps_the_holders_own_ballot(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, rule_key="approval", ballot_kind="approval")
    election.ballots = {"100": ["Alpha"]}
    election.procurations = {"200": "100"}
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    async def submit_twice():
        view = bot.ApprovalView(election, None, "200")
        for choice in ("0", "1"):
            view.select._values = [choice]
            interaction = _interaction(100)
            await view.on_select(interaction)
            view = interaction.response.edit_message.await_args.kwargs["view"]

    asyncio.run(submit_twice())

    assert election.proxy_ballots == {"100": {"200": ["Beta"]}}
    assert election.ballots == {"100": ["Alpha"]}


def test_proxy_ballot_picker_pages_through_unlimited_delegations(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    monkeypatch.setattr(bot, "store", store)
    givers = [str(user_id) for user_id in range(1000, 1050)]
    view = bot.ProxyBallotView(election, givers)

    assert [option.value for option in view.select.options] == ["self", *givers[:24]]
    assert len(view.select.options) == 25
    assert view.previous_button.disabled
    assert not view.next_button.disabled

    interaction = _interaction(99)
    asyncio.run(view.next_page(interaction))
    assert [option.value for option in view.select.options] == givers[24:48]
    assert not view.previous_button.disabled
    assert not view.next_button.disabled

    asyncio.run(view.next_page(interaction))
    assert [option.value for option in view.select.options] == givers[48:]
    assert view.next_button.disabled


def _guild_without_cached_members(names):
    async def fetch_member(member_id):
        if member_id not in names:
            raise discord.NotFound(MagicMock(status=404, reason="Not Found"), "Unknown Member")
        return SimpleNamespace(id=member_id, display_name=names[member_id], bot=False)

    return SimpleNamespace(
        get_member=lambda _: None, fetch_member=AsyncMock(side_effect=fetch_member)
    )


@pytest.mark.parametrize(
    ("language", "labels"),
    [
        ("en", ["My own ballot", "Ballot for Alex", "Ballot for 201"]),
        ("fr", ["Mon propre bulletin", "Bulletin de Alex", "Bulletin de 201"]),
    ],
)
def test_proxy_ballot_picker_fetches_names_of_uncached_members(
    tmp_path, monkeypatch, language, labels
):
    store = Store(str(tmp_path / "elections.json"))
    asyncio.run(store.set_guild_setting(1, "language", language))
    election = _election(store)
    election.procurations = {"200": "100", "201": "100"}
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(100)
    interaction.guild = _guild_without_cached_members({200: "Alex"})

    asyncio.run(bot.VoteButton(election.id).callback(interaction))

    interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    assert interaction.followup.send.await_args.kwargs["ephemeral"] is True
    view = interaction.followup.send.await_args.kwargs["view"]
    assert [option.label for option in view.select.options] == labels
    assert [option.value for option in view.select.options] == ["self", "200", "201"]


def test_display_name_falls_back_to_the_id_when_the_connection_drops():
    guild = SimpleNamespace(
        get_member=lambda _: None, fetch_member=AsyncMock(side_effect=ConnectionResetError)
    )

    assert asyncio.run(bot._display_name(guild, "200")) == "200"


def test_proxy_ballot_picker_fetches_names_one_page_at_a_time(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    election.procurations = {str(giver): "100" for giver in range(1000, 1030)}
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(100)
    interaction.guild = _guild_without_cached_members(
        {giver: f"Voter {giver}" for giver in range(1000, 1030)}
    )

    async def open_both_pages():
        await bot.VoteButton(election.id).callback(interaction)
        view = interaction.followup.send.await_args.kwargs["view"]
        assert interaction.guild.fetch_member.await_count == 24
        await view.next_page(interaction)
        await view.previous_page(interaction)
        await view.next_page(interaction)
        # A second click sent before the buttons were updated must not leave the last page.
        await view.next_page(interaction)
        return view

    view = asyncio.run(open_both_pages())

    assert interaction.guild.fetch_member.await_count == 30
    assert interaction.edit_original_response.await_args.kwargs["view"] is view
    assert [option.label for option in view.select.options] == [
        f"Ballot for Voter {giver}" for giver in range(1024, 1030)
    ]


def test_dummy_election_retains_every_ballot(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, dummy=True)
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    asyncio.run(bot._save_ballot(_interaction(100), election, "Alpha"))
    asyncio.run(bot._save_ballot(_interaction(100), election, "Beta"))

    assert election.ballots == {"100": ["Alpha", "Beta"]}
    assert bot.counted_ballots(election) == ["Alpha", "Beta"]
    persisted = Store(store.path).get(election.id)
    assert persisted.dummy is True
    assert persisted.ballots == {"100": ["Alpha", "Beta"]}


def test_dummy_proxy_ranking_counts_one_ballot_with_tiers(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, dummy=True, ballot_kind="ranking")
    election.procurations = {"200": "100"}
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    ranking = [["Alpha"], ["Beta"]]

    assert asyncio.run(bot._save_ballot(_interaction(100), election, ranking, ballot_owner="200"))

    assert bot.counted_ballots(election) == [ranking]


def test_dummy_direct_ranking_ballots_remain_independent(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, dummy=True, ballot_kind="ranking")
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    first_ranking = [["Alpha"], ["Beta"]]
    second_ranking = [["Beta"], ["Alpha"]]

    asyncio.run(bot._save_ballot(_interaction(100), election, first_ranking))
    asyncio.run(bot._save_ballot(_interaction(100), election, second_ranking))

    assert bot.counted_ballots(election) == [
        first_ranking,
        second_ranking,
    ]


def test_dummy_legacy_proxy_counts_each_stored_ballot(tmp_path):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, dummy=True, ballot_kind="ranking")
    first_ranking = [["Alpha"], ["Beta"]]
    second_ranking = [["Beta"], ["Alpha"]]
    election.ballots = {"200": [first_ranking, second_ranking]}
    election.procurations = {"200": "100"}

    assert bot.counted_ballots(election) == [
        first_ranking,
        second_ranking,
    ]


def test_two_round_results_embed_shows_both_tallies(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(
        store,
        rule_key="two_round",
        ballot_kind="ranking",
        candidates=["Alpha", "Beta", "Gamma"],
    )
    election.ballots = {
        str(index): ranking
        for index, ranking in enumerate(
            [
                [["Alpha"], ["Beta"], ["Gamma"]],
                [["Alpha"], ["Beta"], ["Gamma"]],
                [["Alpha"], ["Beta"], ["Gamma"]],
                [["Beta"], ["Gamma"], ["Alpha"]],
                [["Beta"], ["Gamma"], ["Alpha"]],
                [["Gamma"], ["Beta"], ["Alpha"]],
                [["Gamma"], ["Beta"], ["Alpha"]],
            ]
        )
    }
    monkeypatch.setattr(bot, "store", store)

    embed = bot.results_embed(election, bot.tally(election))
    round_fields = {field.name: field.value for field in embed.fields}

    assert round_fields["Round 1: first choices"].endswith(
        "`2.` **Beta** *(tied)* — 2 votes\n`2.` **Gamma** *(tied)* — 2 votes"
    )
    assert round_fields["Round 2: runoff between the top two"].startswith(
        "`1.` **Beta** — 4 votes"
    )


def test_close_cancels_pending_refresh_and_rejects_new_refresh(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.sqlite3"))
    election = _election(store, message_id=123)
    election.ballots["100"] = "Alpha"
    monkeypatch.setattr(bot, "store", store)
    sleep_started = asyncio.Event()
    never = asyncio.Event()

    async def blocked_sleep(_):
        sleep_started.set()
        await never.wait()

    monkeypatch.setattr(bot.asyncio, "sleep", blocked_sleep)
    channel = MagicMock()
    message = MagicMock()
    close_order = []

    async def edit(**kwargs):
        close_order.append("final-poll")
        message.edit_kwargs = kwargs

    async def send(**kwargs):
        close_order.append("results")
        channel.result_kwargs = kwargs

    message.edit = AsyncMock(side_effect=edit)
    channel.get_partial_message = MagicMock(return_value=message)
    channel.send = AsyncMock(side_effect=send)
    client = MagicMock()
    client.get_channel.return_value = channel

    async def run():
        bot.schedule_refresh(client, election)
        await sleep_started.wait()
        await bot.close_election(client, election)
        bot.schedule_refresh(client, election)

    asyncio.run(run())

    assert election.id not in bot._refresh_tasks
    message.edit.assert_awaited_once()
    assert close_order == ["final-poll", "results"]
    assert "embed" in message.edit.await_args.kwargs
    assert "embeds" not in message.edit.await_args.kwargs
    assert channel.send.await_count == 1


def test_close_waits_for_in_flight_refresh_before_publishing_results(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.sqlite3"))
    election = _election(store, message_id=123)
    election.ballots["100"] = "Alpha"
    monkeypatch.setattr(bot, "store", store)
    first_edit_started = asyncio.Event()
    never = asyncio.Event()

    async def no_delay(_):
        pass

    monkeypatch.setattr(bot.asyncio, "sleep", no_delay)
    channel = MagicMock()
    message = MagicMock()
    edit_calls = 0
    edit_order = []

    async def edit(**kwargs):
        nonlocal edit_calls
        edit_calls += 1
        if edit_calls == 1:
            edit_order.append("refresh-started")
            first_edit_started.set()
            try:
                await never.wait()
            except asyncio.CancelledError:
                edit_order.append("refresh-cancelled")
                raise
        else:
            edit_order.append("final")
            message.edit_kwargs = kwargs

    message.edit = AsyncMock(side_effect=edit)
    channel.get_partial_message = MagicMock(return_value=message)

    async def send(**kwargs):
        edit_order.append("results")

    channel.send = AsyncMock(side_effect=send)
    client = MagicMock()
    client.get_channel.return_value = channel

    async def run():
        bot.schedule_refresh(client, election)
        await first_edit_started.wait()
        await bot.close_election(client, election)

    asyncio.run(run())

    assert election.id not in bot._refresh_tasks
    assert message.edit.await_count == 2
    assert edit_order == ["refresh-started", "refresh-cancelled", "final", "results"]
    assert "embed" in message.edit_kwargs
    assert "embeds" not in message.edit_kwargs
    channel.send.assert_awaited_once()


def test_proxy_command_rejects_self_and_cycles(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    monkeypatch.setattr(bot, "store", store)

    asyncio.run(bot.proxy.callback(_interaction(100), election.id, _member(100)))
    assert election.procurations == {}

    asyncio.run(bot.proxy.callback(_interaction(100), election.id, _member(200)))
    asyncio.run(bot.proxy.callback(_interaction(200), election.id, _member(100)))

    assert election.procurations == {"100": "200"}

    poller = _interaction(99)
    asyncio.run(bot.proxies.callback(poller, election.id))
    proxy_list = poller.response.send_message.await_args.args[0]
    assert "<@100>" in proxy_list and "<@200>" in proxy_list

    regular_voter = _interaction(300)
    asyncio.run(bot.proxies.callback(regular_voter, election.id))
    assert "Only the poll creator" in regular_voter.response.send_message.await_args.args[0]


def test_proxy_rejects_people_who_are_not_members(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(100)
    # Discord sends a User rather than a Member for someone outside the server.
    outsider = MagicMock(spec=discord.User)
    outsider.id = 300
    outsider.bot = False

    asyncio.run(bot.proxy.callback(interaction, election.id, outsider))

    assert election.procurations == {}
    interaction.response.send_message.assert_awaited_once_with(
        "That person isn't on this server.", ephemeral=True
    )


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("en", "You can't give your proxy to a bot."),
        ("fr", "Vous ne pouvez pas donner votre procuration à un bot."),
    ],
)
def test_proxy_rejects_bots(tmp_path, monkeypatch, language, expected):
    store = Store(str(tmp_path / "elections.json"))
    asyncio.run(store.set_guild_setting(1, "language", language))
    election = _election(store)
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(100)

    asyncio.run(bot.proxy.callback(interaction, election.id, _member(200, bot=True)))

    assert election.procurations == {}
    interaction.response.send_message.assert_awaited_once_with(expected, ephemeral=True)


def test_proxy_holder_is_told_by_direct_message(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    asyncio.run(store.set_guild_setting(1, "max_proxy_revocations", 3))
    election = _election(store, message_id=77)
    monkeypatch.setattr(bot, "store", store)

    given = _interaction(100)
    asyncio.run(bot.proxy.callback(given, election.id, _member(200)))

    assert Store(store.path).get(election.id).procurations == {"100": "200"}
    (text,) = given.direct_messages[200]
    assert text == (
        "User 100 gave you their proxy for the poll **Feature test**. "
        "Press **Vote** on the poll to cast their ballot.\n"
        "https://discord.com/channels/1/10/77"
    )
    reply = given.followup.send.await_args
    assert reply.args == ("<@200> now has your proxy.",)
    assert reply.kwargs["ephemeral"] is True
    given.client.get_channel.assert_not_called()

    changed = _interaction(100)
    asyncio.run(bot.proxy.callback(changed, election.id, _member(300)))
    assert "took back their proxy" in changed.direct_messages[200][0]
    assert "gave you their proxy" in changed.direct_messages[300][0]

    revoked = _interaction(100)
    asyncio.run(bot.revoke_proxy.callback(revoked, election.id))
    assert Store(store.path).get(election.id).procurations == {}
    assert revoked.direct_messages == {
        300: [
            "User 100 took back their proxy for the poll **Feature test**. "
            "You no longer vote for them.\nhttps://discord.com/channels/1/10/77"
        ]
    }


@pytest.mark.parametrize(
    ("language", "warning"),
    [
        ("en", "<@200> could not be told by direct message. Please tell them yourself."),
        (
            "fr",
            "<@200> n'a pas pu être prévenu par message privé. Prévenez cette personne vous-même.",
        ),
    ],
)
def test_giver_is_told_when_the_direct_message_fails(tmp_path, monkeypatch, language, warning):
    store = Store(str(tmp_path / "elections.json"))
    asyncio.run(store.set_guild_setting(1, "language", language))
    asyncio.run(store.set_guild_setting(1, "max_proxy_revocations", 2))
    election = _election(store)
    monkeypatch.setattr(bot, "store", store)

    for change in (
        lambda i: bot.proxy.callback(i, election.id, _member(200)),
        lambda i: bot.revoke_proxy.callback(i, election.id),
    ):
        interaction = _interaction(100)
        interaction.refusing_direct_messages.add(200)
        asyncio.run(change(interaction))
        assert interaction.followup.send.await_args.args[0].splitlines()[1:] == [warning]

    assert election.procurations == {}


def test_revoking_without_a_proxy_notifies_nobody(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(100)

    asyncio.run(bot.revoke_proxy.callback(interaction, election.id))

    assert interaction.direct_messages == {}
    interaction.response.send_message.assert_awaited_once_with(
        "You haven't given anyone your proxy.", ephemeral=True
    )


def test_proxy_ballot_picker_shows_which_ballots_are_still_to_cast(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    election.procurations = {"200": "100", "201": "100", "202": "100"}
    election.proxy_ballots = {"100": {"201": "Alpha"}}
    # A ballot the giver cast before giving their proxy is not the holder's to know about.
    election.ballots = {"202": "Beta"}
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(100)

    asyncio.run(bot.VoteButton(election.id).callback(interaction))

    reply = interaction.followup.send.await_args
    assert reply.args[0].splitlines() == [
        "Choose a ballot to cast",
        "Proxy ballots you have not cast yet: 2",
    ]
    assert [option.description for option in reply.kwargs["view"].select.options] == [
        None,
        "Not cast yet",
        "Already cast",
        "Not cast yet",
    ]


def test_proxy_voter_can_review_delegated_ballot_and_must_revoke_before_voting(
    tmp_path, monkeypatch
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    election.ballots["100"] = "Alpha"
    election.procurations["200"] = "100"
    election.proxy_ballots["100"] = {"200": "Beta"}
    monkeypatch.setattr(bot, "store", store)

    interaction = _interaction(200)
    asyncio.run(bot.MyBallotButton(election.id).callback(interaction))
    assert "Your proxy's ballot" in interaction.response.send_message.await_args.args[0]
    assert "Beta" in interaction.response.send_message.await_args.args[0]
    assert bot.effective_ballot_for(election, "200") == "Beta"

    interaction = _interaction(200)
    asyncio.run(bot.VoteButton(election.id).callback(interaction))
    assert "Take back your proxy" in interaction.response.send_message.await_args.args[0]


def test_voter_cannot_submit_an_open_menu_after_giving_their_proxy(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    interaction = _interaction(200)

    async def vote_after_delegating():
        view = bot.PickOneView(election)
        election.procurations["200"] = "100"
        view.select._values = ["0"]
        await view.on_select(interaction)

    asyncio.run(vote_after_delegating())

    assert election.ballots == {}
    interaction.response.send_message.assert_awaited_once_with(
        "Take back your proxy before voting yourself.", ephemeral=True
    )
    interaction.response.edit_message.assert_not_awaited()


def test_my_ballot_uses_only_the_voters_effective_proxy_ballot(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    election.ballots = {"100": "Alpha"}
    election.procurations = {"200": "100"}
    monkeypatch.setattr(bot, "store", store)

    interaction = _interaction(200)
    asyncio.run(bot.MyBallotButton(election.id).callback(interaction))
    assert interaction.response.send_message.await_args.args[0] == "You haven't voted yet."
    assert bot.effective_ballot_for(election, "200") is None

    election.ballots["200"] = "Beta"
    interaction = _interaction(200)
    asyncio.run(bot.MyBallotButton(election.id).callback(interaction))
    assert "Beta" in interaction.response.send_message.await_args.args[0]
    assert bot.effective_ballot_for(election, "200") == "Beta"

    election.proxy_ballots["100"] = {"200": "Alpha"}
    interaction = _interaction(200)
    asyncio.run(bot.MyBallotButton(election.id).callback(interaction))
    assert "Alpha" in interaction.response.send_message.await_args.args[0]
    assert bot.effective_ballot_for(election, "200") == "Alpha"


def test_option_recap_retains_review_history_after_proposal_messages_are_cleared(
    tmp_path, monkeypatch
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting")
    channel = MagicMock()
    messages = {}
    next_message_id = iter((701, 702))

    async def send_message(**kwargs):
        message = MagicMock()
        message.id = next(next_message_id)
        message.edit = AsyncMock()
        message.embeds = [discord.Embed(title="Option submission")]
        messages[message.id] = message
        return message

    channel.send = AsyncMock(side_effect=send_message)
    channel.fetch_message = AsyncMock(side_effect=lambda message_id: messages[message_id])
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    asyncio.run(
        bot.suggest.callback(
            _interaction(201, channel), election.id, "Accepted idea", "A useful change."
        )
    )
    asyncio.run(
        bot.suggest.callback(_interaction(202, channel), election.id, "Rejected idea", None)
    )
    asyncio.run(bot.approve_option.callback(_interaction(99, channel), election.id, 1))
    asyncio.run(bot.reject_option.callback(_interaction(99, channel), election.id, 2))
    election.proposal_message_ids.clear()

    persisted = Store(store.path).get(election.id)
    assert [(item.review_status, item.reviewed_by) for item in persisted.option_submissions] == [
        ("approved", "99"),
        ("rejected", "99"),
    ]
    assert [message.edit.await_count for message in messages.values()] == [1, 1]

    interaction = _interaction(300, channel)
    asyncio.run(bot.option_recap.callback(interaction, election.id))
    recap = interaction.response.send_message.await_args.args[0]
    assert "Accepted idea" in recap and "Rejected idea" in recap
    assert "Approved" in recap and "Rejected" in recap
    assert "<@99>" in recap
    assert "201" not in recap and "202" not in recap
    assert "A member" in recap
    for message in messages.values():
        reviewed_embed = message.edit.await_args.kwargs["embed"]
        assert any(
            field.name == "Decision" and "<@99>" in field.value
            for field in reviewed_embed.fields
        )
    poller_interaction = _interaction(99, channel)
    asyncio.run(bot.option_recap.callback(poller_interaction, election.id))
    poller_recap = poller_interaction.response.send_message.await_args.args[0]
    assert "<@201>" in poller_recap and "<@202>" in poller_recap
    assert "A member" not in poller_recap


def test_concurrent_suggestions_keep_their_own_ids_and_review_actions(tmp_path, monkeypatch):
    async def run_test():
        store = Store(str(tmp_path / "elections.json"))
        election = await store.create(
            guild_id=1,
            channel_id=10,
            creator_id=99,
            title="Concurrent suggestions",
            rule_key="plurality",
            ballot_kind="single",
            candidates=[],
            options={},
            status="submitting",
        )
        monkeypatch.setattr(bot, "store", store)

        channel = MagicMock()
        messages = {}
        next_message_id = iter((701, 702))

        async def send_message(**kwargs):
            message = MagicMock()
            message.id = next(next_message_id)
            message.embeds = [kwargs["embed"]]
            message.edit = AsyncMock()
            messages[message.id] = message
            return message

        channel.send = AsyncMock(side_effect=send_message)
        channel.fetch_message = AsyncMock(side_effect=lambda message_id: messages[message_id])

        original_save = store.save
        saves_started = 0
        both_saves_started = asyncio.Event()
        allow_saves = asyncio.Event()

        async def blocked_save(*_):
            nonlocal saves_started
            saves_started += 1
            if saves_started == 2:
                both_saves_started.set()
            await allow_saves.wait()
            await original_save()

        monkeypatch.setattr(store, "save", blocked_save)
        first = asyncio.create_task(
            bot.suggest.callback(
                _interaction(201, channel), election.id, "First proposal", "First description"
            )
        )
        second = asyncio.create_task(
            bot.suggest.callback(
                _interaction(202, channel), election.id, "Second proposal", "Second description"
            )
        )
        await asyncio.wait_for(both_saves_started.wait(), timeout=1)
        allow_saves.set()
        await asyncio.gather(first, second)

        sent = {
            kwargs["embed"].title: kwargs
            for kwargs in (call.kwargs for call in channel.send.await_args_list)
        }
        proposals = {proposal.name: proposal for proposal in election.pending_options}
        assert set(sent) == {"Suggestion #1", "Suggestion #2"}
        assert "First proposal" in sent["Suggestion #1"]["embed"].description
        assert "First description" in sent["Suggestion #1"]["embed"].description
        assert "Second proposal" in sent["Suggestion #2"]["embed"].description
        assert "Second description" in sent["Suggestion #2"]["embed"].description

        views = {
            kwargs["embed"].title: kwargs["view"]
            for kwargs in (call.kwargs for call in channel.send.await_args_list)
        }
        first_view = views["Suggestion #1"]
        second_view = views["Suggestion #2"]
        assert [button.custom_id for button in first_view.children] == [
            f"option:accept:{election.id}:{proposals['First proposal'].id}",
            f"option:reject:{election.id}:{proposals['First proposal'].id}",
            f"option:withdraw:{election.id}:{proposals['First proposal'].id}",
        ]
        assert [button.custom_id for button in second_view.children] == [
            f"option:accept:{election.id}:{proposals['Second proposal'].id}",
            f"option:reject:{election.id}:{proposals['Second proposal'].id}",
            f"option:withdraw:{election.id}:{proposals['Second proposal'].id}",
        ]

        stale = _interaction(99, channel, manage_guild=True)
        await bot.AcceptOptionButton(election.id, 999).callback(stale)
        assert "No suggestion with that number" in stale.followup.send.await_args.args[0]
        assert len(election.pending_options) == 2

        first_accept = _interaction(99, channel, manage_guild=True)
        first_accept.message = SimpleNamespace(
            components=[
                SimpleNamespace(
                    children=[SimpleNamespace(custom_id=first_view.children[0].custom_id)]
                )
            ]
        )
        second_reject = _interaction(99, channel, manage_guild=True)
        second_reject.message = SimpleNamespace(
            components=[
                SimpleNamespace(
                    children=[SimpleNamespace(custom_id=second_view.children[1].custom_id)]
                )
            ]
        )
        monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())
        await first_view.children[0].callback(first_accept)
        await second_view.children[1].callback(second_reject)

        assert election.candidates == ["First proposal"]
        assert election.option_submitters == {"First proposal": "201"}
        assert not election.pending_options
        assert [
            (proposal.name, proposal.review_status) for proposal in election.option_submissions
        ] == [("First proposal", "approved"), ("Second proposal", "rejected")]

    asyncio.run(run_test())


@pytest.mark.parametrize("approval_path", ["command", "button"])
@pytest.mark.parametrize("candidate_count", [24, 25])
def test_option_approval_enforces_limit_and_preserves_metadata(
    tmp_path, monkeypatch, approval_path, candidate_count
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(
        store,
        status="submitting",
        candidates=[f"Existing {index}" for index in range(candidate_count)],
    )
    channel = MagicMock()
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "_update_submission_message", AsyncMock())
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    async def run():
        await _suggest_option(store, election, channel, "New option", "Details")
        proposal = election.pending_options[0]
        interaction = (
            _interaction(99, channel)
            if approval_path == "command"
            else _button_interaction(99, channel)
        )
        if approval_path == "command":
            await bot.approve_option.callback(interaction, election.id, proposal.id)
        else:
            await bot.AcceptOptionButton(election.id, proposal.id).callback(interaction)
        return proposal, interaction

    proposal, interaction = asyncio.run(run())
    response = interaction.followup.send.await_args.args[0]
    if candidate_count == 25:
        assert "25 options, the maximum" in response
        assert len(election.candidates) == 25
        assert election.option_submitters == {}
        assert election.option_descriptions == {}
        assert election.pending_options == [proposal]
        assert proposal.review_status is None
    else:
        assert response == "**New option** added to the poll."
        assert len(election.candidates) == 25
        assert election.candidates[-1] == "New option"
        assert election.option_submitters == {"New option": "201"}
        assert election.option_descriptions == {"New option": "Details"}
        assert election.pending_options == []
        assert (proposal.review_status, proposal.reviewed_by) == ("approved", "99")


@pytest.mark.parametrize("approval_path", ["command", "button"])
@pytest.mark.parametrize("failure", ["unauthorized", "wrong_status", "not_pending"])
def test_option_approval_rejects_invalid_requests(tmp_path, monkeypatch, approval_path, failure):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting")
    channel = MagicMock()
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "_update_submission_message", AsyncMock())
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    async def run():
        await _suggest_option(store, election, channel, "New option")
        proposal = election.pending_options[0]
        if failure == "wrong_status":
            election.status = "open"
        elif failure == "not_pending":
            election.pending_options.remove(proposal)
        user_id = 300 if failure == "unauthorized" else 99
        interaction = (
            _interaction(user_id, channel)
            if approval_path == "command"
            else _button_interaction(user_id, channel)
        )
        if approval_path == "command":
            await bot.approve_option.callback(interaction, election.id, proposal.id)
        else:
            await bot.AcceptOptionButton(election.id, proposal.id).callback(interaction)
        return proposal, interaction

    proposal, interaction = asyncio.run(run())
    assert election.candidates == ["Alpha", "Beta"]
    assert election.option_submitters == {}
    assert election.option_descriptions == {}
    assert proposal.review_status is None
    response = interaction.followup.send.await_args.args[0]
    assert response
    if failure == "unauthorized":
        assert "Only the poll creator" in response
    elif failure == "wrong_status":
        assert "before voting opens" in response
    else:
        assert "No suggestion with that number" in response


def test_concurrent_option_approvals_cannot_exceed_limit(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(
        store,
        status="submitting",
        candidates=[f"Existing {index}" for index in range(24)],
    )
    channel = MagicMock()
    monkeypatch.setattr(bot, "store", store)
    # Those that other tests waited for belong to their event loop.
    monkeypatch.setattr(bot, "_close_locks", {})
    monkeypatch.setattr(bot, "_option_approval_locks", {})
    monkeypatch.setattr(bot, "_update_submission_message", AsyncMock())
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    async def run():
        await _suggest_option(store, election, channel, "First option")
        await _suggest_option(store, election, channel, "Second option")
        interactions = [_interaction(99, channel), _interaction(99, channel)]
        await asyncio.gather(
            bot.approve_option.callback(interactions[0], election.id, 1),
            bot.AcceptOptionButton(election.id, 2).callback(interactions[1]),
        )
        return interactions

    interactions = asyncio.run(run())
    assert len(election.candidates) == 25
    assert len(election.pending_options) == 1
    assert sum(item.review_status == "approved" for item in election.option_submissions) == 1
    assert (
        sum(
            "25 options, the maximum" in interaction.followup.send.await_args.args[0]
            for interaction in interactions
        )
        == 1
    )


def test_option_review_buttons_parse_persistent_custom_ids(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting")
    monkeypatch.setattr(bot, "store", store)

    for button_type, action in (
        (bot.AcceptOptionButton, "accept"),
        (bot.RejectOptionButton, "reject"),
    ):
        custom_id = f"option:{action}:{election.id}:17"
        match = button_type(election.id, 17).template.fullmatch(custom_id)
        assert match is not None
        button = asyncio.run(button_type.from_custom_id(None, None, match))
        assert button.election_id == election.id
        assert button.submission_id == 17
        assert button.item.custom_id == custom_id

    persistent_view = discord.ui.View(timeout=None)
    persistent_view.add_item(bot.AcceptOptionButton(election.id, 17))
    persistent_view.add_item(bot.RejectOptionButton(election.id, 17))
    assert persistent_view.is_persistent()


def test_setup_hook_registers_option_review_dynamic_items(monkeypatch):
    monkeypatch.delenv("DEV_GUILD_ID", raising=False)
    ballot_bot = bot.BallotBot()
    registered = MagicMock()
    ballot_bot.add_dynamic_items = registered
    ballot_bot.tree.sync = AsyncMock(return_value=[])
    ballot_bot.auto_close.start = MagicMock()

    asyncio.run(ballot_bot.setup_hook())

    assert registered.call_args.args == (
        bot.VoteButton,
        bot.MyBallotButton,
        bot.ProxyButton,
        bot.DeclineProxyButton,
        bot.SuggestButton,
        bot.CloseButton,
        bot.AcceptOptionButton,
        bot.RejectOptionButton,
        bot.CountButton,
        bot.WithdrawButton,
        bot.PairButton,
        bot.WithdrawSuggestionButton,
        bot.CorrectButton,
    )


def test_option_review_buttons_after_restart_only_change_encoded_submission(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting")
    first = OptionSubmission(1, "First proposal", "First description", "201")
    second = OptionSubmission(2, "Second proposal", "Second description", "202")
    election.pending_options.extend((first, second))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(store, "save", AsyncMock())
    monkeypatch.setattr(bot, "_update_submission_message", AsyncMock())
    refresh_poll = AsyncMock()
    monkeypatch.setattr(bot, "_refresh_poll_message", refresh_poll)

    accept_id = bot.AcceptOptionButton(election.id, 1).template.fullmatch(
        f"option:accept:{election.id}:1"
    )
    accept = asyncio.run(bot.AcceptOptionButton.from_custom_id(None, None, accept_id))
    asyncio.run(accept.callback(_interaction(99)))

    assert election.candidates == ["Alpha", "Beta", "First proposal"]
    assert election.pending_options == [second]
    assert first.review_status == "approved"
    assert first.reviewed_by == "99"
    assert election.option_submitters == {"First proposal": "201"}
    assert election.option_descriptions == {"First proposal": "First description"}
    refresh_poll.assert_awaited_once()

    reject_id = bot.RejectOptionButton(election.id, 2).template.fullmatch(
        f"option:reject:{election.id}:2"
    )
    reject = asyncio.run(bot.RejectOptionButton.from_custom_id(None, None, reject_id))
    asyncio.run(reject.callback(_interaction(99)))

    assert election.candidates == ["Alpha", "Beta", "First proposal"]
    assert not election.pending_options
    assert second.review_status == "rejected"
    assert second.reviewed_by == "99"
    assert refresh_poll.await_count == 1


def test_option_review_buttons_reject_unauthorized_stale_and_wrong_guild_ids(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting")
    proposal = OptionSubmission(1, "Proposal", "", "201")
    election.pending_options.append(proposal)
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(store, "save", AsyncMock())
    monkeypatch.setattr(bot, "_update_submission_message", AsyncMock())
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())

    unauthorized = _interaction(201)
    asyncio.run(bot.AcceptOptionButton(election.id, 1).callback(unauthorized))
    assert election.pending_options == [proposal]
    assert "Only the poll creator" in unauthorized.followup.send.await_args.args[0]

    stale = _interaction(99)
    asyncio.run(bot.RejectOptionButton(election.id, 999).callback(stale))
    assert election.pending_options == [proposal]
    assert "No suggestion with that number" in stale.followup.send.await_args.args[0]

    wrong_guild = _interaction(99)
    wrong_guild.guild_id = 2
    asyncio.run(bot.AcceptOptionButton(election.id, 1).callback(wrong_guild))
    assert election.pending_options == [proposal]
    assert "Poll not found." in wrong_guild.response.send_message.await_args.args[0]


def test_reject_proposal_button_interpolates_option_name(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting")
    channel = MagicMock()
    proposal_message = MagicMock()
    proposal_message.id = 701
    proposal_message.embeds = [discord.Embed(title="Option submission")]
    proposal_message.edit = AsyncMock()
    channel.send = AsyncMock(return_value=proposal_message)
    channel.fetch_message = AsyncMock(return_value=proposal_message)
    monkeypatch.setattr(bot, "store", store)

    asyncio.run(bot.suggest.callback(_interaction(201, channel), election.id, "Rejected idea"))

    view = channel.send.await_args.kwargs["view"]
    reject_button = next(
        button for button in view.children if button.custom_id.startswith("option:reject:")
    )
    interaction = _interaction(99, channel)

    asyncio.run(reject_button.callback(interaction))

    response = interaction.followup.send.await_args.args[0]
    assert response == "**Rejected idea** rejected."
    assert "{option}" not in response


def test_start_preserves_proposal_messages_when_rule_validation_fails(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(
        store,
        rule_key="positional",
        ballot_kind="ranking",
        status="submitting",
        options={"pending_points": "5,3,1"},
        proposal_message_ids=[701],
    )
    channel = MagicMock()
    channel.fetch_message = AsyncMock()
    monkeypatch.setattr(bot, "store", store)

    interaction = _interaction(99, channel)
    asyncio.run(bot.start.callback(interaction, election.id))

    assert election.status == "submitting"
    assert election.proposal_message_ids == [701]
    channel.fetch_message.assert_not_awaited()
    persisted = Store(store.path).get(election.id)
    assert persisted.status == "submitting"
    assert persisted.proposal_message_ids == [701]
    assert (
        "more point values than options" in interaction.followup.send.await_args.args[0]
    )


def test_learn_explains_split_elimination_votes_in_both_languages(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)

    def ties(rule_key):
        interaction = _interaction(100)
        asyncio.run(bot.learn.callback(interaction, SimpleNamespace(value=rule_key)))
        embed = interaction.response.send_message.await_args.kwargs["embed"]
        return next((field.value for field in embed.fields if field.name in ("Ties", "Égalités")), "")

    assert "splits its vote against between them" in ties("coombs")
    assert ties("borda") == ""
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    assert "répartit son vote contre entre elles" in ties("coombs")


@pytest.mark.parametrize("rule_key, breaks_ties", [("irv", True), ("borda", False)])
@pytest.mark.parametrize("public_ballots", [True, False])
def test_poll_footer_keeps_only_what_voters_need(
    tmp_path, monkeypatch, rule_key, breaks_ties, public_ballots
):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    election = _election(
        store, rule_key=rule_key, ballot_kind="ranking", public_ballots=public_ballots
    )

    footer = bot.poll_embed(election).footer.text

    assert ("with names" in footer) == public_ballots
    assert ("without names" in footer) != public_ballots
    assert ("random draw" in footer) == breaks_ties


@pytest.mark.parametrize(
    ("status", "buttons"),
    [
        ("submitting", ["Suggest an option", "Give my proxy", "Correct options"]),
        ("nominating", ["Suggest an option", "Give my proxy", "Correct options"]),
        ("draft", ["Give my proxy", "Correct options"]),
        ("scheduled", ["Give my proxy", "Correct options"]),
        ("open", ["Vote", "My ballot", "Give my proxy", "Close and count"]),
        ("closed", ["My ballot"]),
        ("cancelled", None),
    ],
)
def test_poll_buttons_follow_the_poll_status(tmp_path, monkeypatch, status, buttons):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status=status, message_id=77)
    monkeypatch.setattr(bot, "store", store)
    message = MagicMock()
    message.edit = AsyncMock()
    channel = MagicMock()
    channel.get_partial_message = MagicMock(return_value=message)
    client = MagicMock()
    client.get_channel.return_value = channel

    asyncio.run(bot._refresh_poll_message(client, election))

    view = message.edit.await_args.kwargs["view"]
    if buttons is None:
        assert view is None
    else:
        assert [button.item.label for button in view.children] == buttons
        assert view.is_persistent()


@pytest.mark.parametrize(
    ("status", "ending"),
    [
        ("draft", "Vous recevrez un message à l'ouverture du vote."),
        ("open", "Cliquez sur **Voter** dans le sondage pour déposer son bulletin."),
    ],
)
def test_proxy_direct_message_is_translated(tmp_path, monkeypatch, status, ending):
    store = Store(str(tmp_path / "elections.json"))
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    election = _election(store, status=status)
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(100)

    asyncio.run(bot.proxy.callback(interaction, election.id, _member(200)))

    assert interaction.direct_messages[200][0].splitlines()[0] == (
        f"User 100 vous a donné sa procuration pour le sondage **Feature test**. {ending}"
    )


@pytest.mark.parametrize("status", ["submitting", "draft", "scheduled", "open"])
def test_proxy_button_gives_then_revokes_a_proxy(tmp_path, monkeypatch, status):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status=status)
    monkeypatch.setattr(bot, "store", store)

    async def give_then_revoke():
        pressed = _interaction(100)
        await bot.ProxyButton(election.id).callback(pressed)
        reply = pressed.response.send_message.await_args
        assert reply.args == ("Choose who votes for you in this poll.",)
        assert reply.kwargs["ephemeral"] is True
        (picker,) = reply.kwargs["view"].children
        assert isinstance(picker, discord.ui.UserSelect)

        picker._values = [_member(200)]
        chosen = _interaction(100)
        await picker.callback(chosen)
        assert election.procurations == {"100": "200"}
        told = chosen.direct_messages[200][0]
        if status == "open":
            assert "Press **Vote**" in told
        else:
            assert "You will get a message when voting opens." in told
        done = chosen.edit_original_response.await_args.kwargs
        assert done["content"] == "<@200> now has your proxy."
        assert done["view"] is None

        pressed = _interaction(100)
        await bot.ProxyButton(election.id).callback(pressed)
        reply = pressed.response.send_message.await_args
        assert reply.args == (
            "<@200> has your proxy. If you revoke it, you can't give a proxy again in this poll.",
        )
        (revoke,) = reply.kwargs["view"].children
        revoked = _interaction(100)
        await revoke.callback(revoked)
        assert election.procurations == {}
        assert "took back their proxy" in revoked.direct_messages[200][0]

    asyncio.run(give_then_revoke())


def test_proxy_button_applies_the_shared_checks(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="draft")
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(100)

    async def choose_a_bot():
        view = bot.ProxyView(election, None)
        view.select._values = [_member(200, bot=True)]
        await view.select.callback(interaction)

    asyncio.run(choose_a_bot())

    assert election.procurations == {}
    interaction.response.send_message.assert_awaited_once_with(
        "You can't give your proxy to a bot.", ephemeral=True
    )


@pytest.mark.parametrize(
    ("status", "proxy_message", "vote_message"),
    [
        ("closed", "This poll is closed.", "This poll is closed."),
        ("cancelled", "This poll was cancelled.", "This poll was cancelled."),
        ("draft", None, "Voting isn't open yet."),
    ],
)
def test_buttons_say_why_the_poll_is_not_open(
    tmp_path, monkeypatch, status, proxy_message, vote_message
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status=status)
    monkeypatch.setattr(bot, "store", store)

    if proxy_message:
        interaction = _interaction(100)
        asyncio.run(bot.ProxyButton(election.id).callback(interaction))
        interaction.response.send_message.assert_awaited_once_with(proxy_message, ephemeral=True)

    interaction = _interaction(100)
    asyncio.run(bot.VoteButton(election.id).callback(interaction))
    interaction.response.send_message.assert_awaited_once_with(vote_message, ephemeral=True)

    interaction = _interaction(100)
    assert not asyncio.run(bot._save_ballot(interaction, election, "Alpha"))
    interaction.response.send_message.assert_awaited_once_with(vote_message, ephemeral=True)


@pytest.mark.parametrize("start", ["draft", "submitting", "automatic"])
def test_proxy_holders_are_told_when_voting_opens(tmp_path, monkeypatch, start):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(
        store,
        status="scheduled" if start == "automatic" else start,
        starts_at=1 if start == "automatic" else None,
        message_id=77,
    )
    election.procurations = {"100": "200", "101": "200", "102": "300"}
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())
    interaction = _interaction(99)
    interaction.refusing_direct_messages.add(300)
    client = interaction.client
    client.get_guild.return_value = interaction.guild

    async def open_voting():
        if start == "automatic":
            await bot.BallotBot.auto_close.coro(client)
        else:
            await bot.start.callback(interaction, election.id)
        await asyncio.gather(*bot._notice_tasks)

    asyncio.run(open_voting())

    assert election.is_open
    link = "https://discord.com/channels/1/10/77"
    assert interaction.direct_messages == {
        200: [
            "Voting is open in the poll **Feature test**. Press **Vote** on the poll to cast "
            f"a ballot for: User 100, User 101.\n{link}"
        ],
        102: [
            "Voting is open in the poll **Feature test**, but User 300 could not be told by "
            f"direct message. Please tell them yourself.\n{link}"
        ],
    }


@pytest.mark.parametrize("status", ["scheduled", "draft", "submitting"])
def test_proxy_holders_are_told_even_if_the_poll_message_update_fails(
    tmp_path, monkeypatch, status
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status=status, starts_at=1)
    election.procurations = {"100": "200"}
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock(side_effect=ConnectionResetError))
    interaction = _interaction(99)
    interaction.client.get_guild.return_value = interaction.guild

    async def open_voting():
        if status == "scheduled":
            await bot.BallotBot.auto_close.coro(interaction.client)
        else:
            with pytest.raises(ConnectionResetError):
                await bot.start.callback(interaction, election.id)
        await asyncio.gather(*bot._notice_tasks)

    asyncio.run(open_voting())

    assert "Voting is open" in interaction.direct_messages[200][0]


def test_opening_message_fits_when_someone_holds_many_proxies(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, title="*" * 150)
    election.procurations = {str(giver): "200" for giver in range(1000, 1300)}
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(99)
    interaction.guild.get_member = lambda _: SimpleNamespace(display_name="_" * 32)

    asyncio.run(bot._notify_proxy_holders(interaction.client, election))

    (text,) = interaction.direct_messages[200]
    assert len(text) <= 2000
    assert "(+280)" in text


def _hidden_from(guild, *user_ids):
    """Put the poll in a channel that these people can't see."""
    channel = MagicMock(spec=discord.TextChannel)
    channel.permissions_for = lambda member: SimpleNamespace(
        view_channel=member.id not in user_ids
    )
    guild.get_channel_or_thread.return_value = channel


def _failing_for(guild, error, *user_ids):
    """Make Discord fail to find these people."""

    async def fetch_member(user_id):
        if user_id in user_ids:
            raise error
        return guild.get_member(user_id)

    guild.fetch_member = fetch_member


NOT_TOLD = (
    "Voting is open in the poll **Feature test**, but User 200 was not told: they can't see the "
    "poll, or this could not be checked. Make sure they can see it, or take back your proxy to "
    "vote yourself.\nhttps://discord.com/channels/1/10/77"
)


@pytest.mark.parametrize("problem", ["no access", "left", "error", "dropped", "unexpected"])
def test_holder_who_may_not_see_the_poll_is_not_told_that_voting_opens(
    tmp_path, monkeypatch, problem
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, message_id=77)
    election.procurations = {"100": "200", "101": "200", "102": "300"}
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(99)
    if problem == "no access":
        _hidden_from(interaction.guild, 200)
    else:
        error = {
            "left": _channel_error(10007),
            "error": _http_error(),
            "dropped": ConnectionResetError(),
            "unexpected": KeyError("roles"),
        }[problem]
        _failing_for(interaction.guild, error, 200)

    asyncio.run(bot._notify_proxy_holders(interaction.client, election))

    # The other holder is told as usual.
    (told,) = interaction.direct_messages.pop(300)
    assert "cast a ballot for: User 102." in told
    assert interaction.direct_messages == {100: [NOT_TOLD], 101: [NOT_TOLD]}


def test_holder_check_that_never_answers_does_not_stop_the_other_messages(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, message_id=77, procurations={"100": "200", "102": "300"})
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "MEMBER_TIMEOUT", 0.05)
    interaction = _interaction(99)
    found = interaction.guild.get_member

    async def fetch_member(user_id):
        if user_id == 200:
            await asyncio.Event().wait()
        return found(user_id)

    interaction.guild.fetch_member = fetch_member
    interaction.guild.get_member = lambda _: None  # nobody is cached
    asyncio.run(
        asyncio.wait_for(bot._notify_proxy_holders(interaction.client, election), timeout=5)
    )

    assert interaction.direct_messages.keys() == {100, 300}
    assert interaction.direct_messages[100] == [NOT_TOLD.replace("User 200", "200")]


@pytest.mark.parametrize("refuses_messages", [True, False])
def test_giver_who_may_not_see_the_poll_is_not_told_about_it(
    tmp_path, monkeypatch, refuses_messages
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, message_id=77, procurations={"100": "200", "101": "200"})
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(99)
    if refuses_messages:
        _hidden_from(interaction.guild, 100)
        interaction.refusing_direct_messages.add(200)
    else:
        _hidden_from(interaction.guild, 100, 200)

    asyncio.run(bot._notify_proxy_holders(interaction.client, election))

    assert interaction.direct_messages.keys() == {101}


@pytest.mark.parametrize("missing", ["server", "channel"])
def test_nobody_is_told_when_the_poll_cannot_be_reached(tmp_path, monkeypatch, missing):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, procurations={"100": "200"})
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(99)
    if missing == "server":
        interaction.client.get_guild.return_value = None
    else:
        interaction.guild.get_channel_or_thread.return_value = None
        interaction.guild.fetch_channel = AsyncMock(side_effect=_channel_error(10003))

    asyncio.run(bot._notify_proxy_holders(interaction.client, election))

    assert interaction.direct_messages == {}


@pytest.mark.parametrize("ending", ["revoked", "changed", "declined"])
def test_end_of_a_proxy_is_not_told_to_someone_who_cannot_see_the_poll(
    tmp_path, monkeypatch, ending
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, procurations={"100": "200"})
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(200 if ending == "declined" else 100)
    asyncio.run(store.set_guild_setting(1, "max_proxy_revocations", 5))
    unable = 100 if ending == "declined" else 200
    _hidden_from(interaction.guild, unable)

    if ending == "revoked":
        asyncio.run(bot.revoke_proxy.callback(interaction, election.id))
    elif ending == "changed":
        asyncio.run(bot.proxy.callback(interaction, election.id, _member(300)))
    else:
        interaction.guild = None  # the button is in a direct message
        asyncio.run(bot.DeclineProxyButton(election.id, "100").callback(interaction))

    assert election.procurations == ({"100": "300"} if ending == "changed" else {})
    assert interaction.direct_messages.keys() == ({300} if ending == "changed" else set())
    assert interaction.followup.send.await_args.args[0].splitlines()[-1] == (
        f"<@{unable}> could not be told by direct message. Please tell them yourself."
    )


def test_proxies_setting_changes_the_limits(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.json")
    store = Store(path)
    election = _election(store)
    monkeypatch.setattr(bot, "store", store)

    denied = _interaction(100)
    asyncio.run(bot.set_proxies.callback(denied, 5, 5))
    assert "Only someone with **Manage Server**" in denied.response.send_message.await_args.args[0]
    assert services.proxy_limits(store, 1) == {"max_received": 1, "max_revocations": 1}

    asyncio.run(bot.proxy.callback(_interaction(100), election.id, _member(200)))
    refused = _interaction(101)
    asyncio.run(bot.proxy.callback(refused, election.id, _member(200)))
    assert "maximum number of proxies" in refused.response.send_message.await_args.args[0]
    assert refused.direct_messages == {}

    admin = _interaction(99, manage_guild=True)
    asyncio.run(bot.set_proxies.callback(admin, 2, None))
    assert services.proxy_limits(Store(path), 1) == {"max_received": 2, "max_revocations": 1}
    assert admin.response.send_message.await_args.args[0].splitlines() == [
        "Proxies one person can hold in a poll: 2",
        "Times a voter can revoke in a poll before they can't give a proxy again: 1",
    ]

    asyncio.run(bot.proxy.callback(_interaction(101), election.id, _member(200)))
    assert election.procurations == {"100": "200", "101": "200"}


def test_voter_is_told_when_they_cannot_give_a_proxy_again(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    election.procurations = {"100": "200"}
    monkeypatch.setattr(bot, "store", store)

    revoked = _interaction(100)
    asyncio.run(bot.revoke_proxy.callback(revoked, election.id))
    assert revoked.followup.send.await_args.args[0].splitlines()[1:] == [
        "You can't give a proxy again in this poll."
    ]

    pressed = _interaction(100)
    asyncio.run(bot.ProxyButton(election.id).callback(pressed))
    pressed.response.send_message.assert_awaited_once_with(
        "You can no longer give a proxy in this poll, because you already revoked yours.",
        ephemeral=True,
    )


def test_proxy_button_lets_the_holder_be_changed_when_the_server_allows_it(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    asyncio.run(store.set_guild_setting(1, "max_proxy_revocations", 2))
    election = _election(store)
    election.procurations = {"100": "200"}
    monkeypatch.setattr(bot, "store", store)
    pressed = _interaction(100)

    asyncio.run(bot.ProxyButton(election.id).callback(pressed))

    reply = pressed.response.send_message.await_args
    assert reply.args == ("<@200> has your proxy. Choose someone else or revoke it.",)
    assert len(reply.kwargs["view"].children) == 2


@pytest.mark.parametrize("action", ["suggest", "approve_option", "reject_option", "accept_button"])
def test_option_actions_acknowledge_before_saving(tmp_path, monkeypatch, action):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting")
    channel = MagicMock()
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    interaction = _interaction(99, channel)
    events = []
    interaction.response.defer.side_effect = lambda **kwargs: events.append(("defer", kwargs))

    async def run():
        await _suggest_option(store, election, channel, "First idea")
        save = store.save

        async def recorded_save(*elections):
            events.append("save")
            await save(*elections)

        monkeypatch.setattr(store, "save", recorded_save)
        if action == "suggest":
            await bot.suggest.callback(interaction, election.id, "Second idea", None)
        elif action == "accept_button":
            await bot.AcceptOptionButton(election.id, 1).callback(interaction)
        else:
            await getattr(bot, action).callback(interaction, election.id, 1)

    asyncio.run(run())

    assert events[0][0] == "defer" and events[0][1]["ephemeral"] is True
    assert events[1] == "save"
    interaction.response.send_message.assert_not_awaited()
    interaction.followup.send.assert_awaited_once()


def test_suggestion_that_cannot_be_posted_is_explained_and_still_reviewable(
    tmp_path, monkeypatch
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting")
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    channel = MagicMock()
    channel.send = AsyncMock(
        side_effect=discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Blocked")
    )
    interaction = _interaction(201, channel)

    asyncio.run(bot.suggest.callback(interaction, election.id, "New option", None))

    text = interaction.followup.send.await_args.args[0]
    assert "couldn't be posted" in text and "/election review_options" in text
    assert [item.name for item in election.pending_options] == ["New option"]
    assert election.proposal_message_ids == []
    asyncio.run(bot.approve_option.callback(_interaction(99, channel), election.id, 1))
    assert election.candidates[-1] == "New option"


@pytest.mark.parametrize("status", ["submitting", "nominating", "draft", "scheduled", "open"])
@pytest.mark.parametrize("change", ["describe", "language", "approve"])
def test_changes_before_voting_starts_update_the_poll_message(
    tmp_path, monkeypatch, status, change
):
    if change == "approve" and status not in ("submitting", "nominating"):
        pytest.skip("options can only be approved while submissions are open")
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status=status, message_id=123)
    _election(store, status="closed", message_id=124)
    _election(store, status="cancelled", message_id=125)
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "_update_submission_message", AsyncMock())
    real_sleep = asyncio.sleep
    monkeypatch.setattr(bot.asyncio, "sleep", lambda _: real_sleep(0))
    message = MagicMock(edit=AsyncMock())
    channel = MagicMock(get_partial_message=MagicMock(return_value=message))
    interaction = _interaction(99, channel, manage_guild=True)

    async def run():
        if change == "describe":
            await bot.describe_option.callback(interaction, election.id, 1, "Details")
        elif change == "language":
            french = SimpleNamespace(value="fr")
            await bot.set_language.callback(interaction, french)
        else:
            election.pending_options.append(OptionSubmission(1, "New option", "", "201"))
            await bot.approve_option.callback(interaction, election.id, 1)
        await asyncio.gather(*bot._refresh_tasks.values())

    asyncio.run(run())

    channel.get_partial_message.assert_called_once_with(123)
    content = str(message.edit.await_args.kwargs["embed"].to_dict())
    expected = {"describe": "option_info", "language": "Méthode de vote", "approve": "New option"}
    assert expected[change] in content


def test_starting_a_poll_cancels_an_outdated_refresh(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="draft", message_id=123)
    monkeypatch.setattr(bot, "store", store)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(bot.asyncio, "sleep", lambda _: real_sleep(0))
    in_flight = asyncio.Event()
    shown = []

    async def edit(**kwargs):
        if not in_flight.is_set():
            in_flight.set()
            await real_sleep(1)  # longer than saving takes on a busy computer
        shown.append([item.item.custom_id for item in kwargs["view"].children])

    channel = MagicMock(get_partial_message=MagicMock(return_value=MagicMock(edit=edit)))
    interaction = _interaction(99, channel)

    async def run():
        bot.schedule_refresh(interaction.client, election)
        await in_flight.wait()
        await bot.start.callback(interaction, election.id)
        await real_sleep(1.1)

    asyncio.run(run())

    assert len(shown) == 1
    assert f"ballot:vote:{election.id}" in shown[0]


def test_election_list_is_split_to_fit_discord_messages(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    store.next_id = 1000
    for index in range(15):
        _election(
            store,
            title=f"{index:02}" + "x" * 58,
            rule_key="positional",
            ballot_kind="ranking",
            options={"points": [2, 1]},
        )
    store.guild_settings["1"] = {"language": "fr"}
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(99)

    asyncio.run(bot.list_.callback(interaction))

    calls = [
        interaction.response.send_message.await_args,
        *interaction.followup.send.await_args_list,
    ]
    assert len(calls) == 2
    assert all(len(call.args[0]) <= 2000 and call.kwargs["ephemeral"] for call in calls)
    text = "\n".join(call.args[0] for call in calls)
    assert [f"#{number}" in text for number in range(1000, 1015)] == [True] * 15


def _channel_error(code):
    return discord.NotFound(
        MagicMock(status=404, reason="Not Found"), {"code": code, "message": "Unknown"}
    )


def _thread(*, manage=False, members=(), fetched=False):
    thread = MagicMock(spec=discord.Thread)
    thread.is_private.return_value = True
    thread.owner_id = 1
    thread.members = [SimpleNamespace(id=user_id) for user_id in members]
    thread.permissions_for.return_value = SimpleNamespace(
        view_channel=True, manage_threads=manage, read_message_history=True
    )
    thread.fetch_member = AsyncMock(side_effect=None if fetched else _channel_error(10007))
    return thread


def _voice_channel(connect):
    channel = MagicMock(spec=discord.VoiceChannel)
    channel.permissions_for.return_value = SimpleNamespace(
        view_channel=True, connect=connect, read_message_history=True
    )
    return channel


def _text_channel(visible, history=True):
    channel = MagicMock(spec=discord.TextChannel)
    channel.permissions_for.return_value = SimpleNamespace(
        view_channel=visible, read_message_history=history
    )
    return channel


@pytest.mark.parametrize(
    "channel, visible",
    [
        (_text_channel(True), True),
        (_text_channel(False), False),
        (_thread(), False),
        (_thread(manage=True), True),
        (_thread(members=[300]), False),  # still listed after leaving
        (_voice_channel(True), True),
        (_voice_channel(False), False),
        (_thread(fetched=True), True),
    ],
)
def test_commands_hide_polls_whose_channel_the_caller_cannot_see(
    tmp_path, monkeypatch, channel, visible
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="closed", channel_id=20)
    election.ballots["1"] = "Alpha"
    monkeypatch.setattr(bot, "store", store)

    for command, arguments in (
        (bot.results, ()),
        (bot.option_info, (1,)),
        (bot.option_recap, ()),
        (bot.review_options, ()),
        (bot.proxy, (_member(200),)),
    ):
        interaction = _interaction(300)
        interaction.guild.get_channel_or_thread.return_value = channel
        asyncio.run(command.callback(interaction, election.id, *arguments))
        replies = interaction.response.send_message.await_args_list
        hidden = "There is no poll #1" in str(replies)
        assert hidden != visible, command.name
        if hidden:
            assert len(replies) == 1 and not interaction.followup.send.await_args_list


@pytest.mark.parametrize("asked_in", [10, 20])  # elsewhere, or in the poll's channel
@pytest.mark.parametrize("status, user_id, history, visible", [
    ("closed", 300, False, False), ("cancelled", 300, False, False), ("open", 300, False, True),
    ("closed", 300, True, True), ("closed", 99, False, True),
])
def test_finished_polls_follow_the_right_to_read_old_messages(
    tmp_path, monkeypatch, asked_in, status, user_id, history, visible
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status=status, channel_id=20, title="Next book")
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(user_id)
    interaction.channel_id = asked_in
    # The permissions of an interaction are those of the channel where it is.
    interaction.permissions.read_message_history = history or asked_in != 20
    interaction.guild.get_channel_or_thread = {20: _text_channel(True, history)}.get

    asyncio.run(bot.list_.callback(interaction))
    assert ("Next book" in str(interaction.response.send_message.await_args)) is visible
    assert bool(asyncio.run(bot._polls()(interaction, ""))) is visible
    interaction.response.send_message.reset_mock()
    asyncio.run(bot.results.callback(interaction, election.id))
    assert ("There is no poll" in str(interaction.response.send_message.await_args)) is not visible
    # The buttons under a result that is on their screen still work.
    if status == "closed":
        assert asyncio.run(bot._shown_poll(interaction, election.id)) is election


def test_election_list_leaves_out_hidden_polls(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    for channel_id, title in ((20, "Public"), (30, "Secret"), (10, "Here"), (40, "Private thread")):
        _election(store, channel_id=channel_id, title=title)
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(300)
    interaction.guild.get_channel_or_thread = {
        20: _text_channel(True), 30: _text_channel(False), 40: _thread()
    }.get

    asyncio.run(bot.list_.callback(interaction))

    text = interaction.response.send_message.await_args.args[0]
    assert "Public" in text and "Here" in text
    assert "Secret" not in text and "Private thread" not in text


@pytest.mark.parametrize("user_id, visible", [(99, True), (300, False)])
def test_poll_in_a_deleted_channel_is_kept_for_its_creator(
    tmp_path, monkeypatch, user_id, visible
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="closed", channel_id=20)
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(user_id)
    interaction.guild.get_channel_or_thread.return_value = None
    interaction.guild.fetch_channel = AsyncMock(side_effect=_channel_error(10003))

    assert (asyncio.run(bot._get(interaction, election.id)) is not None) == visible


@pytest.mark.parametrize("dummy", [True, False])
def test_test_polls_are_labelled_on_the_poll_and_its_results(tmp_path, monkeypatch, dummy):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, dummy=dummy)
    election.ballots["1"] = ["Alpha", "Alpha"] if dummy else "Alpha"
    monkeypatch.setattr(bot, "store", store)

    for embed in (bot.poll_embed(election), bot.results_embed(election, bot.tally(election))):
        assert ("Test poll" in embed.description) == dummy


def test_database_path_is_read_from_the_env_file(tmp_path):
    (tmp_path / ".env").write_text("BALLOTBOT_DB=custom.db\n")
    root = os.path.dirname(bot.__file__)
    for name in ("access.py", "bot.py", "counting.py", "dashboard.py", "dates.py", "edit_poll.py", "i18n.py", "new_poll.py", "phragmen.py", "poll_page.py", "result_facts.py", "services.py", "sign_in.py", "store.py", "tie_search.py", "voting.py", "web.py"):
        shutil.copy(os.path.join(root, name), tmp_path)
    environment = {
        key: value for key, value in os.environ.items()
        if key not in ("BALLOTBOT_DB", "DISCORD_TOKEN")
    }

    result = subprocess.run(
        [sys.executable, "bot.py"], cwd=tmp_path, env=environment, capture_output=True, text=True,
        timeout=60,
    )

    assert "Set DISCORD_TOKEN" in result.stderr
    assert (tmp_path / "custom.db").exists()
    assert not (tmp_path / "elections.json").exists()


def test_settings_are_hidden_from_members_and_direct_messages():
    payload = bot.settings.to_dict(bot.bot.tree)

    assert payload["default_member_permissions"] == discord.Permissions(manage_guild=True).value
    assert payload["dm_permission"] is False


def test_markdown_in_names_is_shown_as_typed(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    monkeypatch.setattr(bot, "store", store)
    name, shown = "||a|| *b*", r"\|\|a\|\| \*b\*"
    election = _election(store, title="**T**", candidates=[name, "Beta"])
    election.ballots["1"] = name

    assert bot.describe_ballot(election, name) == f"Vote: **{shown}**"
    results = bot.results_embed(election, bot.tally(election))
    for embed in (bot.poll_embed(election), results):
        assert embed.title.startswith(r"\*\*T\*\*")
        assert name not in str([field.value for field in embed.fields])
        assert any(shown in field.value for field in embed.fields)
    assert bot.PickOneView(election).select.options[0].label == name


@pytest.mark.parametrize(
    ("language", "colon", "results", "ballot"),
    [("en", ": ", "Results", "Ballot"), ("fr", " : ", "Résultats", "Bulletin")],
)
def test_colons_follow_the_server_language(tmp_path, monkeypatch, language, colon, results, ballot):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    asyncio.run(store.set_guild_setting(1, "language", language))
    election = _election(
        store, title="Saturday", rule_key="range", ballot_kind="grades", status="closed",
        public_ballots=True, option_submitters={"Alpha": "201"},
    )
    grades = {"Alpha": 8, "Beta": 5}
    election.ballots["100"] = grades

    def reply(command, *args, **kwargs):
        interaction = _interaction(99)
        asyncio.run(command.callback(interaction, *args, **kwargs))
        return interaction.response.send_message.await_args

    assert bot.results_embed(election, bot.tally(election)).title == f"Saturday{colon}{results}"
    shown = f"• Alpha{colon}**8**\n• Beta{colon}**5**"
    assert bot.describe_ballot(election, grades) == shown
    form = bot.GradesModal(election, grades).field.default
    assert form == f"Alpha{colon}8\nBeta{colon}5"
    assert bot.v.parse_grades(form, election.candidates, 10) == grades
    assert reply(bot.candidates, election.id).args[0] == f"**Alpha**{colon}<@201>"
    published = reply(bot.ballots, election.id, identified=True).args[0]
    assert f"**{ballot} 1**{colon}<@100>{colon}{shown}" in published
    example = reply(bot.learn, SimpleNamespace(value="range")).kwargs["embed"]
    assert f"`Option A{colon}8\nOption B{colon}5`" in [field.value for field in example.fields]


@pytest.mark.parametrize("granted", [True, False])
def test_creator_is_told_which_permissions_the_bot_lacks(tmp_path, monkeypatch, granted):
    store = Store(str(tmp_path / "elections.json"))
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(99)
    interaction.response.send_message.return_value = SimpleNamespace(message_id=5)
    interaction.app_permissions = discord.Permissions.all()
    interaction.app_permissions.read_message_history = granted

    asyncio.run(
        bot.create.callback(
            interaction, "Poll", SimpleNamespace(value="plurality"), candidates="A, B"
        )
    )

    if granted:
        interaction.followup.send.assert_not_awaited()
    else:
        warning = interaction.followup.send.await_args
        assert "**Read Message History**" in warning.args[0]
        assert "Send Messages" not in warning.args[0]
        assert warning.kwargs["ephemeral"] is True


def test_suggest_button_opens_a_form_that_records_the_suggestion(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting")
    monkeypatch.setattr(bot, "store", store)
    channel = MagicMock(send=AsyncMock(return_value=SimpleNamespace(id=700)))
    click = _interaction(201, channel)
    click.response.send_modal = AsyncMock()

    asyncio.run(bot.SuggestButton(election.id).callback(click))
    modal = click.response.send_modal.await_args.args[0]
    modal.option._value, modal.description._value = "New option", "Details"
    submit = _interaction(201, channel)
    asyncio.run(modal.on_submit(submit))

    assert [(item.name, item.description) for item in election.pending_options] == [
        ("New option", "Details")
    ]
    assert "sent for approval" in submit.followup.send.await_args.args[0]
    election.status = "open"
    late = _interaction(201, channel)
    asyncio.run(bot.SuggestButton(election.id).callback(late))
    assert "isn't taking suggestions" in late.response.send_message.await_args.args[0]


@pytest.mark.parametrize(
    "arguments, left",
    [
        ({"submission_id": 1}, ["B", "C"]),
        ({"member": SimpleNamespace(id=201)}, ["C"]),
        ({"everything": True}, []),
        ({}, ["A", "B", "C"]),
        ({"submission_id": 1, "everything": True}, ["A", "B", "C"]),
    ],
)
def test_suggestions_can_be_rejected_in_bulk(tmp_path, monkeypatch, arguments, left):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting", candidates=["Existing"])
    monkeypatch.setattr(bot, "store", store)
    for user_id, name in (("201", "A"), ("201", "B"), ("202", "C")):
        services.suggest_option(election, user_id, name)

    asyncio.run(bot.reject_option.callback(_interaction(99), election.id, **arguments))

    assert [item.name for item in election.pending_options] == left


@pytest.mark.parametrize(
    "arguments",
    [
        {"submission_id": 1},
        {"submission_id": 9},
        {"member": SimpleNamespace(id=201)},
        {"member": SimpleNamespace(id=202)},
        {"everything": True},
        {},
    ],
)
def test_rejecting_tells_ordinary_members_nothing(tmp_path, monkeypatch, arguments):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="submitting", candidates=["Existing"])
    monkeypatch.setattr(bot, "store", store)
    services.suggest_option(election, "201", "A")

    member = _interaction(300)
    asyncio.run(bot.reject_option.callback(member, election.id, **arguments))

    member.response.send_message.assert_awaited_once_with(
        "Only the poll creator or someone with **Manage Server** can do that.", ephemeral=True
    )
    member.response.defer.assert_not_awaited()
    member.followup.send.assert_not_awaited()
    assert [item.name for item in election.pending_options] == ["A"]


def _confirm(command, election, user_id, channel=None):
    interaction = _interaction(user_id, channel)
    asyncio.run(command.callback(interaction, election.id))
    reply = interaction.response.send_message.await_args
    if "view" not in reply.kwargs:
        return reply.args[0]
    click = _interaction(user_id, channel)
    asyncio.run(reply.kwargs["view"].children[0].callback(click))
    return click.edit_original_response.await_args.kwargs["content"]


@pytest.mark.parametrize("status", ["submitting", "draft", "scheduled", "open"])
def test_cancel_stops_a_poll_without_publishing_results(tmp_path, monkeypatch, status):
    path = str(tmp_path / "elections.json")
    store = Store(path)
    election = _election(
        store, status=status, message_id=77, proposal_message_ids=[88], starts_at=1, closes_at=1
    )
    monkeypatch.setattr(bot, "store", store)
    messages = {77: MagicMock(edit=AsyncMock()), 88: MagicMock(delete=AsyncMock())}
    channel = MagicMock(
        get_partial_message=messages.get, fetch_message=AsyncMock(side_effect=messages.get),
        send=AsyncMock(),
    )

    assert "Only the poll creator" in _confirm(bot.cancel, election, 300, channel)
    assert election.status == status
    assert _confirm(bot.cancel, election, 99, channel) == "Poll cancelled."

    assert Store(path).get(election.id).status == "cancelled"
    edit = messages[77].edit.await_args.kwargs
    assert edit["view"] is None and "This poll was cancelled." in edit["embed"].description
    messages[88].delete.assert_awaited_once()
    asyncio.run(bot.BallotBot.auto_close.coro(_interaction(99, channel).client))
    channel.send.assert_not_awaited()
    assert "cancelled" in _confirm(bot.cancel, election, 99, channel)
    assert "cancelled" in _confirm(bot.ballots, election, 99, channel)


def test_delete_erases_a_finished_poll_from_the_database(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.json")
    store = Store(path)
    election = _election(store)
    other = _election(store)
    election.ballots["1"] = other.ballots["1"] = "Alpha"
    asyncio.run(store.save())
    monkeypatch.setattr(bot, "store", store)

    assert "Close or cancel" in _confirm(bot.delete, election, 99)
    election.status = "closed"
    assert "Only the poll creator" in _confirm(bot.delete, election, 300)
    assert _confirm(bot.delete, election, 99) == "Poll deleted."

    asyncio.run(store.save())
    reopened = Store(path)
    assert list(reopened.elections) == [other.id]
    assert reopened.get(other.id).ballots == {"1": "Alpha"}
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT count(*) FROM ballots").fetchone() == (1,)


@pytest.mark.parametrize("command, status", [("cancel", "open"), ("delete", "closed")])
def test_confirming_needs_the_right_to_manage_the_poll(tmp_path, monkeypatch, command, status):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status=status)
    monkeypatch.setattr(bot, "store", store)

    manager = _interaction(300, manage_guild=True)
    asyncio.run(getattr(bot, command).callback(manager, election.id))
    view = manager.response.send_message.await_args.kwargs["view"]
    demoted = _interaction(300)
    asyncio.run(view.children[0].callback(demoted))

    edit = demoted.edit_original_response.await_args.kwargs
    assert "Only the poll creator" in edit["content"] and edit["view"] is None
    assert store.get(election.id).status == status


def test_confirming_retention_needs_manage_server(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    monkeypatch.setattr(bot, "store", store)

    manager = _interaction(300, manage_guild=True)
    asyncio.run(bot.set_retention.callback(manager, 10))
    view = manager.response.send_message.await_args.kwargs["view"]
    demoted = _interaction(300)
    asyncio.run(view.children[0].callback(demoted))

    assert "Manage Server" in demoted.edit_original_response.await_args.kwargs["content"]
    assert store.guild_settings == {}


def test_commands_fit_discord_limits():
    def size(node):
        return (
            len(node.get("name", ""))
            + len(node.get("description") or "")
            + len(str(node.get("value", "")))
            + sum(size(child) for key in ("options", "choices") for child in node.get(key) or [])
        )

    for group in (bot.election, bot.settings, bot.privacy, bot.method):
        payload = group.to_dict(bot.bot.tree)
        assert len(payload["options"]) <= 25
        assert size(payload) <= 8000


@pytest.mark.parametrize("route", ["button", "command"])
def test_holder_can_decline_a_proxy_and_later_accept_it(tmp_path, monkeypatch, route):
    path = str(tmp_path / "elections.json")
    store = Store(path)
    election = _election(store, message_id=77)
    monkeypatch.setattr(bot, "store", store)
    asyncio.run(bot.proxy.callback(_interaction(100), election.id, _member(200)))
    election.proxy_ballots["200"] = {"100": "Alpha"}

    stranger = _interaction(300)
    asyncio.run(bot.DeclineProxyButton(election.id, "100").callback(stranger))
    assert election.procurations == {"100": "200"}

    holder = _interaction(200)
    if route == "button":
        holder.guild_id = None  # a direct message has no server
        match = bot.DeclineProxyButton.__discord_ui_compiled_template__.fullmatch(
            f"proxy:decline:{election.id}:100"
        )
        button = asyncio.run(bot.DeclineProxyButton.from_custom_id(holder, None, match))
        asyncio.run(button.callback(holder))
        assert holder.edit_original_response.await_args.kwargs == {"view": None}
    else:
        asyncio.run(bot.decline_proxy.callback(holder, election.id, _member(100)))
    assert "You declined this proxy" in holder.followup.send.await_args.args[0]
    assert "User 200 declined your proxy" in holder.direct_messages[100][0]

    saved = Store(path).get(election.id)
    assert (saved.procurations, saved.proxy_ballots, saved.proxy_revocations) == ({}, {}, {})
    assert saved.proxy_declines == {"200": ["100"]}

    again = _interaction(100)
    asyncio.run(bot.proxy.callback(again, election.id, _member(200)))
    assert "declined your proxy" in again.response.send_message.await_args.args[0]
    asyncio.run(bot.proxy.callback(_interaction(101), election.id, _member(200)))
    asyncio.run(bot.proxy.callback(_interaction(100), election.id, _member(300)))
    assert election.procurations == {"101": "200", "100": "300"}

    undo = _interaction(200)
    asyncio.run(bot.decline_proxy.callback(undo, election.id, _member(100), undo=True))
    assert "can give you their proxy again" in undo.followup.send.await_args.args[0]
    assert election.proxy_declines == {"200": []}


@pytest.mark.parametrize("ending", ["declined", "revoked", "changed"])
def test_ending_a_proxy_updates_the_ballot_count_of_the_poll(tmp_path, monkeypatch, ending):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, procurations={"100": "200"})
    election.proxy_ballots = {"200": {"100": "Alpha"}}
    asyncio.run(store.set_guild_setting(election.guild_id, "max_proxy_revocations", 5))
    monkeypatch.setattr(bot, "store", store)
    counts = []
    monkeypatch.setattr(
        bot, "schedule_refresh", lambda _, e: counts.append(len(bot.effective_ballots(e)))
    )
    assert len(bot.effective_ballots(election)) == 1

    if ending == "declined":
        asyncio.run(bot.decline_proxy.callback(_interaction(200), election.id, _member(100)))
    elif ending == "revoked":
        asyncio.run(bot.revoke_proxy.callback(_interaction(100), election.id))
    else:
        asyncio.run(bot.proxy.callback(_interaction(100), election.id, _member(300)))
    assert counts == [0]


def test_only_members_with_the_eligible_role_can_vote_or_give_a_proxy(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, eligible_role_id=5)
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    def member(user_id, *roles):
        interaction = _interaction(user_id)
        interaction.user.roles = [SimpleNamespace(id=role) for role in roles]
        return interaction

    assert any("<@&5>" in field.value for field in bot.poll_embed(election).fields)
    refused = [member(100, 1) for _ in range(4)]
    asyncio.run(bot.VoteButton(election.id).callback(refused[0]))
    asyncio.run(bot._save_ballot(refused[1], election, "Alpha"))
    asyncio.run(bot.proxy.callback(refused[2], election.id, _member(200)))
    asyncio.run(bot.ProxyButton(election.id).callback(refused[3]))
    for interaction in refused:
        assert "<@&5>" in interaction.response.send_message.await_args.args[0]
    assert election.ballots == {} and election.procurations == {}

    asyncio.run(bot._save_ballot(member(101, 1, 5), election, "Alpha"))
    asyncio.run(bot.proxy.callback(member(102, 5), election.id, _member(100)))
    holder = member(100, 1)
    holder.guild.fetch_member = AsyncMock(return_value=member(102, 5).user)
    asyncio.run(bot.VoteButton(election.id).callback(holder))
    choices = holder.followup.send.await_args.kwargs["view"].children[0].options
    assert [option.value for option in choices] == ["102"]
    asyncio.run(bot._save_ballot(holder, election, "Beta", "102"))
    assert dict(bot.effective_ballots(election)) == {"101": "Alpha", "102": "Beta"}


def _http_error():
    return discord.HTTPException(MagicMock(status=500, reason="Error"), "Down")


def test_proxy_ballots_need_the_giver_to_still_have_the_role(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, eligible_role_id=5, procurations={"102": "100"})
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    def vote(choice, **fetch):
        holder = _interaction(100)
        holder.guild.fetch_member = AsyncMock(**fetch)
        saved = asyncio.run(bot._save_ballot(holder, election, choice, "102"))
        return saved, str(holder.response.send_message.await_args)

    has_role = SimpleNamespace(roles=[SimpleNamespace(id=5)])
    assert vote("Alpha", return_value=has_role)[0]
    for fetch, answer in (
        ({"return_value": SimpleNamespace(roles=[])}, "no longer has the role <@&5>"),
        ({"side_effect": _channel_error(10007)}, "no longer has the role <@&5>"),
        ({"side_effect": _http_error()}, "couldn't be checked"),
    ):
        saved, reply = vote("Beta", **fetch)
        assert not saved and answer in reply
    # The ballot cast while they had the role stays valid.
    assert bot.effective_ballots(election) == [("102", "Alpha")]


def test_a_poll_closed_during_the_role_check_takes_no_ballot(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, eligible_role_id=5, procurations={"102": "100"})
    monkeypatch.setattr(bot, "store", store)

    async def fetch_member(_):
        election.status = "closed"
        return SimpleNamespace(roles=[SimpleNamespace(id=5)])

    holder = _interaction(100)
    holder.guild.fetch_member = fetch_member
    assert not asyncio.run(bot._save_ballot(holder, election, "Alpha", "102"))
    assert election.proxy_ballots == {}


def test_proxy_button_lets_someone_who_lost_the_role_take_their_proxy_back(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, eligible_role_id=5, procurations={"102": "100"})
    monkeypatch.setattr(bot, "store", store)
    pressed = _interaction(102)
    pressed.user.roles = []

    asyncio.run(bot.ProxyButton(election.id).callback(pressed))
    (revoke,) = pressed.response.send_message.await_args.kwargs["view"].children
    asyncio.run(revoke.callback(_interaction(102)))

    assert election.procurations == {}


@pytest.mark.parametrize(
    "channel, allowed",
    [
        (_text_channel(True), True),
        (_text_channel(False), False),
        (_thread(), False),
        (_thread(members=[200]), False),  # still listed after leaving
        (_thread(fetched=True), True),
        (_thread(manage=True), True),
        (_voice_channel(True), True),
        (_voice_channel(False), False),
        (None, False),
    ],
)
def test_a_proxy_holder_must_see_the_poll(tmp_path, monkeypatch, channel, allowed):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store)
    monkeypatch.setattr(bot, "store", store)
    giver = _interaction(100)
    giver.guild.get_channel_or_thread.return_value = channel
    giver.guild.fetch_channel = AsyncMock(side_effect=_channel_error(10003))

    asyncio.run(bot.proxy.callback(giver, election.id, _member(200)))

    assert election.procurations == ({"100": "200"} if allowed else {})
    assert (200 in giver.direct_messages) == allowed
    if not allowed:
        reply = giver.response.send_message.await_args.args[0]
        assert reply == "This person can't see this poll."

    # The same rule applies to the message sent when voting opens.
    giver.direct_messages.clear()
    election.procurations = {"100": "200"}
    asyncio.run(bot._notify_proxy_holders(giver.client, election))
    assert (200 in giver.direct_messages) == allowed


def test_poll_numbers_are_suggested_only_when_usable_and_visible(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    monkeypatch.setattr(bot, "store", store)
    _election(store, title="Lunch")
    _election(store, title="Dinner", status="closed")
    _election(store, title="Secret", channel_id=30)
    _election(store, title="Other creator", creator_id=1)
    _election(store, title="Elsewhere", guild_id=2)

    def suggested(command, current="", parameter="election_id", **typed):
        interaction = _interaction(99)
        interaction.guild.get_channel_or_thread.return_value = _text_channel(False)
        interaction.namespace = SimpleNamespace(**typed)
        choices = asyncio.run(command._params[parameter].autocomplete(interaction, current))
        return [(choice.name, choice.value) for choice in choices]

    assert suggested(bot.close) == [("#1 · open · Lunch", 1)]
    assert suggested(bot.results) == [("#2 · closed · Dinner", 2)]
    assert suggested(bot.proxy) == [("#4 · open · Other creator", 4), ("#1 · open · Lunch", 1)]
    assert suggested(bot.option_info, "din") == [("#2 · closed · Dinner", 2)]
    assert suggested(bot.option_info, "", "option_number", election_id=1) == [
        ("1. Alpha", 1), ("2. Beta", 2),
    ]
    assert suggested(bot.option_info, "", "option_number", election_id=3) == []
    assert suggested(bot.option_info, "", "option_number", election_id="lu") == []


def test_edit_updates_the_poll_and_reminder_is_posted_once(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.json")
    store = Store(path)
    election = _election(store, message_id=77)
    monkeypatch.setattr(bot, "store", store)
    message = MagicMock(edit=AsyncMock())
    channel = MagicMock(get_partial_message=MagicMock(return_value=message), send=AsyncMock())

    stranger = _interaction(300, channel)
    asyncio.run(bot.edit.callback(stranger, election.id, duration_minutes=10))
    assert election.closes_at is None
    creator = _interaction(99, channel)
    asyncio.run(
        bot.edit.callback(creator, election.id, duration_minutes=60, reminder_minutes=10)
    )
    assert creator.followup.send.await_args.args[0] == "Poll updated."
    assert "Closes" in [field.name for field in message.edit.await_args.kwargs["embed"].fields]

    for now in (0, 51 * 60, 52 * 60):
        monkeypatch.setattr(bot.time, "time", lambda now=now: election.closes_at - 3600 + now)
        asyncio.run(bot.BallotBot.auto_close.coro(creator.client))
    channel.send.assert_awaited_once()
    text = channel.send.await_args.args[0]
    assert "closes <t:" in text and "/1/10/77" in text
    assert "Alpha" not in text and "Ballots" not in text
    assert Store(path).get(election.id).reminded_for == election.closes_at


@pytest.mark.parametrize("identified", [True, False])
def test_export_allows_a_recount_and_follows_the_publication_rules(
    tmp_path, monkeypatch, identified
):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(
        store, rule_key="irv", ballot_kind="ranking", status="closed", public_ballots=identified,
        candidates=["A", "B", "C"], tie_break_seed="4821",
    )
    election.ballots = {"100001": [["A"], ["B"], ["C"]], "100002": [["B"], ["A"], ["C"]]}
    monkeypatch.setattr(bot, "store", store)

    stranger = _interaction(300)
    asyncio.run(bot.export.callback(stranger, election.id))
    assert "Only the poll creator" in stranger.response.send_message.await_args.args[0]
    if not identified:
        refused = _interaction(99)
        asyncio.run(bot.export.callback(refused, election.id, identified=True))
        assert "names" in refused.response.send_message.await_args.args[0]

    creator = _interaction(99)
    asyncio.run(bot.export.callback(creator, election.id, identified=identified))
    reply = creator.followup.send.await_args.kwargs
    assert reply["ephemeral"] is True
    content = reply["files"][0].fp.read().decode()
    data = json.loads(content)

    assert ("100001" in content) == identified
    recount = bot.v.evaluate(
        data["poll"]["method"], data["poll"]["ballot"],
        [item["ballot"] for item in data["ballots"]], data["poll"]["options"],
        data["poll"]["settings"], seed=data["poll"]["tie_break_seed"],
    )
    assert recount.winners == data["results"]["winners"] == bot.tally(election).winners


def test_retention_asks_first_then_deletes_expired_polls(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.json")
    store = Store(path)
    old = _election(store, status="closed", closed_at=bot.time.time() - 11 * 86400)
    recent = _election(store, status="closed", closed_at=bot.time.time())
    monkeypatch.setattr(bot, "store", store)
    client = _interaction(1).client

    member = _interaction(300)
    asyncio.run(bot.set_retention.callback(member, 10))
    assert "Manage Server" in member.response.send_message.await_args.args[0]
    manager = _interaction(99, manage_guild=True)
    asyncio.run(bot.set_retention.callback(manager, 10))
    reply = manager.response.send_message.await_args
    assert "right away: 1." in reply.args[0]
    asyncio.run(bot.BallotBot.auto_close.coro(client))
    assert old.id in store.elections

    asyncio.run(reply.kwargs["view"].children[0].callback(_interaction(99, manage_guild=True)))
    asyncio.run(bot.BallotBot.auto_close.coro(client))
    assert list(Store(path).elections) == [recent.id]


def test_privacy_commands_export_and_erase_from_direct_messages(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.json")
    store = Store(path)
    election = _election(store, status="closed", public_ballots=True)
    election.ballots = {"100001": "Alpha", "100002": "Beta"}
    asyncio.run(store.save())
    monkeypatch.setattr(bot, "store", store)

    interaction = _interaction(100001)
    interaction.guild_id = None
    asyncio.run(bot.privacy_export.callback(interaction))
    reply = interaction.response.send_message.await_args.kwargs
    assert reply["ephemeral"] is True
    content = reply["file"].fp.read().decode()
    assert '"ballot": "Alpha"' in content and "100002" not in content

    before = bot.tally(election).winners
    asyncio.run(bot.privacy_erase.callback(interaction))
    view = interaction.response.send_message.await_args.kwargs["view"]
    asyncio.run(view.children[0].callback(_interaction(100001)))
    saved = Store(path).get(election.id)
    assert "100001" not in saved.ballots and len(saved.ballots) == 2
    assert bot.tally(saved).winners == before
    publish = _interaction(99)
    asyncio.run(bot.ballots.callback(publish, election.id, identified=True))
    text = publish.response.send_message.await_args.args[0]
    assert "*erased*" in text and "<@100002>" in text and "erased-" not in text


@pytest.mark.parametrize("command", ["start", "edit"])
def test_failed_acknowledgement_leaves_the_poll_unchanged(tmp_path, monkeypatch, command):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, status="draft", title="Before")
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(99)
    interaction.response.defer.side_effect = ConnectionError("expired")
    options = {"title": "After"} if command == "edit" else {}

    with pytest.raises(ConnectionError):
        asyncio.run(getattr(bot, command).callback(interaction, election.id, **options))

    assert (election.status, election.title) == ("draft", "Before")


def test_start_is_saved_before_the_suggestion_messages_are_deleted(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.json")
    store = Store(path)
    election = _election(store, status="submitting", proposal_message_ids=[5])
    monkeypatch.setattr(bot, "store", store)
    saved = []

    async def delete(*_):
        saved.append(Store(path).get(election.id).status)

    monkeypatch.setattr(bot, "_delete_proposal_messages", delete)
    asyncio.run(bot.start.callback(_interaction(99), election.id))
    assert saved == ["open"]


def test_bot_messages_never_ping(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, title="@everyone", closes_at=bot.time.time() + 60)
    monkeypatch.setattr(bot, "store", store)
    channel = MagicMock(send=AsyncMock())
    asyncio.run(bot._send_reminder(_interaction(1, channel).client, election))
    none = discord.AllowedMentions.none().to_dict()
    assert channel.send.await_args.kwargs["allowed_mentions"].to_dict() == none
    assert bot.bot.allowed_mentions.to_dict() == none


@pytest.mark.parametrize("menu", ["single", "approval", "grades", "ranking", "proxy", "holder"])
def test_menus_of_a_deleted_poll_say_so(tmp_path, monkeypatch, menu):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, procurations={"100": "200"})
    monkeypatch.setattr(bot, "store", store)
    interaction = _interaction(200)

    async def run():
        view = {
            "single": lambda: bot.PickOneView(election),
            "approval": lambda: bot.ApprovalView(election, None),
            "grades": lambda: bot.GradesModal(election, None),
            "ranking": lambda: bot.RankingModal(election, None),
            "proxy": lambda: bot.ProxyView(election, "200"),
            "holder": lambda: bot.ProxyBallotView(election, ["100"]),
        }[menu]()
        await store.delete(election)
        if menu in ("grades", "ranking"):
            await view.on_submit(interaction)
        else:
            await view.on_select(interaction)

    asyncio.run(run())
    assert interaction.response.send_message.await_args.args[0] == "Poll not found."


@pytest.mark.parametrize("language", ["en", "fr"])
def test_long_escaped_titles_fit_discord_limits(tmp_path, monkeypatch, language):
    store = Store(str(tmp_path / "db"))
    monkeypatch.setattr(bot, "store", store)
    asyncio.run(store.set_guild_setting(1, "language", language))
    election = _election(store, title="*" * 150, status="closed")
    assert len(bot.poll_embed(election).title) <= 256
    for page in bot._result_pages(bot.results_embed(election, bot.tally(election)), 1):
        assert len(page.title or "") <= 256
