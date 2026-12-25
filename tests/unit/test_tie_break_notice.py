import random
from itertools import permutations

import pytest

import tie_search
import voting

# The two profiles of issue #169
COOMBS = ["E>C>A>B>D", "C>A>D>B>E", "D>A>E>C>B", "A>D>E>B>C"]
IRV = [">".join(b) for b in "DBAEC CBDAE BACDE CADBE DEABC AECBD EADBC BACDE BDAEC".split()]


def _ballots(texts, options):
    return [voting.parse_ranking(text, list(options), listed_only=True) for text in texts]


def _every_draw(rule_key, ballots, options, rules_version):
    """Count with each of the n! tie-break orders."""
    spec = voting.RULES[rule_key]
    for order in permutations(options):
        yield voting._run(
            rule_key, lambda b, c: spec.build(b, c, {"rules": rules_version}),
            *voting._prepare("ranking", ballots, list(order)),
        )


def _random_poll(rng):
    """A small poll with few ballots, some with tied or left out options."""
    options = list("ABCDE"[:rng.randint(3, 5)])
    ballots = []
    for _ in range(rng.randint(1, 6)):
        ranked = rng.sample(options, rng.randint(1, len(options)))
        text = ranked[0]
        for option in ranked[1:]:
            text += rng.choice([">", ">", ">", "="]) + option
        ballots.append(text)
    return options, _ballots(ballots, options)


@pytest.mark.parametrize("rules_version", [0, 1])
@pytest.mark.parametrize(("rule_key", "texts"), [("coombs", COOMBS), ("irv", IRV)])
def test_a_rare_decisive_draw_is_always_reported(rule_key, texts, rules_version):
    ballots = _ballots(texts, "ABCDE")
    draws = _every_draw(rule_key, ballots, "ABCDE", rules_version)
    decisive = len({tuple(outcome.winners) for outcome in draws}) > 1
    assert decisive or rules_version == 0

    for seed in [None, *map(str, range(60))]:
        result = voting.evaluate(rule_key, "ranking", ballots, list("ABCDE"), seed=seed,
                                 rules_version=rules_version)
        assert result.tie_break_decided == decisive, seed


@pytest.mark.parametrize("rules_version", [0, 1])
@pytest.mark.parametrize("rule_key", sorted(tie_search.ELIMINATION_RULES))
def test_the_search_agrees_with_every_possible_draw(rule_key, rules_version):
    rng = random.Random(169)
    for trial in range(25):
        options, ballots = _random_poll(rng)
        result = voting.evaluate(rule_key, "ranking", ballots, options, seed=str(trial),
                                 rules_version=rules_version)
        draws = list(_every_draw(rule_key, ballots, options, rules_version))
        decided = any(draw.winners != result.winners for draw in draws)
        assert result.tie_break_decided == decided, (options, ballots)


def test_no_elimination_method_without_a_search_has_draws():
    """Nanson and Kim-Roush eliminate every tied option together."""
    elimination = {key for key, spec in voting.RULES.items() if spec.group == "Elimination"}

    assert elimination - tie_search.ELIMINATION_RULES == {"nanson", "kim_roush"}
    assert not any(map(voting.breaks_ties_while_counting, ("nanson", "kim_roush")))


# two_round has no such bound: it can simply try every pair of finalists
@pytest.mark.parametrize("rule_key", ["baldwin", "coombs", "irv"])
def test_a_search_that_is_too_long_still_reports_what_other_orders_find(rule_key, monkeypatch):
    monkeypatch.setattr(tie_search, "MAX_SEARCH_WORK", 0)
    ballots = _ballots(["A>B", "B>A"], "AB")

    assert voting.evaluate(rule_key, "ranking", ballots, ["A", "B"]).tie_break_decided


@pytest.mark.parametrize("rule_key", sorted(tie_search.ELIMINATION_RULES))
def test_options_nobody_ranked_do_not_lengthen_the_search(rule_key, monkeypatch):
    options = [f"Option {i}" for i in range(25)]
    ballots = [[[options[0]], [options[1]]]] * 2 + [[[options[1]], [options[0]]]]
    monkeypatch.setattr(voting, "_other_orders", lambda order: pytest.fail("search too long"))

    result = voting.evaluate(rule_key, "ranking", ballots, options)

    assert result.winners == [options[0]]
    assert not result.tie_break_decided
