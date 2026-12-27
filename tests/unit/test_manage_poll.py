"""Managing a poll on the website (#231): the pages, then what the bot does."""

import asyncio
import re
import time
from unittest.mock import AsyncMock

import discord
import pytest
from test_dashboard import CREATOR, HIDDEN, ME, ROLE, _error, _own_locks, _poll
from test_new_poll import POLLS, _run, _server
from test_poll_page import _text
from test_post_poll import CHANNEL, GUILD, MAY_RUN, MEMBER, P, _channel, _client, _person
from test_post_poll import _server as _real_server
from test_post_poll import store as store  # a fixture

import bot
import services
import voting as v
from store import Store

__all__ = ["_own_locks"]  # a fixture that applies by itself

PAGE = "/servers/1/polls/1"
STATES = {"open": ["close", "cancel"], "scheduled": ["start", "cancel"], "draft": ["start", "cancel"],
          "submitting": ["start", "cancel"], "closed": [], "cancelled": []}


def _manages(site, answer=None):
    """Note what the bot is asked. `answer` replaces its action."""
    asked = []

    async def manage(guild_id, user_id, election_id, action, **values):
        asked.append((guild_id, user_id, election_id, action))
        if answer:
            await answer(site.store.get(election_id))

    site.manage = manage
    return asked


# ---- the pages --------------------------------------------------------------
@pytest.mark.parametrize("manager, creator, status", [
    (True, CREATOR, 200), (False, ME, 200), (False, CREATOR, 403),
])
@pytest.mark.parametrize("state", STATES)
def test_only_organisers_get_the_actions_that_apply(tmp_path, manager, creator, status, state):
    async def scenario(site):
        asked = _manages(site)
        await _poll(site.store, "Next book", channel=POLLS, creator_id=creator, status=state)
        page = await site.get(PAGE)
        for action in ("start", "close", "cancel"):
            possible = action in STATES[state]
            assert (f'href="{PAGE}/{action}"' in page) is (possible and status == 200), action
            if status == 403:
                await site.get(f"{PAGE}/{action}", 403)
                await site.send(f"{PAGE}/{action}", 403)
            elif possible:
                assert "Next book" in await site.get(f"{PAGE}/{action}")
            else:
                assert await site.get(f"{PAGE}/{action}", 303) == PAGE
                assert await site.send(f"{PAGE}/{action}") == PAGE
        assert asked == []  # looking at a confirmation does nothing

    _run(tmp_path, scenario, _server(manager=manager))


def test_a_hidden_poll_cannot_be_managed(tmp_path):
    async def scenario(site):
        asked = _manages(site)
        await _poll(site.store, "Hidden", channel=HIDDEN, creator_id=ME)
        missing = await site.get("/servers/1/polls/999/close", 404)
        assert await site.get(f"{PAGE}/close", 404) == missing
        assert await site.send(f"{PAGE}/close", 404) == missing
        await site.get(f"{PAGE}/explode", 404)
        assert asked == []

    _run(tmp_path, scenario, _server(manager=True))


@pytest.mark.parametrize("action", ["start", "close", "cancel"])
def test_a_confirmed_action_is_done_then_shown(tmp_path, action):
    async def scenario(site):
        asked = _manages(site)
        await _poll(site.store, "Next book", channel=POLLS, creator_id=ME,
                    status="draft" if action == "start" else "open")
        for sent in ({"origin": "https://evil.example"}, {"token": "wrong"}):
            await site.send(f"{PAGE}/{action}", 403, **sent)
        assert asked == []
        assert await site.send(f"{PAGE}/{action}") == PAGE
        assert asked == [(1, ME, 1, action)]

    _run(tmp_path, scenario)


def test_what_each_confirmation_says(tmp_path):
    async def scenario(site):
        soon = time.time() + 7200
        await _poll(site.store, "One", channel=POLLS, creator_id=ME, ballots={"1": "Dune"}, quorum=3,
                    closes_at=soon)
        await _poll(site.store, "Two", channel=POLLS, creator_id=ME, status="scheduled", starts_at=soon,
                    options={"duration_minutes": 60}, eligible_role_id=ROLE, mention_role=True)
        await _poll(site.store, "Three", channel=404, creator_id=ME, status="draft")

        close = _text(await site.get(f"{PAGE}/close"))
        assert "Close this poll with 1 ballot?" in close and "instead of" in close
        assert "3 ballots were needed" in close and "posted in #polls" in close and "can't be undone" in close
        cancel = _text(await site.get(f"{PAGE}/cancel"))
        assert "never counted" in cancel and "close the poll instead" in cancel
        start = _text(await site.get("/servers/1/polls/2/start"))
        assert "instead of" in start and "It closes:" in start and "mentions the role Readers in #polls" in start
        assert "Voting never opens." in _text(await site.get("/servers/1/polls/2/cancel"))
        # Its channel was deleted.
        start = _text(await site.get("/servers/1/polls/3/start"))
        assert "no closing time" in start and "mentions" not in start
        assert "message in Discord" in _text(await site.get("/servers/1/polls/3/cancel"))

    _run(tmp_path, scenario)


@pytest.mark.parametrize("fields, problem", [
    ({"candidates": ["Dune"], "status": "submitting"}, "at least two options"),
    ({"date_options": {"zone": "UTC", "times": {"Dune": 5}}, "status": "draft"}, "before the first date"),
])
def test_a_poll_that_is_not_ready_has_no_button_to_start_it(tmp_path, fields, problem):
    async def scenario(site):
        await _poll(site.store, "Next book", channel=POLLS, creator_id=ME, **fields)
        page = await site.get(f"{PAGE}/start")
        assert problem in page and not re.search("<button[^>]*>Open voting", page)

    _run(tmp_path, scenario)


def test_a_refusal_is_shown_and_nothing_is_done(tmp_path):
    async def refuse(e):
        raise v.BallotError("The poll couldn't be closed, so it is still open. Please try again.")

    async def scenario(site):
        _manages(site, refuse)
        await _poll(site.store, "Next book", channel=POLLS, creator_id=ME)
        page = await site.send(f"{PAGE}/close", 422)
        assert "it is still open" in page and "Close and count</button>" in page
        assert "reste donc ouvert" in await site.send(f"{PAGE}/close?lang=fr", 422)

    _run(tmp_path, scenario)


def test_a_poll_that_someone_else_closed_first(tmp_path):
    async def closed_already(e):
        services.close_election(e)
        raise v.BallotError("This poll is closed.")

    async def scenario(site):
        _manages(site, closed_already)
        await _poll(site.store, "Next book", channel=POLLS, creator_id=ME)
        assert await site.send(f"{PAGE}/cancel") == PAGE

    _run(tmp_path, scenario)


def test_a_slow_action_goes_on(tmp_path, monkeypatch):
    monkeypatch.setattr("new_poll.POST_TIMEOUT", 0.02)
    finished = []

    async def slow(e):
        await asyncio.sleep(0.1)
        finished.append(e.id)

    async def scenario(site):
        _manages(site, slow)
        await _poll(site.store, "Next book", channel=POLLS, creator_id=ME)
        assert await site.send(f"{PAGE}/close") == PAGE
        assert finished == []
        await asyncio.sleep(0.15)
        assert finished == [1]

    _run(tmp_path, scenario)


# ---- the bot ----------------------------------------------------------------
def _setup(**fields):
    """Return a real server's channel, and a poll of this member in it."""
    channel = _channel(_real_server())
    channel.get_partial_message = lambda number: AsyncMock()
    channel.guild.fetch_member = AsyncMock(return_value=_person(channel.guild, MEMBER))
    e = asyncio.run(_poll(bot.store, "Drinks", guild=GUILD, channel=CHANNEL,
                          **{"creator_id": MEMBER} | fields))
    return channel, e


def _manage(channel, e, action, number=None):
    return asyncio.run(bot.manage_from_website(
        _client(channel), GUILD, MEMBER, number or e.id, action))


@pytest.mark.parametrize("action, before, after", [
    ("start", "draft", "open"), ("close", "open", "closed"),
    ("cancel", "open", "cancelled"), ("cancel", "draft", "cancelled"),
])
def test_the_bot_changes_the_poll(store, monkeypatch, action, before, after):
    monkeypatch.setattr(bot, "_announce_results", AsyncMock())
    channel, e = _setup(status=before)

    _manage(channel, e, action)

    assert e.status == Store(store.path).get(e.id).status == after
    assert bot._announce_results.await_count == (action == "close")
    if action != "close":
        with pytest.raises(v.BallotError):
            _manage(channel, e, action)


@pytest.mark.parametrize("problem, reason", [
    ({"creator_id": 5}, "Only the poll creator"),
    ({"channel": 404}, "couldn't check"),
])
def test_the_bot_checks_rights_again(store, problem, reason):
    channel, e = _setup()
    e.creator_id = problem.get("creator_id", MEMBER)
    e.channel_id = problem.get("channel", CHANNEL)
    channel.guild.fetch_channel = AsyncMock(side_effect=OSError)

    with pytest.raises(v.BallotError, match=reason):
        _manage(channel, e, "close")
    assert e.is_open


def test_the_bot_hides_what_is_hidden(store):
    channel, e = _setup()
    denied = _channel(channel.guild, denied=P(view_channel=True))
    for number in (e.id, 999):
        with pytest.raises(v.BallotError, match="Poll not found"):
            _manage(denied, e, "close", number)
    assert e.is_open and MAY_RUN.view_channel


def test_someone_who_left_manages_nothing(store):
    channel, e = _setup()
    channel.guild.fetch_member.side_effect = _error(discord.NotFound, 10007)

    with pytest.raises(v.BallotError, match="no longer in this server"):
        _manage(channel, e, "cancel")
    assert e.is_open


@pytest.mark.parametrize("action, before", [("start", "draft"), ("close", "open"), ("cancel", "open")])
def test_nothing_changes_if_it_cannot_be_saved(store, monkeypatch, action, before):
    channel, e = _setup(status=before)
    monkeypatch.setattr(store, "save", AsyncMock(side_effect=OSError("disk full")))
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    with pytest.raises(v.BallotError, match="Please try again"):
        _manage(channel, e, action)
    assert e.status == before
