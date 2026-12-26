"""The switch of the website for each server, and the links to it from Discord (#231)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from test_dashboard import _error, _guild, _own_locks, _poll, _run
from test_election_features import _interaction

import access
import bot
import services
import sign_in
import web
from store import Store

__all__ = ["_own_locks"]  # a fixture that applies by itself

ADDRESS = "https://dove.example.org"


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "polls.db"))
    monkeypatch.setattr(bot, "store", store)
    return store


@pytest.fixture
def website(store, monkeypatch):
    """The bot with a website that runs."""
    website = web.Website(web.BotFacts(store=lambda: store))
    website._runner = SimpleNamespace(app=web.make_app(web.Settings(ADDRESS)))
    monkeypatch.setattr(bot.bot, "website", website)
    return website


def _set(website, *, manager=True, **options):
    interaction = _interaction(7)
    interaction.permissions = discord.Permissions(manage_guild=manager)
    interaction.client.website = website
    asyncio.run(bot.set_website.callback(interaction, **options))
    call = interaction.response.send_message.await_args
    assert call.kwargs["ephemeral"]
    return call.args[0]


def test_the_website_shows_a_server_until_an_admin_says_no(store, website):
    assert services.website_is_on(store, 1)
    said = _set(website)
    assert "shows this server's polls" in said and f"{ADDRESS}/servers/1" in said
    assert "website" not in store.guild_settings.get("1", {})  # looking changes nothing

    assert "doesn't show" in _set(website, show=False)
    assert "doesn't show" in _set(website)
    assert not services.website_is_on(Store(store.path), 1) and services.website_is_on(store, 2)

    assert "shows this server's polls" in _set(website, show=True)
    assert services.website_is_on(Store(store.path), 1)


def test_only_admins_change_the_switch(store, website):
    assert "Manage Server" in _set(website, manager=False, show=False)
    assert services.website_is_on(store, 1)


def test_the_answer_says_that_the_website_is_down(store):
    assert "isn't running" in _set(web.Website(), show=True)


@pytest.mark.parametrize("address, offered", [("", False), (ADDRESS, True), ("wrong", True)])
def test_the_command_exists_only_with_a_website(monkeypatch, address, offered):
    monkeypatch.setenv("WEB_BASE_URL", address)
    monkeypatch.delenv("DEV_GUILD_ID", raising=False)
    monkeypatch.setattr(web.Website, "start", AsyncMock())
    names = [command.name for command in bot.settings.commands]

    async def scenario():
        client = bot.BallotBot()
        client.tree.sync = AsyncMock(return_value=[])
        client.auto_close.start = MagicMock()
        await client.setup_hook()

    try:
        asyncio.run(scenario())
        assert [command.name for command in bot.settings.commands] == [
            name for name in names if name != "website" or offered
        ]
    finally:
        if bot.settings.get_command("website") is None:
            bot.settings.add_command(bot.set_website)


def _links(e):
    view = bot._results_view(e, bot.tally(e)).get("view")
    return [item.url for item in view.children if getattr(item, "url", None)] if view else []


def test_results_link_to_the_page_of_the_poll(store, website, monkeypatch):
    fields = {"status": "closed", "channel": 5}
    e = asyncio.run(_poll(store, "Next book", ballots={"8": "Dune"}, **fields))
    assert _links(e) == [f"{ADDRESS}/servers/1/polls/{e.id}"]
    channel = MagicMock(send=AsyncMock())
    client = MagicMock()
    client.get_channel.return_value = channel
    asyncio.run(bot._publish_results(client, e, bot.tally(e)))
    assert channel.send.await_args.kwargs["view"].children[-1].url.endswith(f"/polls/{e.id}")

    assert _links(asyncio.run(_poll(store, "Nobody", **fields))) == []
    _set(website, show=False)
    assert _links(e) == []
    _set(website, show=True)
    monkeypatch.setattr(bot.bot, "website", web.Website())
    assert _links(e) == []


def test_a_server_turned_off_shows_nothing(tmp_path):
    async def scenario(site):
        await _poll(site.store, "Next book", status="closed", ballots={"8": "Dune"})
        await _poll(site.store, "Elsewhere", guild=2)
        await site.store.set_guild_setting(1, "website", False)
        for path in ("", "/polls/1", "/polls/9", "/polls/1/methods", "/polls/1/ballots",
                     "/polls/1/files/csv"):
            page = await site.page("/servers/1" + path, 403)
            assert "This server doesn't use the website" in page and "Next book" not in page
        page = await site.page("/")
        assert "Polls not shown on this website" in page and "1 poll waiting" in page
        await site.page("/servers/2")
        await site.store.set_guild_setting(1, "website", True)
        assert "Next book" in await site.page("/servers/1")

    _run(tmp_path, scenario, _guild(1, manager=True), _guild(2, "Chess Club"))


def test_people_outside_a_server_do_not_learn_that_it_is_off(tmp_path):
    guild = _guild()
    guild.fetch_member.side_effect = _error(discord.NotFound, 10007)

    async def scenario(site):
        await site.store.set_guild_setting(1, "website", False)
        assert await site.page("/servers/1", 404) == await site.page("/servers/3", 404)
        assert "Book Club" not in await site.page("/")

    _run(tmp_path, scenario, guild, _guild(2, "Chess Club"))


@pytest.mark.parametrize("address, shown", [
    ("https://example.org/privacy", True), (None, False), ("", False), ("javascript:alert(1)", False),
])
def test_every_page_links_to_the_privacy_policy_of_the_bot(tmp_path, address, shown):
    async def scenario(site):
        site.app[web._FACTS] = facts
        for path, status in (("/", 200), ("/servers/9", 200)):
            page = await site.page(path, status)
            assert ("Privacy policy" in page) == shown
            assert not address or (f'href="{address}"' in page) == shown

    facts = web.BotFacts(privacy_policy=lambda: address)
    _run(tmp_path, scenario, _guild(), signed_in=False)


def test_ended_sessions_are_forgotten_without_a_visit(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "CLEAN_UP_EVERY", 0.01)

    async def scenario(site):
        sessions = site.app[web._SESSIONS]
        await asyncio.sleep(0.05)
        assert len(sessions._sessions) == 1
        started = sessions._clock()
        sessions._clock = lambda: started + sign_in.MAX_IDLE + 1
        await asyncio.sleep(0.05)
        assert not sessions._sessions

    _run(tmp_path, scenario, _guild())


def test_the_privacy_policy_gives_the_real_limits():
    policy = (web.PAGES.parent / "PRIVACY.md").read_text(encoding="utf-8")
    assert (sign_in.MAX_AGE, sign_in.MAX_IDLE) == (12 * 3600, 2 * 3600)
    assert (sign_in.ATTEMPT_AGE, access.Answers.KEEP) == (600, 60)
    for text in ("12 hours after", "after 2 hours", "10 minutes at most", "for 60 seconds",
                 "12 heures après", "après 2 heures", "10 minutes au plus", "60 secondes"):
        assert text in policy
