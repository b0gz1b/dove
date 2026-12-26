"""Apps > Copy this poll (issue #211)."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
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


def _caller(user_id=300, **permissions):
    interaction = _interaction(user_id)
    granted = {
        "manage_guild": False, "manage_threads": False, "use_application_commands": True,
        "send_messages": True, "send_messages_in_threads": True,
    } | permissions
    interaction.permissions = SimpleNamespace(**granted)
    interaction.response.send_modal = AsyncMock()
    interaction.response.send_message.return_value = SimpleNamespace(message_id=600)
    return interaction


def _poll(store, *, message_id=500, **settings):
    settings = {"rule_key": "plurality", "option_lines": "Dune\nAlien"} | settings
    e = asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Films", **settings
    ))
    e.message_id = message_id
    asyncio.run(store.save(e))
    return e


def _copy(e, interaction=None, message_id=None):
    interaction = interaction or _caller()
    message = SimpleNamespace(id=message_id or e.message_id)
    asyncio.run(bot.copy_poll.callback(interaction, message))
    return interaction


def _form(interaction):
    interaction.response.send_message.assert_not_awaited()
    return interaction.response.send_modal.await_args.args[0]


def _reply(interaction):
    interaction.response.send_modal.assert_not_awaited()
    reply = interaction.response.send_message.await_args
    assert reply.kwargs["ephemeral"]
    return reply.args[0]


def _submit(form, *, title=None, options=None, interaction=None):
    interaction = interaction or _caller()
    form.title_field._value = form.title_field.default if title is None else title
    form.field._value = form.field.default if options is None else options
    asyncio.run(form.on_submit(interaction))
    return interaction


def _new(store, source):
    (e,) = [e for e in store.elections.values() if e is not source]
    return e


def _notes(interaction):
    if not interaction.followup.send.await_count:
        return ""
    return interaction.followup.send.await_args.args[0]


def test_every_setting_is_copied_and_nothing_else(store):
    source = _poll(
        store, rule_key="range", max_grade=5, duration_minutes=60, reminder_minutes=10,
        public_ballots=True, dummy=True, max_suggestions=3, eligible_role_id=5,
    )
    source.option_descriptions = {"Dune": "Sand"}
    source.ballots["100"] = [{"Dune": 5, "Alien": 1}]
    source.procurations = {"101": "100"}
    source.proxy_revocations = {"101": 1}
    source.proxy_declines = {"102": ["103"]}
    source.rules_version = 0
    services.close_election(source)

    form = _form(_copy(source))
    assert form.title == "Copy this poll"
    assert (form.title_field.default, form.field.default) == ("Films", "Dune\nAlien")
    submitted = _submit(form, title="March films")

    e = _new(store, source)
    assert (e.title, e.creator_id, e.channel_id, e.message_id) == ("March films", 300, 10, 600)
    assert (e.rule_key, e.ballot_kind, e.candidates) == ("range", "grades", ["Dune", "Alien"])
    assert e.options == {"max_grade": 5}
    assert services.copy_poll(e)[0]["duration_minutes"] == 60
    assert (e.reminder_minutes, e.eligible_role_id, e.max_suggestions) == (10, 5, 3)
    assert e.public_ballots and e.dummy and e.status == "open" and e.closes_at
    assert e.rules_version == v.CURRENT_RULES
    assert e.option_descriptions == {"Dune": "Sand"}
    assert not (e.ballots or e.procurations or e.proxy_revocations or e.proxy_declines)
    assert e.tie_break_seed not in (None, source.tie_break_seed)  # drawn for this poll
    assert (e.closed_at, e.starts_at) == (None, None)
    assert _notes(submitted) == ""
    assert Store(store.path).get(e.id).options == e.options


def test_the_duration_of_a_draft_is_kept_once_voting_opens(store):
    source = _poll(store, duration_minutes=60, manual_start=True)
    assert _submit(_form(_copy(source))) and _new(store, source).status == "draft"

    services.start_election(source, now=source.created_at + 5000)
    poll, _, missing = services.copy_poll(source)

    assert (poll["duration_minutes"], poll["manual_start"], missing) == (60, False, [])


def test_the_duration_survives_an_edited_closing_time(store):
    source = _poll(store, duration_minutes=60)

    services.edit_election(source, duration_minutes=500)
    assert services.copy_poll(source)[0]["duration_minutes"] == 60

    services.edit_election(source, duration_minutes=0)
    poll, _, missing = services.copy_poll(source)
    assert (poll["duration_minutes"], missing) == (None, [])


def test_the_start_time_is_not_copied(store):
    source = _poll(store, start_at="2999-01-01T00:00+00:00", duration_minutes=30)

    submitted = _submit(_form(_copy(source)))

    e = _new(store, source)
    assert (e.status, e.starts_at) == ("open", None)
    assert services.copy_poll(e)[0]["duration_minutes"] == 30
    assert "start time" in _notes(submitted)


@pytest.mark.parametrize(
    ("closes_after", "duration", "notes"),
    [(3600, 60, ""), (5000.5, None, "duration")],
)
def test_a_poll_saved_by_an_older_version(store, closes_after, duration, notes):
    source = _poll(store, duration_minutes=60, reminder_minutes=5)
    source.options = {}
    source.rules_version = 0
    source.max_suggestions = None
    source.closes_at = source.created_at + closes_after

    submitted = _submit(_form(_copy(source)))

    e = _new(store, source)
    assert services.copy_poll(e)[0]["duration_minutes"] == duration
    assert e.reminder_minutes == (5 if duration else None)
    assert notes in _notes(submitted)
    assert ("reminder" in _notes(submitted)) == (duration is None)


@pytest.mark.parametrize(
    ("rule", "settings"),
    [("kapproval", {"k": 2}), ("positional", {"points": "5,3"}), ("majority_judgment", {})],
)
def test_settings_of_methods(store, rule, settings):
    source = _poll(store, rule_key=rule, option_lines="A1\nB1\nC1", **settings)

    _submit(_form(_copy(source)), options="A1\nB1\nC1\nD1")

    e = _new(store, source)
    expected = dict(source.options)
    if rule == "positional":
        expected["points"] = [5, 3, 0, 0]
    assert e.options == expected


@pytest.mark.parametrize("opened", [False, True])
def test_a_poll_that_collected_options(store, opened):
    source = _poll(
        store, rule_key="positional", option_lines="Mine", open_submissions=True,
        points="3,1", duration_minutes=60,
    )
    proposal = services.suggest_option(source, "100", "Theirs", "Their words")
    services.suggest_option(source, "101", "Waiting")
    if opened:
        source.candidates.append(proposal.name)
        source.option_submitters[proposal.name] = "100"
        source.option_descriptions[proposal.name] = "Their words"
        proposal.review_status = "approved"
        source.pending_options = []
        services.start_election(source)

    form = _form(_copy(source))
    assert form.field.default == "Mine" and not form.field.required
    _submit(form)

    e = _new(store, source)
    assert e.status == "submitting" and e.candidates == ["Mine"]
    assert e.options["duration_minutes"] == 60
    if not opened:
        assert e.options == source.options
    assert not (e.option_submissions or e.pending_options or e.option_submitters)
    assert e.option_descriptions == {}


def test_a_collecting_copy_can_start_without_options(store):
    source = _poll(store, option_lines=None, open_submissions=True)

    _submit(_form(_copy(source)), options="")

    assert _new(store, source).candidates == []


def test_a_message_that_is_not_a_poll(store):
    source = _poll(store)

    assert "isn't a poll" in _reply(_copy(source, message_id=1))


def test_a_poll_that_the_person_cannot_see(store, monkeypatch):
    source = _poll(store)
    monkeypatch.setattr(bot, "_can_see", AsyncMock(return_value=False))

    assert "isn't a poll" in _reply(_copy(source))


@pytest.mark.parametrize("missing", ["use_application_commands", "send_messages"])
def test_the_right_to_create_is_checked_twice(store, missing):
    source = _poll(store)
    denied = {missing: False}

    assert "can't create polls" in _reply(_copy(source, _caller(**denied)))

    form = _form(_copy(source))
    submitted = _submit(form, interaction=_caller(**denied))
    assert "can't create polls" in submitted.response.send_message.await_args.kwargs["content"]
    assert list(store.elections) == [source.id]


def test_a_locked_thread_refuses(store):
    source = _poll(store)
    interaction = _caller()
    interaction.channel = discord.Thread.__new__(discord.Thread)
    interaction.channel.locked = True

    assert "can't create polls" in _reply(_copy(source, interaction))


def test_a_role_that_no_longer_exists(store):
    source = _poll(store, eligible_role_id=5)
    gone = _caller()
    gone.guild.get_role = lambda _: None

    assert "no longer exists" in _reply(_copy(source, gone))

    form = _form(_copy(source))
    submitted = _submit(form, interaction=gone_later(gone))
    assert "isn't open to everyone" in submitted.response.send_message.await_args.kwargs["content"]
    assert list(store.elections) == [source.id]


def gone_later(interaction):
    interaction.response.send_message.reset_mock()
    return interaction


def test_refused_options_can_be_edited_and_keep_the_title(store):
    source = _poll(store)
    submitted = _submit(_form(_copy(source)), title="Again", options="Solo")
    view = submitted.response.send_message.await_args.kwargs["view"]
    click = _caller()

    async def press():
        await view.children[0].callback(click)

    asyncio.run(press())
    form = click.response.send_modal.await_args.args[0]
    assert (form.title_field.default, form.field.default) == ("Again", "Solo")
    _submit(form, options="Solo\nDuo")

    assert _new(store, source).title == "Again"


def test_copy_in_french(store):
    source = _poll(store)
    asyncio.run(store.set_guild_setting(1, "language", "fr"))

    form = _form(_copy(source))

    assert (form.title, form.title_field.label) == ("Copier ce sondage", "Titre")
    assert json.dumps(form.to_dict())


@pytest.mark.parametrize("settings, expected", [
    ({"manual_start": True}, (False, True)),
    ({"start_at": "2100-01-01 10:00 +00:00"}, (False, True)),
    ({"open_submissions": True}, (True, False)),
    ({}, (False, False)),
])
def test_a_copy_of_a_cancelled_poll_opens_only_if_it_had(store, settings, expected):
    source = _poll(store, **settings)
    source.status = "cancelled"
    copied = services.copy_poll(source)[0]
    assert (copied["open_submissions"], copied["manual_start"]) == expected
