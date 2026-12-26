import asyncio
import os
import sqlite3
from contextlib import closing

import pytest

import backup
import bot

NOW = 1_800_000_000


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "elections.json"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("CREATE TABLE polls (title TEXT)")
        connection.execute("INSERT INTO polls VALUES ('Lunch')")
    return path


def test_copy_includes_changes_still_in_the_wal(database):
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("INSERT INTO polls VALUES ('Dinner')")
        writer.commit()
        assert (database.parent / "elections.json-wal").stat().st_size
        copy = backup.back_up(database, NOW)
    if os.name != "nt":  # Windows has no such permissions
        assert copy.stat().st_mode & 0o777 == 0o600
        assert copy.parent.stat().st_mode & 0o777 == 0o700
    assert list(copy.parent.iterdir()) == [copy]
    with closing(sqlite3.connect(copy)) as connection:
        assert connection.execute("SELECT title FROM polls").fetchall() == [("Lunch",), ("Dinner",)]
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("delete",)


def test_only_the_last_copies_are_kept(database):
    copies = [backup.back_up(database, NOW + i) for i in range(5)]
    assert sorted(copies[0].parent.iterdir()) == copies[-3:]


def test_old_copies_are_deleted(database):
    old = backup.back_up(database, NOW)
    recent = backup.back_up(database, NOW + 60)
    new = backup.back_up(database, NOW + backup.MAX_AGE + 30)
    assert not old.exists()
    assert recent.exists() and new.exists()


def test_failed_copy_leaves_nothing_and_keeps_the_others(database):
    good = backup.back_up(database, NOW)
    unfinished = good.parent / "elections-20260101T000000Z.tmp"
    unfinished.touch()
    database.write_bytes(b"not a database" * 100)
    with pytest.raises(sqlite3.Error):
        backup.back_up(database, NOW + 60)
    assert list(good.parent.iterdir()) == [good]


def test_no_database_yet(tmp_path):
    assert backup.back_up(tmp_path / "elections.json", NOW) is None
    assert not list(tmp_path.iterdir())


def test_ready_file_is_written_once_connected(monkeypatch, tmp_path):
    """The health check of the container reads it (#163)."""
    monkeypatch.setattr(bot, "READY_FILE", str(tmp_path / "ready"))
    monkeypatch.setattr(bot, "store", bot.Store(str(tmp_path / "polls.db")))
    asyncio.run(bot.BallotBot().on_ready())
    assert (tmp_path / "ready").exists()
