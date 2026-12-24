import random
from fractions import Fraction
from itertools import permutations

import pytest

import voting


def test_parse_ranking_accepts_ties_and_implicitly_ranks_omitted_candidates():
    assert voting.parse_ranking("1 = Beta", ["Alpha", "Beta", "Gamma"]) == [
        ["Alpha", "Beta"],
        ["Gamma"],
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "ranking is empty"),
        ("Alpha > Alpha", "appears twice"),
        ("Unknown", "Unknown candidate"),
    ],
)
def test_parse_ranking_rejects_invalid_ballots(text, message):
    with pytest.raises(voting.BallotError, match=message):
        voting.parse_ranking(text, ["Alpha", "Beta"])


def test_parse_grades_requires_every_candidate_and_enforces_bounds():
    with pytest.raises(voting.BallotError, match="grade every candidate"):
        voting.parse_grades("Alpha: 3", ["Alpha", "Beta"], 5)
    with pytest.raises(voting.BallotError, match="between 0 and 5"):
        voting.parse_grades("Alpha: 6, Beta: 2", ["Alpha", "Beta"], 5)


def test_evaluate_returns_explicit_error_when_no_ballots_were_cast():
    result = voting.evaluate("plurality", "single", [], ["Alpha", "Beta"])

    assert result.winners == []
    assert result.error == "No ballots were cast."


def test_two_round_uses_first_choices_then_runs_off_between_top_two():
    ballots = [[["Alpha"], ["Beta"], ["Gamma"]] for _ in range(3)] + [
        [["Beta"], ["Gamma"], ["Alpha"]],
        [["Beta"], ["Gamma"], ["Alpha"]],
        [["Gamma"], ["Beta"], ["Alpha"]],
        [["Gamma"], ["Beta"], ["Alpha"]],
    ]

    result = voting.evaluate(
        "two_round", "ranking", ballots, ["Alpha", "Beta", "Gamma"]
    )

    assert result.winners == ["Beta"]
    assert [round_result.stage for round_result in result.rounds] == [
        "first_round",
        "runoff",
    ]
    first_round, runoff = result.rounds
    assert first_round.scores == {"Alpha": "3", "Beta": "2", "Gamma": "2"}
    assert runoff.scores == {"Alpha": "3", "Beta": "4"}
    assert {candidate for level in runoff.order for candidate in level} == {
        "Alpha",
        "Beta",
    }


def test_two_round_with_two_candidates_reports_valid_round_results():
    result = voting.evaluate(
        "two_round",
        "ranking",
        [[["Alpha"], ["Beta"]], [["Beta"], ["Alpha"]]],
        ["Alpha", "Beta"],
    )

    assert result.error is None
    assert [round_result.scores for round_result in result.rounds] == [
        {"Alpha": "1", "Beta": "1"},
        {"Alpha": "1", "Beta": "1"},
    ]


def _strict(text):
    return [[name] for name in text.split(">")]


def _reference_ranked_pairs(ballots, candidates):
    """Rank candidates by searching the graph of locked duels.

    Equally strong duels are taken by ascending winner, then descending loser.
    """
    support = {
        (a, b): sum(ballot.index([a]) < ballot.index([b]) for ballot in ballots)
        for a, b in permutations(candidates, 2)
    }
    duels = sorted(pair for pair in support if support[pair] >= support[pair[::-1]])
    duels.sort(key=lambda pair: pair[1], reverse=True)
    duels.sort(key=lambda pair: pair[0])
    duels.sort(key=support.get, reverse=True)
    locked = {candidate: set() for candidate in candidates}

    def below(start):
        found, stack = set(), [start]
        while stack:
            for candidate in locked[stack.pop()] - found:
                found.add(candidate)
                stack.append(candidate)
        return found

    for winner, loser in duels:
        if winner not in below(loser):
            locked[winner].add(loser)
    return [[c] for c in sorted(candidates, key=lambda c: len(below(c)), reverse=True)]


def test_ranked_pairs_skips_majorities_that_create_an_indirect_cycle():
    ballots = (
        [_strict("A>D>B>C")] * 4
        + [_strict("B>C>A>D")] * 2
        + [_strict("C>A>D>B")] * 5
        + [_strict("D>B>C>A")] * 6
    )

    result = voting.evaluate("ranked_pairs", "ranking", ballots, list("ABCD"))
    compared = voting.compare_rankings(ballots, list("ABCD"))

    assert result.winners == ["D"]
    assert result.order == [["D"], ["B"], ["C"], ["A"]]
    assert compared[voting.RULES["ranked_pairs"].label].winners == ["D"]


def test_ranked_pairs_matches_an_independent_implementation():
    rng = random.Random(114)
    for _ in range(200):
        candidates = list("ABCDEFGHIJ")[: rng.randint(4, 10)]
        ballots = [
            [[c] for c in rng.sample(candidates, len(candidates))]
            for _ in range(rng.randint(5, 25))
        ]
        result = voting.evaluate("ranked_pairs", "ranking", ballots, candidates)
        assert result.order == _reference_ranked_pairs(ballots, candidates), ballots


@pytest.mark.parametrize("rule_key", ["coombs", "kim_roush"])
def test_unanimous_favourite_wins_when_other_options_are_unranked(rule_key):
    ballots = [voting.parse_ranking("Z", ["A", "B", "Z"])] * 3

    result = voting.evaluate(rule_key, "ranking", ballots, ["A", "B", "Z"])
    compared = voting.compare_rankings(ballots, ["A", "B", "Z"])

    assert result.winners == ["Z"]
    assert result.order[0] == ["Z"]
    assert compared[voting.RULES[rule_key].label].winners == ["Z"]


def test_comparison_veto_splits_votes_between_options_tied_for_last():
    ballots = [voting.parse_ranking("Z", ["A", "B", "Z"])] * 3

    result = voting.compare_rankings(ballots, ["A", "B", "Z"])["Veto (last choice only)"]

    assert result.winners == ["Z"]
    assert result.order == [["Z"], ["A", "B"]]


def test_coombs_splits_an_elimination_vote_between_options_tied_for_last():
    # C and D get 2 × 1/2 each, less than the 1 1/2 votes against B: B goes out first.
    ballots = [
        [["A"], ["B"], ["C", "D"]],
        [["A"], ["B"], ["C", "D"]],
        [["C"], ["D"], ["A"], ["B"]],
        [["D"], ["C"], ["A", "B"]],
    ]

    rule = voting._coombs(
        [voting.to_whalrus_ballot("ranking", b, list("ABCD")) for b in ballots], set("ABCD"), {}
    )
    first_round = rule.eliminations_[0].rule_

    assert first_round.gross_scores_ == {
        "A": Fraction(-1, 2),
        "B": Fraction(-3, 2),
        "C": -1,
        "D": -1,
    }
    assert rule.eliminations_[0].eliminated_ == {"B"}
