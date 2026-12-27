"""Creating a poll on the website (#231), with an imitation of Discord's servers."""

import asyncio
import html
import logging
import re
import zoneinfo
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest
from aiohttp import CookieJar
from aiohttp.test_utils import TestClient, TestServer
from test_dashboard import ME, SITE, _channel, _error, _guild
from test_poll_page import _text

import access
import i18n
import new_poll
import sign_in
import voting as v
import web
from store import Store

POLLS, ROLE = 200, 50
WRITE = {"view_channel": True, "send_messages": True, "use_application_commands": True,
         "embed_links": True, "read_message_history": True}
NEW = "/servers/1/new"
ABOUT = {"title": "Next book", "options": "Dune\nEmma\nUlysses"}
VOTING = {"ballot": "tick", "priority": "easy"}
PLACE = {"channel": str(POLLS), "zone": "Europe/Paris"}


def _server(number=1, *, manager=False, mentionable=True, **permissions):
    channel = _channel(POLLS, **(WRITE | permissions))
    channel.name, channel.parent = "polls", None
    guild = _guild(number, "Book Club", channel, manager=manager)
    guild.by_category.return_value = [(None, [channel, guild.cached[100]])]
    guild.threads = []
    guild.member.pending, guild.member.is_timed_out = False, lambda: False
    guild.member.flags = discord.MemberFlags()
    guild.roles = []
    for role_id, name in ((number, "@everyone"), (ROLE, "Readers"), (51, "DOVE")):
        role = MagicMock(id=role_id, mentionable=mentionable)
        role.name = name
        role.is_default.return_value = role_id == number
        role.is_bot_managed.return_value = role_id == 51
        guild.roles.append(role)
    guild.get_role.side_effect = lambda number: next((r for r in guild.roles if r.id == number), None)
    return guild


def _in(minutes, zone="Europe/Paris"):
    """Return the fields of a closing time."""
    when = datetime.now(zoneinfo.ZoneInfo(zone)) + timedelta(minutes=minutes)
    return {"date": f"{when:%Y-%m-%d}", "time": f"{when:%H:%M}", "zone": zone}


class Site:
    def __init__(self, client, app, session, store):
        self.client, self.app, self.session, self.store = client, app, session, store
        self.created = []  # what the bot was asked to post
        self.restricted = False
        self.post = None  # replaces the bot's answer

    async def create(self, guild_id, user_id, channel_id, **poll):
        self.created.append((guild_id, user_id, channel_id, poll))
        if self.post:
            return await self.post()
        return SimpleNamespace(id=12, guild_id=guild_id, channel_id=channel_id, message_id=500,
                               closes_at=poll["closes_at"])

    async def limits(self, guild):
        if isinstance(self.restricted, Exception):
            raise self.restricted
        return self.restricted

    async def get(self, path, status=200):
        answer = await self.client.get(path, allow_redirects=False)
        assert answer.status == status, (path, answer.headers.get("Location"))
        return html.unescape(await answer.text()) if status != 303 else answer.headers["Location"]

    async def send(self, path, status=303, *, origin=SITE.base_url, token=None, **fields):
        """Send a form. Return the next address, or the page if it is shown again."""
        answer = await self.client.post(
            path, data={"token": token or self.session.form_token} | fields,
            headers={"Origin": origin}, allow_redirects=False,
        )
        assert answer.status == status, path
        return answer.headers["Location"] if status == 303 else html.unescape(await answer.text())

    async def fill(self, *, about=ABOUT, voting=VOTING, method={"use": "first"}, numbers=None, place=PLACE):
        """Fill in the pages. Return the address of the last one, without its step."""
        page = await self.send(NEW, **about)
        base = page.rpartition("/")[0]
        assert page == f"{base}/voting"
        assert await self.send(page, **voting) == f"{base}/method"
        page = await self.send(f"{base}/method", **method)
        if numbers:
            assert page == f"{base}/numbers"
            page = await self.send(page, **numbers)
        assert page == f"{base}/place"
        assert await self.send(page, **place) == f"{base}/check"
        return base

    async def confirm(self, base, status=303):
        page = await self.get(f"{base}/check")
        return await self.send(
            f"{base}/check", status, revision=re.search('name="revision" value="(.*?)"', page)[1])


def _run(tmp_path, scenario, *guilds, member_of=None, language="en"):
    guilds = guilds or (_server(),)

    async def run():
        known, store = {guild.id: guild for guild in guilds}, Store(str(tmp_path / "polls.db"))
        app = web.make_app(SITE, web.BotFacts(
            lambda: 99, lambda: set(known), known.get, lambda: store,
            restricted=lambda guild: site.limits(guild), create_poll=lambda *a, **k: site.create(*a, **k),
            manage_poll=lambda *a, **k: site.manage(*a, **k),
        ))
        async with TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True)) as client:
            account = sign_in.Account(ME, "Milo", "en", frozenset(member_of or known))
            key = app[web._SESSIONS].open(account, language)
            client.session.cookie_jar.update_cookies({"session": key})
            site = Site(client, app, app[web._SESSIONS].get(key), store)
            await scenario(site)

    asyncio.run(run())


# ---- from the title to the poll ---------------------------------------------
def test_five_short_pages_make_a_poll(tmp_path):
    closing = _in(600)

    async def scenario(site):
        assert f'href="{NEW}"' in await site.get("/servers/1")
        assert "step 1 of 5" in await site.get(NEW)
        base = await site.fill(place=closing | PLACE)
        assert "Approval voting" in await site.get(f"{base}/method")

        check = _text(await site.get(f"{base}/check"))
        for said in ("Title Next book", "Dune Emma Ulysses", "Tick several options",
                     "Approval voting", "#polls", closing["time"], "(Europe/Paris)",
                     "Everyone in the channel", "Never published", "Everyone in #polls will see it"):
            assert said in check, said
        assert site.created == []

        assert await site.confirm(base) == f"{base}/posted"
        posted = await site.get(f"{base}/posted")
        assert "Your poll is posted in #polls" in posted and closing["time"] in posted
        assert "https://discord.com/channels/1/200/500" in posted and "/servers/1/polls/12" in posted

        ((server, person, channel, poll),) = site.created
        assert (server, person, channel) == (1, ME, POLLS)
        closes_at = datetime.fromisoformat(f"{closing['date']}T{closing['time']}").replace(
            tzinfo=zoneinfo.ZoneInfo("Europe/Paris")).timestamp()
        assert poll == {
            "title": "Next book", "option_lines": "Dune\nEmma\nUlysses", "rule_key": "approval",
            "k": None, "points": None, "max_grade": None, "closes_at": closes_at,
            "reminder_minutes": None, "eligible_role_id": None, "mention_role": False,
            "quorum": "", "blank_ballots": False, "public_ballots": False, "max_suggestions": 5,
        }

    _run(tmp_path, scenario)


def test_the_other_settings(tmp_path):
    others = {"reminder": "60", "role": str(ROLE), "mention": "yes", "quorum": "10", "blank": "yes",
              "names": "yes"}

    async def scenario(site):
        base = await site.fill(place=_in(600) | PLACE | others)
        check = _text(await site.get(f"{base}/check"))
        for said in ("1 hour before", "Members with the role Readers", "DOVE will mention them",
                     "10 ballots", "Blank ballots Allowed", "can be published once"):
            assert said in check, said
        await site.confirm(base)
        poll = site.created[0][3]
        assert (poll["reminder_minutes"], poll["eligible_role_id"], poll["mention_role"]) == (60, ROLE, True)
        assert (poll["quorum"], poll["blank_ballots"], poll["public_ballots"]) == ("10", True, True)

    _run(tmp_path, scenario)


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("ballot", [value for value, _, _ in v.QUESTIONS[0][3]])
@pytest.mark.parametrize("priority", [value for value, _, _ in v.QUESTIONS[1][3]])
def test_every_suggestion_can_be_used(tmp_path, ballot, priority, language):
    answers = {"ballot": ballot, "priority": priority}
    advice = v.suggest_methods(ballot, priority, "no")

    async def scenario(site):
        for use, chosen in zip(("first", "second"), advice):
            spec = v.RULES[chosen.rule_key]
            base = await site.fill(voting=answers, method={"use": use})
            page = _text(await site.get(f"{base}/method"))
            assert (chosen.drawback_fr if language == "fr" else chosen.drawback) in page
            assert (spec.label_fr if language == "fr" else spec.label) in await site.get(f"{base}/check")
            await site.confirm(base)
            assert site.created[-1][3]["rule_key"] == chosen.rule_key
            assert site.created[-1][3]["max_grade"] == chosen.max_grade

    _run(tmp_path, scenario, language=language)


@pytest.mark.parametrize("rule_key", v.RULES)
def test_every_method_can_be_chosen(tmp_path, rule_key):
    numbers = {"kapproval": {"k": "2"}, "phragmen": {"k": "2"}, "positional": {"points": "3, 1"}}

    async def scenario(site):
        base = await site.fill(method={"use": "list", "rule": rule_key}, numbers=numbers.get(rule_key))
        assert v.RULES[rule_key].label in await site.get(f"{base}/check")
        await site.confirm(base)
        poll = site.created[0][3]
        assert (poll["rule_key"], poll["max_grade"]) == (rule_key, None)
        assert (poll["k"], poll["points"]) == {
            "kapproval": (2, None), "phragmen": (2, None), "positional": (None, "3, 1"),
        }.get(rule_key, (None, None))

    _run(tmp_path, scenario)


# ---- mistakes ---------------------------------------------------------------
@pytest.mark.parametrize("fields, field, problem", [
    ({"title": " "}, "title", "The title must have from 1 to 150 characters."),
    ({"title": "x" * 151}, "title", "The title must have"),
    ({"options": "Dune"}, "options", "Give between 2 and 25 options, one per line."),
    ({"options": "Dune\ndune"}, "options", "dune is listed twice."),
    ({"options": "Dune\nA*B*C\na*b*c"}, "options", "a*b*c is listed twice."),
    ({"options": "Dune\n" + "x" * 61}, "options", "is too long"),
])
def test_mistakes_on_the_first_page(tmp_path, fields, field, problem):
    async def scenario(site):
        page = await site.send(NEW, 422, **(ABOUT | fields))
        assert re.search(f'<a href="#{field}">.*{re.escape(problem)}', page)
        assert f'aria-describedby="{field}-problem' in page and f'id="{field}-problem"' in page
        assert html.escape((ABOUT | fields)["options"], quote=False) in page  # nothing to type again
        assert not site.session.drafts

    _run(tmp_path, scenario)


@pytest.mark.parametrize("fields, field, problem", [
    ({"channel": ""}, "channel", "Choose a channel from the list."),
    ({"channel": "100"}, "channel", "Choose a channel"),  # they can't write in it
    ({"channel": "٢"}, "channel", "Choose a channel"),
    ({"date": "2027-05-01"}, "date", "Give both a date and a time"),
    ({"date": "2020-05-01", "time": "20:00"}, "date", "is in the past"),
    ({"date": "2199-05-01", "time": "20:00"}, "date", "from 1 minute to 30 days"),
    ({"date": "soon", "time": "20:00"}, "date", "Couldn't read “soon 20:00” as a date"),
    ({"date": "2199-05-01", "time": "20:00", "zone": ""}, "zone", "Choose the time zone"),
    ({"zone": "Mars"}, "zone", "Unknown time zone"),
    ({"reminder": "60"}, "reminder", "A reminder needs a closing time."),
    ({"reminder": "60"} | _in(30), "reminder", "after voting opens and before it closes"),
    ({"reminder": "61"} | _in(600), "reminder", "Choose a reminder from the list."),
    ({"role": "404"}, "role", "no longer exists"),
    ({"role": "1"}, "role", "no longer exists"),
    ({"mention": "yes"}, "mention", "Choose the role to mention."),
    ({"quorum": "many"}, "quorum", "The quorum must be a whole number"),
])
def test_mistakes_on_the_fourth_page(tmp_path, fields, field, problem):
    async def scenario(site):
        base = await site.fill()
        page = await site.send(f"{base}/place", 422, **(PLACE | fields))
        assert re.search(f'<a href="#{field}">.*{re.escape(problem)}', page)
        assert page.count('<li><a href="#') == 1
        assert f'id="{field}"' in page
        assert await site.get(f"{base}/check")  # what was right before is kept
        french = await site.send(f"{base}/place?lang=fr", 422, **(PLACE | fields))
        assert problem not in french and "Le bulletin n'est pas valide" not in french

    _run(tmp_path, scenario)


def test_only_a_role_that_both_can_mention(tmp_path):
    async def scenario(site):
        base = await site.fill()
        page = await site.send(f"{base}/place", 422, **PLACE, role=str(ROLE), mention="yes")
        assert "You can't mention this role in this channel." in page

    _run(tmp_path, scenario, _server(mentionable=False))


@pytest.mark.parametrize("rule_key, field, typed, problem", [
    ("kapproval", "k", "", "Write a whole number"),
    ("kapproval", "k", "0", "Write a whole number"),
    ("phragmen", "k", "3", "must be smaller than the number of options"),
    ("phragmen", "k", "²", "Write a whole number"),
    ("positional", "points", "", "Give at least one number, like 5,3,1."),
    ("positional", "points", "1,2", "go up from one rank to the next"),
    ("positional", "points", "1,1,1", "every option the same score"),
])
def test_mistakes_in_the_numbers_of_a_method(tmp_path, rule_key, field, typed, problem):
    async def scenario(site):
        base = (await site.send(NEW, **ABOUT)).rpartition("/")[0]
        await site.send(f"{base}/voting", **VOTING)
        page = await site.send(f"{base}/method", use="list", rule=rule_key)
        page = await site.send(page, 422, **{field: typed})
        assert problem in page and f'<a href="#{field}">' in page

    _run(tmp_path, scenario)


def test_an_answer_that_no_page_offers(tmp_path):
    async def scenario(site):
        base = (await site.send(NEW, **ABOUT)).rpartition("/")[0]
        assert "Choose one of the answers." in await site.send(f"{base}/voting", 422, ballot="x")
        await site.send(f"{base}/voting", **VOTING)
        assert "Choose a voting method" in await site.send(f"{base}/method", 422, use="list", rule="x")
        await site.get(f"{base}/nothing", 404)

    _run(tmp_path, scenario)


def test_what_is_typed_cannot_become_markup(tmp_path):
    async def scenario(site):
        base = await site.fill(about={"title": "<b>Hi</b>", "options": "<script\n</textarea"})
        for step in ("about", "check"):
            page = await (await site.client.get(f"{base}/{step}")).text()
            assert "<b>Hi" not in page and "<script" not in page and "</textarea\n<" not in page and "</textarea<" not in page

    _run(tmp_path, scenario)


# ---- going back -------------------------------------------------------------
def test_a_change_returns_to_the_last_page_unless_it_breaks_another(tmp_path):
    async def scenario(site):
        base = await site.fill(method={"use": "list", "rule": "phragmen"}, numbers={"k": "2"})
        assert "Next book" in await site.get(f"{base}/about")
        assert await site.send(f"{base}/about", title="Other", options="A\nB\nC") == f"{base}/check"
        assert await site.send(f"{base}/voting", **VOTING) == f"{base}/check"
        # Two winners among two options
        assert await site.send(f"{base}/about", title="Other", options="A\nB") == f"{base}/numbers"
        assert "must be smaller" in await site.get(f"{base}/numbers", 422)
        # Other answers bring other suggestions.
        page = await site.send(f"{base}/voting", ballot="rank", priority="easy")
        assert page == f"{base}/method"
        assert await site.get(f"{base}/check", 303) == page
        assert await site.send(page, use="first") == f"{base}/check"
        assert await site.get(f"{base}/numbers", 303) == f"{base}/check"

    _run(tmp_path, scenario)


def test_a_poll_changed_in_another_tab_is_shown_again(tmp_path):
    async def scenario(site):
        base = await site.fill()
        old = re.search('name="revision" value="(.*?)"', await site.get(f"{base}/check"))[1]
        await site.send(f"{base}/about", title="Other", options="A\nB")
        page = await site.send(f"{base}/check", 200, revision=old)
        assert "changed in another tab" in page and "Other" in page and site.created == []
        assert await site.confirm(base) == f"{base}/posted"

    _run(tmp_path, scenario)


def test_the_time_zone_is_remembered(tmp_path):
    chosen = re.compile("<option selected>(.*)</option>")

    async def scenario(site):
        base = (await site.send(NEW, **ABOUT)).rpartition("/")[0]
        await site.send(f"{base}/voting", **VOTING)
        await site.send(f"{base}/method", use="first")
        assert not chosen.search(await site.get(f"{base}/place"))
        assert chosen.search(await site.get(f"{base}/place?lang=fr"))[1] == "Europe/Paris"
        await site.send(f"{base}/place", **(PLACE | {"zone": "America/Montreal"}))
        base = (await site.send(NEW, **ABOUT)).rpartition("/")[0]
        await site.send(f"{base}/voting", **VOTING)
        await site.send(f"{base}/method", use="first")
        assert chosen.search(await site.get(f"{base}/place"))[1] == "America/Montreal"

    _run(tmp_path, scenario)


# ---- posting once -----------------------------------------------------------
def test_a_poll_sent_twice_is_posted_once(tmp_path):
    async def scenario(site):
        base = await site.fill()
        answer = asyncio.Event()

        async def post():
            await answer.wait()
            return SimpleNamespace(id=12, guild_id=1, channel_id=POLLS, message_id=500, closes_at=None)

        site.post = post
        clicks = [asyncio.create_task(site.confirm(base)) for _ in range(3)]
        while not site.created:
            await asyncio.sleep(0.01)
        answer.set()
        assert set(await asyncio.gather(*clicks)) <= {f"{base}/posted"}
        assert len(site.created) == 1

        # Going back to the form afterwards doesn't post it again either.
        assert await site.send(f"{base}/check", revision="4") == f"{base}/posted"
        assert await site.send(f"{base}/about", title="Other", options="A\nB") == f"{base}/posted"
        assert await site.get(f"{base}/check", 303) == f"{base}/posted"
        assert len(site.created) == 1

    _run(tmp_path, scenario)


def test_a_slow_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(new_poll, "POST_TIMEOUT", 0.05)

    async def scenario(site):
        base, answer = await site.fill(), asyncio.Event()

        async def post():
            await answer.wait()
            return SimpleNamespace(id=12, guild_id=1, channel_id=POLLS, message_id=500, closes_at=None)

        site.post = post
        assert await site.confirm(base) == f"{base}/posted"
        assert "is being posted" in await site.get(f"{base}/posted")
        assert await site.send(f"{base}/check", revision="4") == f"{base}/posted"
        answer.set()
        await asyncio.sleep(0.01)
        assert "Your poll is posted in #polls" in await site.get(f"{base}/posted")
        assert len(site.created) == 1

    _run(tmp_path, scenario)


def test_when_nobody_knows_if_it_is_posted(tmp_path):
    async def post():
        raise new_poll.MaybePosted(SimpleNamespace(id=12, guild_id=1, channel_id=POLLS, message_id=None,
                                                   closes_at=None))

    async def scenario(site):
        base = await site.fill()
        site.post = post
        await site.confirm(base)
        page = await site.get(f"{base}/posted")
        assert "Look in #polls before you create it again" in page
        assert await site.send(f"{base}/check", revision="4") == f"{base}/posted"
        assert len(site.created) == 1

    _run(tmp_path, scenario)


@pytest.mark.parametrize("failure, said", [
    (v.BallotError("DOVE needs these permissions in this channel: **Embed Links**."),
     "DOVE needs these permissions in this channel: Embed Links."),
    (_error(discord.Forbidden, 50001), "Discord didn't accept it."),
    (ValueError("Next book"), "Discord didn't accept it."),
])
def test_a_refused_poll_can_be_corrected_and_posted(tmp_path, caplog, failure, said):
    async def post():
        raise failure

    async def scenario(site):
        base = await site.fill()
        site.post = post
        assert await site.confirm(base) == f"{base}/posted"
        assert await site.get(f"{base}/posted", 303) == f"{base}/check"
        page = await site.get(f"{base}/check")
        assert "The poll wasn't posted." in page and said in page
        site.post = None
        await site.confirm(base)
        assert "is posted in" in await site.get(f"{base}/posted")

    with caplog.at_level(logging.DEBUG):
        _run(tmp_path, scenario)
    assert "Next book" not in caplog.text  # what people type isn't logged


def test_a_failure_nobody_looks_at_is_not_logged_with_what_was_typed(tmp_path, caplog):
    async def post():
        raise v.BallotError("**Secret** is listed twice.")

    async def scenario(site):
        base = await site.fill()
        site.post = post
        await site.confirm(base)
        site.session.drafts.clear()

    _run(tmp_path, scenario)
    assert "Secret" not in caplog.text


# ---- who can ----------------------------------------------------------------
@pytest.mark.parametrize("manager, seen", [(False, 403), (True, 200)])
def test_a_server_that_limits_the_command_limits_the_website(tmp_path, manager, seen):
    async def scenario(site):
        site.restricted = True
        page = await site.get(NEW, seen)
        assert ("limits who can use DOVE's commands" in page) is not manager
        if not manager:
            await site.send(NEW, 403, **ABOUT)
            assert not site.session.drafts

    _run(tmp_path, scenario, _server(manager=manager))


@pytest.mark.parametrize("problem", [OSError(), access.TooManyRequests()])
def test_a_server_whose_limits_are_unknown(tmp_path, problem):
    async def scenario(site):
        site.restricted = problem
        assert "couldn't check whether you can create polls" in await site.get(NEW, 503)

    _run(tmp_path, scenario)


def test_a_server_that_the_website_does_not_show(tmp_path):
    async def scenario(site):
        base = await site.fill()
        await site.app[web._FACTS].store().set_guild_setting(1, "website", False)
        await site.get(NEW, 403)
        await site.send(f"{base}/check", 403, revision="4")
        assert site.created == []

    _run(tmp_path, scenario, _server(manager=True))


def test_someone_who_can_write_nowhere(tmp_path):
    async def scenario(site):
        assert "no channel in Book Club" in await site.get(NEW, 403)
        assert "Create a poll" not in await site.get("/servers/1")

    _run(tmp_path, scenario, _server(send_messages=False))


def test_someone_who_has_not_accepted_the_rules(tmp_path):
    guild = _server()
    guild.member.pending = True

    async def scenario(site):
        assert "You can't create polls here" in await site.get(NEW, 403)
        assert "Create a poll" not in await site.get("/servers/1")

    _run(tmp_path, scenario, guild)


def test_a_channel_lost_before_posting(tmp_path):
    guild = _server()

    async def scenario(site):
        base = await site.fill()
        guild.cached[300] = other = _channel(300, **WRITE)
        other.name, other.parent = "other", None
        guild.by_category.return_value = [(None, [other])]
        assert await site.send(f"{base}/check", revision="4") == f"{base}/place"
        assert "Choose a channel from the list." in await site.get(f"{base}/place", 422)
        assert site.created == []

    _run(tmp_path, scenario, guild)


def test_a_poll_being_written_is_private_and_of_one_server(tmp_path):
    async def scenario(site):
        base = await site.fill()
        assert await site.get(base.replace("/servers/1/", "/servers/2/") + "/check", 303) == "/servers/2/new"
        await site.get(base.replace("/servers/1/", "/servers/3/") + "/check", 404)
        key = site.app[web._SESSIONS].open(sign_in.Account(8, "Ann", "en", frozenset({1})), "en")
        site.client.session.cookie_jar.update_cookies({"session": key})
        assert await site.get(f"{base}/check", 303) == NEW

    _run(tmp_path, scenario, _server(), _server(2), _server(3), member_of={1, 2})


def test_forms_from_elsewhere_are_refused(tmp_path):
    async def scenario(site):
        base = await site.fill()
        for path in (NEW, f"{base}/about", f"{base}/check"):
            await site.send(path, 403, origin="https://example.org", **ABOUT, revision="4")
            await site.send(path, 403, token="wrong", **ABOUT, revision="4")
        assert site.created == [] and len(site.session.drafts) == 1

    _run(tmp_path, scenario)


def test_signed_out(tmp_path):
    async def scenario(site):
        base = await site.fill()
        site.app[web._SESSIONS].forget(ME)
        assert "Sign in with Discord" in await site.get(f"{base}/check")
        assert await site.send(f"{base}/check", revision="4") == "/"
        assert site.created == []

    _run(tmp_path, scenario)


def test_only_the_last_drafts_are_kept(tmp_path):
    async def scenario(site):
        pages = [await site.send(NEW, **ABOUT) for _ in range(new_poll.MAX_DRAFTS + 1)]
        assert len(site.session.drafts) == new_poll.MAX_DRAFTS
        assert await site.get(pages[0], 303) == NEW
        await site.get(pages[1])

    _run(tmp_path, scenario)


def test_the_longest_poll_fits(tmp_path):
    options = "\n".join("🏳️‍🌈" * 9 + chr(0x4E00 + i) for i in range(25))

    async def scenario(site):
        base = await site.fill(about={"title": "🦊" * 150, "options": options})
        await site.confirm(base)
        assert len(site.created[0][3]["option_lines"].splitlines()) == 25

    _run(tmp_path, scenario)


def test_the_time_zones():
    zones = new_poll.zones()
    names = [name for region in zones.values() for name in region]
    assert {"Europe/Paris", "America/Montreal", "Asia/Tokyo", "Pacific/Auckland"} <= set(names)
    assert not any(name.startswith(("Etc", "US/", "posix")) for name in names)


def test_plain_texts():
    assert new_poll.plain(r"**a\*b\_c** and `5,3,1`") == "a*b_c and 5,3,1"
    assert "`" not in new_poll.plain(i18n.ballot_error(v.BallotError("Points must be whole numbers, like `5,3,1`."), "fr"))
