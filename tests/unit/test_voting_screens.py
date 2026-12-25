"""What voters see on the screens where they cast a ballot (#172, #197, #173)."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from test_election_features import _election, _interaction
from test_proxy_ballots import HOLDER, KINDS, VOTER, _choose, _setup, _submit

import bot
import i18n
from store import Store

OWN_STILL_COUNTS = "Your own ballot. It counts until your proxy votes for you."
NAME = "Ana_*B*"
SHOWN_NAME = r"Ana\_\*B\*"
FORMS = (bot.GradesModal, bot.RankingModal)


async def _open_menu(election, name=NAME):
    """Press **Vote** as the holder. Return the menu and the message that carries it."""
    interaction = _interaction(int(HOLDER))
    member = interaction.guild.get_member
    interaction.guild.get_member = lambda i: (
        type(member(i))(id=i, display_name=name, bot=False) if i == int(VOTER) else member(i)
    )
    message = AsyncMock()
    interaction.followup.send = AsyncMock(return_value=message)
    await bot.VoteButton(election.id).callback(interaction)
    return interaction.followup.send.await_args.kwargs["view"], message


async def _choose_with_text(menu):
    """Choose the represented voter. Return what opens, and the text sent with it."""
    menu.select._values = [VOTER]
    click = _interaction(int(HOLDER))
    click.response.send_modal = AsyncMock()
    await menu.on_select(click)
    if click.response.send_modal.called:
        return click.response.send_modal.call_args.args[0], None
    call = click.response.send_message.await_args
    return call.kwargs["view"], call.args[0]


def _status(menu):
    return next(o.description for o in menu.select.options if o.value == VOTER)


@pytest.mark.parametrize("kind", KINDS)
def test_proxy_screens_name_the_represented_voter(tmp_path, monkeypatch, kind):
    _, election = _setup(tmp_path, monkeypatch, kind, already_cast=False)
    entry = KINDS[kind][2]

    async def run():
        menu, message = await _open_menu(election)
        assert _status(menu) == "Not cast yet"
        form, prompt = await _choose_with_text(menu)
        if isinstance(form, FORMS):
            assert form.title == f"For {NAME}: Feature test"
        else:
            assert prompt.startswith(f"Ballot for {SHOWN_NAME}. Pick ")
        answer = await _submit(form, entry)
        if isinstance(form, FORMS):
            reply = answer.response.send_message.await_args.args[0]
        else:
            reply = answer.response.edit_message.await_args.kwargs["content"]
        assert reply.startswith(f"Ballot for {SHOWN_NAME} saved.")
        assert _status(menu) == "Already cast"
        message.edit.assert_awaited_once_with(
            content="Choose a ballot to cast\nProxy ballots you have not cast yet: 0", view=menu
        )

    asyncio.run(run())


def test_long_name_stays_whole_in_the_form_title(tmp_path, monkeypatch):
    _, election = _setup(tmp_path, monkeypatch, "ranking", already_cast=False)
    election.title = "A very long title for a poll about the outing"
    name = "N" * 32

    async def run():
        menu, _ = await _open_menu(election, name)
        return await _choose(menu, VOTER)

    title = asyncio.run(run()).title
    assert len(title) == 45 and title.startswith(f"For {name}: A very") and title.endswith("…")


def test_expired_menu_is_updated_but_stays_disabled(tmp_path, monkeypatch):
    _, election = _setup(tmp_path, monkeypatch, "single", already_cast=False)

    async def run():
        menu, message = await _open_menu(election)
        form, _ = await _choose_with_text(menu)
        await menu.on_timeout()
        menu.stop()
        message.edit.reset_mock()
        await _submit(form, ["1"])
        message.edit.assert_awaited_once_with(
            content="Choose a ballot to cast\nProxy ballots you have not cast yet: 0"
        )
        assert all(item.disabled for item in menu.children)

    asyncio.run(run())


def _my_ballot(election, user_id):
    click = _interaction(int(user_id))
    asyncio.run(bot.MyBallotButton(election.id).callback(click))
    return click.response.send_message.await_args.args[0]


@pytest.mark.parametrize("kind", KINDS)
def test_my_ballot_before_and_after_the_holder_votes(tmp_path, monkeypatch, kind):
    _, election = _setup(tmp_path, monkeypatch, kind, already_cast=False)
    _, theirs, cast, _ = KINDS[kind][1]

    assert _my_ballot(election, VOTER) == (
        f"{OWN_STILL_COUNTS}\n{bot.describe_ballot(election, theirs)}"
    )
    election.proxy_ballots = {HOLDER: {VOTER: cast}}
    assert _my_ballot(election, VOTER) == (
        f"Your proxy's ballot: {bot.describe_ballot(election, cast)}"
    )


@pytest.mark.parametrize("voted", [False, True])
def test_giving_a_proxy_after_voting_says_that_the_ballot_still_counts(
    tmp_path, monkeypatch, voted
):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    monkeypatch.setattr(bot, "_member_can_see", AsyncMock(return_value=True))
    election = _election(store, ballots={"200": "Alpha"} if voted else {})
    click = _interaction(200)
    holder = bot.discord.Object(id=100)
    holder.bot = False
    monkeypatch.setattr(bot.services, "give_proxy", lambda *_, **__: None)

    asyncio.run(bot._change_proxy(click, election, holder))

    assert (OWN_STILL_COUNTS in click.followup.send.await_args.args[0]) == voted


def test_empty_approval_ballot_cast_by_proxy_counts_in_a_test_poll(tmp_path, monkeypatch):
    _, election = _setup(tmp_path, monkeypatch, "approval", already_cast=False)
    election.dummy = True
    election.ballots = {HOLDER: [["Alpha"]], VOTER: [["Beta"]]}

    async def run():
        menu, _ = await _open_menu(election)
        await _submit((await _choose(menu, VOTER)), [])

    asyncio.run(run())

    assert bot.effective_ballots(election) == [(HOLDER, ["Alpha"]), (VOTER, [])]
    fields = bot.results_embed(election, bot.tally(election)).fields
    assert next(field.value for field in fields if field.name == "Ballots") == "2"
    assert "Ballots: 2" in bot.poll_embed(election).footer.text


@pytest.mark.parametrize("kind", ["single", "approval"])
def test_confirmation_in_a_test_poll_says_that_voting_again_adds_a_ballot(
    tmp_path, monkeypatch, kind
):
    _, election = _setup(tmp_path, monkeypatch, kind, already_cast=False)
    election.dummy = True
    election.ballots, election.procurations = {}, {}
    entry = KINDS[kind][2]
    view = bot.PickOneView(election) if kind == "single" else bot.ApprovalView(election, None)

    answer = asyncio.run(_submit(view, entry))

    reply = answer.response.edit_message.await_args.kwargs["content"]
    assert reply.endswith("\nVote again to add another ballot.")


def test_voting_screen_messages_are_translated():
    for text in (
        OWN_STILL_COUNTS,
        "Ballot saved. {ballot}\nVote again to add another ballot.",
        "For {name}: {title}",
        "Ballot for {name}. Pick one:",
        "Ballot for {name}. Pick every option you approve of:",
        "Ballot for {name} saved.\n{ballot}",
        "Ballot for {name} saved. {ballot}\nPress **Vote** again to change it.",
        "Ballot for {name} saved. {ballot}\nUse the menu again to change it.",
    ):
        assert text in i18n._FR
