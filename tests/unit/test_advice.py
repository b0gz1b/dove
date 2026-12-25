"""Help with choosing a method (#184): the table, its claims, the command and its form."""

import asyncio
import itertools
import re
from unittest.mock import AsyncMock

import pytest
from test_election_features import _interaction

import bot
import services
import voting as v
from store import Store


ANSWERS = list(itertools.product(*([value for value, *_ in question[3]] for question in v.QUESTIONS)))
# Kinds of ballot that fit the first answer. Grades of 0 to 2 are the closest to ticking.
FITS = {
    "pick": {"single", "veto"},
    "tick": {"approval", "grades"},
    "grade": {"grades"},
    "rank": {"ranking"},
    "any": {spec.ballot for spec in v.RULES.values()},
}


def test_the_table_has_every_combination_and_nothing_else():
    assert len(ANSWERS) == 5 * 3 * 2
    assert set(v._SUGGESTIONS) == {(ballot, priority) for ballot, priority, _ in ANSWERS}
    assert {name for pairs in v._SUGGESTIONS.values() for pair in pairs for name in pair} == set(
        v._ADVICE
    )


@pytest.mark.parametrize("answers", ANSWERS, ids="-".join)
def test_every_answer_gives_two_different_methods_that_fit(answers):
    first, second = v.suggest_methods(*answers)

    assert first.rule_key != second.rule_key
    for advice in (first, second):
        spec = v.RULES[advice.rule_key]
        assert spec.ballot in FITS[answers[0]]
        if answers[0] == "tick" and spec.ballot == "grades":
            assert advice.max_grade == 2
        for text in (advice.reason, advice.drawback, advice.reason_fr, advice.drawback_fr):
            assert text.endswith(".") and len(text) < 200
        assert advice.reason != advice.reason_fr and advice.drawback != advice.drawback_fr


def test_questions_fit_in_a_discord_form():
    assert len(v.QUESTIONS) <= 5
    for _, question, question_fr, answers in v.QUESTIONS:
        assert len(question) <= 45 and len(question_fr) <= 45
        assert 2 <= len(answers) <= 10
        assert all(len(en) <= 100 and len(fr) <= 100 for _, en, fr in answers)


def parse_command(command):
    """Read the settings of a command as Discord names them."""
    words = command.removeprefix("/election create ")
    names = "|".join(parameter.name for parameter in bot.create.parameters)
    parts = re.split(rf"(?:^| )({names}):", words)
    assert parts[0] == ""
    return dict(zip(parts[1::2], parts[2::2]))


@pytest.mark.parametrize("language", ["en", "fr"])
def test_every_suggested_command_creates_a_poll(tmp_path, language):
    store = Store(str(tmp_path / "elections.db"))
    choices = {choice.name: choice.value for choice in bot.RULE_CHOICES}
    for answers in ANSWERS:
        for advice in v.suggest_methods(*answers):
            settings = parse_command(v.create_command(advice, language))
            rule_key = choices[settings.pop("rule")]
            assert rule_key == advice.rule_key
            for name in ("k", "max_grade"):
                if name in settings:
                    settings[name] = int(settings[name])
            election = asyncio.run(services.create_election(
                store, guild_id=1, channel_id=2, creator_id=3, rule_key=rule_key, **settings
            ))
            if advice.max_grade is not None:
                assert election.options["max_grade"] == advice.max_grade


@pytest.mark.parametrize("rule_key", ["kapproval", "positional"])
def test_a_command_gives_the_settings_a_method_needs(rule_key):
    command = v.create_command(v.Advice(rule_key, "", "", "", ""))
    settings = parse_command(command)

    assert set(v.RULES[rule_key].needs) <= set(settings)


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_form_answers_privately_and_saves_nothing(tmp_path, monkeypatch, language):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    asyncio.run(store.set_guild_setting(1, "language", language))
    before = (dict(store.guild_settings), dict(store.elections))

    opened = _interaction(5)
    opened.response.send_modal = AsyncMock()
    asyncio.run(bot.choose_method.callback(opened))
    for answers in ANSWERS:
        form = bot.ChooseMethodForm(1)
        for group, answer in zip(form.answers.values(), answers):
            assert answer in [option.value for option in group.options]
            group._value = answer
        submitted = _interaction(5)
        asyncio.run(form.on_submit(submitted))

        reply = submitted.response.send_message.await_args
        assert reply.kwargs["ephemeral"] is True
        embed = reply.kwargs["embed"]
        assert len(embed) <= 6000
        for field, advice in zip(embed.fields, v.suggest_methods(*answers), strict=True):
            assert len(field.value) <= 1024
            assert v.create_command(advice, language) in field.value
            reason = advice.reason_fr if language == "fr" else advice.reason
            assert reason in field.value
    assert (store.guild_settings, store.elections) == before
    modal = opened.response.send_modal.await_args.args[0]
    assert [item.component.type.name for item in modal.children] == ["radio_group"] * 3
    assert bot.bot.tree.get_command("method").get_command("choose") is not None


# ---------- the claims made in the table, each on a small poll
def ranked(*groups):
    return [[[option] for option in order] for count, order in groups for _ in range(count)]


def winners(rule_key, ballots, options="ABC", **settings):
    outcome = v.evaluate(rule_key, v.RULES[rule_key].ballot, ballots, list(options), settings)
    assert outcome.error is None
    return outcome.winners


def beats(ballots, one, another):
    place = [{c: i for i, level in enumerate(ballot) for c in level} for ballot in ballots]
    return sum((p[one] < p[another]) - (p[one] > p[another]) for p in place) > 0


def test_similar_options_split_plurality_votes_but_not_approvals():
    # B and C are alike: 6 of 10 voters like both, 4 prefer A.
    assert winners("plurality", ["A"] * 4 + ["B"] * 3 + ["C"] * 3) == ["A"]
    assert winners("approval", [["A"]] * 4 + [["B", "C"]] * 6) == ["B", "C"]


def test_a_second_tick_can_beat_the_favourite():
    others = [["A"]] * 2 + [["B"]] * 3
    assert winners("approval", others + [["A"]], "AB") == ["A", "B"]
    assert winners("approval", others + [["A", "B"]], "AB") == ["B"]


def test_extreme_grades_weigh_more_in_an_average():
    moderate = {"A": 6, "B": 4}
    assert winners("range", [moderate] * 3 + [{"A": 4, "B": 6}] * 2, "AB") == ["A"]
    assert winners("range", [moderate] * 3 + [{"A": 0, "B": 10}] * 2, "AB") == ["B"]
    assert winners("range", [{"A": 9, "B": 8}] * 8 + [{"A": 0, "B": 10}], "AB") == ["B"]


def test_median_grades_ignore_exaggeration_and_minority_dislike():
    others = [{"A": 8, "B": 6}] * 3
    for grades in ({"A": 7, "B": 7}, {"A": 0, "B": 10}):
        assert winners("majority_judgment", others + [grades] * 2, "AB") == ["A"]
    disliked = [{"A": 8, "B": 7}] * 6 + [{"A": 0, "B": 7}] * 4
    assert winners("majority_judgment", disliked, "AB") == ["A"]
    assert winners("range", disliked, "AB") == ["B"]


def test_grades_can_elect_an_option_that_loses_head_to_head():
    ballots = [{"A": 6, "B": 5}] * 3 + [{"A": 0, "B": 10}] * 2  # A beats B 3-2

    assert winners("range", ballots, "AB") == ["B"]
    assert winners("majority_judgment",
                   [{"A": 6, "B": 5}] * 2 + [{"A": 4, "B": 9}] + [{"A": 2, "B": 8}] * 2,
                   "AB") == ["B"]


@pytest.mark.parametrize("rule_key", ["two_round", "irv"])
def test_an_option_that_beats_every_other_can_be_eliminated(rule_key):
    ballots = ranked((4, "ACB"), (3, "BCA"), (2, "CAB"))

    assert beats(ballots, "C", "A") and beats(ballots, "C", "B")
    assert "C" not in winners(rule_key, ballots)


def test_borda_can_beat_a_majority_favourite_and_be_buried():
    assert winners("borda", ranked((3, "ABC"), (2, "BCA"))) == ["B"]
    assert winners("borda", ranked((3, "ABC"), (2, "BAC"))) == ["A"]
    assert winners("borda", ranked((3, "ABC"), (2, "BCA"))) == ["B"]


def test_coombs_can_be_buried():
    others = ((4, "BAC"), (2, "CBA"))
    assert winners("coombs", ranked((5, "ABC"), *others)) == ["B"]
    assert winners("coombs", ranked((5, "ACB"), *others)) == ["A"]


def test_copeland_ties_on_a_circle():
    ballots = ranked((1, "ABC"), (1, "BCA"), (1, "CAB"))

    assert winners("copeland", ballots) == ["A", "B", "C"]


def test_maximin_can_elect_an_option_that_loses_every_duel():
    ballots = ranked((2, "BDAC"), (4, "DACB"), (5, "BACD"), (6, "CDAB"))

    assert all(beats(ballots, other, "B") for other in "ACD")
    assert winners("maximin", ballots, "ABCD") == ["B"]


@pytest.mark.parametrize("rule_key", ["copeland", "maximin", "schulze", "ranked_pairs"])
def test_an_option_that_beats_every_other_one_wins(rule_key):
    ballots = ranked((4, "ACB"), (3, "BCA"), (2, "CAB"))

    assert winners(rule_key, ballots) == ["C"]


def test_a_near_copy_does_not_upset_schulze():
    assert winners("schulze", ranked((4, "ACB"), (3, "BCA"), (2, "CAB"))) == ["C"]
    assert winners("schulze", ranked((4, "ADCB"), (3, "BCAD"), (2, "CADB")), "ABCD") == ["C"]


def test_the_results_show_what_the_reasons_promise():
    ballots = ranked((3, "ABC"), (2, "BCA"))
    for rule_key, unit in (("borda", "points"), ("copeland", "points"), ("maximin", "worst_duel")):
        assert v.evaluate(rule_key, "ranking", ballots, list("ABC")).score_unit == unit
    assert len(v.evaluate("two_round", "ranking", ballots, list("ABC")).rounds) == 2
    for rule_key in ("irv", "coombs", "schulze"):
        outcome = v.evaluate(rule_key, "ranking", ballots, list("ABC"))
        assert not outcome.rounds and outcome.scores is None


def test_no_method_with_a_button_for_its_rounds_is_said_to_hide_them():
    for advice in v._ADVICE.values():
        if advice.rule_key in v.ROUND_RULES:
            assert "don't show" not in advice.drawback
            assert "n'affichent pas" not in advice.drawback_fr
