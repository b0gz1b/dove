import asyncio

import pytest

import services
import voting
from store import Store


def create(store, **kwargs):
    return asyncio.run(services.create_election(store, **kwargs))


def test_create_election_builds_and_persists_rule_options(tmp_path):
    store = Store(str(tmp_path / "elections.json"))

    election = create(
        store,
        guild_id=101,
        channel_id=202,
        creator_id=303,
        title="Choose",
        rule_key="kapproval",
        candidates="Alpha, Beta, Gamma",
        k=2,
        public_ballots=True,
    )

    assert election.candidates == ["Alpha", "Beta", "Gamma"]
    assert election.ballot_kind == "ranking"
    assert election.options == {"k": 2}
    assert election.status == "open"
    assert election.public_ballots is True
    assert Store(store.path).get(election.id, guild_id=101).title == "Choose"
    assert Store(store.path).get(election.id, guild_id=999) is None


def test_create_election_keeps_open_submission_options_pending(tmp_path):
    store = Store(str(tmp_path / "elections.json"))

    election = create(
        store,
        guild_id=1,
        channel_id=2,
        creator_id=3,
        title="Community choices",
        rule_key="positional",
        candidates="Existing, Alternative",
        open_submissions=True,
        points="5,3",
        duration_minutes=30,
    )

    assert election.status == "submitting"
    assert election.candidates == ["Existing", "Alternative"]
    assert election.options == {
        "pending_k": None,
        "pending_points": "5,3",
        "pending_max_grade": 10,
        "duration_minutes": 30,
    }
    assert election.closes_at is None


@pytest.mark.parametrize(
    ("rule_key", "candidates", "kwargs", "message"),
    [
        ("plurality", None, {}, "Provide candidates"),
        ("plurality", "Only one", {}, "between 2 and 25"),
        ("plurality", "Alpha, alpha", {}, "Duplicate candidate"),
        ("kapproval", "Alpha, Beta", {"k": 2}, "k must be smaller"),
        ("positional", "Alpha, Beta", {}, "needs the `points` option"),
    ],
)
def test_create_election_rejects_invalid_input_without_persisting(
    tmp_path, rule_key, candidates, kwargs, message
):
    store = Store(str(tmp_path / "elections.json"))
    with pytest.raises(voting.BallotError, match=message):
        create(
            store,
            guild_id=1,
            channel_id=2,
            creator_id=3,
            title="Invalid",
            rule_key=rule_key,
            candidates=candidates,
            **kwargs,
        )

    assert store.elections == {}
    assert store.next_id == 1
