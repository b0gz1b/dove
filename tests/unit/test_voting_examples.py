"""Small polls whose results were worked out by hand, covering every method.

They avoid the cases where published versions of a method disagree and where ballots contain
ties (issues #116 and #117), so they must pass with every version of the rules (see test_rule_versions.py).
"""
import pytest

import voting

# 14 voters, no option beats all the others.
#   Places (1st, 2nd, 3rd, 4th): A 5 0 5 4 | B 3 5 4 2 | C 2 7 5 0 | D 4 2 0 8
#   Duels: A-B 7-7, C-A 9-5, A-D 8-6, B-C 8-6, B-D 8-6, C-D 10-4
SPLIT = [(1, "ABCD"), (2, "CDAB"), (4, "ACBD"), (3, "BCAD"), (4, "DBCA")]

# The classic "capital of Tennessee" poll, 100 voters: Memphis, Nashville, Chattanooga, Knoxville.
#   Duels: N-M 58-42, N-C 68-32, N-K 68-32, C-M 58-42, K-M 58-42, C-K 83-17
TENNESSEE = [(42, "MNCK"), (26, "NCKM"), (15, "CKNM"), (17, "KCNM")]

# Example from the Wikipedia article on the Schulze method, 45 voters.
#   Duels: B-D 33-12, E-D 31-14, A-D 30-15, C-B 29-16, D-C 28-17, E-B 27-18, A-C 26-19,
#          B-A 25-20, C-E 24-21, E-A 23-22
SCHULZE = [(5, "ACBED"), (5, "ADECB"), (8, "BEDAC"), (3, "CABED"), (7, "CAEBD"), (2, "CBADE"),
           (7, "DCEBA"), (8, "EBADC")]

# Black and Borda disagree: A wins both duels 3-2, but B has 7 points and A 6.
MAJORITY = [(3, "ABC"), (2, "BCA")]

# Coombs and Kim-Roush disagree: A is last twice and D once.
LAST_PLACES = [(1, "BDCA"), (1, "DBCA"), (1, "CBAD")]

# Baldwin and Dodgson disagree on second place. Duels: B-A 6-1, A-C 5-2, B-C 4-3
SECOND_PLACE = [(2, "CBA"), (1, "ACB"), (4, "BAC")]

RANKED_EXAMPLES = [
    # Points (sum of the option's duels): A 20, B 23, C 25, D 16.
    ("borda", SPLIT, {}, "C>B>A>D"),
    ("borda", TENNESSEE, {}, "N>C>M>K"),  # 194, 173, 126, 107
    ("borda", MAJORITY, {}, "B>A>C"),  # 7, 6, 2
    ("kapproval", MAJORITY, {"k": 2}, "B>A>C"),  # 5, 3, 2
    ("kapproval", SPLIT, {"k": 2}, "C>B>D>A"),  # 9, 8, 6, 5
    ("positional", SPLIT, {"points": [5, 1]}, "A>D>B>C"),  # 25, 22, 20, 17
    ("positional", TENNESSEE, {"points": [5, 3, 1]}, "N>C>M>K"),  # 288, 246, 210, 156
    # Medians (last = 0): C and B 2, A 1, D 0. C has 9 voters at 2 or more, B has 8.
    ("bucklin_instant", SPLIT, {}, "C>B>A>D"),
    ("bucklin_instant", TENNESSEE, {}, "N>C>K>M"),
    # Nobody passes 7 first choices; with second choices: C 9, B 8, D 6, A 5.
    ("bucklin_rounds", SPLIT, {}, "C>B>D>A"),
    ("bucklin_rounds", TENNESSEE, {}, "N>C>M>K"),  # 68, 58, 42, 32
    ("bucklin_rounds", MAJORITY, {}, "A>B>C"),  # A passes half in the first round
    # C goes out (2), then B (A 5, D 6, B 3), then A beats D 8-6.
    ("irv", SPLIT, {}, "A>D>B>C"),
    # C goes out (15), then N (M 42, K 32, N 26), then K beats M 58-42.
    ("irv", TENNESSEE, {}, "K>M>N>C"),
    ("two_round", SPLIT, {}, "A>D>B>C"),  # A 5 and D 4 qualify, A wins 8-6
    ("two_round", TENNESSEE, {}, "N>M>K>C"),  # M 42 and N 26 qualify, N wins 58-42
    # D goes out (last 8 times), then A (A 7, B 6, C 1), then B beats C 8-6.
    ("coombs", SPLIT, {}, "B>C>A>D"),
    ("coombs", TENNESSEE, {}, "N>C>K>M"),
    # A goes out alone, then C (C 2, D 1), then B beats D 2-1.
    ("coombs", LAST_PLACES, {}, "B>D>C>A"),
    # D goes out (last 23 times), then C, then A (A 23, B 12, E 10), then E beats B 27-18.
    ("coombs", SCHULZE, {}, "E>B>A>D>C"),
    # D goes out (16 points), then A (A 12, B 15, C 15), then B beats C 8-6.
    ("baldwin", SPLIT, {}, "B>C>A>D"),
    ("baldwin", TENNESSEE, {}, "N>C>M>K"),  # K out (107), then M (N 126, C 90, M 84)
    # C goes out (A 6, B 10, C 5), then B beats A 6-1.
    ("baldwin", SECOND_PLACE, {}, "B>A>C"),
    # D goes out (69), then B (A 68, B 59, C 72, E 71), then C (A 48, C 43, E 44), then E wins 23-22.
    ("baldwin", SCHULZE, {}, "E>A>C>B>D"),
    # The average is 21 points: A and D go out together, then B beats C 8-6.
    ("nanson", SPLIT, {}, "B>C>A>D"),
    ("nanson", TENNESSEE, {}, "N>C>M>K"),
    # C (89) and D (69) are below 90, then A (42) and B (43) are below 45.
    ("nanson", SCHULZE, {}, "E>B>A>C>D"),
    # Last 3.5 times on average: A (4) and D (8) go out together, then B beats C 8-6.
    ("kim_roush", SPLIT, {}, "B>C>A>D"),
    ("kim_roush", TENNESSEE, {}, "N>C>K>M"),
    # A and D are both above the average of 3/4 and go out together, then B beats C 2-1.
    ("kim_roush", LAST_PLACES, {}, "B>C>D>A"),
    ("condorcet", SPLIT, {}, "A=B=C=D"),
    ("condorcet", TENNESSEE, {}, "N>C=K=M"),
    # Wins plus half a point per tie: B 2.5, C 2, A 1.5, D 0.
    ("copeland", SPLIT, {}, "B>C>A>D"),
    ("copeland", SCHULZE, {}, "E>A=B=C>D"),  # 3, 2, 2, 2, 1
    # Fewest votes in any duel: B 7, C 6, A 5, D 4.
    ("maximin", SPLIT, {}, "B>C>A>D"),
    ("maximin", TENNESSEE, {}, "N>M>C>K"),  # 58, 42, 32, 17
    ("schulze", SPLIT, {}, "B>C>A>D"),
    ("schulze", TENNESSEE, {}, "N>C>K>M"),
    ("schulze", SCHULZE, {}, "E>A>C>B>D"),  # as published
    ("ranked_pairs", SPLIT, {}, "B>C>A>D"),
    # D-C, B-A and E-A are skipped: each would close a cycle.
    ("ranked_pairs", SCHULZE, {}, "A>C>E>B>D"),
    ("black", SPLIT, {}, "C>B>A>D"),  # no Condorcet winner: Borda
    ("black", TENNESSEE, {}, "N>C>M>K"),
    ("black", MAJORITY, {}, "A>B>C"),
    # Votes missing in lost duels (sum of margins): B 0, C 2, A 4, D 10.
    ("dodgson", SPLIT, {}, "B>C>A>D"),
    ("dodgson", TENNESSEE, {}, "N>C>M>K"),  # 0, 36, 48, 102
    ("dodgson", SECOND_PLACE, {}, "B>C>A"),  # 0, 4, 5
]

GRADES = [
    {"A": 10, "B": 5, "C": 1},
    {"A": 10, "B": 5, "C": 1},
    {"A": 3, "B": 5, "C": 1},
    {"A": 3, "B": 5, "C": 9},
    {"A": 3, "B": 0, "C": 1},
]

OTHER_EXAMPLES = [
    ("plurality", ["A", "B", "B", "C", "B", "A"], "B>A>C"),
    ("veto", ["A", "B", "B", "C", "B", "A"], "C>A>B"),
    ("approval", [["A", "B"], ["B"], ["B", "C"], ["A"], []], "B>A>C"),
    # One seat, as `k` is left out: the option with the most approvals.
    ("phragmen", [["A", "B"], ["B"], ["B", "C"], ["A"], []], "B>A=C"),
    ("range", GRADES, "A>B>C"),  # totals 29, 20, 13
    ("majority_judgment", GRADES, "B>A>C"),  # medians 5, 3, 1
]


def _order(outcome):
    assert outcome.error is None
    assert outcome.winners == outcome.order[0]
    assert not outcome.tie_break_decided
    return ">".join("=".join(level) for level in outcome.order)


@pytest.mark.parametrize(("rule_key", "poll", "options", "expected"), RANKED_EXAMPLES)
@pytest.mark.parametrize("version", [0, 1])
def test_ranked_method_matches_the_result_worked_out_by_hand(
    rule_key, poll, options, expected, version
):
    ballots = [[[name] for name in ranking] for count, ranking in poll for _ in range(count)]
    names = sorted(poll[0][1])

    outcome = voting.evaluate(
        rule_key, "ranking", ballots, names, options, rules_version=version
    )

    assert _order(outcome) == expected


@pytest.mark.parametrize(("rule_key", "ballots", "expected"), OTHER_EXAMPLES)
@pytest.mark.parametrize("version", [0, 1])
def test_other_method_matches_the_result_worked_out_by_hand(rule_key, ballots, expected, version):
    outcome = voting.evaluate(
        rule_key, voting.RULES[rule_key].ballot, ballots, list("ABC"), {"max_grade": 10},
        rules_version=version,
    )

    assert _order(outcome) == expected


def test_every_method_has_an_example():
    assert {example[0] for example in RANKED_EXAMPLES + OTHER_EXAMPLES} == set(voting.RULES)
