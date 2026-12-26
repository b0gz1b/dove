"""What to tell people about a closed poll's result, as plain facts. No Discord code.

The Discord message and the web dashboard word these facts in their own way, so that what must be
said, and when, is decided only once.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction

import voting as v
from counting import ballots_to_count, count_effective_ballots, counted_ballots, effective_ballots
from store import Election


@dataclass
class MissedQuorum:
    """Too few people voted, so the result is only indicative."""

    cast: int
    needed: int


@dataclass
class Turnout:
    """The ballots, compared with the members who had the poll's role when it closed."""

    cast: int
    members: int
    role_id: int
    share: float | None  # None: more ballots than members, as some lost the role after voting


@dataclass
class Place:
    """A line of the ranking. Several options are tied."""

    rank: int
    options: list[str]
    score: str | None  # exact, as in `Outcome.scores`. None: no score, or not the same for all


@dataclass
class Chart:
    """One number for each option, from the ballots."""

    # "votes", "approvals", "votes_against" (fewer is better), "first_choices", "median_grade" or
    # "average_grade"
    measure: str
    ballots: int  # ballots counted, without the blank ones
    values: dict[str, int | Fraction]  # by option, best first
    scale: int | Fraction  # what a full bar stands for: the best grade, or the highest count


@dataclass
class ResultFacts:
    """The facts of a result, beside those of its `Outcome`.

    If there is no result, only the fields up to `blank` are filled in.
    """

    # "": there is a result. Otherwise "nobody_voted", "all_blank" or "count_failed", which
    # `Outcome.error` explains.
    no_result: str
    test_poll: bool                  # one person could vote several times
    missed_quorum: MissedQuorum | None
    cast: int                        # ballots, with those by proxy and the blank ones
    blank: int                       # how many of them are blank
    # "": nothing to say. "original": the method has changed since the poll was created, and this
    # is the result with the rules of that time. When counting again with the current rules was
    # asked for: "recounted", or "unchanged" if the method hasn't changed.
    rules: str = ""
    # Counted again from older ballots that don't show which options were left out: several
    # options tied for last are treated as left out.
    assumed_left_out: bool = False
    # "": no tie during the count decided the result. Otherwise what settled it: "draw", from the
    # poll's `tie_break_seed`, or "alphabetical".
    decided_by: str = ""
    lower_places_drawn: bool = False  # a draw settled some places below the winner
    # With several winners: an option is elected with fewer approvals than another that isn't.
    fewer_approvals_elected: bool = False
    # Empty with several winners: nothing ranks the options that aren't elected.
    ranking: list[Place] = field(default_factory=list)
    chart: Chart | None = None
    # If grades are words: how many people gave each grade to each option, both best first
    grades_given: dict[str, dict[int, int]] = field(default_factory=dict)
    turnout: Turnout | None = None


def facts_of(e: Election, outcome: v.Outcome, *, recompute: bool = False) -> ResultFacts:
    """Return what to tell about a result. `recompute`: it was counted with the current rules."""
    cast = count_effective_ballots(e)
    facts = ResultFacts(
        no_result=_no_result(outcome, cast),
        test_poll=e.dummy,
        missed_quorum=missed_quorum(e),
        cast=cast,
        blank=sum(v.is_blank(ballot) for _, ballot in effective_ballots(e)),
    )
    if facts.no_result:
        return facts
    facts.rules = _rules(e, recompute)
    facts.assumed_left_out = facts.rules == "recounted" and e.rule_key == "bucklin_rounds"
    if outcome.tie_break_decided:
        facts.decided_by = "alphabetical" if e.tie_break_seed is None else "draw"
    if outcome.seats:
        facts.fewer_approvals_elected = _fewer_approvals_elected(e, outcome)
    else:
        facts.ranking = _ranking(outcome)
        # Without a seed, ties were settled by alphabetical order: nothing was drawn.
        facts.lower_places_drawn = outcome.lower_places_drawn and e.tie_break_seed is not None
    facts.chart = _chart(e, outcome, recompute)
    if e.options.get("grade_words"):
        facts.grades_given = _grades_given(e, outcome)
    facts.turnout = _turnout(e, cast)
    return facts


def missed_quorum(e: Election) -> MissedQuorum | None:
    """Tell whether too few people voted. None: enough did, or the poll has no quorum."""
    if not e.quorum:
        return None
    cast = count_effective_ballots(e)
    return MissedQuorum(cast, e.quorum) if cast < e.quorum else None


def _no_result(outcome: v.Outcome, cast: int) -> str:
    if not outcome.error:
        return ""
    if outcome.error != v.NO_BALLOTS:
        return "count_failed"
    return "all_blank" if cast else "nobody_voted"


def _rules(e: Election, recompute: bool) -> str:
    if v.rules_changed_since(e.rule_key, e.rules_version):
        return "recounted" if recompute else "original"
    return "unchanged" if recompute else ""


def _fewer_approvals_elected(e: Election, outcome: v.Outcome) -> bool:
    seats, approvals = outcome.seats, {c: int(n) for c, n in outcome.scores.items()}
    others = [approvals[c] for c in e.candidates
              if c in approvals and c not in seats.elected and c not in seats.tied]
    chosen = [approvals[c] for c in (*seats.elected, *seats.tied)]
    return bool(others and chosen) and min(chosen) < max(others)


def _ranking(outcome: v.Outcome) -> list[Place]:
    places, rank = [], 1
    for level in outcome.order:
        scores = {(outcome.scores or {}).get(option) for option in level}
        places.append(Place(rank, level, scores.pop() if len(scores) == 1 else None))
        rank += len(level)
    return places


def _chart(e: Election, outcome: v.Outcome, recompute: bool) -> Chart:
    ballots = counted_ballots(e)
    values = dict.fromkeys(e.candidates, 0)
    scale = None
    if e.ballot_kind in ("single", "veto"):
        measure = "votes" if e.ballot_kind == "single" else "votes_against"
        for choice in ballots:
            values[choice] += 1
    elif e.ballot_kind == "approval":
        measure = "approvals"
        for choices in ballots:
            for choice in choices:
                values[choice] += 1
    elif e.rule_key == "majority_judgment":  # the medians that the count used
        measure = "median_grade"
        values = {c: Fraction(outcome.scores[c]) for c in e.candidates}
        scale = e.options.get("max_grade", 10)
    elif e.ballot_kind == "grades":
        measure = "average_grade"
        for ballot in ballots:
            for option, grade in ballot.items():
                values[option] += grade
        values = {c: Fraction(int(total), len(ballots)) for c, total in values.items()}
        scale = e.options.get("max_grade", 10)
    else:
        measure = "first_choices"
        if e.rule_key in ("irv", "two_round"):  # the chart must agree with round 1
            counted, rules_version = ballots_to_count(e, recompute)
            values = v.first_choices(counted, e.candidates, rules_version)
        else:
            values = dict.fromkeys(e.candidates, Fraction())
            for ballot in ballots:
                if ballot:
                    for option in ballot[0]:
                        values[option] += Fraction(1, len(ballot[0]))
    if measure == "median_grade":  # equal medians: the winner of the two goes first
        place = {option: i for i, level in enumerate(outcome.order) for option in level}
        ordered = sorted(e.candidates, key=place.__getitem__)
    else:
        sign = 1 if measure == "votes_against" else -1
        ordered = sorted(e.candidates, key=lambda option: sign * values[option])
    if scale is None:
        scale = max(values.values(), default=0)
    return Chart(measure, len(ballots), {option: values[option] for option in ordered}, scale)


def _grades_given(e: Election, outcome: v.Outcome) -> dict[str, dict[int, int]]:
    ballots, result = counted_ballots(e), {}
    for option in (option for level in outcome.order for option in level):
        given = [ballot[option] for ballot in ballots]
        result[option] = {
            grade: given.count(grade) for grade in sorted(set(given), reverse=True)
        }
    return result


def _turnout(e: Election, cast: int) -> Turnout | None:
    if not e.role_members or e.dummy or e.eligible_role_id is None:
        return None
    share = cast / e.role_members
    return Turnout(cast, e.role_members, e.eligible_role_id, share if share <= 1 else None)
