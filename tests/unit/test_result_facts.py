"""What the Discord message and the web dashboard both say about a result (issue #231)."""

import asyncio
import os
import subprocess
import sys
from fractions import Fraction

import pytest

import fuzz
import result_facts
import voting as v
from counting import tally
from result_facts import MissedQuorum, Place, Turnout, facts_of
from store import Store

RANKINGS = {
    "11": [["A"], ["B"], ["C"]], "12": [["A"], ["C"], ["B"]], "13": [["B"], ["A"], ["C"]],
}


@pytest.fixture
def closed_poll(tmp_path):
    store = Store(str(tmp_path / "elections.db"))

    def create(rule_key="schulze", ballots=RANKINGS, options=None, **changes):
        e = asyncio.run(store.create(
            guild_id=1, channel_id=2, creator_id=3, title="Lunch", rule_key=rule_key,
            ballot_kind=v.RULES[rule_key].ballot, candidates=["A", "B", "C"],
        ))
        e.ballots.update(ballots)
        e.options = options or {}
        e.status, e.closed_at = "closed", 1.0
        for name, value in changes.items():
            setattr(e, name, value)
        return e

    return create


def _facts(e, *, recompute=False):
    return facts_of(e, tally(e, recompute=recompute), recompute=recompute)


def _single(*choices):
    return {str(i): choice for i, choice in enumerate(choices, 11)}


def test_facts_do_not_load_discord():
    result = subprocess.run(
        [sys.executable, "-c", "import sys, result_facts; sys.exit('discord' in sys.modules)"],
        cwd=os.path.dirname(result_facts.__file__), timeout=60,
    )

    assert result.returncode == 0


def test_an_ordinary_result_has_nothing_to_notice(closed_poll):
    facts = _facts(closed_poll("plurality", _single("A", "A", "B")))

    assert (facts.no_result, facts.test_poll, facts.missed_quorum, facts.rules, facts.decided_by,
            facts.lower_places_drawn, facts.turnout, facts.grades_given) == (
        "", False, None, "", "", False, None, {})
    assert (facts.cast, facts.blank) == (3, 0)
    assert facts.ranking == [Place(1, ["A"], "2"), Place(2, ["B"], "1"), Place(3, ["C"], "0")]
    assert (facts.chart.measure, facts.chart.ballots, facts.chart.scale) == ("votes", 3, 2)
    assert list(facts.chart.values.items()) == [("A", 2), ("B", 1), ("C", 0)]


def test_tied_options_share_a_place(closed_poll):
    facts = _facts(closed_poll("plurality", _single("A", "B")))

    assert facts.ranking == [Place(1, ["A", "B"], "1"), Place(3, ["C"], "0")]


def test_why_there_is_no_result(closed_poll):
    failed = tally(closed_poll())
    failed.error = "something broke"

    assert _facts(closed_poll(ballots={})).no_result == "nobody_voted"
    blank = _facts(closed_poll(ballots={"11": v.blank_ballot()}, quorum=2, dummy=True))
    assert (blank.no_result, blank.cast, blank.blank) == ("all_blank", 1, 1)
    assert blank.missed_quorum == MissedQuorum(1, 2) and blank.test_poll
    assert facts_of(closed_poll(), failed).no_result == "count_failed"


def test_quorum_and_turnout_count_blank_ballots(closed_poll):
    ballots = _single("A", "B", v.blank_ballot())
    poll = {"ballots": ballots, "role_members": 4, "eligible_role_id": 7}

    met = _facts(closed_poll("plurality", quorum=3, **poll))
    missed = _facts(closed_poll("plurality", quorum=4, **poll))

    assert met.missed_quorum is None and missed.missed_quorum == MissedQuorum(3, 4)
    assert (met.cast, met.blank, met.chart.ballots) == (3, 1, 2)
    assert met.turnout == Turnout(3, 4, 7, 0.75)


def test_turnout_has_no_share_above_the_number_of_members(closed_poll):
    e = closed_poll(role_members=2, eligible_role_id=7)

    assert _facts(e).turnout == Turnout(3, 2, 7, None)
    e.dummy = True
    assert _facts(e).turnout is None


def test_which_rules_counted(closed_poll):
    old = closed_poll("bucklin_rounds", rules_version=0)
    current = closed_poll("bucklin_rounds", rules_version=v.CURRENT_RULES)

    assert (_facts(old).rules, _facts(old).assumed_left_out) == ("original", False)
    again = _facts(old, recompute=True)
    assert (again.rules, again.assumed_left_out) == ("recounted", True)
    assert _facts(current).rules == ""
    assert _facts(current, recompute=True).rules == "unchanged"


@pytest.mark.parametrize("seed, decided_by, drawn", [
    ("abcd", "draw", True), (None, "alphabetical", False),
])
def test_what_settled_a_tie(closed_poll, seed, decided_by, drawn):
    e = closed_poll(tie_break_seed=seed)
    outcome = tally(e)
    outcome.tie_break_decided = outcome.lower_places_drawn = True

    facts = facts_of(e, outcome)

    assert (facts.decided_by, facts.lower_places_drawn) == (decided_by, drawn)


def test_words_given_to_each_option(closed_poll):
    e = closed_poll("majority_judgment", {
        "11": {"A": 5, "B": 2, "C": 0}, "12": {"A": 5, "B": 3, "C": 0},
        "13": {"A": 4, "B": 3, "C": 1},
    }, {"max_grade": 5, "grade_words": True})

    facts = _facts(e)

    assert [(option, list(given.items())) for option, given in facts.grades_given.items()] == [
        ("A", [(5, 2), (4, 1)]), ("B", [(3, 2), (2, 1)]), ("C", [(1, 1), (0, 2)]),
    ]
    assert (facts.chart.measure, facts.chart.scale) == ("median_grade", 5)


def test_fewest_votes_against_come_first(closed_poll):
    chart = _facts(closed_poll("veto", _single("A", "A", "B"))).chart

    assert chart.measure == "votes_against"
    assert list(chart.values.items()) == [("C", 0), ("B", 1), ("A", 2)]


def test_shared_first_choices_are_exact(closed_poll):
    chart = _facts(closed_poll(ballots={"11": [["A", "B", "C"]]})).chart

    assert chart.measure == "first_choices" and chart.values["A"] == Fraction(1, 3)


def test_several_winners_have_no_ranking(closed_poll):
    # A and B share their three supporters, so C gets the second seat with fewer approvals.
    ballots = {"1": ["A", "B"], "2": ["A", "B"], "3": ["A", "B"], "4": ["A"], "5": ["C"],
               "6": ["C"]}
    facts = _facts(closed_poll("phragmen", ballots, {"k": 2}))

    assert facts.ranking == [] and not facts.lower_places_drawn
    assert facts.fewer_approvals_elected
    assert facts.chart.values == {"A": 4, "B": 3, "C": 2}


@pytest.mark.parametrize("rule_key", v.RULES)
def test_every_method_has_facts(closed_poll, rule_key):
    e = closed_poll(rule_key, {
        str(i): fuzz.rand_ballot(["A", "B", "C"], v.RULES[rule_key]) for i in range(5)
    }, {"k": 2, "points": [2, 1, 0], "max_grade": 10})

    facts = _facts(e)

    assert not facts.no_result
    assert sorted(facts.chart.values) == e.candidates and facts.chart.ballots == 5
    assert all(0 <= value <= facts.chart.scale for value in facts.chart.values.values())
    if rule_key != "phragmen":
        assert sorted(option for place in facts.ranking for option in place.options) == e.candidates
