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
        ("Unknown", "There is no option"),
    ],
)
def test_parse_ranking_rejects_invalid_ballots(text, message):
    with pytest.raises(voting.BallotError, match=message):
        voting.parse_ranking(text, ["Alpha", "Beta"])


def test_parse_grades_requires_every_candidate_and_enforces_bounds():
    with pytest.raises(voting.BallotError, match="Grade every option"):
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
    for _ in range(100):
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
        [voting.to_whalrus_ballot("ranking", b, list("ABCD")) for b in ballots], set("ABCD"),
        {"rules": voting.CURRENT_RULES},
    )
    first_round = rule.eliminations_[0].rule_

    assert first_round.gross_scores_ == {
        "A": Fraction(-1, 2),
        "B": Fraction(-3, 2),
        "C": -1,
        "D": -1,
    }
    assert rule.eliminations_[0].eliminated_ == {"B"}


INTERNAL_TIE_RULES = ["irv", "coombs", "baldwin", "ranked_pairs"]


@pytest.mark.parametrize("rule_key", INTERNAL_TIE_RULES)
def test_seed_settles_internal_ties_without_favouring_a_name(rule_key):
    ballots = [_strict("A>B"), _strict("B>A")]

    winners = [
        voting.evaluate(rule_key, "ranking", ballots, ["A", "B"], seed=str(seed)).winners
        for seed in range(200)
    ]

    assert 70 < winners.count(["A"]) < 130
    assert winners.count(["A"]) + winners.count(["B"]) == 200


@pytest.mark.parametrize("rule_key", INTERNAL_TIE_RULES)
def test_without_a_seed_internal_ties_stay_alphabetical(rule_key):
    ballots = [_strict("b>B>a"), _strict("a>B>b"), _strict("B>a>b"), _strict("b>a>B")]
    aliases = {"B": "x", "a": "y", "b": "z"}  # same alphabetical order, other names

    result = voting.evaluate(rule_key, "ranking", ballots, ["b", "a", "B"])
    renamed = voting.evaluate(
        rule_key, "ranking", [[[aliases[c]] for [c] in b] for b in ballots], ["x", "y", "z"]
    )

    assert [[aliases[c] for c in level] for level in result.order] == renamed.order
    assert voting.evaluate(
        rule_key, "ranking", [_strict("A>B"), _strict("B>A")], ["B", "A"]
    ).winners == ["A"]


def test_draw_order_is_stable_and_documented():
    # sha256(seed + "\0" + name); this order is published, so it must never change.
    assert voting.tie_break_order(["Alpha", "Beta", "Gamma", "Été"], "4821") == ["Gamma", "Été", "Alpha", "Beta"]
    assert voting.tie_break_order(["b", "a", "B"], None) == ["B", "a", "b"]


def test_seeded_result_ignores_the_order_of_ballots_and_options():
    rng = random.Random(118)
    for trial in range(20):
        ballots = [[[c] for c in rng.sample("ABCDE", 5)] for _ in range(6)]
        for rule_key in INTERNAL_TIE_RULES + ["two_round"]:
            first = voting.evaluate(rule_key, "ranking", ballots, list("ABCDE"), seed=str(trial))
            again = voting.evaluate(
                rule_key, "ranking", ballots[::-1], list("DBEAC"), seed=str(trial)
            )
            assert first == again


def test_seed_never_changes_methods_without_internal_ties():
    rng = random.Random(80)
    rules = set(voting.COMPARABLE_ON_RANKINGS) - set(INTERNAL_TIE_RULES) - {"two_round"}
    for trial in range(40):
        ballots = [
            voting.parse_ranking(">".join(rng.sample("ABCD", rng.randint(1, 4))), list("ABCD"))
            for _ in range(5)
        ]
        for rule_key in rules:
            plain = voting.evaluate(rule_key, "ranking", ballots, list("ABCD"))
            seeded = voting.evaluate(rule_key, "ranking", ballots, list("ABCD"), seed=str(trial))
            assert (plain.winners, plain.order, plain.scores) == (
                seeded.winners, seeded.order, seeded.scores
            ), rule_key


@pytest.mark.parametrize(
    ("rule_key", "kind", "ballots"),
    [
        ("plurality", "single", ["B", "B", "A"]),
        ("veto", "veto", ["C", "C", "A"]),
        ("approval", "approval", [["A", "B"], ["B"], []]),
        ("range", "grades", [{"A": 4, "B": 7, "C": 1}]),
    ],
)
def test_seeded_results_use_the_original_option_names(rule_key, kind, ballots):
    result = voting.evaluate(rule_key, kind, ballots, ["A", "B", "C"], seed="7")

    assert result == voting.evaluate(rule_key, kind, ballots, ["A", "B", "C"])
    assert result.winners == ["B"]
    assert result.scores.keys() == {"A", "B", "C"}


def test_comparison_uses_the_seed():
    ballots = [_strict("A>B"), _strict("B>A")]
    label = voting.RULES["irv"].label

    for seed in map(str, range(10)):
        expected = voting.evaluate("irv", "ranking", ballots, ["A", "B"], seed=seed).winners
        compared = voting.compare_rankings(ballots, ["A", "B"], seed=seed)
        assert compared[label].winners == expected


@pytest.mark.parametrize("seed", [None, "4821"])
@pytest.mark.parametrize("rule_key", INTERNAL_TIE_RULES)
def test_reports_when_an_internal_tie_break_decides_the_winner(rule_key, seed):
    tied = [_strict("A>B"), _strict("B>A")]

    result = voting.evaluate(rule_key, "ranking", tied, ["A", "B"], seed=seed)
    clear = voting.evaluate(rule_key, "ranking", tied + [_strict("A>B")], ["A", "B"], seed=seed)

    assert len(result.winners) == 1
    assert result.tie_break_decided
    assert clear.winners == ["A"]
    assert not clear.tie_break_decided


def test_two_round_reports_when_finalists_were_chosen_by_a_tie_break():
    ballots = [_strict("B>A>C"), _strict("C>A>B"), _strict("A>B>C")]

    assert voting.evaluate("two_round", "ranking", ballots, list("ABC")).tie_break_decided


@pytest.mark.parametrize("rule_key", INTERNAL_TIE_RULES + ["two_round"])
def test_harmless_internal_ties_are_not_reported(rule_key):
    # B and C are perfectly tied, but A wins however that tie is settled.
    ballots = [_strict("A>B>C"), _strict("A>C>B")]

    result = voting.evaluate(rule_key, "ranking", ballots, list("ABC"))

    assert result.winners == ["A"]
    assert not result.tie_break_decided
    assert result.lower_places_drawn  # B and C are second and third in the order drawn


def test_ties_announced_by_the_method_are_not_internal_tie_breaks():
    ballots = [_strict("A>B"), _strict("B>A")]

    for rule_key in ("two_round", "schulze", "borda"):
        result = voting.evaluate(rule_key, "ranking", ballots, ["A", "B"])
        assert result.winners == ["A", "B"]
        assert not result.tie_break_decided


@pytest.mark.parametrize("rule_key", INTERNAL_TIE_RULES + ["two_round"])
def test_tie_break_report_matches_every_possible_draw(rule_key):
    rng = random.Random(80)
    reported = 0
    for _ in range(15):
        ballots = [
            voting.parse_ranking(">".join(rng.sample("ABCD", rng.randint(1, 4))), list("ABCD"))
            for _ in range(rng.randint(3, 9))
        ]
        outcomes = set()
        for order in permutations("WXYZ"):  # renaming options reaches every tie-break order
            alias = dict(zip("ABCD", order))
            renamed = [[[alias[c] for c in level] for level in b] for b in ballots]
            winners = voting.evaluate(rule_key, "ranking", renamed, list("WXYZ")).winners
            outcomes.add(frozenset(c for c in "ABCD" if alias[c] in winners))
        result = voting.evaluate(rule_key, "ranking", ballots, list("ABCD"))
        assert result.tie_break_decided == (len(outcomes) > 1), ballots
        reported += result.tie_break_decided
    assert 0 < reported < 15


def test_comparison_reports_the_same_decisive_tie_breaks_as_the_poll():
    tied = [_strict("A>B"), _strict("B>A")]

    for ballots in (tied, tied + [_strict("A>B")]):
        compared = voting.compare_rankings(ballots, ["A", "B"], seed="4821")
        flagged = {label for label, o in compared.items() if o.tie_break_decided}
        expected = INTERNAL_TIE_RULES if ballots is tied else []
        assert flagged == {voting.RULES[key].label for key in expected}


def test_superscript_digits_are_refused_like_any_unknown_option():
    with pytest.raises(voting.BallotError, match="There is no option “²”"):
        voting.parse_ranking("² > 1", ["Alpha", "Beta"])
    assert voting.parse_candidate_name("m²") == "m²"
    with pytest.raises(voting.BallotError, match="There is no option “²”"):
        voting.parse_grades("²: 3, 1: 4", ["Alpha", "Beta"], 5)
    assert voting.parse_ranking("٢ > ١", ["Alpha", "Beta"]) == [["Beta"], ["Alpha"]]
