"""What the bot and the web dashboard share must work without Discord (issue #231)."""

import asyncio
import json
import os
import subprocess
import sys

import pytest

import counting
import services
import voting as v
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


def test_exported_files_use_the_language_and_hide_the_voters(tmp_path):
    e = _closed_poll(tmp_path)

    def files(**options):
        return counting.export_files(e, counting.tally(e), **options)

    anonymous = files(identified=False, language="fr")
    named = files(identified=True, language="en")

    assert list(anonymous) == [f"dove-poll-{e.id}.json", f"dove-poll-{e.id}.csv"]
    assert not any(voter in str(anonymous) for voter in ("voter_id", "<@"))
    assert anonymous[f"dove-poll-{e.id}.csv"].decode("utf-8-sig").startswith("Bulletin;A;B;C")
    assert named[f"dove-poll-{e.id}.csv"].decode("utf-8-sig").startswith("Ballot,Voter,By proxy,A")
    ballots = [
        json.loads(content[f"dove-poll-{e.id}.json"])["ballots"] for content in (anonymous, named)
    ]
    assert [entry["ballot"] for entry in ballots[1]] == [entry["ballot"] for entry in ballots[0]]
    assert {entry["voter_id"] for entry in ballots[1]} == {"11", "12", "13"}


@pytest.mark.parametrize("status, public, identified, is_manager, refusal", [
    ("closed", False, False, True, None),
    ("closed", True, True, True, None),
    ("closed", True, False, False, "Only the poll creator"),
    ("closed", False, True, True, "names"),
    ("open", True, False, True, "once the poll is closed"),
    ("draft", True, False, True, "once the poll is closed"),
    ("cancelled", True, False, True, "cancelled"),
])
def test_who_can_publish_the_ballots(tmp_path, status, public, identified, is_manager, refusal):
    e = _closed_poll(tmp_path)
    e.status, e.public_ballots = status, public

    if refusal is None:
        services.check_can_publish(e, identified, is_manager=is_manager)
    else:
        with pytest.raises(v.BallotError, match=refusal):
            services.check_can_publish(e, identified, is_manager=is_manager)
