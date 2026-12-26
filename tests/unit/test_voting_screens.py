"""What voters see on the screens where they cast a ballot (#172, #197, #173)."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from test_election_features import _election, _interaction
from test_proxy_ballots import (
    HOLDER, KINDS, VOTER, _choose, _setup, _submit, _type_instead,
)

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
    view, prompt = call.kwargs["view"], call.args[0]
    if isinstance(view, bot.RankingView):
        assert prompt.startswith(f"Ballot for {SHOWN_NAME}\n")
        return await _type_instead(view), None
    return view, prompt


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
        if isinstance(form, bot.GradesModal):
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


# Per form: the ballot kind, a text that can't be read, and the same text corrected.
TYPED = {
    "ranking": ("ranking", "Gamma > Betta", "Gamma > Beta"),
    "grades": ("grades", "Alpha: 1\nBetta: 2\nGamma: 3", "Alpha: 1\nBeta: 2\nGamma: 3"),
}


async def _type(form, text, user_id=HOLDER):
    interaction = _interaction(int(user_id))
    form.field._value = text
    await form.on_submit(interaction)
    return interaction


async def _press_correct(view, user_id=HOLDER):
    interaction = _interaction(int(user_id))
    interaction.response.send_modal = AsyncMock()
    await view.children[0].callback(interaction)
    return interaction


async def _refused(election, owner, text):
    """Submit a text that can't be read. Return the button offered with the error."""
    if owner is None:
        form_class = bot.GradesModal if election.ballot_kind == "grades" else bot.RankingModal
        form = form_class(election, None)
        election.procurations = {}
    else:
        menu, _ = await _open_menu(election)
        form = await _choose(menu, owner)
    answer = await _type(form, text)
    view = answer.response.send_message.await_args.kwargs["view"]
    assert [button.label for button in view.children] == ["Correct my ballot"]
    assert view.edit_message is answer.edit_original_response
    return view


@pytest.mark.parametrize("owner", [None, VOTER])
@pytest.mark.parametrize("name", TYPED)
def test_refused_text_can_be_corrected(tmp_path, monkeypatch, caplog, name, owner):
    kind, wrong, right = TYPED[name]
    _, election = _setup(tmp_path, monkeypatch, kind, already_cast=False)

    async def run():
        view = await _refused(election, owner, wrong)
        form = (await _press_correct(view)).response.send_modal.call_args.args[0]
        assert form.field.default == wrong and form.ballot_owner == owner

        # Wrong again: the new text replaces the old one, in the same message.
        again = await _type(form, wrong + "x")
        again.response.send_message.assert_not_awaited()
        new = again.response.edit_message.await_args.kwargs["view"]
        assert view.is_finished() and view.text is None and new.text == wrong + "x"

        form = (await _press_correct(new)).response.send_modal.call_args.args[0]
        assert form.field.default == wrong + "x"
        done = await _type(form, right)
        edit = done.response.edit_message.await_args.kwargs
        saved = "Ballot saved." if owner is None else r"Ballot for Ana\_\*B\* saved."
        assert edit["content"].startswith(saved) and edit["view"] is None
        assert new.is_finished() and new.text is None and form.field.value == ""

    with caplog.at_level("DEBUG"):
        asyncio.run(run())

    stored = (
        election.ballots[HOLDER] if owner is None else election.proxy_ballots[HOLDER][VOTER]
    )
    assert stored
    assert "Betta" not in caplog.text


def test_expired_correction_button_forgets_the_text(tmp_path, monkeypatch):
    _, election = _setup(tmp_path, monkeypatch, "ranking", already_cast=False)

    async def run():
        view = await _refused(election, None, "Betta")
        form = (await _press_correct(view)).response.send_modal.call_args.args[0]
        await view.on_timeout()
        assert view.text is None and view.children[0].disabled
        assert form.field.value == "" and form.field.default is None

    asyncio.run(run())


@pytest.mark.parametrize("change", ["closed", "revoked", "deleted"])
def test_correction_is_refused_like_any_ballot(tmp_path, monkeypatch, change):
    store, election = _setup(tmp_path, monkeypatch, "ranking", already_cast=False)

    async def run():
        view = await _refused(election, VOTER, "Betta")
        if change == "closed":
            election.status = "closed"
        elif change == "revoked":
            election.procurations = {}
        else:
            await store.delete(election)
        return await _press_correct(view)

    click = asyncio.run(run())

    click.response.send_modal.assert_not_awaited()
    assert click.response.send_message.await_args.args[0] == {
        "closed": "This poll is closed.",
        "revoked": "You no longer have this person's proxy.",
        "deleted": "Poll not found.",
    }[change]


@pytest.mark.parametrize("form_class", FORMS)
def test_forms_list_the_numbered_options_within_discords_limits(tmp_path, monkeypatch, form_class):
    _, election = _setup(tmp_path, monkeypatch, "ranking", already_cast=False)
    election.candidates = [f"{i:02}" + "_" * 58 for i in range(25)]

    form = form_class(election, None)

    listed, field = form.to_dict()["components"]
    assert listed["type"] == 10 and len(listed["content"]) <= 4000
    lines = listed["content"].split("\n")
    assert len(lines) == 25 and lines[24] == "`25.` 24" + "\\_" * 58
    assert field["components"][0]["custom_id"] == form.field.custom_id


def test_overlong_grade_error_still_offers_to_correct(tmp_path, monkeypatch):
    _, election = _setup(tmp_path, monkeypatch, "grades", already_cast=False)

    async def run():
        return await _type(bot.GradesModal(election, None), "a" * 3000)

    call = asyncio.run(run()).response.send_message.await_args

    assert len(call.args[0]) < 2000 and call.kwargs["view"].text == "a" * 3000


def test_voting_screen_messages_are_translated():
    for text in (
        OWN_STILL_COUNTS,
        "Correct my ballot",
        "Ballot saved. {ballot}\nVote again to add another ballot.",
        "For {name}: {title}",
        "Ballot for {name}. Pick one:",
        "Ballot for {name}. Pick every option you approve of:",
        "Ballot for {name} saved.\n{ballot}",
        "Ballot for {name} saved. {ballot}\nPress **Vote** again to change it.",
        "Ballot for {name} saved. {ballot}\nUse the menu again to change it.",
    ):
        assert text in i18n._FR


def test_a_correction_that_discord_does_not_answer_keeps_the_text(tmp_path, monkeypatch):
    _, election = _setup(tmp_path, monkeypatch, "ranking", already_cast=False)

    async def run():
        view = await _refused(election, None, "Nope")
        form = (await _press_correct(view)).response.send_modal.await_args.args[0]
        submit = _interaction(int(HOLDER))
        submit.response.edit_message = AsyncMock(side_effect=OSError("no network"))
        form.field._value = "Still wrong"
        with pytest.raises(OSError):
            await form.on_submit(submit)
        assert not view.is_finished()
        again = (await _press_correct(view)).response.send_modal.await_args.args[0]
        return again.field.default

    assert asyncio.run(run()) == "Still wrong"


@pytest.mark.parametrize("new_holder", [None, "555"])
def test_menu_forgets_a_proxy_taken_back_meanwhile(tmp_path, monkeypatch, new_holder):
    _, election = _setup(tmp_path, monkeypatch, "single", already_cast=False)
    election.procurations["888"] = HOLDER

    async def run():
        menu, message = await _open_menu(election)
        assert {"888", VOTER} <= {option.value for option in menu.select.options}
        del election.procurations["888"]
        if new_holder:
            election.procurations["888"] = new_holder
            election.proxy_ballots[new_holder] = {"888": "Alpha"}
        election.proxy_ballots[HOLDER] = {VOTER: "Alpha"}
        await menu.update()
        assert "888" not in {option.value for option in menu.select.options}
        assert message.edit.await_args.kwargs["content"].endswith(": 0")

        menu.include_own = False
        del election.procurations[VOTER]
        await menu.update()
        assert menu.is_finished() and message.edit.await_args.kwargs["view"] is None

    asyncio.run(run())
