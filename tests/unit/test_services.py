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


def test_create_election_persists_dummy_mode(tmp_path):
    store = Store(str(tmp_path / "elections.json"))

    election = create(
        store,
        guild_id=101,
        channel_id=202,
        creator_id=303,
        title="Demo",
        rule_key="plurality",
        candidates="Alpha, Beta",
        dummy=True,
    )

    assert election.dummy is True
    assert Store(store.path).get(election.id).dummy is True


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
    ("points", "message"),
    [
        (None, "needs the `points` option"),
        ("5,three,1", "whole numbers"),
        ("1,3", "non-negative and non-increasing"),
    ],
)
def test_create_open_positional_election_rejects_invalid_points(tmp_path, points, message):
    store = Store(str(tmp_path / "elections.json"))

    with pytest.raises(voting.BallotError, match=message):
        create(
            store,
            guild_id=1,
            channel_id=2,
            creator_id=3,
            title="Community choices",
            rule_key="positional",
            candidates="Alpha, Beta",
            open_submissions=True,
            points=points,
        )

    assert store.elections == {}


def test_create_open_positional_election_defers_candidate_count_check(tmp_path):
    store = Store(str(tmp_path / "elections.json"))
    election = create(
        store,
        guild_id=1,
        channel_id=2,
        creator_id=3,
        title="Community choices",
        rule_key="positional",
        candidates="Alpha, Beta",
        open_submissions=True,
        points="5,3,1",
    )

    with pytest.raises(voting.BallotError, match="More point values than candidates"):
        services.start_election(election)

    assert election.status == "submitting"


def test_create_election_can_be_created_without_starting(tmp_path):
    store = Store(str(tmp_path / "elections.db"))

    election = create(
        store,
        guild_id=1,
        channel_id=2,
        creator_id=3,
        title="Community choices",
        rule_key="plurality",
        candidates="Existing, Alternative",
        duration_minutes=30,
        manual_start=True,
    )

    assert election.status == "draft"
    assert election.closes_at is None
    assert election.starts_at is None
    assert election.options == {"duration_minutes": 30}
    assert Store(store.path).get(election.id).status == "draft"

    services.start_election(election, now=1_000)
    assert election.status == "open"
    assert election.closes_at == 2_800
    assert election.options == {}


def test_create_election_can_schedule_start_and_start_manually(tmp_path):
    store = Store(str(tmp_path / "elections.db"))
    start_at = "2030-01-02T03:04:05+00:00"

    election = create(
        store,
        guild_id=1,
        channel_id=2,
        creator_id=3,
        title="Community choices",
        rule_key="plurality",
        candidates="Existing, Alternative",
        duration_minutes=30,
        start_at=start_at,
    )

    assert election.status == "scheduled"
    assert election.starts_at == pytest.approx(1893553445)
    assert election.closes_at is None
    assert Store(store.path).get(election.id).starts_at == election.starts_at

    services.start_election(election, now=1893553445)
    assert election.status == "open"
    assert election.starts_at is None
    assert election.closes_at == 1893555245
    assert election.options == {}


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"start_at": "2030-01-02T03:04:05"}, "must include a timezone"),
        ({"start_at": "not-a-date"}, "ISO 8601"),
        ({"start_at": "2000-01-02T03:04:05+00:00"}, "must be in the future"),
        ({"manual_start": True, "start_at": "2030-01-02T03:04:05+00:00"}, "Choose either"),
    ],
)
def test_create_election_rejects_invalid_start_options(tmp_path, kwargs, message):
    store = Store(str(tmp_path / "elections.db"))
    with pytest.raises(voting.BallotError, match=message):
        create(
            store,
            guild_id=1,
            channel_id=2,
            creator_id=3,
            title="Invalid",
            rule_key="plurality",
            candidates="Alpha, Beta",
            **kwargs,
        )
    assert store.elections == {}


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


def test_close_election_draws_a_new_seed_only_when_the_poll_closes(tmp_path):
    store = Store(str(tmp_path / "elections.db"))

    async def create():
        return await services.create_election(
            store, guild_id=1, channel_id=10, creator_id=99, title="Seed", rule_key="irv",
            candidates="A, B",
        )

    first, second = asyncio.run(create()), asyncio.run(create())
    assert first.tie_break_seed is None

    services.close_election(first)
    services.close_election(second)

    assert first.status == "closed"
    assert len(first.tie_break_seed) == 32
    assert first.tie_break_seed != second.tie_break_seed
