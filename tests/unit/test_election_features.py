import asyncio
import os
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
    interaction.permissions = SimpleNamespace(manage_guild=manage_guild)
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

    assert sorted(bot._get_proxy_effective_ballots(election)) == ["Alpha", "Beta", "Beta"]

    interaction = _interaction(200)
    asyncio.run(bot.revoke_proxy.callback(interaction, election.id))

    assert "200" not in election.procurations
    assert sorted(bot._get_proxy_effective_ballots(election)) == ["Alpha", "Beta", "Beta"]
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
    assert anonymous_text.count("**Ballot number") == 4
    assert "Vote: **Alpha**" in anonymous_text and "Vote: **Beta**" in anonymous_text
    assert "<@200>" not in anonymous_text and "<@300>" not in anonymous_text

    identified = _interaction(99)
    asyncio.run(bot.ballots.callback(identified, election.id, identified=True))
    identified_text = identified.response.send_message.await_args.args[0]
    assert "<@200>" in identified_text and "<@300>" in identified_text
    assert "Beta" in identified_text.split("<@200> — ", 1)[1].splitlines()[0]
    assert "Alpha" in identified_text.split("<@300> — ", 1)[1].splitlines()[0]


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
    assert "No ballots were cast." in interaction.response.send_message.await_args.args[0]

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
        "This election is closed.", ephemeral=True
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

    assert sorted(bot._get_proxy_effective_ballots(election)) == ["Alpha", "Alpha", "Beta"]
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
    assert bot._get_proxy_effective_ballots(election) == ["Alpha", "Beta"]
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

    assert bot._get_proxy_effective_ballots(election) == [ranking]


def test_dummy_direct_ranking_ballots_remain_independent(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, dummy=True, ballot_kind="ranking")
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    first_ranking = [["Alpha"], ["Beta"]]
    second_ranking = [["Beta"], ["Alpha"]]

    asyncio.run(bot._save_ballot(_interaction(100), election, first_ranking))
    asyncio.run(bot._save_ballot(_interaction(100), election, second_ranking))

    assert bot._get_proxy_effective_ballots(election) == [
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

    assert bot._get_proxy_effective_ballots(election) == [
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

    assert round_fields["Round 1 — first-choice plurality"].endswith("`3.` **Gamma** — 2 votes")
    assert round_fields["Round 2 — runoff between the top two"].startswith(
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
    channel.fetch_message = AsyncMock(return_value=message)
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
    channel.fetch_message = AsyncMock(return_value=message)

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
    assert "Only the creator" in regular_voter.response.send_message.await_args.args[0]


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
        "That user is not a member of this server.", ephemeral=True
    )


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("en", "You cannot give your proxy to a bot."),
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
    assert reply.args == ("Your proxy has been given to user <@200>.",)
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
        "You don't have an active proxy.", ephemeral=True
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
    assert "Revoke your proxy" in interaction.response.send_message.await_args.args[0]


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
        "Revoke your proxy before casting your own ballot.", ephemeral=True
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
            field.name == "Review status" and "<@99>" in field.value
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

        async def blocked_save():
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
        assert set(sent) == {"Option Submission #1", "Option Submission #2"}
        assert "First proposal" in sent["Option Submission #1"]["embed"].description
        assert "First description" in sent["Option Submission #1"]["embed"].description
        assert "Second proposal" in sent["Option Submission #2"]["embed"].description
        assert "Second description" in sent["Option Submission #2"]["embed"].description

        views = {
            kwargs["embed"].title: kwargs["view"]
            for kwargs in (call.kwargs for call in channel.send.await_args_list)
        }
        first_view = views["Option Submission #1"]
        second_view = views["Option Submission #2"]
        assert [button.custom_id for button in first_view.children] == [
            f"option:accept:{election.id}:{proposals['First proposal'].id}",
            f"option:reject:{election.id}:{proposals['First proposal'].id}",
        ]
        assert [button.custom_id for button in second_view.children] == [
            f"option:accept:{election.id}:{proposals['Second proposal'].id}",
            f"option:reject:{election.id}:{proposals['Second proposal'].id}",
        ]

        stale = _interaction(99, channel, manage_guild=True)
        await bot.AcceptOptionButton(election.id, 999).callback(stale)
        assert "No pending option submission" in stale.response.send_message.await_args.args[0]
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
    response = interaction.response.send_message.await_args.args[0]
    if candidate_count == 25:
        assert "maximum of 25" in response
        assert len(election.candidates) == 25
        assert election.option_submitters == {}
        assert election.option_descriptions == {}
        assert election.pending_options == [proposal]
        assert proposal.review_status is None
    else:
        assert "approved" in response.lower()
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
    response = interaction.response.send_message.await_args.args[0]
    assert response
    if failure == "unauthorized":
        assert "Only the creator" in response
    elif failure == "wrong_status":
        assert "before voting starts" in response
    else:
        assert "No pending option submission" in response


def test_concurrent_option_approvals_cannot_exceed_limit(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(
        store,
        status="submitting",
        candidates=[f"Existing {index}" for index in range(24)],
    )
    channel = MagicMock()
    monkeypatch.setattr(bot, "store", store)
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
            "maximum of 25" in interaction.response.send_message.await_args.args[0]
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
        bot.CloseButton,
        bot.AcceptOptionButton,
        bot.RejectOptionButton,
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
    assert "Only the creator" in unauthorized.response.send_message.await_args.args[0]

    stale = _interaction(99)
    asyncio.run(bot.RejectOptionButton(election.id, 999).callback(stale))
    assert election.pending_options == [proposal]
    assert "No pending option submission" in stale.response.send_message.await_args.args[0]

    wrong_guild = _interaction(99)
    wrong_guild.guild_id = 2
    asyncio.run(bot.AcceptOptionButton(election.id, 1).callback(wrong_guild))
    assert election.pending_options == [proposal]
    assert "Election not found." in wrong_guild.response.send_message.await_args.args[0]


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

    response = interaction.response.send_message.await_args.args[0]
    assert response == "Rejected the option submission **Rejected idea**."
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
        "More point values than candidates" in interaction.response.send_message.await_args.args[0]
    )


def test_poll_footer_explains_split_elimination_votes_in_both_languages(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    election = _election(store, rule_key="coombs", ballot_kind="ranking")

    assert "splits its elimination vote" in bot.poll_embed(election).footer.text
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    assert "son vote d'élimination est réparti" in bot.poll_embed(election).footer.text


@pytest.mark.parametrize(
    ("status", "buttons"),
    [
        ("submitting", ["Give my proxy"]),
        ("nominating", ["Give my proxy"]),
        ("draft", ["Give my proxy"]),
        ("scheduled", ["Give my proxy"]),
        ("open", ["Vote", "My ballot", "Give my proxy", "Close & tally"]),
        ("closed", None),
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
    channel.fetch_message = AsyncMock(return_value=message)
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
        assert done["content"] == "Your proxy has been given to user <@200>."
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
        "You cannot give your proxy to a bot.", ephemeral=True
    )


@pytest.mark.parametrize(
    ("status", "proxy_message", "vote_message"),
    [
        ("closed", "This election is closed.", "This election is closed."),
        ("cancelled", "That election was cancelled.", "That election was cancelled."),
        ("draft", None, "Voting has not started yet."),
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
    interaction.client.get_guild.return_value = SimpleNamespace(
        get_member=lambda _: SimpleNamespace(display_name="_" * 32)
    )

    asyncio.run(bot._notify_proxy_holders(interaction.client, election))

    (text,) = interaction.direct_messages[200]
    assert len(text) <= 2000
    assert "(+280)" in text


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
