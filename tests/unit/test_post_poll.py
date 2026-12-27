"""Creating a poll without a command, as the website will (#231)."""

import asyncio
import collections
import datetime
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import discord
import pytest

import access
import bot
import i18n
import new_poll
import voting as v
from store import Store

REAL_SLEEP = asyncio.sleep
GUILD, CHANNEL, BOT, MEMBER, ROLE = 1, 10, 50, 99, 5
P = discord.Permissions
MAY_CREATE = P(view_channel=True, send_messages=True, send_messages_in_threads=True,
               use_application_commands=True)
MAY_RUN = MAY_CREATE | P(embed_links=True, read_message_history=True)


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "_close_locks", {})
    monkeypatch.setattr(bot, "_visitor_requests", collections.Counter())
    monkeypatch.setattr(bot.asyncio, "sleep", AsyncMock())
    return store


# discord.py's own objects, so that it computes the permissions.


def _role(number, permissions=P.none(), **fields):
    return {"id": number, "name": str(number), "permissions": str(permissions.value), "position": 1,
            "color": 0, "colors": {"primary_color": 0}, "hoist": False, "managed": False,
            "mentionable": False, "flags": 0, **fields}


def _person(guild, number, *roles, timeout=False, **fields):
    until = discord.utils.utcnow() + datetime.timedelta(hours=1)
    return discord.Member(guild=guild, state=guild._state, data={
        "user": {"id": number, "username": "someone", "discriminator": "0", "avatar": None},
        "roles": list(roles), "joined_at": None, "flags": 0,
        "communication_disabled_until": until.isoformat() if timeout else None, **fields,
    })


# Without slots, so that the tests can replace their requests to Discord.
Guild = type("Guild", (discord.Guild,), {})
Text = type("Text", (discord.TextChannel,), {})
Voice = type("Voice", (discord.VoiceChannel,), {})
Forum = type("Forum", (discord.ForumChannel,), {})
Category = type("Category", (discord.CategoryChannel,), {})
Thread = type("Thread", (discord.Thread,), {})


def _server(everyone=MAY_RUN, *, role=P.none(), mentionable=False):
    """A server where the bot, like everyone, has the permissions `everyone`."""
    state = MagicMock(self_id=BOT, shard_count=None)
    state.user.id = BOT
    state.store_user = lambda data: discord.User(state=state, data=data)
    guild = Guild(state=state, data={"id": GUILD, "name": "Server", "owner_id": 7, "roles": [
        _role(GUILD, everyone), _role(ROLE, role, mentionable=mentionable),
    ]})
    guild._add_member(_person(guild, BOT))
    return guild


def _channel(guild, kind=Text, *, denied=P.none(), to=MEMBER):
    channel = kind(state=guild._state, guild=guild, data={
        "id": CHANNEL, "type": 0, "name": "polls", "position": 0, "bitrate": 1, "user_limit": 0,
        "permission_overwrites": [{"id": to, "type": 1, "allow": "0", "deny": str(denied.value)}],
    })
    guild._add_channel(channel)
    channel.send = AsyncMock(return_value=SimpleNamespace(id=500))
    return channel


def _thread(guild, *, private=False, locked=False, parent=True, denied=P.none()):
    if parent:
        _channel(guild, Forum, denied=denied)
    thread = Thread(guild=guild, state=guild._state, data={
        "id": 11, "parent_id": CHANNEL, "owner_id": 7, "name": "thread",
        "type": 12 if private else 11, "message_count": 0, "member_count": 0,
        "thread_metadata": {
            "archived": False, "auto_archive_duration": 60, "locked": locked,
            "archive_timestamp": "2026-01-01T00:00:00+00:00",
        },
    })
    thread.send = AsyncMock(return_value=SimpleNamespace(id=500))
    thread.fetch_member = AsyncMock()
    return thread


def _error(kind, status, code=0):
    return kind(MagicMock(status=status, reason=""), {"code": code, "message": ""})


def _allowed(member, channel):
    return asyncio.run(access.can_create_without_command(member, channel))


def _client(channel, rules=()):
    """`rules`: the server's Integrations settings, or the error that Discord gives."""
    client = MagicMock(application_id=BOT)
    client.get_channel.return_value = channel
    client.get_guild.return_value = channel.guild
    client.http.get_guild_application_command_permissions = AsyncMock(
        side_effect=[rules] if isinstance(rules, Exception) else lambda *_: list(rules)
    )
    return client


def _post(channel, member=None, rules=(), **poll):
    client = _client(channel, rules)
    member = member or _person(channel.guild, MEMBER)
    poll = {"title": "Drinks", "rule_key": "approval", "option_lines": "Tea\nCoffee"} | poll
    return asyncio.run(bot.post_poll(client, member, channel, **poll))


# Who can create a poll


@pytest.mark.parametrize("kind", [Text, Voice])
def test_someone_who_can_write_and_use_commands_can_create_a_poll(kind):
    guild = _server(MAY_CREATE | P(connect=True))
    assert _allowed(_person(guild, MEMBER), _channel(guild, kind)) is True


@pytest.mark.parametrize(("kind", "denied"), [
    (Text, P(view_channel=True)),
    (Text, P(send_messages=True)),
    (Text, P(use_application_commands=True)),
    (Voice, P(connect=True)),
    (Forum, P.none()),  # only its threads have messages
    (Category, P.none()),
])
def test_others_cannot(kind, denied):
    guild = _server(MAY_CREATE | P(connect=True))
    assert _allowed(_person(guild, MEMBER), _channel(guild, kind, denied=denied)) is False


def test_nobody_creates_a_poll_during_a_timeout():
    guild = _server()
    assert _allowed(_person(guild, MEMBER, timeout=True), _channel(guild)) is False


def test_the_permissions_of_another_server_are_worth_nothing():
    guild, other = _server(), _server(P.all())
    other.id = 2
    assert _allowed(_person(other, MEMBER), _channel(guild)) is False


def test_threads():
    guild = _server()
    member = _person(guild, MEMBER)
    assert _allowed(member, _thread(guild)) is True
    assert _allowed(member, _thread(guild, denied=P(send_messages=True))) is True
    assert _allowed(member, _thread(guild, denied=P(send_messages_in_threads=True))) is False
    assert _allowed(member, _thread(guild, locked=True)) is False

    guild = _server(role=P(manage_threads=True))
    moderator = _person(guild, MEMBER, ROLE)
    assert _allowed(moderator, _thread(guild, locked=True)) is True


@pytest.mark.parametrize(("answer", "allowed"), [
    (None, True),
    (_error(discord.NotFound, 404), False),
    (_error(discord.Forbidden, 403), False),
    (_error(discord.DiscordServerError, 503), None),
    (OSError(), None),
])
def test_a_private_thread_is_only_for_its_members(answer, allowed):
    guild = _server()
    thread = _thread(guild, private=True)
    thread.fetch_member.side_effect = answer

    assert _allowed(_person(guild, MEMBER), thread) is allowed


def test_a_thread_whose_parent_is_unknown_is_not_open_to_all():
    guild = _server()
    assert _allowed(_person(guild, MEMBER), _thread(guild, parent=False)) is None


def test_the_channels_to_choose_from():
    guild = _server()
    member, thread = _person(guild, MEMBER), _thread(guild)  # in a forum, which can't have a poll
    guild._add_thread(thread)
    assert access.channels_for_polls(guild, member) == [thread]
    guild._remove_thread(thread)
    guild._add_thread(_thread(guild, private=True))
    assert access.channels_for_polls(guild, member) == []

    channel = _channel(guild)
    assert access.channels_for_polls(guild, member) == [channel]
    assert access.channels_for_polls(guild, _person(guild, MEMBER, timeout=True)) == []
    assert access.channels_for_polls(guild, member) == [channel]
    for denied, to in [(P(send_messages=True), MEMBER), (P(embed_links=True), BOT)]:
        _channel(guild, denied=denied, to=to)
        assert access.channels_for_polls(guild, member) == []


# Posting it


def test_the_poll_is_saved_and_posted(store):
    asyncio.run(store.set_guild_setting(GUILD, "language", "fr"))
    channel = _channel(_server())

    with bot._in_language("en"):  # that of the visitor, not of the server
        e = _post(channel, duration_minutes=60)

    assert e.is_open and (e.guild_id, e.channel_id, e.creator_id) == (GUILD, CHANNEL, MEMBER)
    assert Store(store.path).get(e.id).message_id == e.message_id == 500
    channel.send.assert_awaited_once()
    (text,), sent = channel.send.await_args
    assert text == "Sondage créé par <@99>"
    assert sent["allowed_mentions"].to_dict() == {"parse": []}
    assert len(sent["nonce"]) <= 25
    assert sent["embed"].title == "Drinks"
    assert sent["embed"].fields[1].name == "Méthode de vote"
    assert f"ballot:vote:{e.id}" in [item.custom_id for item in sent["view"].children]


def test_the_message_is_the_one_of_the_command(store):
    channel = _channel(_server())
    _post(channel)
    interaction = MagicMock(guild_id=GUILD, channel_id=CHANNEL, app_permissions=P.all())
    interaction.user.id = MEMBER
    interaction.response.send_message = AsyncMock(return_value=SimpleNamespace(message_id=501))

    asyncio.run(bot._create_poll(
        interaction, title="Drinks", rule_key="approval", option_lines="Tea\nCoffee"
    ))

    web, command = channel.send.await_args.kwargs, interaction.response.send_message.await_args.kwargs
    assert web["embed"].to_dict() == command["embed"].to_dict() | {
        "footer": {"text": web["embed"].footer.text}  # the number of the poll
    }
    assert len(web["view"].children) == len(command["view"].children)


def _rule(number, allowed, about=GUILD, kind=1):
    return {"id": str(number), "permissions": [{"id": str(about), "type": kind, "permission": allowed}]}


ELECTION = 77


@pytest.mark.parametrize(("rules", "limited"), [
    ([], False),
    ([_rule(ELECTION, True)], False),  # nobody is kept out
    ([_rule(ELECTION, False)], True),
    ([_rule(BOT, False)], True),  # all of DOVE's commands
    ([_rule(ELECTION, False, about=CHANNEL, kind=3)], True),
    ([_rule(78, False)], False),  # another command
])
def test_the_limits_of_a_server_on_the_command_apply(store, monkeypatch, rules, limited):
    monkeypatch.setitem(bot._command_ids, "election", ELECTION)
    channel = _channel(_server())
    if limited:
        _refused(channel, "limits who can use `/election`", rules=rules)
    else:
        assert _post(channel, rules=rules).message_id == 500


def test_the_limits_do_not_apply_to_those_who_manage_the_server(store):
    guild = _server(role=P(manage_guild=True))

    _post(_channel(guild), _person(guild, MEMBER, ROLE), rules=[_rule(BOT, False)])


def test_nothing_is_posted_when_discord_does_not_give_the_limits(store):
    _refused(_channel(_server()), "couldn't check your permissions",
             rules=_error(discord.DiscordServerError, 503))


def test_a_closing_time_is_kept_as_chosen(store):
    closes_at = int(time.time()) + 7200
    e = _post(_channel(_server()), closes_at=closes_at, reminder_minutes=60)

    assert (e.closes_at, e.options["planned_duration"]) == (closes_at, 120)

    with pytest.raises(v.BallotError, match="must last"):
        _post(_channel(_server()), closes_at=time.time() - 5)


def _from_website(client, channel_id=CHANNEL, **poll):
    poll = {"title": "Drinks", "rule_key": "approval", "option_lines": "Tea\nCoffee"} | poll
    return bot.create_from_website(client, GUILD, MEMBER, channel_id, **poll)


def test_the_website_asks_for_current_roles(store):
    channel = _channel(_server())
    guild = channel.guild
    guild._add_member(_person(guild, MEMBER))
    guild.fetch_member = AsyncMock(return_value=_person(guild, MEMBER, timeout=True))
    with pytest.raises(v.BallotError, match="doesn't let you act"):
        asyncio.run(_from_website(_client(channel)))

    guild.fetch_member = AsyncMock(return_value=_person(guild, MEMBER))
    assert asyncio.run(_from_website(_client(channel))).creator_id == MEMBER
    with pytest.raises(v.BallotError, match="no longer available"):
        asyncio.run(_from_website(_client(channel), 404))


@pytest.mark.parametrize(("failure", "reason"), [
    (_error(discord.NotFound, 404), "no longer in this server"),
    (OSError(), "couldn't check your permissions"),
])
def test_the_website_refuses_someone_unknown(store, failure, reason):
    channel = _channel(_server())
    channel.guild.fetch_member = AsyncMock(side_effect=failure)

    with pytest.raises(v.BallotError, match=reason):
        asyncio.run(_from_website(_client(channel)))
    assert store.elections == {}


@pytest.mark.parametrize("failing", [False, True])
def test_nobody_floods_a_server_from_the_website(store, monkeypatch, failing):
    monkeypatch.setattr(bot, "VISITOR_PERIOD", 0.2)
    channel = _channel(_server())
    channel.guild.fetch_member = AsyncMock(return_value=_person(channel.guild, MEMBER))
    if failing:
        channel.send.side_effect = REFUSED

    async def ask(times):
        """Send forms all at once. Return how many reached Discord."""
        channel.guild.fetch_member.reset_mock()
        answers = await asyncio.gather(
            *(_from_website(_client(channel)) for _ in range(times)), return_exceptions=True)
        refused = [str(answer) for answer in answers if isinstance(answer, v.BallotError)]
        assert all("many changes in a short time" in reason for reason in refused)
        assert channel.guild.fetch_member.await_count == times - len(refused)
        return times - len(refused)

    async def scenario():
        assert await ask(25) == bot.MAX_CREATIONS
        await store.delete(*store.elections.values())
        assert await ask(1) == 0  # deleting polls doesn't make room
        await REAL_SLEEP(0.3)
        assert await ask(1) == 1
        assert sum(bot._visitor_requests.values()) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("fields", [
    {"pending": True}, {"flags": discord.MemberFlags(automod_quarantined_username=True).value},
])
def test_someone_whom_discord_keeps_from_acting(store, fields):
    guild = _server()
    channel, member = _channel(guild), _person(guild, MEMBER, **fields)
    assert _allowed(member, channel) is False
    assert access.channels_for_polls(guild, member) == []
    guild.fetch_member = AsyncMock(return_value=member)
    with pytest.raises(v.BallotError, match="doesn't let you act"):
        asyncio.run(_from_website(_client(channel)))


def test_a_visitor_who_leaves_does_not_stop_the_poll(store):
    channel = _channel(_server())
    channel.guild.fetch_member = AsyncMock(return_value=_person(channel.guild, MEMBER))

    async def scenario():
        visit = asyncio.create_task(_from_website(_client(channel)))
        while not bot._closing_tasks:
            await REAL_SLEEP(0)
        visit.cancel()
        await asyncio.gather(*bot._closing_tasks)

    asyncio.run(scenario())
    assert [e.message_id for e in store.elections.values()] == [500]


def _refused(channel, reason, member=None, **poll):
    with pytest.raises(v.BallotError, match=reason) as refusal:
        _post(channel, member, **poll)
    assert bot.store.elections == {}
    channel.send.assert_not_awaited()
    return i18n.ballot_error(refusal.value, "fr")


def test_refusals_create_nothing(store):
    guild = _server()
    channel = _channel(guild)
    _refused(channel, "title must", title="")
    _refused(channel, "can't create polls", _person(guild, MEMBER, timeout=True))
    _refused(channel, "role chosen", eligible_role_id=404)

    thread = _thread(guild, private=True)
    thread.fetch_member.side_effect = OSError()
    _refused(thread, "couldn't check your permissions")


def test_the_bot_needs_permissions_that_a_command_does_not(store):
    channel = _channel(_server(), denied=P(embed_links=True, read_message_history=True), to=BOT)

    assert _refused(channel, "Embed Links.*Read Message History") == (
        "DOVE a besoin de ces permissions dans ce salon : **Intégrer des liens**, "
        "**Voir les anciens messages**."
    )


@pytest.mark.parametrize("may", [True, False])
def test_only_those_who_can_mention_the_role_make_the_bot_do_it(store, may):
    channel = _channel(_server(mentionable=may))
    if not may:
        return _refused(channel, "can't mention", eligible_role_id=ROLE, mention_role=True)

    _post(channel, eligible_role_id=ROLE, mention_role=True)

    poll, opening = channel.send.await_args_list
    assert poll.kwargs["allowed_mentions"].to_dict() == {"parse": []}
    assert opening.args[0].startswith("<@&5> Voting is open")


LOST = aiohttp.ServerDisconnectedError()
NO_CONNECTION = aiohttp.ClientConnectorError(MagicMock(), OSError())
REFUSED = _error(discord.Forbidden, 403)
BROKEN = _error(discord.DiscordServerError, 503)


@pytest.mark.parametrize("failure", [LOST, NO_CONNECTION, BROKEN, TimeoutError()])
def test_a_second_try_cannot_post_the_poll_twice(store, failure):
    channel = _channel(_server())
    channel.send.side_effect = [failure, SimpleNamespace(id=500)]

    assert _post(channel).message_id == 500

    first, second = channel.send.await_args_list
    assert first.kwargs["nonce"] == second.kwargs["nonce"]


@pytest.mark.parametrize(("failures", "raised"), [
    ([REFUSED], discord.Forbidden),
    ([NO_CONNECTION, NO_CONNECTION], aiohttp.ClientConnectorError),
    ([NO_CONNECTION, REFUSED], discord.Forbidden),
    ([ValueError()], ValueError),
])
def test_a_poll_that_was_not_posted_is_deleted(store, failures, raised):
    channel = _channel(_server())
    channel.send.side_effect = failures

    with pytest.raises(raised):
        _post(channel)

    assert store.elections == {} and Store(store.path).elections == {}


@pytest.mark.parametrize("failures", [
    [LOST, LOST], [BROKEN, BROKEN], [LOST, NO_CONNECTION], [LOST, REFUSED],
])
def test_a_poll_that_may_have_been_posted_is_kept(store, failures):
    channel = _channel(_server())
    channel.send.side_effect = failures

    with pytest.raises(new_poll.MaybePosted) as raised:
        _post(channel)

    assert store.get(raised.value.election.id) is raised.value.election


def test_a_poll_works_even_if_its_message_number_is_not_saved(store, monkeypatch):
    channel = _channel(_server())
    monkeypatch.setattr(store, "save", AsyncMock(side_effect=[None, OSError("disk full")]))

    e = _post(channel)

    assert e.message_id == 500 and store.get(e.id) is e
