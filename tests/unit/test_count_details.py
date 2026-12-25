"""The rounds of a count lead to the same winners and ranking as the count itself."""

import random

import pytest

import voting as v

NAMES = ["Alpha", "Beta", "Gamma", "Delta", "Echo", "Foxtrot"]
EXAMPLE = ([[["A"], ["B"], ["C"]]] * 4 + [[["B"], ["C"], ["A"]]] * 3
           + [[["C"], ["B"], ["A"]]] * 2)


def _random_poll(rng, rules_version):
    """A small poll with ties, partial ballots and, often, ties for last place."""
    candidates = NAMES[: rng.randint(2, 6)]
    ballots = []
    for _ in range(rng.randint(1, 9)):
        listed = rng.sample(candidates, rng.randint(1, len(candidates)))
        levels = [[listed[0]]]
        for name in listed[1:]:
            if rng.random() < 0.2:
                levels[-1].append(name)
            else:
                levels.append([name])
        rest = [c for c in candidates if c not in listed]
        if rules_version == 0 and rest:  # these polls stored the options left out
            levels.append(rest)
        ballots.append(levels)
    return ballots * rng.choice([1, 1, 2]), candidates


@pytest.mark.parametrize("rules_version", [0, 1])
@pytest.mark.parametrize("rule_key", sorted(v.ROUND_RULES))
def test_rounds_imply_the_outcome(rule_key, rules_version):
    rng = random.Random(f"{rule_key}{rules_version}")
    for _ in range(400):
        ballots, candidates = _random_poll(rng, rules_version)
        seed = rng.choice([None, "a1", "b2", "c3"])
        outcome = v.evaluate(rule_key, "ranking", ballots, candidates, seed=seed,
                             rules_version=rules_version)
        rounds = v.count_rounds(rule_key, ballots, candidates, seed=seed,
                                rules_version=rules_version)
        context = (ballots, seed)
        assert not outcome.error, context
        assert rounds[-1].winners == outcome.winners, context
        assert v.implied_order(rounds) == outcome.order, context
        _check_rounds(rule_key, rounds, candidates, context)


def _check_rounds(rule_key, rounds, candidates, context):
    """Each round follows from the one before, and its numbers explain who leaves."""
    left = set(candidates)
    for number, count in enumerate(rounds):
        assert set(count.scores) == left, context
        assert bool(count.winners) == (number == len(rounds) - 1), context
        gone = {c for level in count.eliminated for c in level}
        if count.majority:
            assert not gone, context
            assert set(count.winners) | {c for level in count.then for c in level} == left
            continue
        stay = left - gone
        sign = -1 if rule_key in v.LAST_PLACE_RULES else 1
        for out in gone:
            assert all(sign * count.scores[out] <= sign * count.scores[c] for c in stay), context
            if count.average is not None:
                assert sign * count.scores[out] <= sign * count.average, context
        left = stay


def test_rounds_of_the_example():
    first, second = v.count_rounds("irv", EXAMPLE, ["A", "B", "C"], seed="x")
    assert first.scores == {"A": 4, "B": 3, "C": 2} and first.eliminated == [["C"]]
    assert second.scores == {"A": 4, "B": 5} and second.winners == ["B"]
    assert not first.drawn and not second.drawn


def test_tie_for_last_place_is_reported():
    ballots = [[["A"], ["B"]], [["B"], ["A"]]]
    (only,) = v.count_rounds("irv", ballots, ["A", "B"], seed=None)
    assert only.drawn and only.winners == ["A"] and only.eliminated == [["B"]]


def test_coombs_stops_at_a_majority_only_with_the_current_rules():
    ballots = [[["A"], ["B"], ["C"]]] * 3 + [[["B"], ["C"], ["A"]]] * 2
    (only,) = v.count_rounds("coombs", ballots, ["A", "B", "C"], seed="x")
    assert only.majority and only.winners == ["A"] and only.scores == {"A": 3, "B": 2, "C": 0}
    old = v.count_rounds("coombs", ballots, ["A", "B", "C"], seed="x", rules_version=0)
    assert not any(count.majority for count in old)


def test_withdrawal_needs_ballots_that_rank_or_judge_every_option():
    excluded = {key for key in v.RULES if not v.can_withdraw(key)}
    assert excluded == {"plurality", "veto", "kapproval", "positional"}


def test_without_options():
    assert v.without_options("ranking", [["A"], ["B", "C"], ["D"]], {"A", "D"}) == [["B", "C"]]
    assert v.without_options("approval", ["A", "B"], {"A"}) == ["B"]
    assert v.without_options("grades", {"A": 1, "B": 2}, {"B"}) == {"A": 1}


@pytest.mark.parametrize("rules_version", [0, 1])
@pytest.mark.parametrize("rule_key", sorted(k for k in v.RULES if v.can_withdraw(k)))
def test_every_eligible_method_counts_ballots_left_empty(rule_key, rules_version):
    kind = v.RULES[rule_key].ballot
    ballot = {"ranking": [["A"]], "approval": ["A"], "grades": {"A": 3, "B": 1, "C": 2}}[kind]
    stripped = v.without_options(kind, ballot, {"A"})
    outcome = v.evaluate(rule_key, kind, [stripped, stripped], ["B", "C"], {"max_grade": 5},
                         seed="x", rules_version=rules_version)
    assert not outcome.error and set(outcome.winners) <= {"B", "C"}


def test_no_ballots_no_rounds():
    assert v.count_rounds("irv", [], ["A", "B"]) == []
