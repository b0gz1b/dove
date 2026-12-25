"""Withdrawing a ballot, a suggestion, or oneself from unfinished polls (issue #209)."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
import services
from store import OptionSubmission, Store

FAILED = "Your ballot couldn't be withdrawn, so nothing changed. Please try again."
DONE = "Your ballot was withdrawn. You can vote again while the poll is open."


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", MagicMock())
    monkeypatch.setattr(bot, "_member_can_see", AsyncMock(return_value=True))
    monkeypatch.setattr(bot, "_send_dm", AsyncMock(return_value=True))
    # A lock stays with the event loop that waited for it, and each test has its own.
    monkeypatch.setattr(bot, "_close_locks", {})
    monkeypatch.setattr(bot, "_option_approval_locks", {})
    return store


def _poll(store, **fields):
    election = asyncio.run(
        store.create(
            guild_id=1, channel_id=10, creator_id=99, title="Poll", rule_key="plurality",
            ballot_kind="single", candidates=["Alpha", "Beta"],
        )
    )
    for name, value in fields.items():
        setattr(election, name, value)
    asyncio.run(store.save(election))
    return election


def _interaction(user_id):
    interaction = MagicMock()
    interaction.guild_id = 1
    interaction.user = SimpleNamespace(id=user_id, display_name="Nickname elsewhere", global_name=f"User {user_id}",
                                       name="user", roles=[])
    interaction.permissions = SimpleNamespace(manage_guild=False)
    member = interaction.client.get_guild.return_value.get_member.return_value
    member.display_name = f"User {user_id}"  # on the poll's server
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


def _fail(monkeypatch, store, *outcomes):
    """Make the next writes fail (True) or succeed (False). The ones after that succeed."""
    outcomes, write = list(outcomes), store._write_snapshot

    def flaky(*args):
        if outcomes and outcomes.pop(0):
            raise OSError("disk full")
        write(*args)

    monkeypatch.setattr(store, "_write_snapshot", flaky)


def _saved(store, election):
    return Store(store.path).get(election.id)


def _my_ballot(election, user_id):
    click = _interaction(user_id)
    asyncio.run(bot.MyBallotButton(election.id).callback(click))
    call = click.response.send_message.await_args
    return call.args[0], call.kwargs.get("view")


def _withdraw(view, user_id):
    click = _interaction(user_id)
    asyncio.run(view.children[0].callback(click))
    return click


def _answer(click):
    return click.edit_original_response.await_args.kwargs["content"]


def test_withdrawn_ballot_leaves_nothing_behind(store):
    election = _poll(store, ballots={"5": "Alpha", "6": "Beta"}, ballot_order=["5", "6"])
    text, view = _my_ballot(election, 5)
    assert "Alpha" in text and view.children[0].label == "Withdraw my ballot"

    assert _answer(_withdraw(view, 5)) == DONE

    saved = _saved(store, election)
    assert saved.ballots == {"6": "Beta"} and saved.ballot_order == ["6"]
    assert "5" not in str(services.member_data(store, "5")["polls"])
    assert view.is_finished()
    assert _my_ballot(election, 5) == ("You haven't voted yet.", None)
    assert asyncio.run(bot._save_ballot(_interaction(5), election, "Beta"))
    assert election.ballots["5"] == "Beta"


def test_no_button_once_voting_stopped(store):
    for fields in ({"status": "closed"}, {"closes_at": time.time() - 1}, {"status": "cancelled"}):
        election = _poll(store, ballots={"5": "Alpha"}, **fields)
        assert not isinstance(_my_ballot(election, 5)[1], bot.WithdrawBallotView)


@pytest.mark.parametrize("change", [{"status": "closed"}, {"closes_at": 1.0}])
def test_click_after_the_poll_closed_changes_nothing(store, change):
    election = _poll(store, ballots={"5": "Alpha"})
    view = _my_ballot(election, 5)[1]
    for name, value in change.items():
        setattr(election, name, value)

    click = _withdraw(view, 5)

    assert election.ballots == {"5": "Alpha"}
    assert "closed" in _answer(click)


@pytest.mark.parametrize("fails", [False, True])
def test_poll_closing_while_a_withdrawal_is_saved_waits_for_it(store, monkeypatch, fails):
    election = _poll(store, ballots={"5": "Alpha", "6": "Beta"})
    monkeypatch.setattr(bot, "_announce_results", AsyncMock())
    view = _my_ballot(election, 5)[1]
    _fail(monkeypatch, store, fails)

    async def run():
        withdrawal = asyncio.create_task(view.children[0].callback(_interaction(5)))
        await asyncio.sleep(0)
        await asyncio.gather(withdrawal, bot.close_election(MagicMock(), election))

    asyncio.run(run())
    expected = {"5": "Alpha", "6": "Beta"} if fails else {"6": "Beta"}
    saved = _saved(store, election)
    assert saved.status == "closed" and saved.ballots == expected
    assert sorted(saved.ballot_order) == sorted(expected)


def test_failed_withdrawal_keeps_the_ballot_and_can_be_retried(store, monkeypatch):
    election = _poll(store, ballots={"5": "Alpha"})
    view = _my_ballot(election, 5)[1]
    _fail(monkeypatch, store, True)

    click = _withdraw(view, 5)

    click.followup.send.assert_awaited_once_with(FAILED, ephemeral=True)
    assert election.ballots == _saved(store, election).ballots == {"5": "Alpha"}
    assert not view.is_finished()
    assert _answer(_withdraw(view, 5)) == DONE
    assert _saved(store, election).ballots == {}


def test_two_clicks_at_once_answer_once(store):
    election = _poll(store, ballots={"5": "Alpha"})
    view = _my_ballot(election, 5)[1]
    clicks = [_interaction(5), _interaction(5)]

    async def run():
        await asyncio.gather(*(view.children[0].callback(click) for click in clicks))

    asyncio.run(run())
    assert _answer(clicks[0]) == DONE
    clicks[1].edit_original_response.assert_not_awaited()


def test_second_menu_has_nothing_left_to_withdraw(store):
    election = _poll(store, ballots={"5": "Alpha"})
    first, second = _my_ballot(election, 5)[1], _my_ballot(election, 5)[1]
    _withdraw(first, 5)
    assert _answer(_withdraw(second, 5)) == "You have no ballot to withdraw."


def test_proxy_ballot_is_not_withdrawn(store):
    election = _poll(store, procurations={"5": "6"}, proxy_ballots={"6": {"5": "Beta"}})
    view = _my_ballot(election, 5)[1]

    assert _answer(_withdraw(view, 5)).startswith("Your proxy's ballot counts")
    assert election.proxy_ballots == {"6": {"5": "Beta"}}


def test_own_ballot_is_withdrawn_beside_a_proxy_ballot(store):
    election = _poll(
        store, ballots={"5": "Alpha"}, procurations={"5": "6"},
        proxy_ballots={"6": {"5": "Beta"}},
    )
    view = _my_ballot(election, 5)[1]

    assert "Your proxy's ballot still counts" in _answer(_withdraw(view, 5))
    assert election.ballots == {} and election.proxy_ballots == {"6": {"5": "Beta"}}


def test_all_own_ballots_of_a_test_poll_are_withdrawn(store):
    election = _poll(store, dummy=True, ballots={"5": ["Alpha", "Beta"]})
    view = _my_ballot(election, 5)[1]
    assert _answer(_withdraw(view, 5)) == "All the ballots you cast yourself were withdrawn."
    assert _saved(store, election).ballots == {}


# ---- suggestions -------------------------------------------------------------
def _suggestions(store, **fields):
    mine = OptionSubmission(1, "Gamma", "", "5", message_id=500)
    other = OptionSubmission(2, "Delta", "", "6")
    return _poll(
        store, status="submitting", pending_options=[mine, other],
        option_submissions=[mine, other], next_option_submission_id=3, **fields,
    )


def _message(interaction):
    message = AsyncMock()
    message.embeds = [bot.discord.Embed(title="Suggestion #1")]
    channel = interaction.client.get_channel.return_value
    channel.fetch_message = AsyncMock(return_value=message)
    return message


def _withdraw_suggestion(election, user_id, number=1):
    click = _interaction(user_id)
    message = _message(click)
    asyncio.run(bot.WithdrawSuggestionButton(election.id, number).callback(click))
    return click.followup.send.await_args.args[0], message


def test_author_withdraws_a_suggestion_and_its_message_is_updated(store):
    election = _suggestions(store)

    text, message = _withdraw_suggestion(election, 5)

    assert text == "**Gamma** withdrawn."
    saved = _saved(store, election)
    assert [item.id for item in saved.pending_options] == [2]
    assert [item.id for item in saved.option_submissions] == [2]
    edit = message.edit.await_args.kwargs
    assert edit["view"] is None
    (decision,) = edit["embed"].fields
    assert decision.value == "Withdrawn by its author"  # names nobody
    assert _withdraw_suggestion(election, 5)[0].startswith("This suggestion is no longer")


@pytest.mark.parametrize("user_id", [6, 99])
def test_only_the_author_can_withdraw_a_suggestion(store, user_id):
    election = _suggestions(store)
    text, message = _withdraw_suggestion(election, user_id)
    assert text.startswith("Only the person who made")
    assert len(election.pending_options) == 2
    message.edit.assert_not_awaited()


def test_failed_withdrawal_keeps_the_suggestion(store, monkeypatch):
    election = _suggestions(store)
    _fail(monkeypatch, store, True)

    text, message = _withdraw_suggestion(election, 5)

    assert "so nothing changed" in text
    message.edit.assert_not_awaited()
    for poll in (election, _saved(store, election)):
        assert [item.id for item in poll.pending_options] == [1, 2]
        assert [item.id for item in poll.option_submissions] == [1, 2]
        assert poll.pending_options[0].review_status is None


def test_suggestion_withdrawn_twice_at_once(store):
    election = _suggestions(store)
    clicks = [_interaction(5), _interaction(5)]
    for click in clicks:
        _message(click)

    async def run():
        button = bot.WithdrawSuggestionButton(election.id, 1)
        await asyncio.gather(*(button.callback(click) for click in clicks))

    asyncio.run(run())
    texts = sorted(click.followup.send.await_args.args[0] for click in clicks)
    assert texts[0] == "**Gamma** withdrawn." and texts[1].startswith("This suggestion is no")


# ---- /privacy erase ----------------------------------------------------------
def _erase(user_id):
    interaction = _interaction(user_id)
    asyncio.run(bot.privacy_erase.callback(interaction))
    call = interaction.response.send_message.await_args
    return call.args[0], call.kwargs["view"]


def _click(view, button, user_id=5):
    click = _interaction(user_id)
    _message(click)
    asyncio.run(view.children[button].callback(click))
    return click.edit_original_response.await_args.kwargs["content"]


def _open_poll(store, **fields):
    """User 5 has their own ballot, a proxy given to 6 and one received from 7."""
    values = dict(
        ballots={"5": "Alpha", "8": "Beta"},
        procurations={"5": "6", "7": "5"},
        proxy_ballots={"6": {"5": "Beta"}, "5": {"7": "Alpha"}},
        proxy_revocations={"8": 1},
        proxy_declines={"5": ["9"]},
    )
    return _poll(store, **(values | fields))


def _state(election):
    return (
        dict(election.ballots), dict(election.procurations),
        {holder: dict(cast) for holder, cast in election.proxy_ballots.items()},
        dict(election.proxy_revocations),
    )


def test_erase_leaves_unfinished_polls_unless_asked(store):
    election = _open_poll(store)
    before = _state(election)
    text, view = _erase(5)
    assert [item.label for item in view.children] == ["Erase my data", "Erase and withdraw"]
    assert "waiting suggestion: 1." in text

    _click(view, 0)

    assert _state(election) == before


def test_no_second_choice_without_unfinished_polls(store):
    _poll(store, status="closed", ballots={"5": "Alpha"})
    _poll(store, ballots={"5": "Alpha"}, closes_at=time.time() - 1)  # no longer takes votes
    _poll(store, ballots={"8": "Alpha"})
    _, view = _erase(5)
    assert [item.label for item in view.children] == ["Erase my data"]


def test_erase_and_withdraw(store):
    election = _open_poll(store)
    suggestions = _suggestions(store)
    closed = _poll(store, status="closed", ballots={"5": "Alpha"})

    text = _click(_erase(5)[1], 1)

    assert "from 1 finished poll" in text and "from 2 polls that aren't finished" in text
    saved = _saved(store, election)
    assert _state(saved) == ({"8": "Beta"}, {}, {}, {"8": 1, "5": 1})
    assert saved.proxy_declines == {"5": ["9"]}
    assert [item.user_id for item in _saved(store, suggestions).pending_options] == ["6"]
    assert "5" not in _saved(store, closed).ballots
    told = {call.args[2]: call.args[3] for call in bot._send_dm.await_args_list}
    assert all("User 5" in text for text in told.values())  # the name on the poll's server
    assert "took back their proxy" in told["6"] and "declined your proxy" in told["7"]
    assert len(told) == 2


def test_erase_and_withdraw_says_who_could_not_be_told(store):
    _open_poll(store)
    bot._send_dm.return_value = False
    assert "<@6>, <@7> could not be told" in _click(_erase(5)[1], 1)


def test_failed_withdrawal_by_erase_changes_nothing(store, monkeypatch):
    election = _open_poll(store)
    suggestions = _suggestions(store)
    before = _state(election)
    view = _erase(5)[1]
    _fail(monkeypatch, store, True)

    text = _click(view, 1)

    assert "couldn't be withdrawn" in text
    assert _state(election) == _state(_saved(store, election)) == before
    assert [item.id for item in suggestions.pending_options] == [1, 2]
    assert [item.id for item in _saved(store, suggestions).pending_options] == [1, 2]
    bot._send_dm.assert_not_awaited()


def test_a_poll_past_its_time_but_not_closed_is_mentioned(store):
    election = _open_poll(store)
    view = _erase(5)[1]
    election.closes_at = time.time() - 1
    assert "closing right now" in _click(view, 0)
    assert "closing right now" in _click(_erase(5)[1], 0)
    election.status = "closed"
    assert "closing right now" not in _click(_erase(5)[1], 0)


def test_a_poll_that_closes_during_the_withdrawal_is_erased(store, monkeypatch):
    closing = _open_poll(store)
    _open_poll(store)
    view = _erase(5)[1]
    settled = bot._saves_settled

    async def close_meanwhile():
        closing.status = "closed"
        await settled()

    monkeypatch.setattr(bot, "_saves_settled", close_meanwhile)
    _click(view, 1)
    assert "5" not in closing.ballots and len(closing.ballots) == 2


def test_a_suggestion_withdrawn_meanwhile_does_not_stop_a_bulk_rejection(store, monkeypatch):
    election = _suggestions(store)
    review = bot._apply_option_review

    async def withdrawn_first(interaction, e, number, *, accept):
        if number == 1:
            services.withdraw_suggestion(e, "5", 1)
        return await review(interaction, e, number, accept=accept)

    monkeypatch.setattr(bot, "_apply_option_review", withdrawn_first)
    manager = _interaction(99)
    _message(manager)
    asyncio.run(bot.reject_option.callback(manager, election.id, everything=True))
    assert not election.pending_options
    assert "**Delta** rejected" in manager.followup.send.await_args.args[0]


def test_an_expired_answer_keeps_the_ballot_shown(store):
    election = _poll(store, ballots={"5": "Alpha"})
    assert bot.WithdrawBallotView(election).expire() == {"view": None}


def test_erase_and_withdraw_twice_at_once(store):
    election = _open_poll(store)
    view = _erase(5)[1]

    async def run():
        await asyncio.gather(*(view.children[1].callback(_interaction(5)) for _ in range(2)))

    asyncio.run(run())
    assert election.proxy_revocations == {"8": 1, "5": 1}
    assert election.ballots == {"8": "Beta"} and bot._send_dm.await_count == 2


def test_poll_closed_before_the_confirmation_is_not_withdrawn_from(store):
    election = _open_poll(store)
    view = _erase(5)[1]
    election.status = "closed"

    _click(view, 1)

    # Erasure renames them there: the ballots still count.
    assert len(election.ballots) == 2 and len(election.procurations) == 2
    assert "5" not in election.ballots
