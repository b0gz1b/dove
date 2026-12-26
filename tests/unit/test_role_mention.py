"""Mentioning a poll's role when voting opens and with the reminder (issue #186)."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from test_election_features import _interaction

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
    return store


def _caller(*, member=True, app=True, mentionable=False, default=False):
    """Someone using a command. `member` and `app` say if they may mention every role."""
    channel = MagicMock(send=AsyncMock())
    interaction = _interaction(99, channel)
    interaction.response.send_modal = AsyncMock()
    interaction.response.send_message.return_value = SimpleNamespace(message_id=500)
    interaction.permissions = discord.Permissions(
        mention_everyone=member, use_application_commands=True, send_messages=True
    )
    interaction.app_permissions = discord.Permissions.all()
    interaction.app_permissions.mention_everyone = app
    interaction.guild.get_role = lambda _: SimpleNamespace(
        mentionable=mentionable, is_default=lambda: default
    )
    interaction.sent = channel.send
    interaction.guild.get_channel_or_thread = lambda _: MagicMock(
        permissions_for=lambda _: interaction.permissions
    )
    return interaction


def _open_form(interaction, role=ROLE, **settings):
    asyncio.run(bot.create.callback(
        interaction, title="@everyone lunch", rule=SimpleNamespace(value="plurality"),
        eligible_role=SimpleNamespace(id=role) if role else None,
        more_settings=True, **settings,
    ))
    return interaction.response.send_modal.await_args.args[0]


def _switches(form):
    return {option.value: option.default for option in form.switches.options}


def _submit(form, interaction, text="A\nB", *, mention=True):
    form.field._value = text
    form.switches._values = ["mention_role"] if mention else []
    asyncio.run(form.on_submit(interaction))


def _poll(store, **settings):
    fields = {"guild_id": 1, "channel_id": 10, "creator_id": 99, "title": "@everyone lunch"}
    e = asyncio.run(services.create_election(
        store, **fields, rule_key="plurality", candidates="A, B", eligible_role_id=ROLE, **settings
    ))
    e.message_id = 500
    return e


def _pings(call):
    assert len(call.kwargs["nonce"]) <= 25
    return call.kwargs["allowed_mentions"].to_dict()


ONLY_THE_ROLE = {"parse": [], "roles": [ROLE]}


@pytest.mark.parametrize("mention", [True, False])
def test_a_poll_that_opens_at_once(store, mention):
    interaction = _caller()
    _submit(_open_form(interaction), interaction, mention=mention)

    (e,) = store.elections.values()
    assert e.mention_role is mention and Store(store.path).get(e.id).mention_role is mention
    interaction.followup.send.assert_not_awaited()
    if not mention:
        return interaction.sent.assert_not_awaited()
    interaction.sent.assert_awaited_once()
    assert interaction.sent.await_args.args[0].startswith("<@&5> Voting is open in")
    assert _pings(interaction.sent.await_args) == ONLY_THE_ROLE


@pytest.mark.parametrize(
    ("caller", "role", "offered"),
    [
        ({"member": True}, ROLE, True),
        ({"member": False}, ROLE, False),
        ({"member": False, "mentionable": True}, ROLE, True),
        ({"default": True, "mentionable": True}, ROLE, False),
        ({}, None, False),
    ],
)
def test_offered_only_to_those_who_can_mention_the_role(store, caller, role, offered):
    assert ("mention_role" in _switches(_open_form(_caller(**caller), role))) is offered


def test_a_permission_lost_while_typing(store):
    form = _open_form(_caller())
    interaction = _caller(member=False)
    _submit(form, interaction)

    (e,) = store.elections.values()
    assert not e.mention_role
    interaction.sent.assert_not_awaited()
    assert "won't be mentioned" in interaction.followup.send.await_args.args[0]


def test_dove_says_when_it_cannot_mention_the_role(store):
    interaction = _caller(app=False)
    _submit(_open_form(interaction, manual_start=True), interaction)

    reply = interaction.followup.send.await_args
    assert "can't notify <@&5>" in reply.args[0] and reply.kwargs["ephemeral"]
    interaction.sent.assert_not_awaited()  # not open yet


def test_a_refused_form_keeps_the_options_and_the_choice(store):
    interaction = _caller()
    form = _open_form(interaction, candidates="A, A")
    assert form.field.default == "A\nA"
    _submit(form, interaction, "A\nA")
    view = interaction.response.send_message.await_args.kwargs["view"]

    again = _caller()
    asyncio.run(view.on_edit(again))
    form = again.response.send_modal.await_args.args[0]
    assert form.field.default == "A\nA" and _switches(form)["mention_role"]
    _submit(form, again)
    assert store.elections[1].mention_role


def test_the_form_accepts_no_option_when_members_suggest_them(store):
    interaction = _caller()
    form = _open_form(interaction, open_submissions=True)
    assert not form.field.required
    _submit(form, interaction, "")
    assert store.elections[1].status == "submitting" and store.elections[1].mention_role


@pytest.mark.parametrize("how", ["command", "schedule"])
@pytest.mark.parametrize("mention", [True, False])
def test_the_role_is_told_once_when_voting_opens_later(store, how, mention):
    e = _poll(store, manual_start=True, mention_role=mention)
    interaction = _caller()
    interaction.sent.side_effect = [
        discord.HTTPException(MagicMock(status=500, reason="Error"), "Unavailable")
    ]
    saved = []
    interaction.client.get_channel = lambda _: saved.append(
        Store(store.path).get(e.id).status
    ) or MagicMock(send=interaction.sent)
    if how == "schedule":
        e.status, e.starts_at = "scheduled", time.time() - 1
    for _ in range(2):  # the second time, voting is already open
        if how == "command":
            asyncio.run(bot.start.callback(interaction, e.id))
        else:
            asyncio.run(bot.BallotBot.auto_close.coro(interaction.client))

    assert e.is_open
    assert interaction.sent.await_count == int(mention)
    if mention:
        assert saved == ["open"]  # recorded before the message
        assert _pings(interaction.sent.await_args) == ONLY_THE_ROLE


def test_an_opening_that_is_not_saved_mentions_nobody(store, monkeypatch):
    e = _poll(store, manual_start=True, mention_role=True)
    monkeypatch.setattr(store, "save", AsyncMock(side_effect=OSError("disk full")))
    interaction = _caller()
    asyncio.run(bot.start.callback(interaction, e.id))
    assert e.status == "draft"
    interaction.sent.assert_not_awaited()


@pytest.mark.parametrize("mention", [True, False])
def test_the_reminder_mentions_the_role(store, mention):
    e = _poll(store, mention_role=mention)
    e.message_id, e.closes_at = 10**19, time.time() + 60
    interaction = _caller()
    asyncio.run(bot._send_reminder(interaction.client, e))
    text = interaction.sent.await_args.args[0]
    assert text.startswith("<@&5> ") is mention and "closes <t:" in text
    none = discord.AllowedMentions.none().to_dict()
    assert _pings(interaction.sent.await_args) == (ONLY_THE_ROLE if mention else none)


@pytest.mark.parametrize("allowed", [True, False])
def test_a_copy_mentions_the_role_only_if_the_person_could(store, allowed):
    e = _poll(store, mention_role=True)
    interaction = _caller(member=allowed)
    poll, _, missing = services.copy_poll(e)
    asyncio.run(bot._submit_options(interaction, "A\nB", poll=poll, missing=missing))
    assert store.elections[2].mention_role is allowed
    assert interaction.followup.send.await_count == int(not allowed)


def test_a_poll_without_a_role_mentions_nobody(store):
    e = asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Lunch", rule_key="plurality",
        candidates="A, B", mention_role=True,
    ))
    assert not e.mention_role


def test_discord_gets_a_number_of_choices(store):
    (label,) = [c for c in _open_form(_caller()).to_dict()["components"] if c["type"] == 18]
    assert label["component"]["max_values"] == len(label["component"]["options"]) == 2


def test_a_failed_private_note_does_not_silence_the_opening(store):
    interaction = _caller(app=False)
    interaction.followup.send.side_effect = discord.HTTPException(
        MagicMock(status=500, reason="Error"), "Unavailable"
    )
    with pytest.raises(discord.HTTPException):
        _submit(_open_form(interaction), interaction)
    interaction.sent.assert_awaited_once()


@pytest.mark.parametrize("how", ["cancelled", "deleted"])
def test_no_reminder_after_a_change_that_was_under_way(store, how):
    e = _poll(store, mention_role=True)
    e.closes_at, e.reminder_minutes = time.time() + 60, 5
    interaction = _caller()

    async def run():
        async with bot._close_locks.setdefault(e.id, asyncio.Lock()):
            loop = asyncio.create_task(bot.BallotBot.auto_close.coro(interaction.client))
            await asyncio.sleep(0.05)
            if how == "cancelled":
                services.cancel_election(e)
            else:
                del store.elections[e.id]
        await loop

    asyncio.run(run())
    interaction.sent.assert_not_awaited()


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("reminded", [True, False])
def test_a_second_reminder_needs_the_permission_to_mention(store, allowed, reminded):
    e = _poll(store, mention_role=True)
    e.closes_at, e.reminder_minutes = time.time() + 3600, 5
    e.reminded_for = e.closes_at if reminded else None
    interaction = _caller(member=allowed)
    asyncio.run(bot.edit.callback(interaction, e.id, reminder_minutes=6))
    assert e.mention_role is (allowed or not reminded)
    text = interaction.followup.send.await_args.args[0]
    assert ("won't mention the role" in text) is not e.mention_role


@pytest.mark.parametrize("removal", [{"reminder_minutes": 0}, {"duration_minutes": 0}])
def test_removing_the_reminder_first_does_not_get_around_that(store, removal):
    e = _poll(store, mention_role=True)
    e.closes_at, e.reminder_minutes = time.time() + 3600, 5
    e.reminded_for = e.closes_at
    asyncio.run(bot.edit.callback(_caller(member=False), e.id, **removal))
    asyncio.run(bot.edit.callback(
        _caller(member=False), e.id, duration_minutes=10, reminder_minutes=9
    ))
    assert e.reminder_minutes == 9 and services.reminder_is_due(e, e.closes_at - 60)
    assert not e.mention_role


@pytest.mark.parametrize("allowed", [True, False])
def test_the_permission_is_that_of_the_channel_of_the_poll(store, allowed):
    e = _poll(store, mention_role=True)
    e.closes_at, e.reminder_minutes = time.time() + 3600, 5
    e.reminded_for = e.closes_at
    interaction = _caller(member=not allowed)  # in the channel where the command is typed
    asked = []
    interaction.guild.get_channel_or_thread = lambda number: asked.append(number) or MagicMock(
        permissions_for=lambda _: discord.Permissions(mention_everyone=allowed)
    )
    asyncio.run(bot.edit.callback(interaction, e.id, reminder_minutes=6))
    assert e.mention_role is allowed and asked == [10]


@pytest.mark.parametrize("allowed", [True, False])
def test_a_poll_in_an_archived_thread(store, allowed):
    e = _poll(store, mention_role=True)
    e.closes_at, e.reminder_minutes = time.time() + 3600, 5
    e.reminded_for = e.closes_at
    interaction = _caller()
    thread = MagicMock(permissions_for=lambda _: discord.Permissions(mention_everyone=allowed))
    interaction.guild.get_channel_or_thread = lambda _: None
    interaction.guild.fetch_channel = AsyncMock(return_value=thread)
    asyncio.run(bot.edit.callback(interaction, e.id, reminder_minutes=6))
    assert e.mention_role is allowed
