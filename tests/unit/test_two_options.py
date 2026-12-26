"""The two options that suit the most people (#215)."""

import asyncio
import random
from itertools import combinations
from unittest.mock import MagicMock

import discord
import pytest
from test_result_buttons import _click, _closed, _labels, _post, store  # noqa: F401

import bot
import dates
import voting as v

GAMES = ["Catan", "Azul", "Codenames"]


def _ask(e, click=None):
    click = click or _click()
    asyncio.run(bot.PairButton(e.id).callback(click))
    call = click.followup.send.await_args
    assert call.kwargs["ephemeral"] is True
    return call


def _answer(e, click=None):
    return _ask(e, click).kwargs["embed"].description


def _games(store, **kwargs):  # noqa: F811
    """8 people love strategy games and 6 love party games."""
    ballots = [["Catan", "Azul"]] * 8 + [["Codenames"]] * 5 + [[]]
    return _closed(store, **{"ballots": ballots, "candidates": GAMES, "rule_key": "approval",
                             "ballot_kind": "approval", **kwargs})


@pytest.mark.parametrize("kind, ballot, suitable", [
    ("ranking", [["A"], ["B"], ["C"]], "AB"),
    ("ranking", [["A"], ["B", "C"], ["D"]], "ABC"),
    ("ranking", [["A", "B"], ["C"]], "AB"),
    ("ranking", [["A", "B", "C"], ["D"]], "ABC"),
    ("ranking", [["A"]], "A"),
    ("ranking", [], ""),
    ("approval", ["A", "C"], "AC"),
    ("approval", [], ""),
    ("grades", {"A": 3, "B": 5, "C": 5}, "BC"),
    ("grades", {"A": 1, "B": 0, "C": 0}, "A"),
    ("grades", {"A": 0, "B": 0, "C": 0}, ""),
])
def test_what_suits_a_voter(kind, ballot, suitable):
    assert v.suitable_options(kind, ballot) == set(suitable)


def test_ballots_from_before_the_rules_had_versions():
    # The last level of these ballots ties the options that the voter left out.
    ballots = [[["A"], ["B", "C", "D"]]]
    order = [["A"], ["B", "C", "D"]]
    old = v.best_pairs("ranking", ballots, list("ABCD"), order, 0)
    assert old.pairs == [("A", "B"), ("A", "C"), ("A", "D")]
    assert v.best_pairs("ranking", ballots, list("ABCD"), order, 1).every_pair


def test_no_other_pair_suits_more_voters():
    rng = random.Random(215)
    for _ in range(200):
        names = list("ABCDEFG")[:rng.randint(3, 7)]
        ballots = [rng.sample(names, rng.randint(0, 3)) for _ in range(rng.randint(1, 12))]
        found = v.best_pairs("approval", ballots, names, [names])

        def suited(pair):
            return len([b for b in ballots if pair[0] in b or pair[1] in b])

        best = max(suited(pair) for pair in combinations(names, 2))
        assert found.suited == best and found.voters == len(ballots)
        assert found.pairs == [p for p in combinations(names, 2) if suited(p) == best]


@pytest.mark.parametrize("order, leading", [
    ([["C"], ["A"], ["B"]], ("A", "C")),
    ([["A", "B"], ["C"]], ("A", "B")),
    ([["A"], ["B", "C"]], None),
    ([["A", "B", "C"]], None),
])
def test_the_first_two_are_compared_only_without_a_tie(order, leading):
    assert v.best_pairs("approval", [["A"]], list("ABC"), order).leading == leading


def test_the_example_of_the_issue(store):  # noqa: F811
    text = _answer(_games(store))
    assert text.startswith("2 pairs do equally well:\n- **Catan** and **Codenames**\n"
                           "- **Azul** and **Codenames**\n")
    assert "Voters who get an option they approved: **13 of 14**." in text
    assert "The first two in the ranking would suit 8." in text
    assert "only a suggestion" in text and "<@" not in text


def test_one_best_pair(store):  # noqa: F811
    ballots = [["Catan", "Azul"]] * 7 + [["Catan"]] + [["Codenames"]] * 6
    text = _answer(_games(store, ballots=ballots))
    assert text.startswith("**Catan** and **Codenames**\n") and "**14 of 14**" in text


def test_the_best_pair_can_be_the_first_two(store):  # noqa: F811
    text = _answer(_games(store, ballots=[["Catan"]] * 3 + [["Azul"]] * 2))
    assert text.startswith("**Catan** and **Azul**\n")
    assert "They are also the first two in the ranking." in text


def test_rankings_and_grades_say_what_suits(store):  # noqa: F811
    ranked = _closed(store, ballots=[[["A"], ["B"], ["C"]]] * 5)
    text = _answer(ranked)
    assert "All pairs of options do equally well." in text  # only one option isn't in the first two
    assert "one of their first two choices: **5 of 5**" in text and "The first two in" not in text
    graded = _closed(store, ballots=[{"A": 5, "B": 1, "C": 0}] * 5, rule_key="range",
                     ballot_kind="grades", options={"max_grade": 5})
    assert "gave their best grade: **5 of 5**" in _answer(graded)


def test_nobody_chose_anything(store):  # noqa: F811
    assert "nobody chose any" in _answer(_games(store, ballots=[[]] * 5), _click(99))


def test_answer_in_french(store):  # noqa: F811
    e = _games(store)
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    text = _answer(e)
    assert "- **Catan** et **Codenames**" in text and "**13 sur 14**" in text


@pytest.mark.parametrize("ballots, user_id, manage_guild, allowed", [
    (5, 100, False, True), (4, 100, False, False), (4, 99, False, True), (4, 100, True, True),
])
def test_small_polls_only_answer_people_who_can_publish(
    store, ballots, user_id, manage_guild, allowed  # noqa: F811
):
    e = _games(store, ballots=[["Catan"]] * ballots)
    call = _ask(e, _click(user_id, manage_guild=manage_guild))
    assert ("embed" in call.kwargs) is allowed
    if not allowed:
        assert "Fewer than 5 people" in call.args[0] and "Catan" not in call.args[0]


def test_blank_ballots_neither_count_nor_hide_others(store):  # noqa: F811
    e = _games(store, ballots=[["Catan"]] * 4 + [v.blank_ballot()] * 3)
    assert "embed" not in _ask(e).kwargs
    assert "**4 of 4**" in _answer(e, _click(99))


@pytest.mark.parametrize("rule_key, candidates, offered", [
    ("irv", 4, True), ("kapproval", 4, True), ("approval", 3, True), ("range", 3, True),
    ("irv", 3, False), ("kapproval", 3, False), ("approval", 2, False), ("range", 2, False),
    ("plurality", 4, False), ("veto", 4, False),
])
def test_the_button_is_offered_when_it_can_help(store, rule_key, candidates, offered):  # noqa: F811
    e = _closed(store, rule_key=rule_key, candidates=list("ABCD")[:candidates])
    outcome = v.Outcome(rule_key, ["A"], [["A"]], None)
    view = bot._results_view(e, outcome, requested=True).get("view")
    labels = [item.item.label for item in view.children] if view else []
    assert ("Two activities?" in labels) is offered


def test_only_the_results_command_has_the_button(store):  # noqa: F811
    e = _games(store)
    (posted,) = _post(e)
    assert "Two activities?" not in _labels(posted)
    for recompute in (False, True):
        click = _click()
        asyncio.run(bot.results.callback(click, e.id, recompute=recompute))
        labels = _labels(click.followup.send.await_args)
        assert ("Two activities?" in labels) is not recompute
    assert "pair" not in str([item.custom_id for item in bot.poll_view(e).children])
    assert bot.PairButton.__discord_ui_compiled_template__.fullmatch("results:pair:12")


def test_hidden_and_reopened_polls_give_nothing_away(store):  # noqa: F811
    e = _games(store)
    hidden = _click()
    hidden.channel_id = 11
    channel = MagicMock()
    channel.permissions_for.return_value = discord.Permissions.none()
    hidden.guild.get_channel_or_thread.return_value = channel
    assert _ask(e, hidden).args[0] == f"There is no poll #{e.id} on this server."
    e.status = "open"
    assert _ask(e).args[0] == "Results appear when the poll closes."


def test_dates_are_shown_in_the_time_of_each_reader(store):  # noqa: F811
    times = [1_800_000_000 + 86_400 * day for day in range(3)]
    names = [dates.label(time, "Europe/Paris", "en") for time in times]
    e = _games(store, ballots=[[names[0]]] * 3 + [[names[2]]] * 2, candidates=names,
               date_options={"zone": "Europe/Paris", "times": dict(zip(names, times))})
    first = _answer(e).splitlines()[0]
    assert f"<t:{times[0]}:F>" in first and f"<t:{times[2]}:F>" in first


def test_longest_answer_fits(store):  # noqa: F811
    names = [f"{n:02}" + "*" * 58 for n in range(25)]
    e = _games(store, ballots=[[name] for name in names], candidates=names, title="*" * 200,
               dummy=True, quorum=100)
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    ballots = [[names[0]]] * 5 + [[names[1], names[2]]] * 5
    for order in ([names], [[names[3]], [names[4]], names[5:]]):
        for votes in (ballots, [[name] for name in names[:24]]):
            embed = bot.pairs_embed(e, v.best_pairs("approval", votes, names, order))
            assert len(embed) <= 6000 and len(embed.description) <= 4096
            assert len(embed.title) <= 256
    assert "- et 266 de plus" in embed.description


def test_ballots_cast_by_the_same_person_do_not_open_the_answer(store):  # noqa: F811
    e = _games(store, ballots=[["Catan"], ["Codenames", "Azul"]])
    e.procurations = {str(200 + i): "100" for i in range(3)}
    e.proxy_ballots = {"100": {giver: ["Catan"] for giver in e.procurations}}
    assert len(bot.effective_ballots(e)) == 5
    assert "embed" not in _ask(e).kwargs and "embed" in _ask(e, _click(99)).kwargs


def test_repeated_ballots_of_a_test_poll_do_not_open_the_answer(store):  # noqa: F811
    e = _games(store, ballots=[[["Catan"]] * 4, [["Codenames", "Azul"]]], dummy=True)
    assert len(bot.effective_ballots(e)) == 5
    assert "embed" not in _ask(e).kwargs


def test_ballots_that_choose_nothing_do_not_open_the_answer(store):  # noqa: F811
    e = _games(store, ballots=[["Catan", "Azul"]] + [[]] * 4)
    assert "embed" not in _ask(e).kwargs


def test_a_proxy_holder_counts_as_one_person(store):  # noqa: F811
    e = _games(store, ballots=[["Catan"]] * 4)
    e.procurations = {"200": "300"}
    e.proxy_ballots = {"300": {"200": ["Azul"]}}
    assert "embed" in _ask(e).kwargs
