"""What a server member may see and do with a poll. No interaction needed, only the member."""

from __future__ import annotations

import logging

import aiohttp
import discord

from store import FINISHED, Election

log = logging.getLogger("ballotbot")

# What a Discord request can raise, including when the network is down.
DISCORD_ERRORS = (discord.DiscordException, aiohttp.ClientError, OSError, TimeoutError)


def is_eligible(member: discord.Member, e: Election) -> bool:
    """Tell whether someone has the role that a poll requires to vote, if any."""
    return e.eligible_role_id is None or any(
        role.id == e.eligible_role_id for role in member.roles
    )


def can_manage(
    member: discord.Member, e: Election, permissions: discord.Permissions | None
) -> bool:
    """Tell whether someone can run a poll: its creator, or a person who manages the server.

    `permissions` are theirs: those of an interaction, or `member.guild_permissions`.
    """
    return member.id == e.creator_id or bool(permissions and permissions.manage_guild)


def can_see_channel(channel, member: discord.Member) -> bool | None:
    """Tell whether someone can see a poll's channel. None: only Discord can tell."""
    if channel is None:
        return None
    try:
        permissions = channel.permissions_for(member)
    except discord.ClientException:  # a thread whose parent channel isn't cached
        return None
    if not permissions.view_channel:
        return False
    # Reading the chat of a voice channel also takes the right to join it.
    if isinstance(channel, discord.VoiceChannel | discord.StageChannel) and not permissions.connect:
        return False
    if isinstance(channel, discord.Thread) and channel.is_private():
        if permissions.manage_threads:
            return True
        # Not channel.members: without the members intent, it can keep people who left.
        return None
    return True


def can_find(
    channel, member: discord.Member, e: Election, permissions: discord.Permissions | None
) -> bool | None:
    """Tell whether someone can see a poll through its channel. None: only Discord can tell.

    `permissions` are the same as for `can_manage`.
    """
    return can_see_channel(channel, member) if reads_history(channel, member, e, permissions) else False


def reads_history(
    channel, member: discord.Member, e: Election, permissions: discord.Permissions | None
) -> bool:
    """Tell whether a poll is recent enough for someone: a finished one also takes the right to
    read the old messages of its channel, except for those who manage it."""
    if e.status not in FINISHED or can_manage(member, e, permissions) or channel is None:
        return True  # without the channel, `can_see` asks Discord for it
    try:
        return channel.permissions_for(member).read_message_history
    except discord.ClientException:  # a thread whose parent channel isn't cached
        return False


async def can_see(
    guild: discord.Guild,
    member: discord.Member,
    e: Election,
    permissions: discord.Permissions | None,
    *,
    shown: bool = False,
) -> bool | None:
    """Tell whether someone can see a poll, asking Discord if needed. None: it couldn't say, so
    don't show the poll.

    Without the members intent, the roles of a cached member can be out of date. Pass the member
    of an interaction, or one just fetched. `permissions` are the same as for `can_manage`.
    `shown`: a message about this poll is on their screen, so only its channel matters.
    """
    try:
        channel = guild.get_channel_or_thread(e.channel_id) or await guild.fetch_channel(
            e.channel_id
        )
        known = (
            can_see_channel(channel, member) if shown
            else can_find(channel, member, e, permissions)
        )
        if known is None:
            await channel.fetch_member(member.id)  # NotFound if not in the thread
            known = True
        return known
    except (discord.NotFound, discord.Forbidden) as exc:
        # The channel was deleted or is closed to the bot: its poll can still be managed.
        # Any other NotFound means that the person isn't in the thread.
        channel_is_gone = isinstance(exc, discord.Forbidden) or exc.code == 10003
        return channel_is_gone and can_manage(member, e, permissions)
    except DISCORD_ERRORS as exc:
        log.warning("Couldn't check who can see election %s: %s", e.id, exc)
        return None
