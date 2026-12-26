"""Phragmén's method: who is elected, which ties are announced, and what people read (#219)."""

import asyncio
import itertools
import json
import random
from fractions import Fraction

import pytest

import bot
import phragmen
import services
import voting as v
from store import Store

ABCD = ["A", "B", "C", "D"]


def _fill(ballots, seats, candidates=ABCD, order=None):
    return phragmen.fill_seats(ballots, candidates, seats, order or candidates)


def _every_committee(ballots, candidates, seats):
    """Every possible result, by the definition: one load per voter, every tie tried."""
    found = set()

    def fill(elected, loads):
        totals = {
            c: (1 + sum(load for ballot, load in zip(ballots, loads) if c in ballot))
            / Fraction(sum(c in ballot for ballot in ballots))
            for c in candidates if c not in elected and any(c in ballot for ballot in ballots)
        }
        if len(elected) == seats or not totals:
            return found.add(elected)
        for c, total in totals.items():
            if total == min(totals.values()):
                fill(elected | {c}, [total if c in ballot else load
                                     for ballot, load in zip(ballots, loads)])

    fill(frozenset(), [Fraction(0)] * len(ballots))
    return found


def test_seats_are_shared_between_groups():
    left, right = ["A1", "A2", "A3", "A4", "A5"], ["B1", "B2", "B3", "B4", "B5"]
    result = _fill([left] * 60 + [right] * 40, 5, left + right)
    # Nothing tells A1 from A2, but the groups get 3 and 2 seats whatever happens.
    assert result.ties == [phragmen.Tie(left, 3), phragmen.Tie(right, 2)] and not result.elected
    assert len([c for c in result.drawn if c in left]) == 3 and len(result.drawn) == 5


def test_result_worked_out_by_hand():
    # A: 1/3 each. Then B, approved by the same people: (1 + 1) / 3. C: 1/2, so C is elected.
    # Then B 2/3, and D (1 + 1/2) / 2 = 3/4.
    ballots = [["A", "B"], ["A", "B"], ["A", "B"], ["C", "D"], ["C"], ["D"]]
    seats = phragmen.fill_by_draw(ballots, ABCD, 3, ABCD)
    assert [(seat.elected, seat.drawn) for seat in seats] == [
        ("A", True), ("C", True), ("B", False)]
    assert seats[0].totals == {"A": Fraction(1, 3), "B": Fraction(1, 3), "C": Fraction(1, 2),
                               "D": Fraction(1, 2)}
    assert seats[1].totals == {"B": Fraction(2, 3), "C": Fraction(1, 2), "D": Fraction(1, 2)}
    assert seats[2].totals == {"B": Fraction(2, 3), "D": Fraction(3, 4)}


def test_every_possible_result_is_found():
    rng = random.Random(219)
    tied = mixed = 0
    for _ in range(1500):
        candidates = list("ABCDEF"[: rng.randint(2, 6)])
        seats = rng.randint(1, len(candidates))
        pool = [rng.sample(candidates, rng.randint(0, len(candidates)))
                for _ in range(rng.randint(1, 6))]
        ballots = [rng.choice(pool) for _ in range(rng.randint(1, 9))]
        result = _fill(ballots, seats, candidates, rng.sample(candidates, len(candidates)))

        possible = _every_committee(ballots, candidates, seats)
        always, ever = frozenset.intersection(*possible), frozenset.union(*possible)
        context = (ballots, seats)
        assert set(result.elected) == always and set(result.tied) == ever - always, context
        assert always | set(result.drawn) in possible, context
        assert len(always) + len(result.drawn) + result.empty == seats, context
        assert sum(tie.seats for tie in result.ties) == len(result.drawn), context
        announced = {
            always.union(*choice) for choice in itertools.product(*(
                itertools.combinations(tie.options, tie.seats) for tie in result.ties))
        }
        if all(tie.any_of_them for tie in result.ties):
            assert possible == announced, context
        else:
            assert possible < announced, context
            mixed += 1
        tied += bool(result.tied)
    assert tied > 100 and mixed


def test_a_tie_that_changes_nothing_is_not_announced():
    result = _fill([["A"], ["B"], ["A"], ["B"], ["C"]], 2)
    assert (result.elected, result.tied, result.unchecked) == (["A", "B"], [], False)


def test_seats_stay_empty_rather_than_go_to_options_nobody_approved():
    result = _fill([["A"], ["A"]], 3)
    assert (result.elected, result.tied, result.empty) == (["A"], [], 2)
    assert _fill([[], []], 2).empty == 2


def test_too_many_ties_are_left_to_the_draw():
    names = [f"o{i}" for i in range(25)]
    order = names[::-1]
    result = _fill([[name] for name in names], 12, names, order)
    assert result.unchecked and not result.tied and set(result.elected) == set(order[:12])
    assert not _fill([names] * 3, 12, names).unchecked  # same supporters: easy to follow


# ---- what people read ------------------------------------------------------
@pytest.fixture
def poll(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    monkeypatch.setattr(bot, "store", store)

    def make(ballots, k=2, language="en", candidates=ABCD, close=True, **settings):
        asyncio.run(store.set_guild_setting(1, "language", language))
        e = asyncio.run(services.create_election(
            store, title="Committee", rule_key="phragmen", candidates=", ".join(candidates), k=k,
            points=None, max_grade=None, duration_minutes=None, public_ballots=False, dummy=False,
            guild_id=1, channel_id=2, creator_id=3, **settings,
        ))
        e.ballots = {str(n): ballot for n, ballot in enumerate(ballots)}
        if close:
            services.close_election(e)
        return e

    return make


def _text(embed):
    return json.dumps(embed.to_dict(), ensure_ascii=False)


def test_results_name_the_elected_and_the_tied(poll):
    e = poll([["A"]] * 3 + [["C"], ["D"]])
    embed = bot.results_embed(e, bot.tally(e))
    first, second, third = embed.description.split("\n")
    assert first == "Elected: **A**."
    assert second == "Tied for 1 seat: **C**, **D**."
    drawn = next(c for c in v.tie_break_order(ABCD, e.tie_break_seed) if c in "CD")
    assert third == (f"If you need to decide now, the random draw gives **{drawn}** "
                     f"(seed `{e.tie_break_seed}`).")
    assert "All tied winners" not in _text(embed) and "Full ranking" not in _text(embed)
    assert "Phragmén (2 winners)" in _text(embed)


def test_results_in_french(poll):
    e = poll([["A"]] * 3 + [["C"], ["D"]], language="fr")
    embed = bot.results_embed(e, bot.tally(e))
    assert embed.description.startswith("Élue : **A**.\nÀ égalité pour 1 siège : **C**, **D**.")
    assert "Phragmén (2 élus)" in _text(embed)


def test_fewer_approvals_are_explained(poll):
    e = poll([["A", "B"]] * 5 + [["A"], ["C"], ["C"], ["C"], ["C"]])
    assert bot.tally(e).winners == ["A", "C"]  # B has 5 approvals and C 4
    assert "with fewer approvals than another" in bot.results_embed(e, bot.tally(e)).description
    e = poll([["A"], ["A"], ["B"], ["B"], ["C"]])
    assert "fewer approvals" not in bot.results_embed(e, bot.tally(e)).description


def test_nobody_is_elected_if_nothing_is_approved(poll):
    e = poll([[], []])
    outcome = bot.tally(e)
    assert bot.results_embed(e, outcome).description == "Nobody is elected: no option was approved."
    labels = [item.item.label for item in bot._results_view(e, outcome)["view"].children]
    assert "Show the count" not in labels


def test_the_count_shows_each_seat(poll):
    e = poll([["A"]] * 3 + [["C"], ["D"]])
    rounds = v.count_rounds(e.rule_key, list(e.ballots.values()), e.candidates, e.options,
                            seed=e.tie_break_seed)
    first, second = (bot.round_embed(e, rounds, page).fields[0] for page in (0, 1))
    assert first.name == "Seat 1 of 2" and "**A**: 0.33" in first.value
    assert first.value.endswith("**A** gets the seat.") and "Tie" not in first.value
    assert "Tie for this seat." in second.value and e.tie_break_seed in second.value
    drawn = bot.tally(e).seats.drawn[0]
    assert second.value.endswith(f"**{drawn}** gets the seat.")


def test_the_open_poll_explains_ties(poll):
    e = poll([], close=False)
    text = _text(bot.poll_embed(e))
    assert "Ties for a seat are announced" in text and services.seed_fingerprint(e) in text
    assert e.tie_break_seed not in text


def test_counting_without_an_option(poll):
    e = poll([["A"]] * 3 + [["C"], ["D"]])
    outcome = asyncio.run(bot._count_without(e, ["D"]))
    assert outcome.winners == ["A", "C"]
    assert bot.withdrawal_preview(e, ["D"], outcome).description == (
        "Without **D**:\nElected (2): **A**, **C**.")
    assert "Elected (2): **A**, **C**." in bot.withdrawal_embed(e, ["D"], outcome).description
    # Everyone left empty ballots, once their only choice is gone
    outcome = asyncio.run(bot._count_without(e, ["A", "C"]))
    assert "1 seat stays empty" in bot.withdrawal_preview(e, ["A", "C"], outcome).description


def test_the_export_holds_the_seats(poll):
    e = poll([["A"]] * 3 + [["C"], ["D"]])
    results = json.loads(json.dumps(bot.export_data(e, bot.tally(e), identified=False)))["results"]
    assert results["winners"] == ["A"] and results["seats"]["tied"] == ["C", "D"]
    assert results["seats"]["count"] == 2


@pytest.mark.parametrize("k, message", [(None, "number of winners"), (4, "must be smaller")])
def test_the_number_of_winners_is_checked(poll, k, message):
    with pytest.raises(v.BallotError, match=message):
        poll([], k=k)


def test_a_poll_that_collects_options_keeps_its_number_of_winners(poll):
    e = poll([], k=2, candidates=["A", "B", "C"], close=False, open_submissions=True)
    assert "Phragmén (2 winners)" in _text(bot.poll_embed(e))
    settings, names, _ = services.copy_poll(e)
    assert settings["k"] == 2 and names == ["A", "B", "C"]
    services.start_election(e)
    assert e.options["k"] == 2 and "Phragmén (2 winners)" in _text(bot.poll_embed(e))


def test_two_options_that_suit_most_people_are_not_offered():
    assert not v.can_pair("phragmen", ABCD) and v.can_pair("approval", ABCD)


@pytest.mark.parametrize("language", ["en", "fr"])
def test_long_names_fit_in_the_results(poll, language):
    names = [f"{n:02d}" + "*" * 58 for n in range(25)]  # each * is shown as \*
    e = poll([names, names], k=24, language=language, candidates=names)
    outcome = bot.tally(e)
    assert len(outcome.seats.tied) == 25
    for page in bot._result_pages(bot.results_embed(e, outcome), e.guild_id):
        assert len(page.description or "") <= 4096 and len(page) <= 6000
    outcome = asyncio.run(bot._count_without(e, names[:1]))
    for embed in (bot.withdrawal_preview(e, names[:1], outcome),
                  bot.withdrawal_embed(e, names[:1], outcome)):
        assert len(embed.description) <= 4096
