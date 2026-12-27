"""What a server member may see and do with a poll. No interaction needed, only the member."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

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


def can_act(member: discord.Member) -> bool:
    """Tell whether Discord lets someone act in a server, whatever their roles.

    It checks this itself for commands and buttons.
    """
    timed_out = member.is_timed_out() and not member.guild_permissions.administrator
    # `pending`: they haven't accepted the server's rules yet
    return not (member.pending or timed_out or member.flags.automod_quarantined_username)


def can_create(channel, permissions: discord.Permissions) -> bool:
    """Tell whether these permissions allow someone to create a poll in a channel they can see.

    A server's Integrations settings aren't read: they restrict `/election` separately.
    """
    if isinstance(channel, discord.Thread):
        can_write = permissions.send_messages_in_threads and (
            not channel.locked or permissions.manage_threads
        )
    else:
        can_write = permissions.send_messages
    return permissions.use_application_commands and can_write


async def can_create_without_command(member: discord.Member, channel) -> bool | None:
    """Tell whether someone could create a poll in a channel with a command. None: Discord
    couldn't say, so refuse.

    Discord itself checks a command. Here, fetch the member just before, as for `can_see`.
    """
    if not isinstance(channel, discord.abc.Messageable) or channel.guild.id != member.guild.id:
        return False
    if not can_act(member):
        return False
    try:
        seen = can_see_channel(channel, member)
        # Also takes a timeout into account. Raises if the parent of a thread isn't cached.
        if seen is False or not can_create(channel, channel.permissions_for(member)):
            return False
        if seen is None:
            await channel.fetch_member(member.id)  # NotFound if not in the private thread
        return True
    except (discord.NotFound, discord.Forbidden):
        return False
    except DISCORD_ERRORS as exc:
        log.warning("Couldn't check who can create a poll in channel %s: %s", channel.id, exc)
        return None


def missing_permissions(channel, permissions: discord.Permissions) -> list[str]:
    """Name, in English, what DOVE may not do in a channel and needs to run a poll there."""
    needed = {
        "view_channel": "View Channel",
        "send_messages": "Send Messages",
        "embed_links": "Embed Links",
        "read_message_history": "Read Message History",
    }
    if isinstance(channel, discord.Thread):
        del needed["send_messages"]
        needed["send_messages_in_threads"] = "Send Messages in Threads"
    return [label for name, label in needed.items() if not getattr(permissions, name)]


def channels_for_polls(guild: discord.Guild, member: discord.Member) -> list:
    """Return the channels where both this person and DOVE could post a poll, in Discord's order.

    Each is followed by its threads, except private ones: only Discord knows who is in them.
    """
    threads: dict[int, list] = {}
    for thread in guild.threads:
        if not thread.is_private():
            threads.setdefault(thread.parent_id, []).append(thread)
    return [
        channel
        for _, channels in guild.by_category()
        for parent in channels
        for channel in (parent, *threads.get(parent.id, ()))
        if isinstance(channel, discord.abc.Messageable)
        and can_act(member)
        and can_see_channel(channel, member)
        and can_create(channel, channel.permissions_for(member))
        and not missing_permissions(channel, channel.permissions_for(guild.me))
    ]


async def command_is_restricted(client, guild: discord.Guild, command_id: int | None) -> bool:
    """Tell whether a server's Integrations settings keep some people or channels from a command.

    Raises a Discord error if it doesn't answer. Without `command_id`, any command counts.
    """
    rules = await client.http.get_guild_application_command_permissions(
        client.application_id, guild.id
    )
    # Rules for the whole application have its number.
    concerned = {str(client.application_id), str(command_id)}
    return any(
        not permission["permission"]
        for rule in rules if command_id is None or str(rule["id"]) in concerned
        for permission in rule["permissions"]
    )


def can_mention(role: discord.Role | None, permissions: discord.Permissions) -> bool:
    """Say if someone with these permissions could mention this role. @everyone never counts."""
    return (
        role is not None
        and not role.is_default()
        and (role.mentionable or permissions.mention_everyone)
    )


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


async def _ask_now(key: tuple, request: Callable[[], Awaitable]):
    return await request()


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
    ask=_ask_now,
    *,
    shown: bool = False,
) -> bool | None:
    """Tell whether someone can see a poll, asking Discord if needed. None: it couldn't say, so
    don't show the poll.

    Without the members intent, the roles of a cached member can be out of date. Pass the member
    of an interaction, or one just fetched. `permissions` are the same as for `can_manage`.
    `ask` makes the requests to Discord: `Answers.ask` reuses recent answers.
    `shown`: a message about this poll is on their screen, so only its channel matters.
    """
    try:
        channel = guild.get_channel_or_thread(e.channel_id) or await ask(
            ("channel", e.channel_id), lambda: guild.fetch_channel(e.channel_id)
        )
        known = (
            can_see_channel(channel, member) if shown
            else can_find(channel, member, e, permissions)
        )
        if known is None:
            await ask(  # NotFound if not in the thread
                ("thread", channel.id, member.id), lambda: channel.fetch_member(member.id)
            )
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


class TooManyRequests(Exception):
    """Someone's visits already made DOVE ask Discord a lot. Asking again in a minute works."""


class Answers:
    """Asks Discord what the visitors of the website can see, and reuses each answer for a while.

    For reading only: check again before any change. Each request has a key that starts with its
    kind and, unless it is about nobody in particular, ends with the person's ID.
    """

    KEEP = 60  # seconds. PRIVACY.md gives this limit
    TIMEOUT = 5  # with the wait for a turn, and when discord.py waits because of Discord's limits
    MAX_PER_PERSON = 60  # requests in KEEP seconds
    MAX_AT_ONCE = 3  # for the whole website, as Discord's limits are shared with the rest of the bot

    def __init__(self):
        self._tasks: dict[tuple, asyncio.Task] = {}
        self._made: dict[int, int] = {}  # recent requests by person
        self._turns = asyncio.Semaphore(self.MAX_AT_ONCE)

    def has(self, key: tuple) -> bool:
        return key in self._tasks

    async def ask(self, key: tuple, request: Callable[[], Awaitable], person: int):
        """Return the answer to `request`, or raise its error. People asking at once share it.

        A new request counts for `person`, the visitor's ID. Raises TooManyRequests past the limit.
        """
        task = self._tasks.get(key)
        if task is None:
            self._note_request(person)
            task = self._tasks[key] = asyncio.create_task(self._request(request))
            task.add_done_callback(lambda done: self._drop_failure(key, done))
            asyncio.get_running_loop().call_later(self.KEEP, self._expire, key, task)
        return await asyncio.shield(task)  # a visitor who leaves doesn't cancel it for the others

    async def _request(self, request):
        async with asyncio.timeout(self.TIMEOUT), self._turns:
            return await request()

    def _note_request(self, person: int):
        if self._made.get(person, 0) >= self.MAX_PER_PERSON:
            raise TooManyRequests
        self._made[person] = self._made.get(person, 0) + 1
        asyncio.get_running_loop().call_later(self.KEEP, self._forget_request, person)

    def _forget_request(self, person: int):
        self._made[person] -= 1
        if not self._made[person]:
            del self._made[person]

    def _forget(self, key: tuple, task: asyncio.Task):
        if self._tasks.get(key) is task:
            del self._tasks[key]

    def _drop_failure(self, key: tuple, task: asyncio.Task):
        """Keep a refusal, which is an answer, but ask again after any other error."""
        error = None if task.cancelled() else task.exception()
        if task.cancelled() or (
            error and not isinstance(error, discord.NotFound | discord.Forbidden)
        ):
            self._forget(key, task)

    def _expire(self, key: tuple, task: asyncio.Task):
        # A deleted channel never comes back, and a server can have many polls in some.
        deleted = (
            key[0] == "channel" and task.done() and not task.cancelled()
            and getattr(task.exception(), "code", None) == 10003
        )
        if not deleted:
            self._forget(key, task)

    def forget(self, user_id: int):
        """Drop what is known about someone, when they erase their data."""
        for key in [key for key in self._tasks if key[0] != "channel" and key[-1] == user_id]:
            del self._tasks[key]
