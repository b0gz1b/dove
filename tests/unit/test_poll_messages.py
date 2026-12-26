"""A poll always ends up with an up-to-date message, whatever fails in between."""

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


class Discord:
    """One poll message, and the errors that its next updates get."""

    def __init__(self):
        self.shown, self.errors = [], []
        self.channel = MagicMock(send=AsyncMock())
        self.channel.get_partial_message = MagicMock(
            return_value=SimpleNamespace(edit=self._edit, delete=AsyncMock())
        )
        self.client = MagicMock()
        self.client.get_channel.return_value = self.channel

    async def _edit(self, *, embed, view):
        await asyncio.sleep(0)
        if self.errors:
            raise self.errors.pop(0)
        self.shown.append((str(embed.to_dict()), view))

    def can_vote(self):
        view = self.shown[-1][1]
        return any(isinstance(item, bot.VoteButton) for item in view.children)


def _error(kind=discord.HTTPException, status=500):
    return kind(MagicMock(status=status, reason="Error"), "Discord is unavailable")


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    for name in ("_close_locks", "_refresh_tasks", "_outdated_messages"):
        monkeypatch.setattr(bot, name, {})
    monkeypatch.setattr(bot, "_refresh_again", set())
    real_sleep = asyncio.sleep
    monkeypatch.setattr(bot.asyncio, "sleep", lambda _: real_sleep(0))
    return store


def _poll(store, **options):
    fields = {"guild_id": 1, "channel_id": 10, "creator_id": 99, "title": "Lunch"}
    election = asyncio.run(
        services.create_election(
            store, **fields, rule_key="plurality", candidates="A, B", **options
        )
    )
    election.message_id = 123
    asyncio.run(store.save(election))
    return election


def _scheduled(store):
    election = _poll(store, manual_start=True, duration_minutes=60)
    election.status, election.starts_at = "scheduled", time.time() - 1
    asyncio.run(store.save(election))
    return election


def _fail_next_save(monkeypatch, store):
    write, failures = store._write_snapshot, [OSError("disk full")]

    def flaky(*args):
        if failures:
            raise failures.pop()
        write(*args)

    monkeypatch.setattr(store, "_write_snapshot", flaky)


def _pass(client):
    """Run the loop once, and the updates that it starts."""

    async def run():
        await bot.BallotBot.auto_close.coro(client)
        await asyncio.gather(*bot._refresh_tasks.values())

    asyncio.run(run())


def _later(monkeypatch, seconds):
    now = time.time() + seconds
    monkeypatch.setattr(bot, "time", SimpleNamespace(time=lambda: now))


def test_vote_button_appears_later_when_discord_fails_at_the_opening(store, monkeypatch):
    election, dc = _scheduled(store), Discord()
    dc.errors = [_error(), _error()]

    _pass(dc.client)
    assert election.is_open and not dc.shown
    _later(monkeypatch, 25)
    _pass(dc.client)
    assert not dc.shown
    _later(monkeypatch, 50)  # the second wait is longer
    _pass(dc.client)
    assert not dc.shown
    _later(monkeypatch, 70)
    _pass(dc.client)
    assert dc.can_vote() and bot._outdated_messages == {}

    _later(monkeypatch, 1000)
    _pass(dc.client)
    assert len(dc.shown) == 1


def test_update_is_not_tried_again_once_the_message_is_deleted(store):
    _scheduled(store)
    dc = Discord()
    dc.errors = [_error(discord.NotFound, 404)]
    _pass(dc.client)
    assert bot._outdated_messages == {}


def test_scheduled_opening_that_cannot_be_saved_is_tried_again(store, monkeypatch):
    election, dc = _scheduled(store), Discord()
    _fail_next_save(monkeypatch, store)

    monkeypatch.setattr(bot.store, "save_unsaved", AsyncMock())
    _pass(dc.client)
    assert election.status == "scheduled" and election.starts_at and election.closes_at is None
    assert election.options["duration_minutes"] == 60 and not dc.can_vote()

    _pass(dc.client)
    assert election.is_open and election.closes_at and dc.can_vote()
    assert Store(store.path).get(election.id).status == "open"


def test_manual_opening_that_cannot_be_saved_is_undone(store, monkeypatch):
    election, dc = _poll(store, manual_start=True), Discord()
    _fail_next_save(monkeypatch, store)
    monkeypatch.setattr(bot, "schedule_refresh", MagicMock())

    interaction = _interaction(99, dc.channel)
    asyncio.run(bot.start.callback(interaction, election.id))
    assert "couldn't be opened" in interaction.followup.send.await_args.args[0]
    assert election.status == "draft" and not dc.shown

    interaction = _interaction(99, dc.channel)
    asyncio.run(bot.start.callback(interaction, election.id))
    assert interaction.followup.send.await_args.args[0] == "Voting is open."
    assert dc.can_vote()


def test_polls_are_updated_once_after_a_restart(store):
    # The bot may have been killed after saving a change, before updating the message.
    polls = {
        "open": _poll(store),
        "draft": _poll(store, manual_start=True),
        "cancelled": _poll(store),
        "cancelled long ago": _poll(store),
    }
    services.cancel_election(polls["cancelled"])
    services.cancel_election(polls["cancelled long ago"])
    polls["cancelled long ago"].closed_at -= 2 * 86400
    bot._mark_messages_outdated()
    assert set(bot._outdated_messages) == {
        polls[name].id for name in ("open", "draft", "cancelled")
    }
    dc = Discord()
    _pass(dc.client)
    _pass(dc.client)
    assert len(dc.shown) == 3 and bot._outdated_messages == {}


def test_older_update_cannot_land_after_a_newer_one(store):
    election, dc = _poll(store), Discord()
    edit, released = dc._edit, asyncio.Event()

    async def slow_first(**shown):
        dc.channel.get_partial_message.return_value.edit = edit
        await released.wait()  # discord.py is trying again after an error
        await edit(**shown)

    async def run():
        dc.channel.get_partial_message.return_value.edit = slow_first
        older = asyncio.create_task(bot._refresh_poll_message(dc.client, election))
        while dc.channel.get_partial_message.return_value.edit is not edit:
            await asyncio.sleep(0)
        services.cancel_election(election)
        newer = asyncio.create_task(bot._refresh_poll_message(dc.client, election))
        for _ in range(5):
            await asyncio.sleep(0)
        released.set()
        await asyncio.gather(older, newer)

    asyncio.run(run())
    assert len(dc.shown) == 2 and dc.shown[-1][1] is None


def test_votes_during_an_outage_do_not_lengthen_the_wait(store):
    election, dc = _poll(store), Discord()
    dc.errors = [_error() for _ in range(9)]

    async def run():
        for _ in range(9):
            await bot._refresh_poll_message(dc.client, election)

    asyncio.run(run())
    failures, retry_at = bot._outdated_messages[election.id]
    assert failures == 1 and retry_at <= time.time() + 20


def test_edit_during_an_opening_that_is_undone_is_kept(store, monkeypatch):
    election, dc = _poll(store, manual_start=True), Discord()
    _fail_next_save(monkeypatch, store)
    monkeypatch.setattr(bot, "schedule_refresh", MagicMock())

    async def run():
        await asyncio.gather(
            bot.start.callback(_interaction(99, dc.channel), election.id),
            bot.edit.callback(_interaction(99, dc.channel), election.id, duration_minutes=30),
        )

    asyncio.run(run())
    saved = Store(store.path).get(election.id)
    assert saved.status == "draft" and saved.options["duration_minutes"] == 30


def test_ballot_cast_during_an_update_gets_its_own_update(store):
    election, dc = _poll(store), Discord()

    async def run():
        partial = dc.channel.get_partial_message.side_effect
        edit = dc._edit

        async def vote_meanwhile(**shown):
            if not election.ballots.get("2"):
                election.ballots["2"] = "B"
                bot.schedule_refresh(dc.client, election)
            await edit(**shown)

        assert partial is None
        dc.channel.get_partial_message.return_value.edit = vote_meanwhile
        election.ballots["1"] = "A"
        bot.schedule_refresh(dc.client, election)
        await asyncio.gather(*bot._refresh_tasks.values())

    asyncio.run(run())
    assert ["Ballots: 1" in dc.shown[0][0], "Ballots: 2" in dc.shown[-1][0]] == [True, True]
    assert len(dc.shown) == 2 and bot._refresh_tasks == {}


def _create(store, interaction):
    return bot.create.callback(
        interaction, "Lunch", SimpleNamespace(value="plurality"), candidates="A, B"
    )


def test_no_poll_remains_when_the_answer_to_create_fails(store):
    interaction = _interaction(99)
    interaction.response.send_message.side_effect = _error()
    interaction.original_response = AsyncMock(side_effect=_error(discord.NotFound, 404))
    with pytest.raises(discord.HTTPException):
        asyncio.run(_create(store, interaction))
    assert store.elections == Store(store.path).elections == {}


def test_posted_poll_is_kept_when_only_the_confirmation_is_lost(store):
    interaction = _interaction(99)
    interaction.app_permissions = discord.Permissions.all()
    interaction.response.send_message.side_effect = _error()
    interaction.original_response = AsyncMock(return_value=SimpleNamespace(id=5))
    asyncio.run(_create(store, interaction))
    assert [e.message_id for e in Store(store.path).elections.values()] == [5]


def test_no_poll_remains_when_it_cannot_be_saved(store, monkeypatch):
    _fail_next_save(monkeypatch, store)
    interaction = _interaction(99)
    with pytest.raises(OSError):
        asyncio.run(_create(store, interaction))
    _pass(Discord().client)
    interaction.response.send_message.assert_not_awaited()
    assert store.elections == Store(store.path).elections == {}


def test_created_poll_remembers_its_message_without_another_request(store):
    interaction = _interaction(99)
    interaction.app_permissions = discord.Permissions.all()
    interaction.response.send_message.return_value = SimpleNamespace(message_id=5)
    interaction.original_response = AsyncMock(side_effect=_error())
    asyncio.run(_create(store, interaction))
    assert [e.message_id for e in Store(store.path).elections.values()] == [5]
