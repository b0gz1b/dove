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
