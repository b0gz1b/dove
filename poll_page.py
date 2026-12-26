"""What the page of a poll shows on the web dashboard (#231). No Discord code.

It returns facts, with those of `result_facts`. The page puts them into words.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from fractions import Fraction

import counting
import services
import voting as v
from result_facts import ResultFacts, facts_of
from store import Election, Store

log = logging.getLogger("ballotbot")

COUNT_TIMEOUT = 3  # seconds to wait for a result before showing the page without it


@dataclass(frozen=True)
class Bar:
    option: str
    value: Fraction
    share: float  # length of the bar, from 0 to 1
    rank: int | None = None  # in the full ranking. Tied options share it
    voters: str = ""  # only for Bucklin (instant), which compares them if values are equal
    gain: Fraction | None = None  # since the round before, if ballots moved to this option


@dataclass(frozen=True)
class Bars:
    """A number for each option."""

    # What is counted: the `score_unit` of an outcome, a measure of `result_facts.Chart`, "runoff",
    # or what a `v.CountRound` counts: "first_choices", "last_places", "borda" or "cost"
    measure: str
    bars: list[Bar]
    ballots: int  # counted, without the blank ones
    decimals: int  # with which different numbers don't read the same
    average: Fraction | None = None  # of the numbers, if the method eliminates by it

    def value_of(self, option: str | None) -> Fraction | None:
        return next((bar.value for bar in self.bars if bar.option == option), None)


@dataclass(frozen=True)
class Round:
    """A round of a method that removes options, or a seat filled by Phragmén."""

    bars: Bars
    removed: list[str]
    winners: list[str]  # only in the last round, or who gets the seat
    drawn: bool  # a tie for last place, or for the seat, was settled
    majority: bool = False  # Coombs stops when an option has more than half of the first choices


@dataclass(frozen=True)
class Duel:
    other: str
    ahead: int  # ballots that rank the winner higher
    behind: int
    equal: int

    @property
    def won(self) -> bool:
        return self.ahead > self.behind


@dataclass(frozen=True)
class Result:
    outcome: v.Outcome
    facts: ResultFacts
    scores: Bars | None = None  # those that make the ranking. None: see `final` or `duels`
    rounds: list[Round] = field(default_factory=list)  # all of them, for `v.shows_count`
    # Methods that eliminate options
    final: Bars | None = None  # the round that decides
    first: Bars | None = None  # Two-round system: the round before
    # For rankings: how many ballots put each option first, unless `scores` says it all
    first_choices: Bars | None = None
    # The only winner against each other option, the closest first, if the method compares them so
    duels: list[Duel] = field(default_factory=list)

    @property
    def wins_all_duels(self) -> bool:
        return all(duel.won for duel in self.duels)

    @property
    def runner_up(self) -> str | None:
        """The only option in second place, if only one won."""
        ranking = self.facts.ranking
        if len(ranking) > 1 and len(ranking[0].options) == len(ranking[1].options) == 1:
            return ranking[1].options[0]
        return None

    @property
    def led_at_first(self) -> str | None:
        """The option that alone had the most votes in the first round and still didn't win."""
        if self.outcome.rule_key not in ("irv", "two_round") or len(self.outcome.winners) != 1:
            return None
        best, second, *_ = self.first_choices.bars
        if best.value == second.value or best.option in self.outcome.winners:
            return None
        return best.option


def _bars(
    measure: str, values: dict[str, Fraction], ballots: int, *, order: Iterable[str],
    ranks: dict[str, int] | None = None, out_of: int | Fraction | None = None,
    voters: dict[str, str] | None = None, average: Fraction | None = None,
) -> Bars:
    """`out_of`: what a full bar stands for. Without it, the highest value."""
    full = out_of or max(values.values(), default=0)
    return Bars(
        measure,
        [
            Bar(
                option, Fraction(values[option]),
                min(1.0, max(0.0, float(values[option] / full))) if full > 0 else 0.0,
                (ranks or {}).get(option), (voters or {}).get(option, ""),
            )
            for option in order
        ],
        ballots,
        v.decimals_needed([*values.values(), *([] if average is None else [average])]),
        average,
    )


def _best_first(values: dict[str, Fraction], ranking: list[str], *, low: bool = False) -> list[str]:
    """Order options by their number, and equal ones as in the ranking."""
    return sorted(
        (option for option in ranking if option in values),
        key=lambda option: values[option], reverse=not low,
    )


def _score_bars(e: Election, outcome: v.Outcome, facts: ResultFacts) -> Bars | None:
    if not outcome.scores:
        return None
    parts = {option: v.score_parts(score) for option, score in outcome.scores.items()}
    ballots, unit = facts.chart.ballots, outcome.score_unit
    out_of = None
    if unit in ("votes", "votes_against", "approvals", "worst_duel"):
        out_of = ballots
    elif unit in ("average", "median_grade"):
        out_of = e.options.get("max_grade", 10)
    return _bars(
        unit, {option: Fraction(number) for option, (number, _) in parts.items()}, ballots,
        order=[option for level in outcome.order for option in level],
        ranks={option: place.rank for place in facts.ranking for option in place.options},
        out_of=out_of, voters={option: voters for option, (_, voters) in parts.items()},
    )


def _round_bars(
    e: Election, count: v.CountRound, ranking: list[str], ballots: int
) -> Bars:
    if e.rule_key == "phragmen":
        measure = "cost"
    elif count.majority or e.rule_key == "irv":
        measure = "first_choices"
    else:
        measure = "last_places" if e.rule_key in v.LAST_PLACE_RULES else "borda"
    return _bars(
        measure, count.scores, ballots,
        order=_best_first(count.scores, ranking, low=measure in ("last_places", "cost")),
        out_of=ballots if measure in ("first_choices", "last_places") else None,
        average=count.average,
    )


def _rounds(
    e: Election, counts: list[v.CountRound], ranking: list[str], ballots: int
) -> list[Round]:
    rounds: list[Round] = []
    for count in counts:
        bars = _round_bars(e, count, ranking, ballots)
        if e.rule_key == "irv" and rounds:
            before = rounds[-1].bars
            bars = replace(bars, bars=[
                replace(bar, gain=bar.value - before.value_of(bar.option)) for bar in bars.bars
            ])
        removed = [option for level in count.eliminated for option in level]
        rounds.append(Round(bars, removed, count.winners, count.drawn, count.majority))
    return rounds


def _chart_bars(facts: ResultFacts) -> Bars:
    chart = facts.chart
    return _bars(chart.measure, chart.values, chart.ballots, order=chart.values, out_of=chart.ballots)


async def _result(e: Election) -> Result:
    outcome = await counting.count_closed(e)
    facts = facts_of(e, outcome)
    if facts.no_result:
        result = Result(outcome, facts)
    else:
        ranking = [option for level in outcome.order for option in level]
        ballots = facts.chart.ballots
        final = first = None
        rounds, duels = [], []
        if v.shows_count(e.rule_key):
            rounds = _rounds(e, await counting.count_rounds(e), ranking, ballots)
            if e.rule_key in v.ROUND_RULES:
                final = rounds[-1].bars
        elif outcome.rounds:
            first, final = (
                _bars(measure, values, ballots, order=_best_first(values, ranking), out_of=ballots)
                for measure, values in (
                    (measure, {c: Fraction(score) for c, score in stage.scores.items()})
                    for measure, stage in zip(("first_choices", "runoff"), outcome.rounds)
                )
            )
        elif v.compares_pairs(e.rule_key) and len(outcome.winners) == 1:
            compared = await counting.count_duels(e, outcome.winners[0])
            duels = sorted(
                (Duel(other, ahead, behind, ballots - ahead - behind)
                 for other, (ahead, behind) in compared.items()),
                key=lambda duel: duel.ahead - duel.behind,
            )
        result = Result(
            outcome, facts, _score_bars(e, outcome, facts), rounds, final, first,
            _chart_bars(facts) if facts.chart.measure == "first_choices" else None, duels,
        )
    return result


# ---- comparison of methods --------------------------------------------------
@dataclass(frozen=True)
class Method:
    label: str  # in English
    label_fr: str  # empty: the English one has a translation
    drawn: bool  # a tie during its count decided its result


@dataclass(frozen=True)
class Comparison:
    """What the other methods give with the same rankings."""

    outcome: v.Outcome  # the official one
    same: list[Method]  # those with the official result
    others: list[tuple[list[str], list[Method]]]  # winners and methods, the most frequent first
    failed: list[Method]


def can_compare(e: Election) -> bool:
    return e.ballot_kind == "ranking"


async def _comparison(e: Election) -> Comparison:
    outcome = await counting.count_closed(e)
    official = tuple(outcome.winners)
    by_label = {spec.label: spec for spec in v.RULES.values()}
    groups: dict[tuple[str, ...], list[Method]] = {official: []}
    failed = []
    for label, other in (await counting.compare_methods(e)).items():
        spec = by_label.get(label)
        if spec and spec.key == e.rule_key:
            continue
        method = Method(label, spec.label_fr if spec else "", other.tie_break_decided)
        (failed if other.error else groups.setdefault(tuple(other.winners), [])).append(method)
    same = groups.pop(official)
    others = sorted(groups.items(), key=lambda group: -len(group[1]))
    return Comparison(outcome, same, [(list(winners), found) for winners, found in others], failed)


# ---- someone's own ballot ---------------------------------------------------
@dataclass(frozen=True)
class OwnBallots:
    """For the voter only. Never kept: `/privacy erase` must make DOVE forget whose they were."""

    # With their number in the published list, or None if its order isn't saved yet: only the bot
    # draws it. Several in a test poll.
    ballots: list[tuple[int | None, object]]
    by_proxy: bool


async def own_ballots(store: Store, e: Election, user_id: str) -> OwnBallots:
    """Return the ballots of a closed poll that were counted for someone."""
    await store.load_ballots(e)
    ballots = counting.effective_ballots(e)
    keys = counting.ballot_keys(ballots)
    present = set(keys)
    order = [key for key in e.ballot_order or [] if key in present]
    if len(order) == len(keys):
        found = services.published_ballots_of(order, keys, ballots, user_id)
    else:
        found = [(None, ballot) for voter, ballot in ballots if voter == user_id]
    return OwnBallots(
        [(number, v.in_poll_order(e.ballot_kind, ballot, e.candidates)) for number, ballot in found],
        services.proxy_ballot_is_cast(e, user_id),
    )


# ---- for the people who run the poll ----------------------------------------
class NotSaved(Exception):
    """The order of the ballots was just drawn and couldn't be saved. It isn't certain yet."""


async def _save_order(store: Store, e: Election) -> None:
    """Keep the published order, which older polls draw when it is first needed.

    Always call it before showing that order: another visit may have drawn it without saving it.
    """
    try:
        await store.save(e)
    except Exception as error:
        log.error("Couldn't save the ballot order of election %d for the website: %s",
                  e.id, type(error).__name__)
        raise NotSaved from None


async def published_ballots(store: Store, e: Election) -> list[object]:
    """Return the ballots of a closed poll in their published order, without their voters.

    Raises NotSaved. Ask `services.check_can_publish` first.
    """
    await store.load_ballots(e)
    ballots = counting.effective_ballots(e)
    by_key = dict(zip(counting.ballot_keys(ballots), ballots))
    found = [
        v.in_poll_order(e.ballot_kind, by_key[key][1], e.candidates)
        for key in counting.ensure_ballot_order(e)
    ]
    await _save_order(store, e)
    return found


async def files_of(
    store: Store, e: Election, outcome: v.Outcome, *, identified: bool, language: str
) -> dict[str, bytes]:
    """Return the files of `/election export` by name, in the same way as `published_ballots`."""
    await store.load_ballots(e)
    files = counting.export_files(e, outcome, identified=identified, language=language)
    await _save_order(store, e)
    return files


# ---- counts in the background -----------------------------------------------


class CountFailed(Exception):
    pass


_counting: dict[tuple, asyncio.Task] = {}


def _count_ended(key: tuple, task: asyncio.Task) -> None:
    del _counting[key]
    # Also when nobody waits any more: asyncio would log the message, which could quote a ballot.
    if not task.cancelled() and task.exception():
        log.error("Couldn't count election %d for the website: %s",
                  key[0], type(task.exception()).__name__)


async def _count(store: Store, e: Election, key: tuple, count):
    if key not in e._counts:
        await store.load_ballots(e)
        e._counts[key] = await count(e)
    return e._counts[key]


async def _soon(store: Store, e: Election, count):
    # A closure that couldn't be saved is undone, and the next one has another time and seed.
    key = (e.id, count.__name__, e.closed_at, e.tie_break_seed)
    task = _counting.get(key)
    if task is None:
        task = _counting[key] = asyncio.create_task(_count(store, e, key, count))
        task.add_done_callback(functools.partial(_count_ended, key))
    await asyncio.wait([task], timeout=COUNT_TIMEOUT)
    if not task.done():
        return None
    if task.exception():
        raise CountFailed
    return task.result()


async def result_of(store: Store, e: Election) -> Result | None:
    """Return the result of a closed poll. None: the count is slow, and goes on for the next visit.

    Raises CountFailed. Ask `dashboard.is_published` first.
    """
    return await _soon(store, e, _result)


async def comparison_of(store: Store, e: Election) -> Comparison | None:
    """Compare the methods on a closed poll with `can_compare`, in the same way as `result_of`."""
    return await _soon(store, e, _comparison)
