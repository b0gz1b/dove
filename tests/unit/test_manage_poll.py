"""Managing a poll on the website (#231): the pages, then what the bot does."""

import asyncio
import re
import time
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import discord
import pytest
from test_dashboard import CREATOR, HIDDEN, ME, ROLE, _error, _own_locks, _poll
from test_new_poll import POLLS, _run, _server
from test_poll_page import _text
from test_post_poll import (
    CHANNEL, GUILD, MAY_RUN, MEMBER, REAL_SLEEP, P, _channel, _client, _person,
)
from test_post_poll import _server as _real_server
from test_post_poll import store as store  # a fixture

import bot
import services
import voting as v
from store import OptionSubmission, Store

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


@pytest.mark.parametrize("action, refused", [
    ("start", True), ("cancel", True), ("edit", True), ("close", False),
])
def test_a_server_can_limit_who_uses_the_commands(store, monkeypatch, action, refused):
    monkeypatch.setattr(bot, "_announce_results", AsyncMock())
    channel, e = _setup(status="draft" if action == "start" else "open")
    rules = [{"id": str(bot._command_ids.get("election")), "permissions": [{"permission": False}]}]
    asked = bot.manage_from_website(_client(channel, rules), GUILD, MEMBER, e.id, action)

    if refused:
        before = e.status
        with pytest.raises(v.BallotError, match="limits who can use"):
            asyncio.run(asked)
        assert e.status == before
    else:
        asyncio.run(asked)
        assert e.status == "closed"


def test_the_pages_follow_these_limits(tmp_path):
    async def scenario(site):
        site.restricted = True
        await _poll(site.store, "Next book", channel=POLLS, creator_id=ME)
        page = await site.get(PAGE)
        assert "limits who can use DOVE's commands" in page and f"{PAGE}/close" in page
        for action in ("cancel", "edit"):
            assert f"{PAGE}/{action}" not in page
            assert "You can't do this here" in await site.get(f"{PAGE}/{action}", 403)
            await site.send(f"{PAGE}/{action}", 403)
        await site.get(f"{PAGE}/close")

    _run(tmp_path, scenario)


def test_a_poll_deleted_while_discord_answers(store, monkeypatch):
    channel, e = _setup(status="draft", mention_role=True, eligible_role_id=ROLE)
    announced = AsyncMock()
    monkeypatch.setattr(bot, "_announce_opening", announced)

    async def slow(*_):
        await store.delete(e)
        return True

    monkeypatch.setattr(bot.access, "can_see", slow)
    with pytest.raises(v.BallotError, match="Poll not found"):
        _manage(channel, e, "start")
    with pytest.raises(v.BallotError, match="Poll not found"):
        asyncio.run(bot.open_election(_client(channel), e))
    announced.assert_not_awaited()


# ---- changing the settings --------------------------------------------------
def _at(minutes):
    """Return the date and the time in some minutes, as a form writes them, and the timestamp."""
    moment = (time.time() + minutes * 60) // 60 * 60
    when = datetime.fromtimestamp(moment, UTC)
    return f"{when:%Y-%m-%d}", f"{when:%H:%M}", moment


def _form(page):
    """Return what a browser would send if nothing was changed in the form."""
    form = page[page.index('<form class="answers"'):]
    form = form[:form.index("</form>")]
    fields = {}
    for tag in re.findall("<input[^>]*>", form):
        name, value = (re.search(f' {part}="(.*?)"', tag) for part in ("name", "value"))
        fields[name[1]] = value[1]
    for name, choices in re.findall(r'<select id="\w+" name="(\w+)".*?>(.*?)</select>', form, re.S):
        chosen = re.search(r'<option(?: value="([^"]*)")? selected>([^<]*)', choices)
        fields[name] = "" if not chosen else chosen[2] if chosen[1] is None else chosen[1]
    del fields["token"]
    return fields


def _notes(site, *answers):
    """Note the changes that the bot is asked for."""
    asked = []

    async def manage(guild_id, user_id, election_id, action, **values):
        values.pop("seen", None)
        asked.append((action, values))
        if answers:
            raise answers[0]

    site.manage = manage
    return asked


def test_a_form_sent_as_it_is_changes_nothing(tmp_path):
    async def scenario(site):
        asked = _notes(site)
        soon = time.time() + 7201.5
        await _poll(site.store, "One", channel=POLLS, creator_id=ME, closes_at=soon, reminder_minutes=45)
        await _poll(site.store, "Two", channel=POLLS, creator_id=ME, status="scheduled", starts_at=soon,
                    options={"duration_minutes": 180}, reminder_minutes=60)
        await _poll(site.store, "Three", channel=POLLS, creator_id=ME, status="submitting")
        await _poll(site.store, "Four", channel=POLLS, creator_id=ME, status="draft")
        for number in range(1, 5):
            address = f"/servers/1/polls/{number}"
            form = _form(await site.get(f"{address}/edit"))
            assert await site.send(f"{address}/edit", **form) == address
            assert await site.get(f"{address}/edit?lang=fr")
        assert asked == []
        assert "45 minutes avant" in await site.get(f"{PAGE}/edit")

    _run(tmp_path, scenario)


def test_each_setting_is_changed(tmp_path):
    async def scenario(site):
        asked = _notes(site)
        await _poll(site.store, "One", channel=POLLS, creator_id=ME, closes_at=time.time() + 90000)
        await _poll(site.store, "Two", channel=POLLS, creator_id=ME, status="draft")
        form = _form(await site.get(f"{PAGE}/edit"))
        date, hour, moment = _at(3000)
        await site.send(f"{PAGE}/edit", **form | {"date": date, "time": hour, "reminder": "60"})
        await site.send(f"{PAGE}/edit", **form | {"date": "", "time": ""})
        form = _form(await site.get("/servers/1/polls/2/edit"))
        await site.send("/servers/1/polls/2/edit", **form | {
            "title": "Our next book", "start_date": date, "start_time": hour, "length": "2",
            "unit": "hours"})
        assert asked == [
            ("edit", {"closes_at": moment, "reminder_minutes": 60}), ("edit", {"duration_minutes": 0}),
            ("edit", {"title": "Our next book", "duration_minutes": 120,
                      "start_at": datetime.fromtimestamp(moment, UTC).isoformat()}),
        ]

    _run(tmp_path, scenario)


@pytest.mark.parametrize("state, typed, field, problem", [
    ("open", {"date": "2020-01-01", "time": "10:00"}, "date", ".*is in the past"),
    ("open", {"date": "2100-01-01", "time": "10:00"}, "date", "from 1 minute to 30 days"),
    ("open", {"date": "2020-01-01", "time": ""}, "date", "both a date and a time"),
    ("open", {"zone": "Mars/Base"}, "zone", "Unknown time zone"),
    ("open", {"reminder": "10080"}, "reminder", "must come after voting opens"),
    ("open", {"date": "", "time": "", "reminder": "60"}, "reminder", "needs a closing time"),
    ("open", {"reminder": "7"}, "reminder", "from the list"),
    ("scheduled", {"title": " "}, "title", "from 1 to 150"),
    ("scheduled", {"start_date": "", "start_time": ""}, "start_date", "when voting opens"),
    ("scheduled", {"start_date": "2020-01-01", "start_time": "10:00"}, "start_date", ".*is in the past"),
    ("scheduled", {"title": "", "length": "x"}, "title", "from 1 to 150"),
    ("scheduled", {"length": "x"}, "length", "whole number"),
    ("scheduled", {"length": "31", "unit": "days"}, "length", "from 1 minute to 30 days"),
    ("scheduled", {"length": "1", "unit": "hours", "reminder": "60"}, "reminder", "must come after"),
])
def test_a_wrong_setting_is_explained(tmp_path, state, typed, field, problem):
    async def scenario(site):
        asked = _notes(site)
        soon = time.time() + 7200
        fields = {"closes_at": soon} if state == "open" else {"starts_at": soon}
        e = await _poll(site.store, "Next book", channel=POLLS, creator_id=ME, status=state, **fields)
        form = _form(await site.get(f"{PAGE}/edit"))
        page = await site.send(f"{PAGE}/edit", 422, **form | typed)
        assert re.search(f'<a href="#{field}">[^<]*{problem}', page), _text(page)
        assert f'id="{field}"' in page and f'id="{field}-problem"' in page
        assert asked == [] and e.title == "Next book"

    _run(tmp_path, scenario)


def test_a_poll_changed_by_someone_else_is_shown_again(tmp_path):
    async def scenario(site):
        asked = _notes(site)
        e = await _poll(site.store, "Next book", channel=POLLS, creator_id=ME, status="draft")
        form = _form(await site.get(f"{PAGE}/edit"))
        services.edit_election(e, title="Next film")
        page = await site.send(f"{PAGE}/edit", 422, **form | {"length": "3"})
        assert "changed in the meantime" in page and 'value="Next film"' in page and asked == []

    _run(tmp_path, scenario)


# ---- correcting the options -------------------------------------------------
def test_the_options_are_corrected(tmp_path):
    async def scenario(site):
        asked = _notes(site)
        await _poll(site.store, "Next book", channel=POLLS, creator_id=ME, status="draft",
                    candidates=["Dune", "<b>Emma"], option_descriptions={"<b>Emma": "By Austen"})
        assert f'href="{PAGE}/option?number=2"' in await site.get(f"{PAGE}/edit")
        page = await site.get(f"{PAGE}/option?number=2")
        assert "By Austen" in page and "can't be undone" in page
        assert "By Austen" not in await site.get(f"{PAGE}/option?number=1")
        for number in ("0", "3", "x", ""):
            assert await site.get(f"{PAGE}/option?number={number}", 303) == f"{PAGE}/edit"
        for sent in ({"action": "rename", "new": "Emma"}, {"action": "remove"},
                     {"action": "remove_description"}, {"action": "rename", "new": "<b>Emma"}):
            assert await site.send(f"{PAGE}/option", name="<b>Emma", **sent) == f"{PAGE}/edit"
        await site.send(f"{PAGE}/option", name="Gone", action="remove")
        await site.send(f"{PAGE}/option", 400, name="Dune", action="explode")
        assert asked == [("rename", {"name": "<b>Emma", "new": "Emma", "language": "en"}),
                         ("remove", {"name": "<b>Emma"}), ("remove_description", {"name": "<b>Emma"})]

    _run(tmp_path, scenario)


def test_a_refused_correction_is_explained(tmp_path):
    async def scenario(site):
        _notes(site, v.BallotError("The poll needs at least two options before voting can open."))
        await _poll(site.store, "Next book", channel=POLLS, creator_id=ME, status="draft")
        page = await site.send(f"{PAGE}/option", 422, name="Dune", action="remove")
        assert "at least two options" in page
        page = await site.send(f"{PAGE}/option", 422, name="Dune", action="rename", new="Emma")
        assert 'id="new-problem"' in page and 'value="Emma"' in page

    _run(tmp_path, scenario)


def test_options_are_fixed_once_voting_opens(tmp_path):
    async def scenario(site):
        asked = _notes(site)
        await _poll(site.store, "Next book", channel=POLLS, creator_id=ME)
        page = await site.get(f"{PAGE}/edit")
        assert "before voting opens" in page and f"{PAGE}/option" not in page
        assert await site.get(f"{PAGE}/option?number=1", 303) == f"{PAGE}/edit"
        assert await site.send(f"{PAGE}/option", name="Dune", action="remove") == f"{PAGE}/edit"
        assert asked == []

    _run(tmp_path, scenario)


@pytest.mark.parametrize("action, values, expected", [
    ("edit", {"title": "Tea or coffee", "duration_minutes": 60}, {"title": "Tea or coffee"}),
    ("rename", {"name": "Dune", "new": "Tea", "language": "en"}, {"candidates": ["Tea", "Emma", "Ulysses"]}),
    ("remove", {"name": "Dune"}, {"candidates": ["Emma", "Ulysses"]}),
    ("remove_description", {"name": "Dune"}, {"option_descriptions": {}}),
])
@pytest.mark.parametrize("saved", [True, False])
def test_the_bot_makes_the_changes(store, monkeypatch, action, values, expected, saved):
    channel, e = _setup(status="draft", candidates=["Dune", "Emma", "Ulysses"],
                        option_descriptions={"Dune": "By Herbert"})
    before = {name: getattr(e, name) for name in expected}
    if not saved:
        monkeypatch.setattr(store, "save", AsyncMock(side_effect=OSError("disk full")))
        monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    asked = bot.manage_from_website(_client(channel), GUILD, MEMBER, e.id, action, **values)
    if saved:
        asyncio.run(asked)
    else:
        with pytest.raises(v.BallotError, match="nothing changed"):
            asyncio.run(asked)
    for name, value in (expected if saved else before).items():
        assert getattr(e, name) == getattr(Store(store.path).get(e.id), name) == value


def test_the_bot_refuses_a_change_made_from_an_old_page(store):
    channel, e = _setup()
    seen = services.settings_version(e)
    closing = time.time() + 7200
    for _ in range(2):
        asked = bot.manage_from_website(
            _client(channel), GUILD, MEMBER, e.id, "edit", seen=seen, closes_at=closing)
        if e.closes_at is None:
            asyncio.run(asked)
            assert e.closes_at == closing
        else:
            with pytest.raises(v.BallotError, match="changed in the meantime"):
                asyncio.run(asked)


# ---- reviewing suggestions --------------------------------------------------
def _suggested(*names, **fields):
    waiting = [OptionSubmission(number, name, "", "7") for number, name in enumerate(names, 1)]
    return {"status": "submitting", "pending_options": waiting, "option_submissions": list(waiting)} | fields


def test_suggestions_are_reviewed(tmp_path):
    async def scenario(site):
        asked = _notes(site)
        e = await _poll(site.store, "Next book", channel=POLLS, creator_id=ME, **_suggested("<i>Ulysses", "Persuasion"))
        e.pending_options[1].description = "By Austen"
        assert "Review 2 suggested options" in await site.get(PAGE)
        page = await site.client.get(f"{PAGE}/suggestions")
        page = await page.text()
        assert "&lt;i&gt;Ulysses" in page and "By Austen" in page
        for number, decision in (("1", "approve"), ("2", "reject")):
            assert await site.send(f"{PAGE}/suggestions", number=number, decision=decision) == f"{PAGE}/suggestions"
        for sent in ({"number": "x", "decision": "reject"}, {"number": "1", "decision": "keep"}, {}):
            await site.send(f"{PAGE}/suggestions", 400, **sent)
        assert asked == [("review", {"submission_id": 1, "accept": True}),
                         ("review", {"submission_id": 2, "accept": False})]
        e.pending_options.clear()
        assert "No suggestions are waiting" in await site.get(f"{PAGE}/suggestions")
        assert "suggested option" not in await site.get(PAGE)

    _run(tmp_path, scenario)


@pytest.mark.parametrize("fields, status", [
    ({"creator_id": CREATOR}, 403), ({"channel": HIDDEN}, 404), ({"status": "open"}, 303),
])
def test_who_reviews_suggestions_and_when(tmp_path, fields, status):
    async def scenario(site):
        asked = _notes(site)
        await _poll(site.store, "Next book",
                    **{"channel": POLLS, "creator_id": ME} | _suggested("Ulysses") | fields)
        await site.get(f"{PAGE}/suggestions", status)
        await site.send(f"{PAGE}/suggestions", status, number="1", decision="approve")
        assert "suggested option" not in await site.get(PAGE, 404 if status == 404 else 200)
        assert asked == []

    _run(tmp_path, scenario)


def test_a_suggestion_that_cannot_be_approved(tmp_path):
    async def scenario(site):
        _notes(site, v.BallotError("This poll already has 25 options, the maximum."))
        await _poll(site.store, "Next book", channel=POLLS, creator_id=ME, **_suggested("Ulysses"))
        page = await site.send(f"{PAGE}/suggestions", 422, number="1", decision="approve")
        assert "already has 25 options" in page and "Ulysses" in page

    _run(tmp_path, scenario)


@pytest.mark.parametrize("accept", [True, False])
@pytest.mark.parametrize("saved", [True, False])
def test_the_bot_reviews_a_suggestion(store, monkeypatch, accept, saved):
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    updated = AsyncMock()
    monkeypatch.setattr(bot, "_update_submission_message", updated)
    channel, e = _setup(**_suggested("Ulysses", "Persuasion"))
    e.pending_options[0].description = "By Joyce"
    if not saved:
        monkeypatch.setattr(store, "save", AsyncMock(side_effect=OSError("disk full")))

    asked = bot.manage_from_website(
        _client(channel), GUILD, MEMBER, e.id, "review", submission_id=1, accept=accept)
    if saved:
        asyncio.run(asked)
    else:
        with pytest.raises(v.BallotError, match="nothing changed"):
            asyncio.run(asked)

    approved = saved and accept
    assert e.candidates == ["Dune", "Emma", "Ulysses"][:3 if approved else 2]
    assert e.option_descriptions == ({"Ulysses": "By Joyce"} if approved else {})
    assert [item.id for item in e.pending_options] == ([2] if saved else [1, 2])
    status = ("approved" if accept else "rejected") if saved else None
    first = e.option_submissions[0]
    assert (first.review_status, first.reviewed_by) == (status, str(MEMBER) if saved else None)
    assert updated.await_count == saved


def test_a_poll_does_not_open_during_a_review_that_fails(store, monkeypatch):
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    channel, e = _setup(**_suggested("Ulysses"))

    save = AsyncMock(side_effect=[OSError("disk full"), None])

    async def slow(*elections):
        await REAL_SLEEP(0.05)
        await save(*elections)

    monkeypatch.setattr(store, "save", slow)

    async def scenario():
        return await asyncio.gather(
            bot.review_suggestion(e, 1, str(MEMBER), accept=True),
            bot.open_election(_client(channel), e), return_exceptions=True)

    refused, opened = asyncio.run(scenario())
    assert "nothing changed" in str(refused)
    assert "Approve or reject every suggestion" in str(opened)  # it waits for a review again
    assert e.status == "submitting" and e.candidates == ["Dune", "Emma"]
