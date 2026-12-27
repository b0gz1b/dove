"""The lists of servers and polls of the web dashboard, with an imitation of Discord's servers."""

import asyncio
import functools
import gc
import html
import re
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from aiohttp import CookieJar
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

import access
import dashboard
import sign_in
import web
from store import Store

ME, CREATOR, ROLE = 7, 3, 50
GENERAL, HIDDEN = 100, 101
SITE = web.Settings("http://localhost:8080")


@pytest.fixture(autouse=True)
def _own_locks(monkeypatch):
    # A lock that was waited for belongs to one event loop, and each test runs its own.
    monkeypatch.setattr(dashboard.counting, "_count_locks", {})
    monkeypatch.setattr(dashboard.counting, "_running", None)


def _error(kind, code):
    return kind(MagicMock(status=404, reason=""), {"code": code, "message": ""})


def _channel(number, kind=discord.TextChannel, *, private=False, role=None, **permissions):
    """`role`: only the people who have it see the channel. Old messages can be read by default."""
    allowed = {"read_message_history": True} | (permissions or {"view_channel": True})
    channel = MagicMock(spec=kind, id=number)
    channel.permissions_for.side_effect = lambda member: discord.Permissions(
        **allowed if role is None or role in [r.id for r in member.roles] else {}
    )
    if kind is discord.Thread:
        channel.is_private.return_value = private
        channel.fetch_member = AsyncMock()
    return channel


def _guild(number=1, name="Book Club", *channels, roles=(), manager=False):
    guild = MagicMock(id=number, unavailable=False)
    guild.name = name
    guild.cached = {
        channel.id: channel
        for channel in (*channels, _channel(GENERAL), _channel(HIDDEN, view_channel=False))
    }
    guild.get_channel_or_thread.side_effect = guild.cached.get
    guild.fetch_channel = AsyncMock(side_effect=_error(discord.NotFound, 10003))
    guild.member = SimpleNamespace(
        id=ME, roles=[SimpleNamespace(id=role) for role in roles],
        guild_permissions=discord.Permissions(manage_guild=manager),
        pending=False, is_timed_out=lambda: False, flags=discord.MemberFlags(),
    )
    guild.fetch_member = AsyncMock(side_effect=lambda number: guild.member)
    return guild


async def _poll(store, title, *, status="open", channel=GENERAL, guild=1, ballots=None, **fields):
    settings = {
        "creator_id": CREATOR, "rule_key": "plurality", "ballot_kind": "single",
        "candidates": ["Dune", "Emma"], "message_id": 900,
    }
    if status in ("closed", "cancelled"):
        settings["closed_at"] = time.time() - 60
    return await store.create(
        guild_id=guild, channel_id=channel, title=title, status=status, ballots=ballots or {},
        **(settings | fields),
    )


def _run(tmp_path, scenario, *guilds, signed_in=True, member_of=None):
    """Run a scenario with a website whose visitor is signed in."""
    async def run():
        store = Store(str(tmp_path / "polls.db"))
        known = {guild.id: guild for guild in guilds}
        app = web.make_app(SITE, web.BotFacts(lambda: 99, lambda: set(known), known.get, lambda: store))
        async with TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True)) as client:
            if signed_in:
                account = sign_in.Account(ME, "Milo", "en", frozenset(member_of or known))
                client.session.cookie_jar.update_cookies(
                    {"session": app[web._SESSIONS].open(account, "en")}
                )

            async def page(path="/servers/1", status=200):
                response = await client.get(path, allow_redirects=False)
                assert response.status == status, path
                return html.unescape(await response.text())

            await scenario(SimpleNamespace(store=store, app=app, client=client, page=page))

    asyncio.run(run())


def _titles(page):
    return re.findall(r"^<strong>(.*)</strong>$", page.partition("<main>")[2].partition("<form")[0].partition("</main>")[0], re.M)


# ---- who sees what ----------------------------------------------------------
@pytest.mark.parametrize("channel, seen", [
    (_channel(200), True),
    (_channel(200, view_channel=False), False),
    (_channel(200, role=ROLE), False),
    (_channel(200, discord.VoiceChannel, view_channel=True), False),
    (_channel(200, discord.VoiceChannel, view_channel=True, connect=True), True),
    (_channel(200, discord.StageChannel, view_channel=True), False),
    (_channel(200, discord.Thread), True),
    (_channel(200, discord.Thread, view_channel=False), False),
])
@pytest.mark.parametrize("status", ["open", "closed", "cancelled", "submitting"])
def test_only_polls_in_channels_the_person_sees(tmp_path, channel, seen, status):
    # Managing the server doesn't show a poll whose channel is hidden.
    guild = _guild(1, "Book Club", channel, manager=True)

    async def scenario(site):
        await _poll(site.store, "Next book", status=status, channel=200)
        assert _titles(await site.page()) == ["Next book"] * seen
        # An archived thread or a channel created lately is unknown to the bot until it asks.
        del guild.cached[200]
        guild.fetch_channel.side_effect = None
        guild.fetch_channel.return_value = channel
        assert _titles(await site.page()) == ["Next book"] * seen

    _run(tmp_path, scenario, guild)


@pytest.mark.parametrize("cached", [True, False])
@pytest.mark.parametrize("status, creator, manager, seen", [
    ("open", CREATOR, False, True), ("closed", CREATOR, False, False),
    ("cancelled", CREATOR, False, False), ("closed", ME, False, True),
    ("closed", CREATOR, True, True),
])
def test_finished_polls_follow_the_right_to_read_old_messages(
    tmp_path, cached, status, creator, manager, seen
):
    channel = _channel(200, view_channel=True, read_message_history=False)
    guild = _guild(1, "Book Club", channel, manager=manager)
    if not cached:
        del guild.cached[200]
        guild.fetch_channel.side_effect = None
        guild.fetch_channel.return_value = channel

    async def scenario(site):
        await _poll(site.store, "Next book", status=status, channel=200, creator_id=creator)
        page = await site.page()
        assert _titles(page) == ["Next book"] * seen and "may be missing" not in page
        page = await site.page("/servers/1/polls/1", 200 if seen else 404)
        assert ("Next book" in page) is seen

    _run(tmp_path, scenario, guild)


@pytest.mark.parametrize("error, seen", [
    (None, True), (_error(discord.NotFound, 10007), False),
])
def test_a_private_thread_shows_its_polls_to_its_members(tmp_path, error, seen):
    thread = _channel(200, discord.Thread, private=True)
    thread.fetch_member.side_effect = error

    async def scenario(site):
        await _poll(site.store, "Secret party", channel=200)
        for _ in range(2):
            page = await site.page()
            assert _titles(page) == ["Secret party"] * seen
            assert "may be missing" not in page
        thread.fetch_member.assert_awaited_once_with(ME)

    _run(tmp_path, scenario, _guild(1, "Book Club", thread))


@pytest.mark.parametrize("manager, creator, seen", [
    (False, CREATOR, False), (True, CREATOR, True), (False, ME, True),
])
def test_polls_of_deleted_channels_are_for_those_who_manage_them(tmp_path, manager, creator, seen):
    async def scenario(site):
        await _poll(site.store, "Old", status="closed", channel=404, creator_id=creator)
        assert _titles(await site.page()) == ["Old"] * seen

    _run(tmp_path, scenario, _guild(manager=manager))


def test_a_hidden_poll_leaves_no_trace(tmp_path):
    async def scenario(site):
        empty = await site.page()
        await _poll(site.store, "Hidden", channel=HIDDEN)
        for number in range(12):
            await _poll(site.store, f"Hidden {number}", status="closed", channel=HIDDEN)
        assert await site.page() == empty
        assert "Hidden" not in await site.page("/servers/1?q=hidden")

    _run(tmp_path, scenario, _guild())


def test_polls_of_another_server_are_not_shown(tmp_path):
    async def scenario(site):
        await _poll(site.store, "Elsewhere", guild=2)
        assert _titles(await site.page()) == []

    _run(tmp_path, scenario, _guild(1), _guild(2))


def test_people_who_left_or_lost_a_role_see_it_within_a_minute(tmp_path, monkeypatch):
    monkeypatch.setattr(access.Answers, "KEEP", 0.2)
    guild = _guild(1, "Book Club", _channel(200, role=ROLE), roles=[ROLE])

    async def scenario(site):
        await _poll(site.store, "For the team", channel=200)
        assert _titles(await site.page()) == ["For the team"]
        guild.member.roles.clear()
        guild.member = SimpleNamespace(**vars(guild.member))  # Discord's new answer
        await asyncio.sleep(0.3)
        assert _titles(await site.page()) == []
        guild.fetch_member.side_effect = _error(discord.NotFound, 10007)
        await asyncio.sleep(0.3)
        left = await site.page(status=404)
        assert left == await site.page("/servers/12345", status=404)
        assert left == await site.page("/servers/wrong", status=404)
        assert "Book Club" not in left

    _run(tmp_path, scenario, guild)
    assert access.Answers.KEEP == 0.2


def test_answers_are_kept_for_a_minute_at_most():
    assert access.Answers.KEEP <= 60


def test_a_server_that_the_person_is_not_in_looks_missing(tmp_path):
    other = _guild(2, "Secret Society")

    async def scenario(site):
        assert await site.page("/servers/2", 404) == await site.page("/servers/3", 404)
        other.fetch_member.assert_not_awaited()

    _run(tmp_path, scenario, _guild(1), other, member_of={1})


@pytest.mark.parametrize("error", [
    OSError("no network"), discord.DiscordException(), _error(discord.Forbidden, 50001),
])
def test_nothing_is_shown_when_discord_does_not_answer(tmp_path, error):
    guild = _guild()

    async def scenario(site):
        await _poll(site.store, "Next book")
        guild.fetch_member.side_effect = error
        page = await site.page(status=503)
        assert "Discord isn't answering" in page
        assert "Next book" not in page and "Book Club" not in page

    _run(tmp_path, scenario, guild)


def test_an_error_is_not_kept_as_an_answer(tmp_path):
    guild = _guild()

    async def scenario(site):
        await _poll(site.store, "Next book")
        guild.fetch_member.side_effect = OSError
        await site.page(status=503)
        guild.fetch_member.side_effect = lambda number: guild.member
        assert _titles(await site.page()) == ["Next book"]

    _run(tmp_path, scenario, guild)


def test_a_poll_that_could_not_be_checked_is_left_out_and_the_page_says_so(tmp_path):
    guild = _guild()
    guild.fetch_channel.side_effect = OSError

    async def scenario(site):
        await _poll(site.store, "Unsure", channel=200)
        await _poll(site.store, "Sure")
        page = await site.page()
        assert _titles(page) == ["Sure"]
        assert "may be missing" in page

    _run(tmp_path, scenario, guild)


def test_a_page_makes_few_requests_to_discord(tmp_path):
    guild = _guild(manager=True)

    async def scenario(site):
        for number in range(dashboard.MAX_REQUESTS + 5):
            await _poll(site.store, f"Poll {number}", channel=1000 + number)
        page = await site.page()
        assert guild.fetch_channel.await_count == dashboard.MAX_REQUESTS
        assert len(_titles(page)) == dashboard.MAX_REQUESTS and "may be missing" in page
        # The next visit reuses these answers and asks for the rest.
        page = await site.page()
        assert guild.fetch_channel.await_count == dashboard.MAX_REQUESTS + 5
        assert len(_titles(page)) == dashboard.MAX_REQUESTS + 5 and "may be missing" not in page
        guild.fetch_member.assert_awaited_once_with(ME)

    _run(tmp_path, scenario, guild)


def test_many_servers_make_few_requests_in_a_minute(tmp_path):
    asked, now, most = [], 0, 0

    async def answer(result):
        nonlocal now, most
        asked.append(result)
        now += 1
        most = max(most, now)
        await asyncio.sleep(0.001)
        now -= 1
        return result

    guilds = [_guild(number, f"Server {number}") for number in range(1, 41)]
    async def channel(number):
        return await answer(_channel(number))

    for guild in guilds:
        async def member(number, found=guild.member):
            return await answer(found)

        guild.fetch_member.side_effect = member
        guild.fetch_channel.side_effect = channel

    async def scenario(site):
        for guild in guilds:
            for number in range(8):
                await _poll(site.store, "Poll", guild=guild.id, channel=1000 * guild.id + number)
        assert len(_titles(await site.page("/"))) == 40  # each membership is checked first
        assert "Discord isn't answering" in await site.page("/")
        assert "may be missing" in await site.page("/servers/40")
        assert len(asked) == access.Answers.MAX_PER_PERSON
        assert most == access.Answers.MAX_AT_ONCE

    _run(tmp_path, scenario, *guilds)


def test_the_limit_is_for_each_person_and_ends_after_a_minute(monkeypatch):
    monkeypatch.setattr(access.Answers, "KEEP", 0.05)
    monkeypatch.setattr(access.Answers, "MAX_PER_PERSON", 2)

    async def scenario():
        answers = access.Answers()
        for channel in (1, 2, 1):  # an answer that is reused doesn't count
            await answers.ask(("channel", channel), AsyncMock(), ME)
        with pytest.raises(access.TooManyRequests):
            await answers.ask(("channel", 3), AsyncMock(), ME)
        await answers.ask(("channel", 3), AsyncMock(), 8)
        await asyncio.sleep(0.1)
        await answers.ask(("channel", 4), AsyncMock(), ME)
        await asyncio.sleep(0.1)
        assert answers._made == {}  # nothing is kept about visitors

    asyncio.run(scenario())


def test_only_deleted_channels_are_remembered_longer(monkeypatch):
    monkeypatch.setattr(access.Answers, "KEEP", 0.05)

    async def scenario():
        answers = access.Answers()
        deleted = AsyncMock(side_effect=_error(discord.NotFound, 10003))
        closed = AsyncMock(side_effect=_error(discord.Forbidden, 50001))
        for _ in range(2):
            for number, request in ((1, deleted), (2, closed)):
                with pytest.raises(discord.HTTPException):
                    await answers.ask(("channel", number), request, ME)
            await asyncio.sleep(0.1)
        assert (deleted.await_count, closed.await_count) == (1, 2)

    asyncio.run(scenario())


def test_people_who_ask_at_once_share_a_request_that_can_time_out(monkeypatch):
    monkeypatch.setattr(access.Answers, "TIMEOUT", 0.05)

    async def scenario():
        answers = access.Answers()
        slow = AsyncMock(side_effect=functools.partial(asyncio.sleep, 5))
        results = await asyncio.gather(
            *(answers.ask(("member", 1, ME), slow, ME) for _ in range(3)), return_exceptions=True
        )
        assert [type(result) for result in results] == [TimeoutError] * 3
        assert slow.await_count == 1
        assert not answers.has(("member", 1, ME))

    asyncio.run(scenario())


def test_erasing_data_forgets_the_answers_about_someone():
    async def scenario():
        answers = access.Answers()
        keys = [("member", 1, ME), ("thread", 5, ME), ("member", 1, 8), ("channel", ME)]
        for key in keys:
            await answers.ask(key, AsyncMock(), ME)
        answers.forget(ME)
        assert [answers.has(key) for key in keys] == [False, False, True, True]

    asyncio.run(scenario())


# ---- open polls -------------------------------------------------------------
def test_open_polls_say_where_the_vote_stands(tmp_path):
    me, now = str(ME), time.time()

    async def scenario(site):
        async def add(title, **fields):
            await _poll(site.store, title, **fields)

        await add("Collecting", status="submitting")
        await add("Scheduled", status="scheduled", starts_at=now + 3600)
        await add("Voted", ballots={me: "Dune"}, dummy=True, closes_at=now + 86400)
        await add("Given", procurations={me: "8"})
        await add("Used", procurations={me: "8"}, proxy_ballots={"8": {me: "Dune"}})
        await add("Other role", eligible_role_id=51)
        await add("No end", eligible_role_id=ROLE)
        await add("Later", closes_at=now + 3 * 86400 + 60)
        await add("Soon", closes_at=now + 5 * 3600 + 60)
        await add("Time is up", closes_at=now - 5)
        page = await site.page()
        assert _titles(page)[:3] == ["Soon", "Later", "No end"]
        assert _titles(page)[-2:] == ["Scheduled", "Collecting"]
        said = dict(re.findall(r"<strong>(.*)</strong>\s*<b>(.*)</b>", page))
        assert said == {
            "Collecting": "Collecting options",
            "Scheduled": "Voting isn't open yet",
            "Voted": "You voted",
            "Given": "You gave your proxy, and it hasn't been used yet",
            "Used": "Your proxy voted for you",
            "Other role": "Only members with a certain role can vote",
            "Time is up": "Closed, the result is on its way",
        } | dict.fromkeys(("Soon", "Later", "No end"), "You haven't voted yet")
        assert re.search(r"Test poll · Closes in 2[34] hours: ", page)
        assert re.search(r"Closes in 3 days: .* \(UTC\)", page)
        assert re.search(r"Closes in 5 hours: .* \(UTC\)", page)
        assert _titles(await site.page("/servers/1?show=waiting")) == ["Soon", "Later", "No end"]
        assert re.search(r'href="/servers/1/polls/[0-9]+"', page)

    _run(tmp_path, scenario, _guild(roles=[ROLE]))


def test_an_open_poll_shows_no_vote(tmp_path):
    async def scenario(site):
        await _poll(site.store, "Next book", ballots={"8": "Dune", "9": "Dune"}, quorum=5)
        page = await site.page()
        assert "Dune" not in page and "ballot" not in page

    _run(tmp_path, scenario, _guild())


# ---- finished polls ---------------------------------------------------------
@pytest.mark.parametrize("fields, said", [
    ({"ballots": {"8": "Dune", "9": "Dune", "10": "Emma"}}, "Winner: Dune"),
    ({"ballots": {"8": "Dune", "9": "Emma"}}, "Tie between Dune, Emma."),
    ({"ballots": {"8": "Dune"}, "quorum": 3}, "Not enough ballots: 1 of 3"),
    ({}, "Nobody voted."),
    ({"ballots": {"8": {"blank": True}}, "blank_ballots": True}, "No result: every ballot is blank"),
    ({"status": "cancelled", "ballots": {"8": "Dune"}}, "Called off, no result"),
    # Until its results are posted, a closure can still be undone.
    ({"ballots": {"8": "Dune"}, "pending_results_page": 0},
     "The result isn't ready yet. Try again in a minute."),
    ({"rule_key": "phragmen", "ballot_kind": "approval", "options": {"k": 1},
      "ballots": {"8": ["Dune"]}}, "Elected: Dune."),
    ({"rule_key": "phragmen", "ballot_kind": "approval", "options": {"k": 1},
      "ballots": {"8": ["Dune", "Emma"]}}, "Some seats are tied."),
    ({"rule_key": "phragmen", "ballot_kind": "approval", "options": {"k": 2},
      "candidates": ["Dune", "Emma", "Ulysses"],
      "ballots": {"8": ["Dune"], "9": ["Dune", "Emma"], "10": ["Dune", "Ulysses"]}},
     "Elected: Dune. Some seats are tied."),
    ({"rule_key": "phragmen", "ballot_kind": "approval", "options": {"k": 1},
      "ballots": {"8": []}}, "Nobody is elected: no option was approved."),
])
def test_finished_polls_say_how_they_ended(tmp_path, fields, said):
    async def scenario(site):
        await _poll(site.store, "Next book", **({"status": "closed"} | fields))
        for _ in range(2):
            page = await site.page()
            (result,) = re.findall(r"<b>(.*?)</b>", page, re.S)
            assert result.strip() == said

    _run(tmp_path, scenario, _guild())


def test_finished_polls_come_by_pages_and_only_those_shown_are_read(tmp_path, monkeypatch):
    async def scenario(site):
        start = time.time() - 9000
        for number in range(25):
            await _poll(
                site.store, f"Poll {number}", status="closed", closed_at=start + number,
                channel=HIDDEN if number % 5 == 4 else GENERAL, ballots={str(ME): "Dune"},
            )
        for e in site.store.elections.values():
            e.forget_ballots()
        await _poll(site.store, "Open one")
        visible = [f"Poll {number}" for number in range(24, -1, -1) if number % 5 != 4]
        page = await site.page()
        assert _titles(page) == ["Open one", *visible[:10]]
        assert page.count("You voted") == 10
        read = [e for e in site.store.elections.values() if e.status == "closed" and e.has_ballots_in_memory]
        assert len(read) == 10
        older = re.search(r'href="([^"]*before=[^"]*)"', page.partition("<main>")[2])[1]
        page = await site.page(older)
        assert _titles(page) == visible[10:]
        assert "Older polls" not in page
        for wrong in ("x", "nan_1", "1e9_1", "9" * 5000 + "_1", "_"):
            assert _titles(await site.page(f"/servers/1?before={wrong}"))[1:] == visible[:10]

    _run(tmp_path, scenario, _guild())


def test_a_slow_count_does_not_hold_the_page_nor_start_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "COUNT_TIMEOUT", 0.05)
    release, count = asyncio.Event(), dashboard.counting.count_closed
    calls = []

    async def slow(e):
        calls.append(e.id)
        await release.wait()
        return await count(e)

    monkeypatch.setattr(dashboard.counting, "count_closed", slow)

    async def scenario(site):
        await _poll(site.store, "Big", status="closed", ballots={"8": "Dune"})
        for _ in range(2):
            assert "The result isn't ready yet" in await site.page()
        release.set()
        await asyncio.sleep(0.1)
        assert "Winner: Dune" in await site.page()
        assert calls == [1]

    _run(tmp_path, scenario, _guild())


def test_a_count_that_fails_after_the_page_is_gone_logs_no_message(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(dashboard, "COUNT_TIMEOUT", 0.02)

    async def fail(e):
        await asyncio.sleep(0.1)
        raise ValueError("secret ballot")

    monkeypatch.setattr(dashboard.counting, "count_closed", fail)

    async def scenario(site):
        await _poll(site.store, "Damaged", status="closed", ballots={"8": "Dune"})
        assert "The result isn't ready yet" in await site.page()
        await asyncio.sleep(0.15)
        dashboard.counting._running = None
        gc.collect()

    _run(tmp_path, scenario, _guild())
    assert "Couldn't count election 1" in caplog.text and "secret ballot" not in caplog.text


def test_the_website_counts_one_poll_at_a_time_after_the_bot(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "COUNT_TIMEOUT", 0.1)
    release, count = asyncio.Event(), dashboard.counting.count_closed
    started = []

    async def slow(e):
        started.append(e.id)
        await release.wait()
        return await count(e)

    monkeypatch.setattr(dashboard.counting, "count_closed", slow)

    async def scenario(site):
        for guild in (1, 2):
            for number in range(15):
                await _poll(site.store, f"Poll {number}", guild=guild, status="closed",
                            ballots={"8": "Dune"})
        # The bot is counting: the website waits, then gives up.
        lock = dashboard.counting._count_locks.setdefault(3, asyncio.Lock())
        async with lock:
            assert (await site.page()).count("The result isn't ready yet") == 10
        assert started == []
        for path in ("/servers/1", "/servers/2", "/servers/1?q=poll+3"):
            assert "The result isn't ready yet" in await site.page(path)
        assert len(started) == 1
        # Nothing else was left waiting.
        release.set()
        await asyncio.sleep(0.05)
        assert len(started) == 1
        monkeypatch.setattr(dashboard, "COUNT_TIMEOUT", 5)
        assert (await site.page()).count("Winner: Dune") == 10
        assert len(started) == 10

    _run(tmp_path, scenario, _guild(1), _guild(2))


def test_a_damaged_poll_does_not_hide_the_others(tmp_path, monkeypatch, caplog):
    count = dashboard.counting.count_closed

    async def fail_once(e):
        if e.title == "Damaged":
            raise ValueError("secret ballot")
        return await count(e)

    monkeypatch.setattr(dashboard.counting, "count_closed", fail_once)

    async def scenario(site):
        await _poll(site.store, "Damaged", status="closed", ballots={"8": "Dune"})
        await _poll(site.store, "Fine", status="closed", ballots={"8": "Dune"})
        page = await site.page()
        assert "The count failed" in page and "Winner: Dune" in page

    _run(tmp_path, scenario, _guild())
    assert "Couldn't count election 1" in caplog.text and "secret ballot" not in caplog.text


# ---- search and filters -----------------------------------------------------
def test_search_and_filters(tmp_path):
    async def scenario(site):
        await _poll(site.store, "Format des réunions", ballots={str(ME): "Dune"})
        await _poll(site.store, "Meeting format", creator_id=ME)
        await _poll(site.store, "REUNION de mars", status="closed", creator_id=ME)
        await _poll(site.store, "Snacks", status="cancelled")

        async def titles(query):
            return set(_titles(await site.page(f"/servers/1?{query}")))

        assert await titles("q=reunion") == {"Format des réunions", "REUNION de mars"}
        assert await titles("q=FORMAT+Réunion") == {"Format des réunions"}
        assert await titles("q=nothing") == set()
        assert await titles("show=open") == {"Format des réunions", "Meeting format"}
        assert await titles("show=waiting") == {"Meeting format"}
        assert await titles("show=finished") == {"REUNION de mars", "Snacks"}
        assert await titles("show=mine") == {"Meeting format", "REUNION de mars"}
        assert await titles("show=mine&q=reunion") == {"REUNION de mars"}
        assert len(await titles("show=wrong&q=++")) == 4
        # The form and the link that changes the language keep the search.
        page = await site.page("/servers/1?q=reunion&show=mine")
        assert 'value="reunion"' in page and '<option value="mine" selected>' in page
        assert 'href="/servers/1?show=mine&q=reunion&lang=fr"' in page

    _run(tmp_path, scenario, _guild())


def test_typed_texts_are_escaped(tmp_path):
    bad = "<script>alert(1)</script>"

    async def scenario(site):
        await _poll(site.store, bad, status="closed", candidates=[bad, "Emma"], ballots={"8": bad})
        response = await site.client.get("/servers/1", params={"q": "<script>"})
        text = await response.text()
        assert "<script" not in text and text.count("&lt;script&gt;alert(1)") == 4

    _run(tmp_path, scenario, _guild(1, bad))


# ---- servers ----------------------------------------------------------------
def test_the_list_of_servers(tmp_path):
    left, silent = _guild(4, "Left"), _guild(5, "Silent")
    left.fetch_member.side_effect = _error(discord.NotFound, 10007)
    silent.fetch_member.side_effect = OSError

    async def scenario(site):
        await _poll(site.store, "Hidden", guild=1, channel=HIDDEN)
        await _poll(site.store, "Voted", guild=2, ballots={str(ME): "Dune"})
        await _poll(site.store, "To do", guild=3)
        page = await site.page("/")
        assert _titles(page) == ["Zebras", "Book Club", "Climbers", "Silent"]
        assert re.findall(r"(?:<b>|\"muted\">)(.*)</(?:b|span)>", page)[:4] == [
            "1 poll waiting for your vote", "No open poll", "1 open poll", "Discord isn't answering",
        ]

    _run(tmp_path, scenario, _guild(1), _guild(2, "Climbers"), _guild(3, "Zebras"), left, silent)


def test_a_single_server_opens_directly(tmp_path):
    async def scenario(site):
        response = await site.client.get("/?lang=fr", allow_redirects=False)
        assert (response.status, response.headers["Location"]) == (303, "/servers/1")
        assert "Actualiser mes serveurs" in await site.page()

    _run(tmp_path, scenario, _guild())


def test_signing_in_is_asked_first_without_saying_if_the_server_exists(tmp_path):
    guild = _guild()

    async def scenario(site):
        page = await site.page("/servers/1")
        assert "Book Club" not in page
        assert 'href="/sign-in?lang=en&server=1"' in page
        assert page.replace("server=1", "server=2").replace("servers/1", "servers/2") == (
            await site.page("/servers/2")
        )
        guild.fetch_member.assert_not_awaited()

    _run(tmp_path, scenario, guild, signed_in=False)


@pytest.mark.parametrize("server, expected", [
    ("1", "/servers/1"), ("2", "/"), ("", "/"), ("//evil.example", "/"), ("1.2", "/"),
])
def test_signing_in_returns_to_the_server_asked_for(tmp_path, server, expected):
    async def scenario(site):
        async def account(*args):
            return sign_in.Account(ME, "Milo", "en", frozenset({1}))

        site.app[web._DISCORD].account = account
        response = await site.client.get(
            "/sign-in", params={"server": server}, allow_redirects=False
        )
        state = URL(response.headers["Location"]).query["state"]
        response = await site.client.get(
            "/callback", params={"state": state, "code": "c"}, allow_redirects=False
        )
        assert (response.status, response.headers["Location"]) == (303, expected)

    _run(tmp_path, scenario, _guild(), signed_in=False)
