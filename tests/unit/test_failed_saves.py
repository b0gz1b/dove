"""What happens when the database can't be written, for instance because the disk is full."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
from store import OptionSubmission, Store


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", MagicMock())
    return store


def _poll(store, **fields):
    election = asyncio.run(
        store.create(
            guild_id=1,
            channel_id=10,
            creator_id=99,
            title="Poll",
            rule_key="plurality",
            ballot_kind="single",
            candidates=["Alpha", "Beta"],
        )
    )
    for name, value in fields.items():
        setattr(election, name, value)
    asyncio.run(store.save(election))
    return election


def _interaction(user_id):
    interaction = MagicMock()
    interaction.guild_id = 1
    interaction.user = SimpleNamespace(id=user_id, display_name=f"User {user_id}", roles=[])
    interaction.permissions = SimpleNamespace(manage_guild=False)
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    channel = interaction.client.get_channel.return_value
    channel.fetch_message = AsyncMock(return_value=AsyncMock())
    channel.get_partial_message.return_value = AsyncMock()
    return interaction


def _fail(monkeypatch, store, *outcomes):
    """Make the next writes fail (True) or succeed (False). The ones after that succeed."""
    outcomes, write = list(outcomes), store._write_snapshot

    def flaky(*args):
        if outcomes and outcomes.pop(0):
            raise OSError("disk full")
        write(*args)

    monkeypatch.setattr(store, "_write_snapshot", flaky)


def _loop():
    asyncio.run(bot.BallotBot.auto_close.coro(MagicMock()))


def _saved(store, election):
    return Store(store.path).get(election.id)


@pytest.mark.parametrize("before", [{}, {"5": "Alpha"}])
def test_ballot_that_cannot_be_saved_does_not_count(store, monkeypatch, before):
    election = _poll(store, ballots=before)
    _fail(monkeypatch, store, True)
    interaction = _interaction(5)

    assert not asyncio.run(bot._save_ballot(interaction, election, "Beta"))
    assert "couldn't be saved" in interaction.response.send_message.await_args.args[0]
    assert election.ballots == before
    _loop()
    assert _saved(store, election).ballots == before

    assert asyncio.run(bot._save_ballot(_interaction(5), election, "Beta"))
    assert _saved(store, election).ballots == {"5": "Beta"}


@pytest.mark.parametrize("before", [{}, {"5": {"6": "Alpha"}}])
def test_proxy_ballot_that_cannot_be_saved_does_not_count(store, monkeypatch, before):
    election = _poll(store, procurations={"6": "5"}, proxy_ballots=before)
    monkeypatch.setattr(bot, "_proxy_giver_refusal", AsyncMock(return_value=None))
    _fail(monkeypatch, store, True)

    assert not asyncio.run(bot._save_ballot(_interaction(5), election, "Beta", "6"))
    _loop()
    assert election.proxy_ballots == _saved(store, election).proxy_ballots == before


def test_test_poll_only_loses_the_ballot_that_failed(store, monkeypatch):
    election = _poll(store, dummy=True, ballots={"5": ["Alpha"]})
    _fail(monkeypatch, store, True)
    assert not asyncio.run(bot._save_ballot(_interaction(5), election, "Beta"))
    assert election.ballots == {"5": ["Alpha"]}


@pytest.mark.parametrize(
    "outcomes, results, ballots",
    [
        ((True, False), [False, True], {"5": "Beta"}),
        ((True, True), [False, False], {}),
    ],
)
def test_undoing_a_ballot_leaves_the_next_one_of_the_same_voter(
    store, monkeypatch, outcomes, results, ballots
):
    election = _poll(store)
    _fail(monkeypatch, store, *outcomes)

    async def vote_twice():
        return await asyncio.gather(
            *(bot._save_ballot(_interaction(5), election, "Beta") for _ in range(2))
        )

    assert asyncio.run(vote_twice()) == results
    _loop()
    assert election.ballots == _saved(store, election).ballots == ballots


def _confirm(command, *args):
    interaction = _interaction(99)
    asyncio.run(command.callback(interaction, *args))
    view = interaction.response.send_message.await_args.kwargs["view"]
    click = _interaction(99)
    asyncio.run(view.children[0].callback(click))
    return click.edit_original_response.await_args.kwargs["content"]


def test_poll_goes_on_when_cancelling_cannot_be_saved(store, monkeypatch):
    suggestion = OptionSubmission(1, "Gamma", "", "7")
    election = _poll(store, status="submitting", pending_options=[suggestion])
    monkeypatch.setattr(bot, "_get", AsyncMock(return_value=election))
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())
    _fail(monkeypatch, store, True)

    assert "couldn't be cancelled" in _confirm(bot.cancel, election.id)
    assert (election.status, election.closed_at) == ("submitting", None)
    assert election.pending_options == [suggestion] and suggestion.review_status is None
    bot._refresh_poll_message.assert_not_awaited()

    assert _confirm(bot.cancel, election.id) == "Poll cancelled."
    assert _saved(store, election).status == "cancelled"


def test_poll_stays_cancelled_when_only_the_cleanup_cannot_be_saved(store, monkeypatch):
    election = _poll(store, proposal_message_ids=[1])
    monkeypatch.setattr(bot, "_get", AsyncMock(return_value=election))
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())
    _fail(monkeypatch, store, False, True)

    assert _confirm(bot.cancel, election.id) == "Poll cancelled."
    _loop()
    saved = _saved(store, election)
    assert (saved.status, saved.proposal_message_ids) == ("cancelled", [])


@pytest.mark.parametrize("again", ["loop", "command"])
def test_erasure_is_saved_later_when_it_cannot_be_saved_now(store, monkeypatch, again):
    election = _poll(store, status="closed", ballots={"99": "Alpha"})
    _fail(monkeypatch, store, True)

    assert "isn't saved yet" in _confirm(bot.privacy_erase)
    assert "99" not in election.ballots and "99" in _saved(store, election).ballots
    if again == "loop":
        _loop()
    else:
        assert "no longer contain" in _confirm(bot.privacy_erase)
    saved = _saved(store, election)
    assert "99" not in saved.ballots and len(saved.ballots) == 1


def test_erasure_says_so_each_time_it_cannot_be_saved(store, monkeypatch):
    _poll(store, status="closed", ballots={"99": "Alpha"})
    _fail(monkeypatch, store, True, True)
    assert "isn't saved yet" in _confirm(bot.privacy_erase)
    assert "isn't saved yet" in _confirm(bot.privacy_erase)


@pytest.mark.parametrize("change", ["cancel", "close"])
def test_erasure_waits_for_a_change_that_may_be_undone(store, monkeypatch, change):
    election = _poll(store, ballots={"5": "Alpha"})
    _fail(monkeypatch, store, True)
    fail, may_fail = store._write_snapshot, threading.Event()

    def held(*args):  # or the save could already have failed when this test looks at the poll
        may_fail.wait(5)
        fail(*args)

    monkeypatch.setattr(store, "_write_snapshot", held)

    async def run():
        action = getattr(bot, f"{change}_election")(MagicMock(), election)
        pending = asyncio.create_task(action)
        await asyncio.sleep(0)
        assert not election.is_open
        may_fail.set()
        interaction = _interaction(5)
        await bot.privacy_erase.callback(interaction)
        view = interaction.response.send_message.await_args.kwargs["view"]
        await asyncio.gather(
            pending, view.children[0].callback(_interaction(5)), return_exceptions=True
        )

    asyncio.run(run())
    assert election.is_open and election.ballots == {"5": "Alpha"}


def test_failed_cancellation_replaces_a_refresh_in_progress(store, monkeypatch):
    election = _poll(store)
    refresh = MagicMock()
    monkeypatch.setattr(bot, "_cancel_refresh", AsyncMock(side_effect=refresh.cancelled))
    monkeypatch.setattr(bot, "schedule_refresh", refresh.scheduled)
    _fail(monkeypatch, store, True)
    assert not asyncio.run(bot.cancel_election(MagicMock(), election))
    assert [call[0] for call in refresh.mock_calls] == ["cancelled", "scheduled"]


def test_ballot_already_written_by_another_save_is_not_refused(store, monkeypatch):
    election = _poll(store)

    async def vote_during_another_save():
        # The second save takes both ballots, so the third one has nothing left to write.
        first = asyncio.create_task(store.save())
        votes = [
            asyncio.create_task(bot._save_ballot(_interaction(voter), election, "Beta"))
            for voter in (5, 6)
        ]
        return await asyncio.gather(first, *votes)

    election.title = "Changed"
    _fail(monkeypatch, store, False, False, True)
    assert asyncio.run(vote_during_another_save())[1:] == [True, True]
    assert _saved(store, election).ballots == {"5": "Beta", "6": "Beta"}


def test_setting_that_cannot_be_saved_is_saved_later(store, monkeypatch):
    _fail(monkeypatch, store, True)
    with pytest.raises(OSError):
        asyncio.run(store.set_guild_setting(1, "language", "fr"))
    _loop()
    assert Store(store.path).guild_setting(1, "language") == "fr"
