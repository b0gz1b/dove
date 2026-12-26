"""A closed poll keeps **My ballot**, which gives the ballot's number (issue #216)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
import services
import voting
from store import Store

NONE = "No ballot in this poll is recorded as yours."


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", MagicMock())
    monkeypatch.setattr(bot, "_close_locks", {})
    return store


def _poll(store, **fields):
    election = asyncio.run(
        store.create(
            guild_id=1, channel_id=10, creator_id=99, title="Poll", rule_key="plurality",
            ballot_kind="single", candidates=[f"Option {i}" for i in range(12)],
        )
    )
    for name, value in ({"status": "closed"} | fields).items():
        setattr(election, name, value)
    asyncio.run(store.save(election))
    return election


def _interaction(user_id):
    interaction = MagicMock()
    interaction.guild_id = 1
    interaction.user = SimpleNamespace(id=user_id, display_name=f"User {user_id}", roles=[])
    interaction.response.send_message = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


def _my_ballot(election, user_id):
    click = _interaction(user_id)
    asyncio.run(bot.MyBallotButton(election.id).callback(click))
    calls = [click.response.send_message.await_args, *click.followup.send.await_args_list]
    assert all(call.kwargs["ephemeral"] for call in calls)
    return "\n".join(call.args[0] for call in calls)


def _export(election, identified=True):
    outcome = voting.Outcome([], [], {}, [])
    return bot.export_data(election, outcome, identified=identified)["ballots"]


def _published(election):
    """Return the lines of `/election ballots`."""
    interaction = _interaction(99)
    interaction.channel_id = 10
    interaction.permissions = SimpleNamespace(manage_guild=True)
    bot._get, get = AsyncMock(return_value=election), bot._get
    try:
        asyncio.run(bot.ballots.callback(interaction, election.id))
    finally:
        bot._get = get
    calls = [interaction.response.send_message.await_args, *interaction.followup.send.await_args_list]
    return "\n".join(call.args[0] for call in calls).split("\n")


def _ten():
    return {str(voter): f"Option {voter}" for voter in range(10)}


@pytest.mark.parametrize("public", [False, True])
@pytest.mark.parametrize("saved_order", [False, True])
def test_number_is_that_of_the_published_list_and_export(store, public, saved_order):
    election = _poll(store, ballots=_ten(), public_ballots=public)
    if saved_order:
        bot._ensure_ballot_order(election)

    answers = {voter: _my_ballot(election, int(voter)) for voter in _ten()}

    exported = _export(election)
    published = _published(election)
    for voter, choice in _ten().items():
        number = [row["voter_id"] for row in exported].index(voter) + 1
        assert answers[voter].startswith(
            f"Your ballot is number {number} in the published list: Vote: **{choice}**\n"
        )
        assert f"**Ballot {number}**: Vote: **{choice}**" in published
    assert "doesn't prove that the bot is honest" in answers["0"]


def test_order_drawn_on_request_survives_a_restart(store):
    election = _poll(store, ballots=_ten())
    first = _my_ballot(election, 3)

    restarted = Store(store.path)
    assert restarted.get(election.id).ballot_order == election.ballot_order
    bot.store = restarted
    assert _my_ballot(restarted.get(election.id), 3) == first


def test_proxy_ballot(store):
    election = _poll(
        store, ballots={"5": "Option 1", "8": "Option 2"}, procurations={"5": "6"},
        proxy_ballots={"6": {"5": "Option 3"}}, ballot_order=["8", "5"],
    )
    assert _my_ballot(election, 5).startswith(
        "Cast by your proxy: number 2 in the published list: Vote: **Option 3**"
    )
    # The holder is not told the number of the ballot they cast for someone else.
    assert _my_ballot(election, 6).startswith(NONE)


def test_own_ballot_counting_for_a_giver(store):
    election = _poll(store, ballots={"5": "Option 1"}, procurations={"5": "6"})
    assert _my_ballot(election, 5).startswith("Your ballot is number 1 ")


def test_test_poll_lists_each_ballot(store):
    election = _poll(store, dummy=True, ballots={"5": ["Option 1", "Option 2"], "8": ["Option 3"]})

    text = _my_ballot(election, 5)

    exported = _export(election)
    mine = [(n, row) for n, row in enumerate(exported, 1) if row["voter_id"] == "5"]
    assert f"numbers {mine[0][0]}, {mine[1][0]} in the published list" in text
    for number, row in mine:
        assert f"**Ballot {number}**: Vote: **{row['ballot']}**" in text
    assert "Option 3" not in text


def test_after_erasure_the_ballot_is_no_longer_known(store):
    election = _poll(store, ballots=_ten())
    bot._ensure_ballot_order(election)
    others = {voter: _my_ballot(election, int(voter)) for voter in _ten() if voter != "3"}
    before = _export(election, identified=False)

    services.erase_member(store, "3")

    assert _my_ballot(election, 3).startswith(NONE)
    assert _export(election, identified=False) == before
    assert others == {voter: _my_ballot(election, int(voter)) for voter in others}


def test_no_number_that_is_not_saved(store, monkeypatch):
    election = _poll(store, ballots=_ten())
    write = store._write_snapshot
    monkeypatch.setattr(store, "_write_snapshot", MagicMock(side_effect=OSError("disk full")))
    assert _my_ballot(election, 3).startswith("Your ballot's number couldn't be saved")
    assert _my_ballot(election, 3).startswith("Your ballot's number couldn't be saved")

    monkeypatch.setattr(store, "_write_snapshot", write)
    assert _my_ballot(election, 3).startswith("Your ballot is number")
    assert Store(store.path).get(election.id).ballot_order == election.ballot_order


def test_two_clicks_at_once_give_the_same_number(store):
    election = _poll(store, ballots=_ten())
    clicks = [_interaction(3), _interaction(3)]

    async def run():
        button = bot.MyBallotButton(election.id)
        await asyncio.gather(*(button.callback(click) for click in clicks))

    asyncio.run(run())
    first, second = (click.response.send_message.await_args.args[0] for click in clicks)
    assert first == second


@pytest.mark.parametrize("fails", [False, True])
def test_click_while_the_poll_closes(store, monkeypatch, fails):
    election = _poll(store, status="open", ballots=_ten())
    monkeypatch.setattr(bot, "_announce_results", AsyncMock())
    write = store._write_snapshot
    outcomes = [fails]

    def flaky(*args):
        if outcomes and outcomes.pop(0):
            raise OSError("disk full")
        write(*args)

    monkeypatch.setattr(store, "_write_snapshot", flaky)
    click = _interaction(3)

    async def run():
        closing = asyncio.create_task(bot.close_election(MagicMock(), election))
        await asyncio.sleep(0)
        assert election.status == "closed"
        await bot.MyBallotButton(election.id).callback(click)
        await asyncio.gather(closing, return_exceptions=True)

    asyncio.run(run())
    text = click.response.send_message.await_args.args[0]
    # A closure that is undone leaves an open poll, which has no published list.
    assert text.startswith("Vote: **Option 3**" if fails else "Your ballot is number")
    view = click.response.send_message.await_args.kwargs.get("view")
    assert isinstance(view, bot.WithdrawBallotView) is fails


def test_closed_poll_keeps_only_this_button(store):
    election = _poll(store, ballots={"5": "Option 1"})
    view = bot.poll_view(election)
    assert [item.custom_id for item in view.children] == [f"ballot:mine:{election.id}"]
    assert view.is_persistent()
    election.status = "cancelled"
    assert bot.poll_view(election) is None


def test_longest_answer_is_split_to_fit(store):
    names = [f"{i:02} " + "*" * 57 for i in range(25)]
    election = _poll(
        store, candidates=names, ballot_kind="approval", rule_key="approval",
        ballots={"5": names},
    )
    click = _interaction(5)
    store.guild_settings["1"] = {"language": "fr"}
    asyncio.run(bot.MyBallotButton(election.id).callback(click))
    calls = [click.response.send_message.await_args, *click.followup.send.await_args_list]
    assert all(len(call.args[0]) <= 2000 for call in calls)
