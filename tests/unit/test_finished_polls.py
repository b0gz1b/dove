"""Ballots of finished polls leave memory, and come back when they are needed."""

import asyncio
import time

import pytest
from test_election_features import _election

import bot
import services
from store import KEEP_BALLOTS, Store


@pytest.fixture
def path(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.db")
    monkeypatch.setattr(bot, "store", Store(path))
    return path


def _finished(status="closed", **fields):
    e = _election(bot.store, **fields)
    e.ballots = {"1": "Alpha", "2": "Beta"}
    e.status, e.closed_at = status, time.time()
    asyncio.run(bot.store.save(e))
    return e


def _forget(later=KEEP_BALLOTS + 1):
    asyncio.run(bot.store.forget_ballots(time.time() + later))


def _saved(path, e):
    return dict(Store(path).get(e.id).ballots)


@pytest.mark.parametrize("status", ["closed", "cancelled"])
def test_only_finished_polls_are_read_when_needed_after_a_restart(path, status):
    finished, running = _finished(status), _election(bot.store)
    running.ballots["1"] = "Alpha"
    asyncio.run(bot.store.save(running))

    store = Store(path)
    e = store.get(finished.id)
    assert not e.has_ballots_in_memory and store.get(running.id).has_ballots_in_memory
    assert e.ballot_count == 2 and not e.has_ballots_in_memory
    assert e.ballots == {"1": "Alpha", "2": "Beta"} and e.has_ballots_in_memory
    assert not e._dirty_ballots


def test_ballots_leave_memory_some_time_after_the_end_or_the_last_reading(path):
    e, running = _finished(), _election(bot.store)
    _forget(KEEP_BALLOTS - 5)
    assert e.has_ballots_in_memory
    _forget()
    assert not e.has_ballots_in_memory and running.has_ballots_in_memory
    e.closed_at -= 1000
    assert e.ballots["1"] == "Alpha"
    _forget(0)
    assert e.has_ballots_in_memory  # just read
    _forget()
    assert not e.has_ballots_in_memory


def test_ballots_that_are_not_saved_stay_in_memory(path, monkeypatch):
    e = _finished()

    def fail(*_):
        raise OSError("disk full")

    services.erase_member(bot.store, "1")
    with monkeypatch.context() as patch:
        patch.setattr(bot.store, "_write_snapshot", fail)
        with pytest.raises(OSError):
            asyncio.run(bot.store.save(e))
        _forget()
        assert e.has_ballots_in_memory and "1" not in e.ballots
    asyncio.run(bot.store.save_unsaved())
    _forget()
    assert not e.has_ballots_in_memory
    assert "1" not in e.ballots and list(e.ballots.values()) == ["Beta", "Alpha"]


def test_ballots_of_a_poll_never_saved_stay_in_memory(path):
    e = _finished()
    e._store = None
    _forget()
    assert e.has_ballots_in_memory


def test_ballots_stay_until_the_results_are_posted(path):
    e = _finished(pending_results_page=0)
    _forget()
    assert e.has_ballots_in_memory


def test_forgetting_waits_for_a_save_in_progress(path, monkeypatch):
    e = _finished()
    write, held = bot.store._write, []

    async def slow(*args):
        held.append(e.has_ballots_in_memory)
        await asyncio.sleep(0.05)
        held.append(e.has_ballots_in_memory)
        await write(*args)

    monkeypatch.setattr(bot.store, "_write", slow)
    services.erase_member(bot.store, "1")

    async def run():
        await asyncio.gather(
            bot.store.save(e), bot.store.forget_ballots(time.time() + KEEP_BALLOTS + 1)
        )

    asyncio.run(run())
    assert held == [True, True] and not e.has_ballots_in_memory
    assert "1" not in e.ballots


def test_loading_does_not_replace_a_change_made_meanwhile(path, monkeypatch):
    e = _finished()
    _forget()

    async def run():
        read = bot.store.read_ballots

        def slow(election_id):
            saved = read(election_id)
            time.sleep(0.1)
            return saved

        monkeypatch.setattr(bot.store, "read_ballots", slow)
        loading = asyncio.create_task(bot.store.load_ballots(e))
        await asyncio.sleep(0.02)
        monkeypatch.setattr(bot.store, "read_ballots", read)
        services.erase_member(bot.store, "1")
        await loading

    asyncio.run(run())
    assert "1" not in e.ballots and len(e.ballots) == 2


def test_erasing_reads_only_the_polls_where_the_person_voted(path):
    voted, other = _finished(), _finished()
    other.ballots = {"3": "Alpha"}
    created = _finished()
    created.creator_id, created.ballots = 1, {"3": "Beta"}
    asyncio.run(bot.store.save())
    _forget()

    assert [p["poll"] for p in services.member_data(bot.store, "1")["polls"]] == [
        voted.id, created.id,
    ]
    assert not other.has_ballots_in_memory and not created.has_ballots_in_memory
    _forget()
    assert services.erase_member(bot.store, "1") == [voted, created]
    assert not other.has_ballots_in_memory and not created.has_ballots_in_memory
    asyncio.run(bot.store.save(voted, created))
    assert "1" not in _saved(path, voted) and len(_saved(path, voted)) == 2
    assert _saved(path, other) == {"3": "Alpha"} and _saved(path, created) == {"3": "Beta"}


def test_other_changes_keep_ballots_that_are_not_in_memory(path):
    e = _finished()
    _forget()
    e.title = "Renamed"
    asyncio.run(bot.store.save(e))
    assert not e.has_ballots_in_memory
    assert _saved(path, e) == {"1": "Alpha", "2": "Beta"}
    assert Store(path).get(e.id).title == "Renamed"


def test_deleting_a_poll_not_in_memory_deletes_its_ballots(path):
    e = _finished()
    _forget()
    asyncio.run(bot.store.delete(e))
    assert bot.store.count_ballots(e.id) == 0


def test_results_are_the_same_after_ballots_left_memory(path):
    e = _finished()
    before = bot.tally(e)
    _forget()
    assert bot.count_effective_ballots(e) == 2 and not e.has_ballots_in_memory
    assert bot.tally(e) == before


def test_replacing_ballots_that_are_not_in_memory(path):
    e = _finished()
    _forget()
    e.ballots = {"2": "Alpha"}
    asyncio.run(bot.store.save(e))
    assert _saved(path, e) == {"2": "Alpha"}


def test_ballots_given_to_a_new_poll_are_saved(path):
    e = _election(bot.store, ballots={"5": "Alpha"})
    assert _saved(path, e) == {"5": "Alpha"}


def test_erasing_changes_nothing_if_a_poll_cannot_be_read(path, monkeypatch):
    first, second = _finished(), _finished()
    _forget()
    read = bot.store.read_ballots

    def damaged(election_id):
        if election_id == second.id:
            raise OSError("disk error")
        return read(election_id)

    with monkeypatch.context() as patch:
        patch.setattr(bot.store, "read_ballots", damaged)
        with pytest.raises(OSError):
            services.erase_member(bot.store, "1")
    assert "1" in first.ballots and not first._dirty_ballots
    assert services.erase_member(bot.store, "1") == [first, second]
