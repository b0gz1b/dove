"""What the page of a poll shows on the web dashboard (#231). No Discord code.

It returns facts, with those of `result_facts`. The page puts them into words.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from fractions import Fraction

import counting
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


@dataclass(frozen=True)
class Bars:
    """A number for each option."""

    # What is counted: the `score_unit` of an outcome, a measure of `result_facts.Chart`, "runoff",
    # or the same as in the rounds of `v.CountRound`: "first_choices", "last_places" or "borda"
    measure: str
    bars: list[Bar]
    ballots: int  # counted, without the blank ones
    decimals: int  # with which different numbers don't read the same
    average: Fraction | None = None  # of the numbers, if the method eliminates by it

    def value_of(self, option: str | None) -> Fraction | None:
        return next((bar.value for bar in self.bars if bar.option == option), None)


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


def _final_round(e: Election, rounds: list[v.CountRound], ranking: list[str], ballots: int) -> Bars:
    last = rounds[-1]
    if last.majority or e.rule_key == "irv":
        measure = "first_choices"
    else:
        measure = "last_places" if e.rule_key in v.LAST_PLACE_RULES else "borda"
    return _bars(
        measure, last.scores, ballots,
        order=_best_first(last.scores, ranking, low=measure == "last_places"),
        out_of=None if measure == "borda" else ballots, average=last.average,
    )


def _chart_bars(facts: ResultFacts) -> Bars:
    chart = facts.chart
    return _bars(chart.measure, chart.values, chart.ballots, order=chart.values, out_of=chart.ballots)


async def _count(store: Store, e: Election) -> Result:
    # A closure that couldn't be saved is undone, and the next one has another time and seed.
    key = ("page", e.closed_at, e.tie_break_seed)
    if key in e._counts:
        return e._counts[key]
    await store.load_ballots(e)
    outcome = await counting.count_closed(e)
    facts = facts_of(e, outcome)
    if facts.no_result:
        result = Result(outcome, facts)
    else:
        ranking = [option for level in outcome.order for option in level]
        ballots = facts.chart.ballots
        final = first = None
        duels = []
        if e.rule_key in v.ROUND_RULES:
            final = _final_round(e, await counting.count_rounds(e), ranking, ballots)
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
            outcome, facts, _score_bars(e, outcome, facts), final, first,
            _chart_bars(facts) if facts.chart.measure == "first_choices" else None, duels,
        )
    e._counts[key] = result
    return result


class CountFailed(Exception):
    pass


_counting: dict[tuple, asyncio.Task] = {}


def _count_ended(key: tuple, task: asyncio.Task) -> None:
    del _counting[key]
    # Also when nobody waits any more: asyncio would log the message, which could quote a ballot.
    if not task.cancelled() and task.exception():
        log.error("Couldn't count election %d for the website: %s",
                  key[0], type(task.exception()).__name__)


async def result_of(store: Store, e: Election) -> Result | None:
    """Return the result of a closed poll. None: the count is slow, and goes on for the next visit.

    Raises CountFailed. Ask `dashboard.is_published` first.
    """
    key = (e.id, e.closed_at, e.tie_break_seed)
    task = _counting.get(key)
    if task is None:
        task = _counting[key] = asyncio.create_task(_count(store, e))
        task.add_done_callback(functools.partial(_count_ended, key))
    await asyncio.wait([task], timeout=COUNT_TIMEOUT)
    if not task.done():
        return None
    if task.exception():
        raise CountFailed
    return task.result()
