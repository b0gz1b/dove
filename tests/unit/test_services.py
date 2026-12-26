import asyncio
import hashlib
import json

import pytest

import i18n
import services
import voting
from store import Election, OptionSubmission, Store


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
        (None, "needs `points`"),
        ("5,three,1", "whole numbers"),
        ("1,3", "can't be negative"),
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

    with pytest.raises(voting.BallotError, match="more point values than options"):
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
    assert election.options == {"planned_duration": 30}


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
    assert election.options == {"planned_duration": 30}


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"start_at": "2030-01-02T03:04:05"}, "Add a timezone"),
        ({"start_at": "not-a-date"}, "Write the start time"),
        ({"start_at": "2000-01-02T03:04:05+00:00"}, "must be in the future"),
        ({"manual_start": True, "start_at": "2030-01-02T03:04:05+00:00"}, "not both"),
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
        ("plurality", None, {}, "List the options"),
        ("plurality", "Only one", {}, "between 2 and 25"),
        ("plurality", "Alpha, alpha", {}, "is listed twice"),
        ("kapproval", "Alpha, Beta", {"k": 2}, "must be smaller"),
        ("positional", "Alpha, Beta", {}, "needs `points`"),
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


def test_seed_is_drawn_when_voting_opens_and_kept_at_closing(tmp_path):
    store = Store(str(tmp_path / "elections.db"))

    async def create():
        return await services.create_election(
            store, guild_id=1, channel_id=10, creator_id=99, title="Seed", rule_key="irv",
            candidates="A, B",
        )

    first, second = asyncio.run(create()), asyncio.run(create())
    seed, fingerprint = first.tie_break_seed, services.seed_fingerprint(first)
    assert fingerprint == hashlib.sha256(seed.encode()).hexdigest()

    services.close_election(first)
    assert first.tie_break_seed == seed
    services.undo_close(first)
    services.close_election(first)

    assert first.status == "closed" and first.tie_break_seed == seed
    assert services.seed_fingerprint(first) == fingerprint
    assert len(first.tie_break_seed) == len("opening-") + 32
    assert first.tie_break_seed != second.tie_break_seed


def _poll(**kwargs):
    defaults = {
        "id": 1,
        "guild_id": 1,
        "channel_id": 10,
        "creator_id": 99,
        "title": "Proxy test",
        "rule_key": "plurality",
        "ballot_kind": "single",
        "candidates": ["Alpha", "Beta"],
    }
    return Election(**{**defaults, **kwargs})


@pytest.mark.parametrize(
    ("holder", "kwargs", "message"),
    [
        ("100", {}, "You can't give your proxy to yourself."),
        ("200", {"is_member": False}, "That person isn't on this server."),
        ("200", {"is_bot": True}, "You can't give your proxy to a bot."),
        ("300", {}, "This person's proxy already leads back to you."),
    ],
)
def test_give_proxy_rejects_invalid_holders(holder, kwargs, message):
    poll = _poll(procurations={"300": "400", "400": "100"})

    with pytest.raises(voting.BallotError) as error:
        services.give_proxy(poll, "100", holder, **kwargs)

    assert str(error.value) == message
    assert poll.procurations == {"300": "400", "400": "100"}
    assert i18n.ballot_error(error.value, "fr") == i18n._FR[message]


def test_give_proxy_to_someone_else_drops_the_previous_holders_ballot():
    poll = _poll(
        procurations={"100": "200", "300": "200"},
        proxy_ballots={"200": {"100": "Alpha", "300": "Beta"}},
    )

    assert services.give_proxy(poll, "100", "400", max_revocations=2) == "200"
    assert poll.procurations == {"100": "400", "300": "200"}
    assert poll.proxy_ballots == {"200": {"300": "Beta"}}


def test_revoke_proxy_returns_the_holder_and_drops_their_ballot():
    poll = _poll(procurations={"100": "200"}, proxy_ballots={"200": {"100": "Alpha"}})

    assert services.revoke_proxy(poll, "100") == "200"
    assert poll.procurations == {}
    assert poll.proxy_ballots == {}
    with pytest.raises(voting.BallotError, match="You haven't given anyone your proxy."):
        services.revoke_proxy(poll, "100")


def test_proxies_cannot_change_once_the_poll_is_closed():
    poll = _poll(status="closed", procurations={"100": "200"})

    with pytest.raises(voting.BallotError, match="This poll is closed.") as error:
        services.give_proxy(poll, "100", "300")
    with pytest.raises(voting.BallotError, match="This poll is closed."):
        services.revoke_proxy(poll, "100")

    assert poll.procurations == {"100": "200"}
    assert i18n.ballot_error(error.value, "fr") == "Ce sondage est clôturé."


def test_giving_the_same_proxy_again_keeps_the_ballot_already_cast():
    poll = _poll(procurations={"100": "200"}, proxy_ballots={"200": {"100": "Alpha"}})

    with pytest.raises(voting.BallotError, match="This person already has your proxy.") as error:
        services.give_proxy(poll, "100", "200")

    assert poll.proxy_ballots == {"200": {"100": "Alpha"}}
    assert i18n.ballot_error(error.value, "fr") == "Cette personne a déjà votre procuration."


@pytest.mark.parametrize("status", ["submitting", "nominating", "draft", "scheduled"])
def test_proxies_given_before_voting_carry_over_when_it_starts(tmp_path, status):
    path = str(tmp_path / "elections.json")
    store = Store(path)
    poll = _poll(status=status)
    store.elections[poll.id] = poll

    services.give_proxy(poll, "100", "200")
    services.give_proxy(poll, "300", "400")
    services.revoke_proxy(poll, "300")
    services.start_election(poll)
    asyncio.run(store.save())

    reopened = Store(path).get(poll.id)
    assert reopened.is_open
    assert reopened.procurations == {"100": "200"}


def test_proxies_cannot_change_in_a_cancelled_poll():
    poll = _poll(status="cancelled")

    with pytest.raises(voting.BallotError, match="This poll was cancelled.") as error:
        services.give_proxy(poll, "100", "200")

    assert i18n.ballot_error(error.value, "fr") == "Ce sondage a été annulé."


def test_one_person_holds_one_proxy_by_default(tmp_path):
    poll = _poll()
    services.give_proxy(poll, "100", "200")

    message = "This person already holds the maximum number of proxies for this poll."
    with pytest.raises(voting.BallotError, match=message) as error:
        services.give_proxy(poll, "300", "200")

    assert poll.procurations == {"100": "200"}
    assert i18n.ballot_error(error.value, "fr") == i18n._FR[message]
    services.give_proxy(poll, "300", "200", max_received=2)
    assert poll.procurations == {"100": "200", "300": "200"}


def test_proxy_cannot_be_given_again_after_the_last_revocation(tmp_path):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    poll = _poll()
    store.elections[poll.id] = poll
    services.give_proxy(poll, "100", "200")
    services.revoke_proxy(poll, "100")
    asyncio.run(store.save())

    poll = Store(path).get(poll.id)
    message = "You can no longer give a proxy in this poll, because you already revoked yours."
    with pytest.raises(voting.BallotError, match=message) as error:
        services.give_proxy(poll, "100", "300")
    assert poll.procurations == {}
    assert i18n.ballot_error(error.value, "fr") == i18n._FR[message]

    services.give_proxy(poll, "100", "300", max_revocations=2)
    services.revoke_proxy(poll, "100")
    with pytest.raises(voting.BallotError, match=message):
        services.give_proxy(poll, "100", "300", max_revocations=2)
    # Another voter is not affected.
    services.give_proxy(poll, "101", "300")


def test_changing_the_holder_counts_as_a_revocation():
    poll = _poll()
    services.give_proxy(poll, "100", "200")

    message = "You can't change who holds your proxy in this poll. You can only revoke it."
    with pytest.raises(voting.BallotError, match=message) as error:
        services.give_proxy(poll, "100", "300")
    assert poll.procurations == {"100": "200"}
    assert i18n.ballot_error(error.value, "fr") == i18n._FR[message]

    services.give_proxy(poll, "100", "300", max_revocations=2)
    with pytest.raises(voting.BallotError, match=message):
        services.give_proxy(poll, "100", "200", max_revocations=2)
    assert services.revoke_proxy(poll, "100") == "300"


def test_proxies_above_the_limit_stay_and_can_be_revoked():
    poll = _poll(procurations={"100": "200", "101": "200"})

    with pytest.raises(voting.BallotError):
        services.give_proxy(poll, "102", "200")
    assert services.revoke_proxy(poll, "101") == "200"
    assert poll.procurations == {"100": "200"}


def test_suggestions_are_limited_per_member_but_not_for_managers():
    election = _poll(status="submitting", max_suggestions=2)
    for name in ("One", "Two"):
        services.suggest_option(election, "201", name)
    with pytest.raises(voting.BallotError, match="maximum number of suggestions"):
        services.suggest_option(election, "201", "Three")
    services.suggest_option(election, "202", "Three")
    services.suggest_option(election, "201", "Four", is_manager=True)

    rejected = election.pending_options.pop(0)
    rejected.review_status = "rejected"
    with pytest.raises(voting.BallotError, match="already rejected"):
        services.suggest_option(election, "203", "one")
    assert services.suggest_option(election, "203", "one", is_manager=True).name == "one"
    election.pending_options.pop(0)
    services.suggest_option(election, "201", "Five")


def test_editing_a_poll_before_and_after_voting_opens(monkeypatch):
    now = 1_000_000.0
    monkeypatch.setattr(services.time, "time", lambda: now)
    draft = _poll(status="draft", options={"duration_minutes": 60})
    services.edit_election(draft, title="New", duration_minutes=90, reminder_minutes=30)
    services.edit_election(draft, start_at="2099-01-01T00:00+00:00")
    assert (draft.title, draft.status, draft.reminder_minutes) == ("New", "scheduled", 30)
    services.start_election(draft, now=now)
    assert draft.closes_at == now + 90 * 60

    services.edit_election(draft, duration_minutes=45)
    assert draft.closes_at == now + 45 * 60
    for change in ({"title": "Late"}, {"start_at": "2099-01-01T00:00+00:00"}):
        with pytest.raises(voting.BallotError, match="Once voting is open"):
            services.edit_election(draft, **change)
    with pytest.raises(voting.BallotError, match="reminder must come"):
        services.edit_election(draft, duration_minutes=20)
    assert draft.closes_at == now + 45 * 60
    services.edit_election(draft, duration_minutes=0)
    assert (draft.closes_at, draft.reminder_minutes) == (None, None)

    draft.status = "closed"
    with pytest.raises(voting.BallotError, match="closed"):
        services.edit_election(draft, duration_minutes=5)
    with pytest.raises(voting.BallotError, match="collects options"):
        services.edit_election(_poll(status="submitting"), start_at="2099-01-01T00:00+00:00")


def test_reminder_is_due_once_per_closing_time():
    poll = _poll(closes_at=6000.0, reminder_minutes=10)
    assert not services.reminder_is_due(poll, 5399)
    assert services.reminder_is_due(poll, 5400)
    assert not services.reminder_is_due(poll, 6000)
    poll.reminded_for = 6000.0
    assert not services.reminder_is_due(poll, 5500)
    poll.closes_at = 9000.0
    assert services.reminder_is_due(poll, 8500)


DAY = 86400


def test_polls_expire_only_once_finished_and_past_the_retention_period(tmp_path, monkeypatch):
    now = 1_000_000_000.0
    monkeypatch.setattr(services.time, "time", lambda: now)
    store = Store(str(tmp_path / "db"))
    store.elections = {
        poll.id: poll
        for poll in (
            _poll(id=1, status="closed", closed_at=now - 11 * DAY),
            _poll(id=2, status="closed", closed_at=now - 9 * DAY),
            _poll(id=3, status="cancelled", closed_at=now - 11 * DAY),
            _poll(id=4, status="open", created_at=now - 99 * DAY),
            _poll(id=5, status="closed", closed_at=now - 11 * DAY, pending_results_page=0),
            _poll(id=6, status="closed", created_at=now - 99 * DAY),  # closed by an old version
            _poll(id=7, status="closed", closed_at=now - 99 * DAY, guild_id=2),
        )
    }

    def expired(at=now):
        return [poll.id for poll in services.expired_elections(store, at)]

    assert expired() == []
    asyncio.run(services.set_retention(store, 1, 10))
    assert expired() == [1, 3]
    assert expired(now + 10.5 * DAY) == [1, 2, 3, 6]
    asyncio.run(services.set_retention(store, 1, 0))
    assert expired(now + 999 * DAY) == []


def test_polls_of_a_server_that_removed_the_bot_expire_after_a_grace_period(tmp_path):
    store = Store(str(tmp_path / "db"))
    store.elections = {1: _poll(id=1, guild_id=1), 2: _poll(id=2, guild_id=2)}
    services.note_present_guilds(store, {1}, 1000.0)
    services.note_guild(store, 2, 5000.0)  # keeps the first date

    def expired(at, present=frozenset({1})):
        left = services.guilds_left_for_good(store, at, present)
        return [poll.id for poll in services.expired_elections(store, at, left_guilds=left)]

    assert expired(1000 + 30 * DAY) == []
    late = 1001 + 30 * DAY
    assert expired(late) == [2]
    assert services.expired_elections(store, late) == []  # the caller must say who left
    assert expired(late, {1, 2}) == expired(late) == []  # it was there after all


def _poll_involving(user_id, **kwargs):
    return _poll(
        creator_id=int(user_id),
        ballots={user_id: ["Alpha", "Beta"], "8": ["Beta"]},
        ballot_order=["8", f'["effective-ballot", "{user_id}", 1]',
                      f'["effective-ballot", "{user_id}", 0]', "9"],
        dummy=True,
        procurations={"9": user_id},
        proxy_ballots={user_id: {"9": ["Alpha"]}},
        proxy_revocations={user_id: 1},
        proxy_declines={user_id: ["8"], "8": [user_id]},
        option_submitters={"Alpha": user_id, "Beta": "8"},
        option_submissions=[
            OptionSubmission(1, "Alpha", "", user_id, "8", "approved"),
            OptionSubmission(2, "Beta", "", "8", user_id, "approved"),
        ],
        **kwargs,
    )


def test_erasing_a_member_keeps_the_result_but_not_their_identity(tmp_path):
    path = str(tmp_path / "db")
    store = Store(path)
    finished = _poll_involving("7777", id=1, status="closed")
    running = _poll_involving("7777", id=2, status="open")
    store.elections = {1: finished, 2: running}
    for poll in (finished, running):
        poll.ballots = dict(poll.ballots)  # so that they are saved
    asyncio.run(store.save())

    changed = services.erase_member(store, "7777")
    assert len(finished._dirty_ballots) == 2  # other ballots aren't written again
    asyncio.run(store.save(*changed))

    assert [poll.id for poll in changed] == [1]
    assert services.erase_member(store, "7777") == []
    saved = Store(path).get(1)
    assert "7777" not in repr(saved)
    assert "7777" in repr(Store(path).get(2))
    (alias,) = saved.proxy_ballots
    assert saved.ballots == {alias: ["Alpha", "Beta"], "8": ["Beta"]}
    assert saved.procurations == {"9": alias}
    assert saved.ballot_order == [
        "8", f'["effective-ballot", "{alias}", 1]', f'["effective-ballot", "{alias}", 0]', "9",
    ]


def test_member_data_holds_their_data_and_nobody_elses(tmp_path):
    store = Store(str(tmp_path / "db"))
    store.elections = {1: _poll_involving("7777", id=1), 2: _poll(id=2, ballots={"8": "Beta"})}

    data = services.member_data(store, "7777")

    (poll,) = data["polls"]
    assert poll["ballot"] == ["Alpha", "Beta"]
    assert poll["suggestions"] == [
        {"option": "Alpha", "description": "", "status": "approved"}
    ]
    assert (poll["proxies_received"], poll["created_this_poll"]) == (1, True)
    assert '"8"' not in json.dumps(data) and '"9"' not in json.dumps(data)
    assert services.member_data(store, "12")["polls"] == []


def test_member_data_leaves_out_the_title_for_someone_who_only_received_proxies(tmp_path):
    store = Store(str(tmp_path / "db"))
    store.elections = {
        1: _poll(id=1, title="Secret", procurations={"8": "7"}, proxy_declines={"7": ["9"]}),
        2: _poll(id=2, title="Cast", procurations={"8": "7"}, proxy_ballots={"7": {"8": "Beta"}}),
        3: _poll(id=3, title="Voted", procurations={"8": "7"}, ballots={"7": "Alpha"}),
        4: _poll(id=4, title="Given", procurations={"7": "8"}),
    }

    first, *others = services.member_data(store, "7")["polls"]

    assert first == {
        "server_id": str(store.elections[1].guild_id),
        "poll": 1,
        "status": store.elections[1].status,
        "proxies_received": 1,
        "proxies_declined": 1,
    }
    assert [poll["title"] for poll in others] == ["Cast", "Voted", "Given"]


def test_changing_a_sent_reminder_schedules_a_new_one():
    poll = _poll(closes_at=services.time.time() + 1800, reminder_minutes=25)
    poll.reminded_for = poll.closes_at
    services.edit_election(poll, reminder_minutes=10)
    assert services.reminder_is_due(poll, poll.closes_at - 300)


def test_cancelling_a_poll_settles_its_pending_suggestions():
    waiting = OptionSubmission(1, "Alpha", "", "7")
    poll = _poll(status="submitting", option_submissions=[waiting], pending_options=[waiting])
    services.cancel_election(poll)
    assert (waiting.review_status, poll.pending_options) == ("cancelled", [])
