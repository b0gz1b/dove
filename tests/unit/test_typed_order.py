import json

import pytest

import bot
import voting
from store import Election

OPTIONS = ["Milk", "Tea", "Coffee"]


def _poll(kind, ballot):
    return Election(
        id=1, guild_id=1, channel_id=10, creator_id=99, title="Drinks",
        rule_key={"ranking": "borda", "grades": "range", "approval": "approval"}[kind],
        ballot_kind=kind, candidates=OPTIONS, ballots={"1": ballot}, status="closed",
    )


def test_ballots_are_read_in_the_order_of_the_poll():
    assert voting.parse_ranking("3 = 1 > 2", OPTIONS) == [["Milk", "Coffee"], ["Tea"]]
    grades = voting.parse_grades("Tea: 5\nCoffee: 1\nMilk: 3", OPTIONS, 10)
    assert list(grades.items()) == [("Milk", 3), ("Tea", 5), ("Coffee", 1)]


@pytest.mark.parametrize(
    "kind, typed, plain",
    [
        ("ranking", [["Coffee", "Milk"], ["Tea"]], [["Milk", "Coffee"], ["Tea"]]),
        ("grades", {"Tea": 5, "Coffee": 1, "Milk": 3}, {"Milk": 3, "Tea": 5, "Coffee": 1}),
        ("approval", ["Tea", "Milk"], ["Milk", "Tea"]),
    ],
)
def test_older_ballots_are_published_in_the_order_of_the_poll(kind, typed, plain):
    old, new = _poll(kind, typed), _poll(kind, plain)

    assert bot.describe_ballot(old, typed) == bot.describe_ballot(new, plain)
    # As text, because dictionaries are equal whatever their order.
    published = [json.dumps(bot.export_data(e, bot.tally(e), identified=False)["ballots"]) for e in (old, new)]
    assert published[0] == published[1] == json.dumps([{"ballot": plain}])
    assert bot.tally(old).order == bot.tally(new).order
