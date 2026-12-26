"""Versions of the voting rules (issues #116 and #117). Version 0 counts polls created before."""
import asyncio
import json
import random
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import bot
import services
import voting
from store import Store


def _ballots(*poll):
    names = sorted({name for _, text in poll for name in text if name.isalpha()})
    return [
        voting.parse_ranking(text, names, listed_only=True) for count, text in poll
        for _ in range(count)
    ], names


def _winners(rule_key, version, *poll):
    ballots, names = _ballots(*poll)
    outcome = voting.evaluate(rule_key, "ranking", ballots, names, rules_version=version)
    assert outcome.error is None
    return outcome.winners


TIED_FIRST = [(6, "Y=Z>A=B"), (1, "A>B>Y=Z"), (1, "B>A>Y=Z")]


def test_two_round_splits_votes_tied_for_first():
    ballots, names = _ballots(*TIED_FIRST)
    old = voting.evaluate("two_round", "ranking", ballots, names, rules_version=0)
    new = voting.evaluate("two_round", "ranking", ballots, names)

    assert old.winners == ["A", "B"]
    assert new.winners == ["Y", "Z"]
    assert new.rounds[0].scores == {"A": "1", "B": "1", "Y": "3", "Z": "3"}
    # In the runoff those six ballots can't tell Y from Z, and neither can the other two.
    assert new.rounds[1].scores == {"Y": "0", "Z": "0"}


def test_irv_splits_votes_tied_for_first():
    # Before: A 1, B 0, C 2, so B goes out, then A wins.
    # Now: A 3 1/2, B 2 1/2, C 2, so C goes out, then B beats A 4 1/2 to 3 1/2.
    poll = [(5, "A=B>C"), (2, "C>B>A"), (1, "A>B>C")]

    assert _winners("irv", 0, *poll) == ["A"]
    assert _winners("irv", 1, *poll) == ["B"]


def test_bucklin_gives_no_support_to_options_left_out():
    poll = [(1, "C"), (1, "B>A>C>D")]

    assert _winners("bucklin_rounds", 0, *poll) == ["A", "B"]
    assert _winners("bucklin_rounds", 1, *poll) == ["C"]


def test_bucklin_still_supports_options_the_voter_tied_for_last():
    # The voter ranked everything: A, B and D share the last ranks.
    assert _winners("bucklin_rounds", 1, (1, "C>A=B=D"), (1, "B>A>C>D")) == ["A", "B"]


def test_nanson_eliminates_options_at_the_average():
    poll = [(1, "A>C>B"), (2, "C>B>A"), (2, "B>A>C")]

    assert _winners("nanson", 0, *poll) == ["C"]
    assert _winners("nanson", 1, *poll) == ["B"]
    assert _winners("nanson", 1, (1, "A>B"), (1, "B>A")) == ["A", "B"]


def test_coombs_stops_at_a_majority_of_first_choices():
    poll = [(2, "C>A>B"), (2, "C>B>A"), (3, "A>B>C")]
    ballots, names = _ballots(*poll)

    assert _winners("coombs", 0, *poll) == ["A"]
    assert voting.evaluate("coombs", "ranking", ballots, names).order == [["C"], ["A"], ["B"]]


def test_coombs_majority_counts_ballots_that_tie_every_option():
    # A has 4 first choices and a third of the last ballot: 4 1/3 of 8.
    poll = [(2, "A>B>C"), (2, "A>C>B"), (2, "B>C>A"), (1, "C>B>A"), (1, "A=B=C")]

    assert _winners("coombs", 1, *poll) == ["A"]


@pytest.mark.parametrize("version", [0, 1])
def test_every_method_in_the_comparison_gives_a_result(version):
    ballots, names = _ballots((5, "A=B>C"), (2, "C>B>A"), (1, "A>B>C"))
    compared = voting.compare_rankings(ballots, names, rules_version=version)

    assert {label: o.error for label, o in compared.items() if o.error} == {}
    # First choices: C 2 and A 1 if ties abstain, A 3 1/2, B 2 1/2 and C 2 if they are split.
    assert compared["Plurality (top choice only)"].winners == (["A"] if version else ["C"])


def test_majority_judgment_removes_median_grades_one_by_one():
    ballots = [{"A": 3, "B": 2}, {"A": 2, "B": 1}, {"A": 0, "B": 2}]

    def winners(version):
        return voting.evaluate(
            "majority_judgment", "grades", ballots, ["A", "B"], {"max_grade": 3},
            rules_version=version,
        ).winners

    assert winners(0) == ["A"]
    assert winners(1) == ["B"]


def test_majority_judgment_matches_a_count_by_hand():
    def key(grades):
        grades, removed = sorted(grades), []
        while grades:
            middle = grades[(len(grades) - 1) // 2]
            grades.remove(middle)
            removed.append(middle)
        return removed

    rng = random.Random(117)
    for _ in range(100):
        ballots = [{c: rng.randint(0, 3) for c in "ABC"} for _ in range(rng.randint(1, 8))]
        keys = {c: key([b[c] for b in ballots]) for c in "ABC"}
        outcome = voting.evaluate(
            "majority_judgment", "grades", ballots, list("ABC"), {"max_grade": 3}
        )
        assert outcome.winners == [c for c in "ABC" if keys[c] == max(keys.values())]


def test_only_the_declared_methods_change():
    rng = random.Random(116)
    changed = set()
    for _ in range(400):
        names = list("ABCD")
        texts = ["".join(c + rng.choice(">=") for c in rng.sample(names, rng.randint(1, 4)))[:-1]
                 for _ in range(rng.choice((3, 4, 5, 7)))]
        ballots = [voting.parse_ranking(text, names, listed_only=True) for text in texts]
        for rule_key in voting.COMPARABLE_ON_RANKINGS:
            old, new = (
                voting.evaluate(rule_key, "ranking", ballots, names, rules_version=version)
                for version in (0, 1)
            )
            assert not old.error and not new.error
            if old.order != new.order:
                changed.add(rule_key)
                assert voting.rules_changed_since(rule_key, 0), rule_key

    assert changed == {"irv", "two_round", "bucklin_rounds", "nanson", "coombs"}
    assert not any(
        voting.rules_changed_since(rule_key, voting.CURRENT_RULES) for rule_key in voting.RULES
    )


def test_old_ballots_and_new_ballots_that_leave_options_out_count_the_same_in_old_polls():
    ballots, names = _ballots((2, "C"), (1, "B>A"), (1, "A=D>C"))
    completed = [[*b, voting.left_out(b, names)] if voting.left_out(b, names) else b for b in ballots]

    for rule_key in voting.COMPARABLE_ON_RANKINGS:
        assert voting.evaluate(rule_key, "ranking", ballots, names, rules_version=0) == (
            voting.evaluate(rule_key, "ranking", completed, names, rules_version=0)
        )


# ---- polls

def _poll(tmp_path, monkeypatch, **kwargs):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    election = asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Lunch",
        **{"rule_key": "bucklin_rounds", "candidates": "A, B, C, D", **kwargs},
    ))
    return store, election


def _old_closed_poll(tmp_path, monkeypatch):
    store, election = _poll(tmp_path, monkeypatch)
    election.rules_version = 0
    election.ballots = {"1": [["C"], ["A", "B", "D"]], "2": [["B"], ["A"], ["C"], ["D"]]}
    services.close_election(election)
    return store, election


def _interaction():
    return SimpleNamespace(
        guild_id=1,
        channel_id=10,
        user=SimpleNamespace(id=99),
        client=None,
        response=SimpleNamespace(
            defer=AsyncMock(), send_message=AsyncMock(), is_done=lambda: False
        ),
        followup=SimpleNamespace(send=AsyncMock()),
        edit_original_response=AsyncMock(),
    )


def _results(monkeypatch, election, **kwargs):
    monkeypatch.setattr(bot, "_get", AsyncMock(return_value=election))
    interaction = _interaction()
    asyncio.run(bot.results.callback(interaction, election.id, **kwargs))
    return [call.kwargs["embed"] for call in interaction.followup.send.await_args_list]


def test_polls_saved_without_a_version_keep_the_old_rules(tmp_path):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    election = asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Lunch", rule_key="irv",
        candidates="A, B",
    ))
    assert Store(path).get(election.id).rules_version == voting.CURRENT_RULES
    with sqlite3.connect(path) as connection:
        metadata = json.loads(connection.execute("SELECT metadata FROM elections").fetchone()[0])
        del metadata["rules_version"]
        connection.execute("UPDATE elections SET metadata = ?", (json.dumps(metadata),))

    assert Store(path).get(election.id).rules_version == 0


def test_an_old_poll_keeps_its_result_and_can_be_counted_again(tmp_path, monkeypatch):
    _, election = _old_closed_poll(tmp_path, monkeypatch)

    [official] = _results(monkeypatch, election)
    [recount] = _results(monkeypatch, election, recompute=True)

    assert "Tie between **A**, **B**" in official.description
    assert "original rules" in official.description
    assert "Result: **C**" in recount.description
    assert "official result hasn't changed" in recount.description
    assert "treated as left out" in recount.description
    assert election.rules_version == 0
    assert election.ballots["1"] == [["C"], ["A", "B", "D"]]


def test_the_comparison_uses_the_same_rules_as_the_results(tmp_path, monkeypatch):
    _, election = _old_closed_poll(tmp_path, monkeypatch)
    label = voting.RULES["bucklin_rounds"].label

    def compared_winner(**kwargs):
        embed = _results(monkeypatch, election, compare=True, **kwargs)[-1]
        return next(f.name for f in embed.fields if f"• {label}" in f.value.splitlines())

    assert compared_winner().startswith("A / B")
    assert compared_winner(recompute=True).startswith("C ")


def test_recounting_a_current_poll_says_nothing_changed(tmp_path, monkeypatch):
    _, election = _poll(tmp_path, monkeypatch)
    election.ballots = {"1": [["C"]]}
    services.close_election(election)

    [official] = _results(monkeypatch, election)
    [recount] = _results(monkeypatch, election, recompute=True)

    assert official.description == "Result: **C**"
    assert recount.description.startswith("This method hasn't changed")


@pytest.mark.parametrize(("version", "stored"), [(0, [["C"], ["A", "B", "D"]]), (1, [["C"]])])
def test_new_polls_remember_which_options_were_left_out(tmp_path, monkeypatch, version, stored):
    _, election = _poll(tmp_path, monkeypatch)
    election.rules_version = version
    monkeypatch.setattr(bot, "_poll_or_reply", AsyncMock(return_value=election))
    monkeypatch.setattr(bot, "_is_eligible", lambda *_: True)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    async def submit():
        modal = bot.RankingModal(election, None)
        modal.field._value = "C"
        await modal.on_submit(_interaction())
        return bot.RankingModal(election, election.ballots["99"]).field.default

    assert asyncio.run(submit()) == ("3" if version else "3 > 1 = 2 = 4")
    assert election.ballots["99"] == stored
    assert ("left out: **A**, **B**, **D**" in bot.describe_ballot(election, stored)) == bool(version)


def test_open_polls_say_when_they_use_earlier_rules(tmp_path, monkeypatch):
    _, election = _poll(tmp_path, monkeypatch)
    names = [field.name for field in bot.poll_embed(election).fields]
    election.rules_version = 0

    assert "Earlier rules" not in names
    assert "Earlier rules" in [field.name for field in bot.poll_embed(election).fields]
    assert bot.export_data(election, bot.tally(election), identified=False)["poll"]["rules_version"] == 0


def test_my_ballot_shows_the_last_ranking_of_a_test_poll(tmp_path, monkeypatch):
    _, election = _poll(tmp_path, monkeypatch, dummy=True)
    election.ballots = {"99": [[["A"], ["B"]], [["C"], ["B"]]]}
    interaction = _interaction()

    asyncio.run(bot.MyBallotButton(election.id).callback(interaction))

    text = interaction.response.send_message.await_args.args[0]
    assert text == "**C** > **B** (left out: **A**, **D**)"
