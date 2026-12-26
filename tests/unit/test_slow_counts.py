import asyncio
import json
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import bot
import counting
from store import Store


async def _closed_poll(store, guild_id=1):
    election = await store.create(
        guild_id=guild_id, channel_id=10, creator_id=99, title="Slow", rule_key="plurality",
        ballot_kind="single", candidates=["Alpha", "Beta"], ballots={"1": "Alpha"},
    )
    bot.services.close_election(election)
    await store.save(election)
    return election


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(counting, "_count_locks", {})
    return store


@pytest.fixture
def slow_tally(monkeypatch):
    """Make counts wait for `release`, and record the polls being counted."""
    slow = SimpleNamespace(release=threading.Event(), started=[])
    prepare = counting._prepare_count

    def prepare_slow(e, recompute):
        count = prepare(e, recompute)

        def wait():
            slow.started.append(e.id)
            assert slow.release.wait(10)
            return count()

        return wait

    monkeypatch.setattr(counting, "_prepare_count", prepare_slow)
    yield slow
    slow.release.set()


async def _until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


def test_votes_are_saved_while_every_other_thread_is_busy(store, slow_tally):
    async def scenario():
        polls = [await _closed_poll(store, guild_id) for guild_id in (1, 2, 3)]
        voting = await store.create(
            guild_id=4, channel_id=10, creator_id=99, title="Open", rule_key="plurality",
            ballot_kind="single", candidates=["Alpha", "Beta"],
        )
        counts = [asyncio.create_task(bot.count_closed(e)) for e in polls]
        shared = [asyncio.create_task(asyncio.to_thread(slow_tally.release.wait, 10))
                  for _ in range(40)]
        await _until(lambda: len(slow_tally.started) == 2)
        try:
            voting.ballots["5"] = "Beta"
            await asyncio.wait_for(store.save(voting), 5)
        finally:
            slow_tally.release.set()
        assert Store(store.path).get(voting.id).ballots == {"5": "Beta"}
        await asyncio.gather(*counts, *shared)

    asyncio.run(scenario())


def test_threads_take_short_turns():
    # What keeps votes fast during counts. The next test may pass without it on a single core.
    assert sys.getswitchinterval() <= 0.0005


def test_votes_are_saved_in_time_while_counts_keep_the_processor_busy(store, monkeypatch):
    stop = threading.Event()
    started = []
    prepare = counting._prepare_count

    def prepare_endless(e, recompute):
        count = prepare(e, recompute)

        def count_until_stopped():
            started.append(e.id)
            while not stop.is_set():
                outcome = count()
            return outcome

        return count_until_stopped

    monkeypatch.setattr(counting, "_prepare_count", prepare_endless)

    async def scenario():
        options = [f"Option {i}" for i in range(8)]
        ranking = [[option] for option in options]
        polls = [
            await store.create(
                guild_id=guild_id, channel_id=10, creator_id=99, title="Slow", rule_key="baldwin",
                ballot_kind="ranking", candidates=options, status="closed", tie_break_seed="ab",
                ballots={"1": ranking, "2": ranking[::-1], "3": ranking[3:] + ranking[:3]},
            )
            for guild_id in (1, 2)
        ]
        voting = [
            await store.create(
                guild_id=3, channel_id=10, creator_id=99, title="Open", rule_key="plurality",
                ballot_kind="single", candidates=["Alpha", "Beta"],
            )
            for _ in range(20)
        ]

        async def vote(election):
            election.ballots["5"] = "Beta"
            await store.save(election)

        counts = [asyncio.create_task(bot.count_closed(e)) for e in polls]
        try:
            await _until(lambda: len(started) == 2)
            start = time.perf_counter()
            async with asyncio.timeout(10):
                await asyncio.gather(*(vote(election) for election in voting))
            elapsed = time.perf_counter() - start
            assert not any(count.done() for count in counts)
        finally:
            stop.set()
        await asyncio.gather(*counts)
        assert elapsed < 3  # the time Discord allows to answer

    asyncio.run(scenario())


def test_one_server_cannot_hold_up_the_counts_of_another(store, slow_tally):
    async def scenario():
        busy = [await _closed_poll(store, 1) for _ in range(4)]
        other = await _closed_poll(store, 2)
        counts = [asyncio.create_task(bot.count_closed(e)) for e in [*busy, other]]
        await _until(lambda: len(slow_tally.started) == 2)
        assert sorted(slow_tally.started) == [busy[0].id, other.id]
        slow_tally.release.set()
        await asyncio.gather(*counts)

    asyncio.run(scenario())


def test_a_closed_poll_is_counted_once(store, slow_tally):
    slow_tally.release.set()

    async def scenario():
        election = await _closed_poll(store)
        outcomes = await asyncio.gather(*(bot.count_closed(election) for _ in range(5)))
        assert slow_tally.started == [election.id]
        assert all(outcome.winners == ["Alpha"] for outcome in outcomes)
        await bot.count_closed(election, recompute=True)
        assert len(slow_tally.started) == 2
        await store.save(election)
        assert "_counts" not in json.loads(store._metadata(election))

    asyncio.run(scenario())


def test_a_poll_closed_again_is_counted_again(store):
    async def scenario():
        election = await _closed_poll(store)
        assert (await bot.count_closed(election)).winners == ["Alpha"]
        bot.services.undo_close(election)
        election.ballots = {"1": "Beta"}
        bot.services.close_election(election)
        assert (await bot.count_closed(election)).winners == ["Beta"]

    asyncio.run(scenario())


def test_a_slow_count_does_not_delay_the_next_closures(store, slow_tally, monkeypatch):
    for name in ("_refresh_poll_message", "_publish_results"):
        monkeypatch.setattr(bot, name, AsyncMock())
    wait = asyncio.wait
    monkeypatch.setattr(bot.asyncio, "wait", lambda tasks, timeout: wait(tasks, timeout=0.2))

    async def scenario():
        first, second = [
            await store.create(
                guild_id=1, channel_id=10, creator_id=99, title="Due",
                rule_key="plurality", ballot_kind="single", candidates=["Alpha", "Beta"],
                ballots={"1": "Alpha"}, closes_at=1,
            )
            for _ in range(2)
        ]
        async with asyncio.timeout(5):
            await bot.BallotBot.auto_close.coro(SimpleNamespace())
        # Both stopped taking votes, although neither count is finished.
        assert first.status == second.status == "closed"
        assert slow_tally.started == [first.id]
        slow_tally.release.set()
        await asyncio.gather(*bot._closing_tasks)
        assert slow_tally.started == [first.id, second.id]

    asyncio.run(scenario())
