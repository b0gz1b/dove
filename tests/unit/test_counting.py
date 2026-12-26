"""What the bot and the web dashboard share must work without Discord (issue #231)."""

import asyncio
import os
import subprocess
import sys

import pytest

import counting
from store import Store


@pytest.fixture(autouse=True)
def _new_locks(monkeypatch):
    monkeypatch.setattr(counting, "_count_locks", {})  # they are tied to their event loop


def _closed_poll(tmp_path, rule_key="schulze", kind="ranking", ballots=None):
    store = Store(str(tmp_path / "elections.db"))
    e = asyncio.run(store.create(
        guild_id=1, channel_id=2, creator_id=3, title="Lunch", rule_key=rule_key,
        ballot_kind=kind, candidates=["A", "B", "C"],
    ))
    e.ballots.update(ballots if ballots is not None else {
        "11": [["A"], ["B"], ["C"]], "12": [["A"], ["C"], ["B"]], "13": [["B"], ["A"], ["C"]],
    })
    e.status, e.closed_at = "closed", 1.0
    return e


def test_counting_does_not_load_discord():
    result = subprocess.run(
        [sys.executable, "-c", "import sys, counting; sys.exit('discord' in sys.modules)"],
        cwd=os.path.dirname(counting.__file__), timeout=60,
    )

    assert result.returncode == 0


def test_every_count_of_a_closed_poll(tmp_path):
    e = _closed_poll(tmp_path)

    async def count():
        return (
            await counting.count_closed(e),
            await counting.compare_methods(e),
            await counting.count_without(e, ["A"]),
            await counting.count_without(e, ["A", "B"]),
            await counting.best_pairs(e),
        )

    outcome, compared, without, too_few, pairs = asyncio.run(count())

    assert outcome == counting.tally(e) and outcome.winners == ["A"]
    assert len(compared) > 5 and all(other.winners == ["A"] for other in compared.values())
    assert without.winners == ["B"] and too_few is None
    assert pairs.pairs


def test_the_rounds_of_a_closed_poll(tmp_path):
    e = _closed_poll(tmp_path, "irv")
    empty = _closed_poll(tmp_path, "irv", ballots={})

    assert asyncio.run(counting.count_rounds(e))[-1].winners == ["A"]
    counting._count_locks.clear()
    assert asyncio.run(counting.count_rounds(empty)) == []


def test_comparisons_are_counted_once_for_each_version_of_the_rules(tmp_path):
    e = _closed_poll(tmp_path)

    async def compare():
        own, again = await counting.compare_methods(e), await counting.compare_methods(e)
        return own, again, await counting.compare_methods(e, recompute=True)

    own, again, recount = asyncio.run(compare())

    assert own is again and recount is not own
