"""Voting stops at the closing time, and results are posted exactly once."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from test_election_features import _interaction

import bot
import counting
import services
import voting
from store import Store

DAY = 86400


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", MagicMock())
    for name in ("_close_locks", "_publish_retry_at"):
        monkeypatch.setattr(bot, name, {})
    monkeypatch.setattr(counting, "_count_locks", {})
    return store


def _poll(store, **fields):
    election = asyncio.run(
        services.create_election(
            store,
            guild_id=1,
            channel_id=10,
            creator_id=99,
            title="Lunch",
            rule_key="plurality",
            candidates="A, B",
            duration_minutes=60,
        )
    )
    for name, value in fields.items():
        setattr(election, name, value)
    asyncio.run(store.save(election))
    return election


def _overdue(store, **fields):
    """A poll whose closing time has passed, but that the loop hasn't closed yet."""
    return _poll(store, closes_at=time.time() - 1, **fields)


def _reply(interaction):
    call = interaction.response.send_message.await_args or interaction.followup.send.await_args
    return call.args[0]


# ---- after the closing time


@pytest.mark.parametrize("owner", [None, "7"])
def test_ballot_after_the_closing_time_is_refused(store, owner):
    election = _overdue(store, procurations={"7": "5"} if owner else {})
    interaction = _interaction(5)
    assert not asyncio.run(bot._save_ballot(interaction, election, "A", owner))
    assert _reply(interaction) == "This poll is closed."
    assert election.is_open and not election.ballots and not election.proxy_ballots


def test_vote_button_after_the_closing_time_says_that_the_poll_is_closed(store):
    election, interaction = _overdue(store), _interaction(5)
    asyncio.run(bot.VoteButton(election.id).callback(interaction))
    assert _reply(interaction) == "This poll is closed."


def test_closing_time_that_passes_during_the_checks_refuses_a_proxy_ballot(store, monkeypatch):
    election = _poll(store, procurations={"7": "5"})

    async def slow_check(*_):
        election.closes_at = time.time() - 1

    monkeypatch.setattr(bot, "_proxy_giver_refusal", slow_check)
    assert not asyncio.run(bot._save_ballot(_interaction(5), election, "A", "7"))
    assert not election.proxy_ballots


@pytest.mark.parametrize("change", ["give", "revoke", "decline"])
def test_proxies_cannot_change_after_the_closing_time(store, change):
    before = {} if change == "give" else {"5": "6"}
    election = _overdue(store, procurations=dict(before))
    with pytest.raises(voting.BallotError, match="This poll is closed."):
        if change == "give":
            services.give_proxy(election, "5", "6", max_received=None, max_revocations=None)
        elif change == "revoke":
            services.revoke_proxy(election, "5")
        else:
            services.decline_proxy(election, "6", "5")
    assert election.procurations == before


def test_poll_cannot_be_extended_after_the_closing_time(store):
    election, interaction = _overdue(store), _interaction(99)
    closes_at = election.closes_at
    asyncio.run(bot.edit.callback(interaction, election.id, duration_minutes=60))
    assert _reply(interaction) == "This poll is closed." and election.closes_at == closes_at


def test_description_cannot_change_after_the_closing_time(store):
    election, interaction = _overdue(store), _interaction(99)
    asyncio.run(bot.describe_option.callback(interaction, election.id, 1, "Details"))
    assert "once the poll is closed" in _reply(interaction) and not election.option_descriptions


def test_scheduled_poll_gets_its_whole_duration_when_the_loop_is_late(store, monkeypatch):
    first = _poll(store, status="scheduled", closes_at=None, starts_at=time.time() - 1)
    second = _poll(store, status="scheduled", closes_at=None, starts_at=time.time() - 1)
    for election in (first, second):
        election.options["duration_minutes"] = 1
    clock = SimpleNamespace(now=time.time())
    monkeypatch.setattr(bot, "time", SimpleNamespace(time=lambda: clock.now))
    monkeypatch.setattr(services.time, "time", lambda: clock.now)

    async def slow_refresh(*_):
        clock.now += 90  # Discord is slow

    monkeypatch.setattr(bot, "_refresh_poll_message", slow_refresh)
    asyncio.run(bot.BallotBot.auto_close.coro(MagicMock()))
    assert second.is_open and second.closes_at == first.closes_at + 90


def test_voting_goes_on_before_the_closing_time_or_without_one(store):
    for closes_at in (None, time.time() + 60):
        election = _poll(store, closes_at=closes_at)
        assert asyncio.run(bot._save_ballot(_interaction(5), election, "A"))


# ---- publishing results


class Channel:
    def __init__(self, on_send=None):
        self.sent, self.nonces, self.on_send = [], [], on_send
        self.client = MagicMock()
        self.client.get_channel.return_value = self
        self.get_partial_message = MagicMock(return_value=MagicMock(edit=AsyncMock()))

    async def send(self, *, embed, nonce):
        self.nonces.append(nonce)
        if self.on_send:
            await self.on_send()
        self.sent.append(embed.title)


@pytest.fixture
def three_pages(monkeypatch):
    pages = [discord.Embed(title=str(number)) for number in range(3)]
    monkeypatch.setattr(bot, "_result_pages", lambda *_: pages)


class Killed(BaseException):
    pass


def test_pages_already_posted_are_not_posted_again_after_a_kill(store, monkeypatch, three_pages):
    election = _poll(store, message_id=123)
    channel = Channel()

    async def killed_at_the_third_page():
        if len(channel.sent) == 2:
            raise Killed

    channel.on_send = killed_at_the_third_page
    with pytest.raises(Killed):
        asyncio.run(bot.close_election(channel.client, election))
    assert channel.sent == ["0", "1"]

    monkeypatch.setattr(bot, "store", Store(store.path))
    restarted = Channel()
    asyncio.run(bot.BallotBot.auto_close.coro(restarted.client))
    assert restarted.sent == ["2"]
    # Discord drops the page if the first attempt had arrived after all.
    assert len(set(channel.nonces)) == 3 and restarted.nonces == channel.nonces[-1:]
    assert all(len(nonce) <= 25 for nonce in channel.nonces)
    assert Store(store.path).unpublished_elections() == []


def test_nothing_is_posted_for_a_poll_deleted_during_the_count(store, monkeypatch, three_pages):
    election, channel = _poll(store, message_id=123), Channel()
    count = bot.count_closed

    async def deleted_meanwhile(e):
        outcome = await count(e)
        await bot._delete_elections(e)
        return outcome

    monkeypatch.setattr(bot, "count_closed", deleted_meanwhile)
    asyncio.run(bot.close_election(channel.client, election))
    assert channel.sent == [] and Store(store.path).elections == {}


def test_deletion_waits_for_the_results_being_posted(store, three_pages):
    election = _poll(store, message_id=123)
    order = []

    async def run():
        async def delete_during_the_first_page():
            if not order:
                order.append(asyncio.create_task(bot._delete_elections(election)))
            for _ in range(5):
                await asyncio.sleep(0)
            assert store.get(election.id) is election

        channel = Channel(delete_during_the_first_page)
        await bot.close_election(channel.client, election)
        await order[0]
        return channel.sent

    assert asyncio.run(run()) == ["0", "1", "2"]
    assert store.elections == Store(store.path).elections == {}


@pytest.mark.parametrize("works", [True, False])
def test_results_are_tried_once_when_the_bot_returns_days_later(store, monkeypatch, works):
    election = _poll(store, message_id=123)
    services.close_election(election)
    election.closed_at = time.time() - 2 * DAY
    asyncio.run(store.save(election))
    attempts = []

    async def send():
        attempts.append(1)
        if not works:
            raise discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "No access")

    channel = Channel(send)
    now = time.time()
    for hours in (0, 2, 4):
        monkeypatch.setattr(bot, "time", SimpleNamespace(time=lambda: now + hours * 3600))
        asyncio.run(bot.BallotBot.auto_close.coro(channel.client))
    assert len(attempts) == 1 and store.unpublished_elections() == []
    assert len(channel.sent) == works


def test_retry_does_not_post_results_that_are_already_out(store):
    election, channel = _poll(store, message_id=123), Channel()
    asyncio.run(bot.close_election(channel.client, election))
    asyncio.run(bot._retry_results(channel.client, election))
    assert len(channel.sent) == 1
