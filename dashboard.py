"""What the lists of the web dashboard show (#231): someone's servers, and the polls they can see.

It returns facts. The pages put them into words.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field

import discord

import access
import counting
import services
import voting as v
from store import FINISHED, Election, Store

log = logging.getLogger("ballotbot")

PAGE = 10  # finished polls on a page
MAX_REQUESTS = 30  # to Discord for one page about a server
MAX_REQUESTS_IN_LIST = 2  # the same, for each server of the list of servers
COUNT_TIMEOUT = 3  # seconds to wait for the results before showing the page without them
MAX_SEARCH = 100  # characters
SHOWN = ("all", "waiting", "open", "finished", "mine")


class Unavailable(Exception):
    """Discord didn't say whether this person is in the server."""


class Visit:
    """Someone looking at a server, while one page is made."""

    def __init__(
        self, guild: discord.Guild, member: discord.Member, answers: access.Answers,
        requests: int = MAX_REQUESTS,
    ):
        self.guild = guild
        self.member = member
        self.incomplete = False  # True: a poll may be missing, as Discord didn't answer
        self._answers = answers
        self._requests = requests

    async def _ask(self, key: tuple, request):
        if not self._answers.has(key):
            if not self._requests:
                raise access.TooManyRequests
            self._requests -= 1
        return await self._answers.ask(key, request, self.member.id)

    async def can_see(self, e: Election) -> bool:
        try:
            seen = await access.can_see(
                self.guild, self.member, e, self.member.guild_permissions, self._ask
            )
        except access.TooManyRequests:
            seen = None
        if seen is None:
            self.incomplete = True
        return bool(seen)

    async def visible(self, polls: list[Election], limit: int | None = None) -> list[Election]:
        """Return the polls that this person can see, the first ones only if there is a `limit`."""
        found: list[Election] = []
        for start in range(0, len(polls), 20):
            some = polls[start:start + 20]
            seen = await asyncio.gather(*map(self.can_see, some))
            found += [e for e, can_see in zip(some, seen) if can_see]
            if limit is not None and len(found) >= limit:
                break
        return found[:limit]


async def start_visit(
    guild: discord.Guild | None, user_id: int, answers: access.Answers,
    requests: int = MAX_REQUESTS,
) -> Visit | None:
    """Start a visit, with the person's current roles. None: they or DOVE aren't in the server."""
    if guild is None:
        return None
    if guild.unavailable:
        raise Unavailable
    try:
        # Not the cache: without the members intent, its roles can be out of date.
        member = await answers.ask(
            ("member", guild.id, user_id), lambda: guild.fetch_member(user_id), user_id
        )
    except discord.NotFound:
        return None
    except access.TooManyRequests:
        raise Unavailable from None
    except access.DISCORD_ERRORS as error:
        log.warning("Couldn't check a member for the website: %s", type(error).__name__)
        raise Unavailable from None
    return Visit(guild, member, answers, requests)


# ---- open polls -------------------------------------------------------------
@dataclass(frozen=True)
class OpenPoll:
    election: Election
    # "waiting" for their vote, "voted", "proxy given", "proxy voted", "not allowed" to vote,
    # "closing" (time is up), "scheduled", "draft" (someone will open it) or "collecting" options
    state: str


def state_of(e: Election, member: discord.Member) -> str:
    if services.is_not_started(e):
        return e.status if e.status in ("scheduled", "draft") else "collecting"
    if not services.accepts_votes(e):
        return "closing"
    user_id = str(member.id)
    if services.proxy_ballot_is_cast(e, user_id):
        return "proxy voted"
    if user_id in e.ballots:
        return "voted"
    if user_id in e.procurations:
        return "proxy given"
    return "waiting" if access.is_eligible(member, e) else "not allowed"


def _urgency(poll: OpenPoll) -> tuple:
    e = poll.election
    not_started = poll.state in ("scheduled", "draft", "collecting")
    when = e.starts_at if not_started else e.closes_at
    return poll.state != "waiting", not_started, when or float("inf"), -e.id


async def open_polls(visit: Visit, polls: list[Election]) -> list[OpenPoll]:
    """Return those of `polls` that aren't finished, those waiting for this person's vote first."""
    seen = await visit.visible([e for e in polls if e.status not in FINISHED])
    return sorted((OpenPoll(e, state_of(e, visit.member)) for e in seen), key=_urgency)


# ---- finished polls ---------------------------------------------------------
@dataclass(frozen=True)
class Result:
    # "winner", "tie", "elected" (method with several winners), "nobody elected", "no quorum",
    # "no ballot", "all blank", "failed", "cancelled", or "counting" if it isn't ready
    kind: str
    names: list[str] = field(default_factory=list)
    tied: bool = False  # with "elected": other seats are tied
    ballots: int = 0  # with "no quorum"


@dataclass(frozen=True)
class FinishedPoll:
    election: Election
    result: Result
    voted: str  # "voted", "proxy voted" or ""


# The website counts one poll at a time, so that a poll that closes never waits for many of them.
_running: asyncio.Task | None = None


def _summary(e: Election, outcome: v.Outcome) -> Result:
    if e.quorum:
        ballots = counting.count_effective_ballots(e)
        if ballots < e.quorum:
            return Result("no quorum", ballots=ballots)
    if outcome.error:
        if outcome.error != v.NO_BALLOTS:
            return Result("failed")
        return Result("all blank" if counting.count_effective_ballots(e) else "no ballot")
    if outcome.seats:
        seats = outcome.seats
        if seats.empty == seats.count:
            return Result("nobody elected")
        return Result("elected", seats.elected, tied=bool(seats.tied))
    return Result("winner" if len(outcome.winners) == 1 else "tie", outcome.winners)


def _summary_key(e: Election) -> tuple:
    # A closure that couldn't be saved is undone, and the next one has another time and seed.
    return "summary", e.closed_at, e.tie_break_seed


async def _count(store: Store, e: Election) -> None:
    await store.load_ballots(e)
    e._counts[_summary_key(e)] = _summary(e, await counting.count_closed(e))


def is_published(e: Election) -> bool:
    """Tell whether a closed poll's results were posted. Before that, its closure can be undone."""
    return e.pending_results_page is None


def _log_failure(number: int, task: asyncio.Task) -> None:
    # Even if the page is gone: asyncio would log the message, which could quote a ballot.
    if not task.cancelled() and task.exception():
        log.error("Couldn't count election %d for the website: %s",
                  number, type(task.exception()).__name__)


async def _result(store: Store, e: Election, deadline: float) -> Result:
    """Return how a poll ended, or "counting" if that isn't known at the `deadline`."""
    global _running
    mine = None
    while _summary_key(e) not in e._counts:
        if mine and mine.done():
            return Result("failed")
        left = deadline - time.monotonic()
        if left <= 0:
            return Result("counting")
        if _running and not _running.done():
            await asyncio.wait({_running}, timeout=left)  # this doesn't cancel it
        elif counting.is_busy():
            await asyncio.sleep(min(left, 0.05))
        else:
            mine = _running = asyncio.create_task(_count(store, e))
            mine.add_done_callback(functools.partial(_log_failure, e.id))
    return e._counts[_summary_key(e)]


async def _results(store: Store, polls: list[Election]) -> dict[int, Result]:
    """Return how polls ended. Once the time is up, a count already started goes on for the next
    visit, and no other starts."""
    deadline = time.monotonic() + COUNT_TIMEOUT
    return {
        e.id: await _result(store, e, deadline)
        for e in polls if e.status == "closed" and is_published(e)
    }


def _ended(e: Election) -> tuple[float, int]:
    # Old polls have no closing time.
    return e.closed_at or e.created_at, e.id


def position(text: str) -> tuple[float, int] | None:
    """Read where a page of finished polls starts, as `Finished.older` wrote it.

    It is a position, not the number of a poll to look up: that would tell if a hidden poll exists.
    """
    match = re.fullmatch(r"([0-9]{1,12}(?:\.[0-9]{1,9})?)_([0-9]{1,18})", text)
    return (float(match[1]), int(match[2])) if match else None


@dataclass(frozen=True)
class Finished:
    polls: list[FinishedPoll]
    older: str  # where the next page starts, or ""


async def finished_polls(
    visit: Visit, store: Store, polls: list[Election], before: str = ""
) -> Finished:
    """Return a page of those of `polls` that are finished, the latest first."""
    start = position(before)
    ended = sorted(
        (e for e in polls if e.status in FINISHED and (start is None or _ended(e) < start)),
        key=_ended, reverse=True,
    )
    seen = await visit.visible(ended, PAGE + 1)
    page = seen[:PAGE]
    user_id = str(visit.member.id)
    results = await _results(store, page)
    voted = store.ballots_of(user_id, page) if page else set()

    def vote(e: Election) -> str:
        if services.proxy_ballot_is_cast(e, user_id):
            return "proxy voted"
        return "voted" if e.id in voted else ""

    return Finished(
        [
            FinishedPoll(
                e,
                Result("cancelled") if e.status == "cancelled"
                else results.get(e.id, Result("counting")),
                vote(e),
            )
            for e in page
        ],
        "{!r}_{}".format(*_ended(page[-1])) if len(seen) > PAGE else "",
    )


# ---- search and pages -------------------------------------------------------
def _plain(text: str) -> str:
    """Drop what a search ignores: capitals and accents."""
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(char for char in text if not unicodedata.combining(char))


def search(polls: list[Election], text: str) -> list[Election]:
    """Return the polls whose title contains all the words of `text`."""
    words = _plain(text[:MAX_SEARCH]).split()
    if not words:
        return polls
    return [e for e in polls if all(word in _plain(e.title) for word in words)]


@dataclass(frozen=True)
class ServerPolls:
    open: list[OpenPoll] | None  # None: not asked for
    finished: Finished | None  # the same
    incomplete: bool


async def server_polls(
    visit: Visit, store: Store, *, shown: str = "all", text: str = "", before: str = ""
) -> ServerPolls:
    """Return the polls of a server that this person can see. `shown` is one of SHOWN."""
    polls = search(store.in_guild(visit.guild.id), text)
    if shown == "mine":
        polls = [e for e in polls if e.creator_id == visit.member.id]
    opened = finished = None
    if shown != "finished" and not before:
        opened = await open_polls(visit, polls)
        if shown == "waiting":
            opened = [poll for poll in opened if poll.state == "waiting"]
    if shown in ("all", "finished", "mine"):
        finished = await finished_polls(visit, store, polls, before)
    return ServerPolls(opened, finished, visit.incomplete)


@dataclass(frozen=True)
class Server:
    id: int
    name: str
    open: int = 0
    waiting: int = 0
    unsure: bool = False  # Discord didn't answer


async def _server(
    guild: discord.Guild, user_id: int, store: Store, answers: access.Answers
) -> Server | None:
    try:
        visitor = await start_visit(guild, user_id, answers, MAX_REQUESTS_IN_LIST)
    except Unavailable:
        return Server(guild.id, guild.name, unsure=True)
    if visitor is None:
        return None
    polls = await open_polls(visitor, store.in_guild(guild.id))
    return Server(
        guild.id, guild.name, len(polls), sum(poll.state == "waiting" for poll in polls),
        visitor.incomplete,
    )


async def servers(
    guilds: list[discord.Guild], user_id: int, store: Store, answers: access.Answers
) -> list[Server]:
    """Return the servers that someone is still in, those with polls waiting for them first."""
    found = await asyncio.gather(*(_server(guild, user_id, store, answers) for guild in guilds))
    return sorted(
        (server for server in found if server),
        key=lambda server: (not server.waiting, server.name.casefold(), server.id),
    )
