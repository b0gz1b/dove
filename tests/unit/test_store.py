import asyncio
import json
import logging
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from contextlib import closing
from unittest.mock import MagicMock

import pytest

import services
from store import Election, OptionSubmission, Store


def _create_election(store):
    return asyncio.run(
        store.create(
            guild_id=101,
            channel_id=202,
            creator_id=303,
            title="Choose",
            rule_key="plurality",
            ballot_kind="single",
            candidates=["Alpha", "Beta"],
        )
    )


def _saved_metadata(path, election_id):
    with closing(sqlite3.connect(path)) as connection:
        return json.loads(
            connection.execute(
                "SELECT metadata FROM elections WHERE id = ?", (election_id,)
            ).fetchone()[0]
        )


def _execute(path, sql, *values):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(sql, values)


def _poll_with_unknown_fields(path):
    """Save a poll and its suggestions as a newer version would."""
    store = Store(path)
    election = _create_election(store)
    election.option_submissions = [
        OptionSubmission(1, "Gamma", "", "100", "303", "approved"),
        OptionSubmission(2, "Delta", "", "200"),
    ]
    election.pending_options = election.option_submissions[1:]
    asyncio.run(store.save(election))
    metadata = _saved_metadata(path, election.id)
    metadata["quorum"] = {"voters": 12345}
    for submission in metadata["option_submissions"] + metadata["pending_options"]:
        submission["emoji"] = f"secret-{submission['id']}"
    _execute(path, "UPDATE elections SET metadata = ?", json.dumps(metadata))
    return election.id


def test_store_persists_only_changed_ballots_and_reopens(tmp_path):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    election = _create_election(store)
    election.ballots.update({"100": "Alpha", "200": "Beta"})
    asyncio.run(store.save())

    election.ballots["100"] = "Beta"
    election.ballots.pop("200")
    asyncio.run(store.save())

    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute(
            "SELECT user_id, ballot FROM ballots WHERE election_id = ?",
            (election.id,),
        ).fetchall() == [("100", '"Beta"')]
    assert Store(path).get(election.id).ballots == {"100": "Beta"}


def test_store_migrates_existing_json_data_to_sqlite(tmp_path):
    path = tmp_path / "elections.json"
    legacy = {
        "next_id": 2,
        "guild_settings": {"101": {"language": "fr"}},
        "elections": {
            "1": {
                "id": 1,
                "guild_id": 101,
                "channel_id": 202,
                "creator_id": 303,
                "title": "Choose",
                "rule_key": "plurality",
                "ballot_kind": "single",
                "candidates": ["Alpha", "Beta"],
                "ballots": {"100": "Alpha"},
            }
        },
    }
    path.write_text(json.dumps(legacy), encoding="utf-8")

    store = Store(str(path))
    election = store.get(1, guild_id=101)

    assert election.tie_break_seed is None
    assert election.ballots == {"100": "Alpha"}
    assert store.guild_setting(101, "language") == "fr"
    assert Store(str(path)).get(1).ballots == {"100": "Alpha"}
    with path.open("rb") as database:
        assert database.read(16).startswith(b"SQLite format 3")


def test_store_loads_elections_saved_before_tie_break_seeds(tmp_path):
    path = str(tmp_path / "elections.db")
    election = _create_election(Store(path))
    with sqlite3.connect(path) as connection:
        metadata = json.loads(connection.execute("SELECT metadata FROM elections").fetchone()[0])
        del metadata["tie_break_seed"]
        connection.execute("UPDATE elections SET metadata = ?", (json.dumps(metadata),))

    assert Store(path).get(election.id).tie_break_seed is None


def test_store_repairs_proxy_holders_saved_with_leading_zeros(tmp_path):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    election = _create_election(store)
    election.ballots["100"] = "Alpha"
    election.procurations = {"100": "0200", "300": "200"}
    election.proxy_ballots = {"200": {"300": "Beta"}}
    asyncio.run(store.save())

    reopened = Store(path).get(election.id)

    assert reopened.procurations == {"100": "200", "300": "200"}
    assert reopened.proxy_ballots == {"200": {"300": "Beta"}}
    assert reopened.ballots == {"100": "Alpha"}


def test_store_roundtrips_ballots_for_100_large_guilds(tmp_path):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    for guild_id in range(100):
        election = Election(
            id=guild_id + 1,
            guild_id=guild_id + 1,
            channel_id=202,
            creator_id=303,
            title="Choose",
            rule_key="plurality",
            ballot_kind="single",
            candidates=["Alpha", "Beta"],
        )
        election.ballots.update(
            {str(user_id): "Alpha" if user_id % 2 else "Beta" for user_id in range(1000)}
        )
        store.elections[election.id] = election
    store.next_id = 101

    asyncio.run(store.save())
    reopened = Store(path)

    assert len(reopened.elections) == 100
    assert sum(len(election.ballots) for election in reopened.elections.values()) == 100_000
    assert reopened.get(100, guild_id=100).ballots["999"] == "Alpha"


def test_store_loads_elections_saved_before_proxy_limits(tmp_path):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    election = _create_election(store)
    election.procurations = {"100": "300", "200": "300"}
    asyncio.run(store.save())
    with sqlite3.connect(path) as connection:
        metadata = json.loads(connection.execute("SELECT metadata FROM elections").fetchone()[0])
        del metadata["proxy_revocations"]
        connection.execute("UPDATE elections SET metadata = ?", (json.dumps(metadata),))

    reopened = Store(path).get(election.id)
    assert reopened.proxy_revocations == {}
    assert reopened.procurations == {"100": "300", "200": "300"}


def test_polls_closed_before_retries_existed_are_not_published_again(tmp_path):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    election = _create_election(store)
    election.status = "closed"
    asyncio.run(store.save())
    with sqlite3.connect(path) as connection:
        metadata = json.loads(connection.execute("SELECT metadata FROM elections").fetchone()[0])
        del metadata["closed_at"], metadata["pending_results_page"]
        connection.execute("UPDATE elections SET metadata = ?", (json.dumps(metadata),))

    reopened = Store(path)
    assert reopened.get(election.id).status == "closed"
    assert reopened.unpublished_elections() == []


def test_saving_one_poll_leaves_the_others_alone_but_retries_failed_ones(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    first, second = _create_election(store), _create_election(store)
    read = []
    metadata = store._metadata
    monkeypatch.setattr(
        store, "_metadata", lambda election: read.append(election.id) or metadata(election)
    )
    first.ballots["1"] = "Alpha"
    first.proxy_ballots["2"] = {"3": "Beta"}
    asyncio.run(store.save(first))
    assert read == [first.id]
    saved = Store(path).get(first.id)
    assert saved.ballots == {"1": "Alpha"} and saved.proxy_ballots == {"2": {"3": "Beta"}}

    second.title, second.ballots["9"] = "Changed", "Beta"
    with monkeypatch.context() as patch:
        patch.setattr(store, "_write_snapshot", MagicMock(side_effect=OSError("disk full")))
        with pytest.raises(OSError):
            asyncio.run(store.save(second))
    asyncio.run(store.save(first))
    saved = Store(path).get(second.id)
    assert (saved.title, saved.ballots) == ("Changed", {"9": "Beta"})


def test_saving_a_deleted_poll_does_not_bring_it_back(tmp_path):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    election = _create_election(store)
    asyncio.run(store.delete(election))
    election.title = "Back"
    asyncio.run(store.save(election))
    assert Store(path).elections == {}


def test_erased_identities_are_overwritten_in_the_file(tmp_path, monkeypatch):
    connect = sqlite3.connect

    def connect_without_secure_delete(*args, **kwargs):
        # The default depends on how SQLite was built.
        connection = connect(*args, **kwargs)
        connection.execute("PRAGMA secure_delete = OFF")
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect_without_secure_delete)
    path = tmp_path / "elections.db"
    store = Store(str(path))
    voter = "987654321012345678"
    for _ in range(20):
        election = _create_election(store)
        election.ballots.update({voter: "Alpha", "100": "Beta"})
        election.status = "closed"
    asyncio.run(store.save())
    assert voter.encode() in path.read_bytes()

    asyncio.run(store.save(*services.erase_member(store, voter)))

    assert not any(voter.encode() in file.read_bytes() for file in tmp_path.iterdir())


def test_fields_of_newer_versions_are_kept_for_the_next_save(tmp_path, caplog):
    path = str(tmp_path / "elections.db")
    election_id = _poll_with_unknown_fields(path)

    with caplog.at_level(logging.WARNING):
        store = Store(path)

    assert "quorum" in caplog.text and "emoji" in caplog.text
    assert "12345" not in caplog.text and "secret" not in caplog.text
    election = store.get(election_id)
    assert election.title == "Choose"
    assert election.pending_options == [OptionSubmission(2, "Delta", "", "200")]
    assert election.pending_options[0] is election.option_submissions[1]
    assert "secret" not in repr(election) and "12345" not in repr(election)

    election.title = "Changed"
    election.pending_options.pop().review_status = "rejected"
    asyncio.run(store.save(election))

    saved = _saved_metadata(path, election_id)
    assert saved["title"] == "Changed"
    assert saved["quorum"] == {"voters": 12345}
    assert saved["pending_options"] == []
    assert [(item["emoji"], item["review_status"]) for item in saved["option_submissions"]] == [
        ("secret-1", "approved"),
        ("secret-2", "rejected"),
    ]


def test_unknown_fields_of_json_data_are_kept_too(tmp_path):
    path = tmp_path / "elections.json"
    poll = {
        "id": 1,
        "guild_id": 101,
        "channel_id": 202,
        "creator_id": 303,
        "title": "Choose",
        "rule_key": "plurality",
        "ballot_kind": "single",
        "candidates": ["Alpha", "Beta"],
        "pending_options": [
            {"id": 1, "name": "Gamma", "description": "", "user_id": "100", "emoji": "x"}
        ],
        "quorum": 5,
    }
    path.write_text(json.dumps({"next_id": 2, "elections": {"1": poll}}), encoding="utf-8")

    store = Store(str(path))
    store.get(1).title = "Changed"
    asyncio.run(store.save())

    saved = _saved_metadata(path, 1)
    assert (saved["title"], saved["quorum"]) == ("Changed", 5)
    assert saved["pending_options"][0]["emoji"] == "x"
    assert saved["option_submissions"][0]["emoji"] == "x"


def test_starting_the_bot_shows_the_warnings_of_the_store(tmp_path):
    path = str(tmp_path / "elections.db")
    _poll_with_unknown_fields(path)
    # Without a token, the bot stops after opening the database. Never read a real .env here.
    code = (
        "import runpy, sys; sys.modules['dotenv'] = None; "
        "runpy.run_path('bot.py', run_name='__main__')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).parents[2],
        env=os.environ | {"BALLOTBOT_DB": path, "DISCORD_TOKEN": "", "PYTHONUTF8": "1"},
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )

    assert "Set DISCORD_TOKEN" in result.stderr
    assert "WARNING:ballotbot:Saved polls have fields" in result.stderr
