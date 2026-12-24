import asyncio
import json
import sqlite3

from store import Election, Store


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
