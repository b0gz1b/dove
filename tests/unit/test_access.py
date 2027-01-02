"""Permission checks that take a member instead of an interaction (issue #231)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import access

CREATOR, OTHER = 3, 4
MANAGER = discord.Permissions(manage_guild=True)
NOBODY = discord.Permissions.none()


def _poll(**fields):
    return SimpleNamespace(**{"id": 1, "channel_id": 2, "creator_id": CREATOR,
                              "eligible_role_id": None, "status": "open"} | fields)


def _member(number=OTHER, *roles):
    return SimpleNamespace(id=number, roles=[SimpleNamespace(id=role) for role in roles])


def _channel(kind=discord.TextChannel, private=False, **permissions):
    channel = MagicMock(spec=kind)
    channel.permissions_for.return_value = discord.Permissions(**permissions)
    if kind is discord.Thread:
        channel.is_private.return_value = private
        channel.fetch_member = AsyncMock()
    return channel


def _error(kind, code=0):
    return kind(MagicMock(status=404, reason=""), {"code": code, "message": ""})


def _can_see(member, permissions=NOBODY, *, cached=None, fetched=None, status="open", **how):
    guild = MagicMock()
    guild.get_channel_or_thread.return_value = cached
    guild.fetch_channel = AsyncMock(
        side_effect=fetched if isinstance(fetched, Exception) else None, return_value=fetched
    )
    return asyncio.run(access.can_see(guild, member, _poll(status=status), permissions, **how))


def test_only_the_required_role_can_vote():
    e = _poll()
    assert access.is_eligible(_member(), e)
    e.eligible_role_id = 7
    assert access.is_eligible(_member(OTHER, 6, 7), e)
    assert not access.is_eligible(_member(OTHER, 6), e)
    assert not access.is_eligible(_member(CREATOR), e)


def test_the_creator_and_server_managers_can_manage():
    assert access.can_manage(_member(CREATOR), _poll(), NOBODY)
    assert access.can_manage(_member(), _poll(), MANAGER)
    assert not access.can_manage(_member(), _poll(), NOBODY)
    assert not access.can_manage(_member(), _poll(), None)


@pytest.mark.parametrize("channel, expected", [
    (_channel(view_channel=True), True),
    (_channel(), False),
    (_channel(discord.VoiceChannel, view_channel=True), False),
    (_channel(discord.VoiceChannel, view_channel=True, connect=True), True),
    (_channel(discord.Thread, view_channel=True), True),
    (_channel(discord.Thread, private=True, view_channel=True, manage_threads=True), True),
    (_channel(discord.Thread, private=True), False),
])
def test_seeing_the_channel_is_seeing_the_poll(channel, expected):
    assert _can_see(_member(), cached=channel) is expected
    assert _can_see(_member(), fetched=channel) is expected
    # Managing the server doesn't show a poll whose channel is hidden.
    assert _can_see(_member(), MANAGER, cached=channel) is expected


@pytest.mark.parametrize("error, expected", [
    (None, True),
    (_error(discord.NotFound, 10007), False),  # not in the thread
    (discord.DiscordException(), None),
    (TimeoutError(), None),
])
def test_discord_is_asked_who_is_in_a_private_thread(error, expected):
    thread = _channel(discord.Thread, private=True, view_channel=True)
    thread.fetch_member.side_effect = error

    assert _can_see(_member(), cached=thread) is expected
    thread.fetch_member.assert_awaited_once_with(OTHER)


@pytest.mark.parametrize("error", [
    _error(discord.NotFound, 10003), _error(discord.Forbidden, 50001),
])
def test_a_poll_whose_channel_is_gone_is_only_shown_to_those_who_manage_it(error):
    assert _can_see(_member(CREATOR), fetched=error) is True
    assert _can_see(_member(), MANAGER, fetched=error) is True
    assert _can_see(_member(), fetched=error) is False


def test_managing_a_poll_is_not_enough_when_discord_cannot_say():
    assert _can_see(_member(CREATOR), MANAGER, fetched=OSError()) is None


@pytest.mark.parametrize("status", ["closed", "cancelled"])
@pytest.mark.parametrize("where", ["cached", "fetched"])
def test_finished_polls_take_the_right_to_read_old_messages(status, where):
    recent, old = _channel(view_channel=True), _channel(view_channel=True, read_message_history=True)

    assert _can_see(_member(), **{where: recent}) is True
    assert _can_see(_member(), **{where: recent}, status=status) is False
    assert _can_see(_member(), **{where: old}, status=status) is True
    assert _can_see(_member(CREATOR), **{where: recent}, status=status) is True
    assert _can_see(_member(), MANAGER, **{where: recent}, status=status) is True
    # They used its message, so it is on their screen.
    assert _can_see(_member(), **{where: recent}, status=status, shown=True) is True
    assert _can_see(_member(), **{where: _channel(read_message_history=True)}, status=status) is False


def test_old_messages_of_a_thread_whose_channel_is_unknown():
    thread = _channel(discord.Thread)
    thread.permissions_for.side_effect = discord.ClientException()

    assert _can_see(_member(), cached=thread, status="closed") is False
    assert _can_see(_member(CREATOR), cached=thread, status="closed") is True
