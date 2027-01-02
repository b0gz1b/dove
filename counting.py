"""Which ballots of a poll count, their published order, the count and the export. No Discord code."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
import secrets
import time
from concurrent.futures import ThreadPoolExecutor

import i18n
import services
import voting as v
from store import Election

log = logging.getLogger("ballotbot")

# Counting can take seconds. Each server gets one thread at most, so it can't hold up the others.
_count_threads = ThreadPoolExecutor(max_workers=2, thread_name_prefix="count")
_count_locks: dict[int, asyncio.Lock] = {}


# ---- ballots ----------------------------------------------------------------
def effective_ballots(e: Election) -> list[tuple[str, object]]:
    """Return each counted ballot with the voter identity it belongs to."""
    result: list[tuple[str, object]] = []
    delegated = set(e.procurations)

    for voter, data in e.ballots.items():
        if voter in delegated:
            continue
        result.extend((voter, ballot) for ballot in _expand_dummy_ballots(e, data))

    for holder, delegated_ballots in getattr(e, "proxy_ballots", {}).items():
        for giver, data in delegated_ballots.items():
            if e.procurations.get(giver) != holder:
                continue
            # An empty list holds no ballot, except for approval: approving nothing is one.
            if e.dummy and data == [] and e.ballot_kind != "approval":
                continue
            # Proxy payloads are already one delegated ballot. A ranked ballot
            # is list-shaped, so do not split its tiers into separate ballots.
            result.append((giver, data))

    # Legacy assignments and ballots cast before proxy_ballots existed keep
    # the giver's own ballot as its delegated ballot.
    for giver, holder in e.procurations.items():
        if giver in getattr(e, "proxy_ballots", {}).get(holder, {}):
            continue
        data = e.ballots.get(giver)
        if data is None:
            continue
        result.extend((giver, ballot) for ballot in _expand_dummy_ballots(e, data))
    return result


def count_effective_ballots(e: Election) -> int:
    """Return the number of `effective_ballots` without reading them all, as each vote needs it."""
    if e.dummy:  # one person can cast several ballots
        return len(effective_ballots(e))
    count = e.ballot_count
    for giver, holder in e.procurations.items():
        own = giver in e.ballots
        cast = giver in e.proxy_ballots.get(holder, {}) or e.ballots.get(giver) is not None
        count += cast - own
    return count


def effective_ballot_for(e: Election, voter_id: str) -> object | None:
    """Return the most recent ballot attributed to a voter in the effective ballot set."""
    return next(
        (ballot for voter, ballot in reversed(effective_ballots(e)) if voter == voter_id),
        None,
    )


def _expand_dummy_ballots(e: Election, data: object) -> list:
    if not e.dummy or not isinstance(data, list):
        return [data]
    if (
        e.ballot_kind == "ranking"
        and data
        and all(
            isinstance(tier, list) and all(isinstance(candidate, str) for candidate in tier)
            for tier in data
        )
    ):
        return [data]
    return data


def counted_ballots(e: Election) -> list:
    """Return the ballots to count: those of `effective_ballots`, without the blank ones."""
    return [data for _, data in effective_ballots(e) if not v.is_blank(data)]


def ballot_keys(ballots: list[tuple[str, object]]) -> list[str]:
    """Name each of `effective_ballots` as `Election.ballot_order` does. The names hold voters."""
    counts: dict[str, int] = {}
    for voter, _ in ballots:
        counts[voter] = counts.get(voter, 0) + 1
    occurrences: dict[str, int] = {}
    keys = []
    for voter, _ in ballots:
        occurrence = occurrences.get(voter, 0)
        occurrences[voter] = occurrence + 1
        if counts[voter] == 1:
            keys.append(voter)
        else:
            keys.append(json.dumps(["effective-ballot", voter, occurrence]))
    return keys


def ensure_ballot_order(e: Election) -> list[str]:
    """Return the shuffled order in which the ballots are published, by their `ballot_keys`.

    It is drawn the first time. Save the poll before showing anything in that order.
    """
    keys = ballot_keys(effective_ballots(e))
    if e.ballot_order is None:
        secrets.SystemRandom().shuffle(keys)
        e.ballot_order = keys
        return keys

    present = set(keys)
    order = [key for key in e.ballot_order if key in present]
    included = set(order)
    missing = [key for key in keys if key not in included]
    if missing:
        secrets.SystemRandom().shuffle(missing)
        order.extend(missing)
    if order != e.ballot_order:
        e.ballot_order = order
    return order


# ---- count ------------------------------------------------------------------
def ballots_to_count(e: Election, recompute: bool) -> tuple[list, int]:
    """Return the ballots of a poll and the version of the rules that counts them."""
    ballots = counted_ballots(e)
    if not recompute:
        return ballots, e.rules_version
    if e.ballot_kind == "ranking" and e.rules_version < 1:
        ballots = [v.assume_left_out(ballot) for ballot in ballots]
    return ballots, v.CURRENT_RULES


def _prepare_count(e: Election, recompute: bool):
    """Return a function that counts a poll. It doesn't read the poll, so a thread can run it."""
    ballots, rules_version = ballots_to_count(e, recompute)
    return functools.partial(
        v.evaluate,
        e.rule_key,
        e.ballot_kind,
        ballots,
        e.candidates,
        e.options,
        seed=e.tie_break_seed,
        rules_version=rules_version,
    )


def tally(e: Election, *, recompute: bool = False) -> v.Outcome:
    """Count a poll with its own rules, or with the current ones if `recompute`."""
    return _prepare_count(e, recompute)()


async def _count_once(e: Election, key: str, prepare, still_wanted=lambda: True):
    """Run a slow count of a closed poll in a thread, or return the result of the last time.

    `prepare` returns the function to run. It is called here, not in the thread, so that the poll
    can't change while it reads the ballots. The result is shared between callers, so they must not change it.
    `still_wanted` is asked after waiting for other counts: if it says no, return None.
    """
    # A closure that couldn't be saved is undone, and people can vote before the next one.
    key = (e.closed_at, e.tie_break_seed, key)
    async with _count_locks.setdefault(e.guild_id, asyncio.Lock()):
        if key not in e._counts:
            if not still_wanted():
                return None
            e._counts[key] = await asyncio.get_running_loop().run_in_executor(
                _count_threads, prepare()
            )
        return e._counts[key]


def is_busy() -> bool:
    """Tell whether a count is running or waiting. The website lets the bot's own counts go first."""
    return any(lock.locked() for lock in _count_locks.values())


class CountFailed(Exception):
    """A count of the website failed. Its error is logged, without its message."""


# The website counts one poll at a time, so that a poll that closes never waits for many of them.
_running: asyncio.Task | None = None


def _log_failure(number: int, task: asyncio.Task) -> None:
    # Even if the page is gone: asyncio would log the message, which could quote a ballot.
    if not task.cancelled() and task.exception():
        log.error("Couldn't count election %d for the website: %s",
                  number, type(task.exception()).__name__)


async def count_for_website(e: Election, name: str, count, deadline: float):
    """Return what the coroutine function `count` gives for a closed poll, or None if it isn't known
    at the `deadline`, in `time.monotonic()`. Raises CountFailed.

    The result is kept under `name`. A count already started goes on after the deadline, for the
    next visit.
    """
    global _running
    # A closure that couldn't be saved is undone, and the next one has another time and seed.
    key = (e.closed_at, e.tie_break_seed, f"website:{name}")

    async def keep():
        e._counts[key] = await count()

    mine = None
    while key not in e._counts:
        if mine and mine.done():
            raise CountFailed
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        if _running and not _running.done():
            await asyncio.wait({_running}, timeout=left)  # this doesn't cancel it
        elif is_busy():
            await asyncio.sleep(min(left, 0.05))
        else:
            mine = _running = asyncio.create_task(keep())
            mine.add_done_callback(functools.partial(_log_failure, e.id))
    return e._counts[key]


async def count_closed(e: Election, *, recompute: bool = False) -> v.Outcome:
    """Count a closed poll without blocking the bot. See `tally`."""
    return await _count_once(e, f"result:{recompute}", lambda: _prepare_count(e, recompute))


async def count_without(
    e: Election, removed: list[str], still_wanted=lambda: True
) -> v.Outcome | None:
    """Count a closed poll again without some options. None: fewer than two would be left."""
    remaining = [c for c in e.candidates if c not in removed]
    if len(remaining) < 2:
        return None

    def prepare():
        ballots, rules_version = ballots_to_count(e, False)
        return functools.partial(
            v.evaluate,
            e.rule_key,
            e.ballot_kind,
            [v.without_options(e.ballot_kind, ballot, set(removed)) for ballot in ballots],
            remaining,
            dict(e.options),
            seed=e.tie_break_seed,
            rules_version=rules_version,
        )

    return await _count_once(e, f"without:{json.dumps(sorted(removed))}", prepare, still_wanted)


async def count_rounds(e: Election) -> list[v.CountRound]:
    """Return the rounds of a closed poll's count. Empty: nobody voted."""
    return await _count_once(e, "rounds", lambda: functools.partial(
        v.count_rounds,
        e.rule_key,
        ballots_to_count(e, False)[0],
        e.candidates,
        e.options,
        seed=e.tie_break_seed,
        rules_version=e.rules_version,
    ))


async def count_duels(e: Election, option: str) -> dict[str, tuple[int, int]]:
    """Compare an option of a closed poll with each of the others. For rankings: `voting.duels`."""
    return await _count_once(e, f"duels:{option}", lambda: functools.partial(
        v.duels, option, ballots_to_count(e, False)[0], e.candidates,
    ))


async def compare_methods(e: Election, *, recompute: bool = False) -> dict[str, v.Outcome]:
    """Count the rankings of a closed poll with every method that takes rankings and needs no
    setting, and with its own. Empty: nobody voted."""
    ballots, rules_version = ballots_to_count(e, recompute)
    return await _count_once(e, f"compare:{recompute}", lambda: functools.partial(
        v.compare_rankings,
        ballots,
        e.candidates,
        seed=e.tie_break_seed,
        rules_version=rules_version,
        rule_key=e.rule_key,
        options=dict(e.options),
    ))


async def best_pairs(e: Election) -> v.PairResult:
    """Find the two options of a closed poll that suit the most people.

    Not everyone may see them: ask `services.pairs_are_public` first.
    """
    ballots, rules_version = ballots_to_count(e, False)
    outcome = await count_closed(e)
    return await _count_once(e, "pairs", lambda: functools.partial(
        v.best_pairs, e.ballot_kind, ballots, e.candidates, outcome.order, rules_version,
    ))


# ---- export -----------------------------------------------------------------
def _prepare_export(e: Election, outcome: v.Outcome, *, identified: bool, language: str):
    """Return a function that makes `export_data`. It doesn't read the poll's voters or ballots, so
    that a thread can run it."""
    ballots = effective_ballots(e)
    by_key = dict(zip(ballot_keys(ballots), ballots))
    entries = [
        ({"voter_id": voter, "by_proxy": services.proxy_ballot_is_cast(e, voter)}
         if identified else {}, ballot)
        for voter, ballot in map(by_key.__getitem__, ensure_ballot_order(e))
    ]
    data = {
        "poll": {
            "id": e.id,
            "title": e.title,
            "method": e.rule_key,
            "ballot": e.ballot_kind,
            "options": e.candidates,
            "settings": e.options,
            # The words behind the grades 0, 1, 2…
            **({"grade_words": v.GRADE_WORDS[language]}
               if e.options.get("grade_words") else {}),
            "test_poll": e.dummy,
            "blank_ballots": e.blank_ballots,
            "quorum": e.quorum,
            "role_members_at_closing": e.role_members,
            "created_at": e.created_at,
            "closed_at": e.closed_at,
            "tie_break_seed": e.tie_break_seed,
            "rules_version": e.rules_version,
        },
        "results": {
            "winners": outcome.winners,
            "ranking": outcome.order,
            "scores": outcome.scores,
            "rounds": [dataclasses.asdict(round_result) for round_result in outcome.rounds],
            "decided_by_tie_break": outcome.tie_break_decided,
            **({"seats": dataclasses.asdict(outcome.seats)} if outcome.seats else {}),
            "error": outcome.error,
        },
    }

    def finish() -> dict:
        kind, options = data["poll"]["ballot"], data["poll"]["options"]
        # Older ballots kept the order in which their options were typed.
        return data | {"ballots": [
            voter | {"ballot": v.in_poll_order(kind, ballot, options)} for voter, ballot in entries
        ]}

    return finish


def export_data(
    e: Election, outcome: v.Outcome, *, identified: bool, language: str = "en"
) -> dict:
    """Return everything needed to count a closed poll again, in the published ballot order.

    This can draw that order: see `ensure_ballot_order`. `services.check_can_publish` tells who
    may have it, and with names."""
    return _prepare_export(e, outcome, identified=identified, language=language)()


EXPORTS = ("json", "csv")


def _write_export(data: dict, kind: str, language: str) -> bytes:
    if kind == "json":
        return json.dumps(data, ensure_ascii=False, indent=2).encode()
    labels = tuple(i18n.translate(language, text) for text in ("Ballot", "Voter", "By proxy"))
    # What a spreadsheet expects where decimals are written with a comma
    return services.ballots_csv(data, labels=labels, delimiter=";" if language == "fr" else ",")


def export_name(e: Election, kind: str) -> str:
    return f"dove-poll-{e.id}.{kind}"


def export_files(
    e: Election, outcome: v.Outcome, *, identified: bool, language: str
) -> dict[str, bytes]:
    """Return the files of `export_data` by name: JSON, and CSV for a spreadsheet."""
    data = export_data(e, outcome, identified=identified, language=language)
    return {export_name(e, kind): _write_export(data, kind, language) for kind in EXPORTS}


def prepare_file(e: Election, outcome: v.Outcome, kind: str, *, identified: bool, language: str):
    """Return a function that makes one of `export_files`, and that a thread can run."""
    finish = _prepare_export(e, outcome, identified=identified, language=language)
    return lambda: _write_export(finish(), kind, language)
