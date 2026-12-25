"""How a proxy holder casts a ballot: from `ProxyBallotView` to what gets stored."""

import asyncio
from unittest.mock import AsyncMock

import discord
import pytest
from test_election_features import _election, _interaction

import bot
from store import Store

HOLDER, VOTER = "100", "200"
BLANK_GRADES = "Alpha: \nBeta: \nGamma: "


def _ranking(*order):
    return [[name] for name in order]


# Per ballot kind: the rule, four stored ballots (the holder's own, the voter's own, the one the
# holder cast for the voter, the one submitted now), what is typed or picked to submit the last,
# and what the form shows for the holder's own, the cast one, and no ballot at all.
KINDS = {
    "single": ("plurality", ["Alpha", "Beta", "Gamma", "Beta"], ["1"], [[], [], []]),
    "veto": ("veto", ["Alpha", "Beta", "Gamma", "Beta"], ["1"], [[], [], []]),
    "approval": (
        "approval",
        [["Alpha"], ["Beta"], ["Gamma"], ["Alpha", "Beta"]],
        ["0", "1"],
        [["Alpha"], ["Gamma"], []],
    ),
    "grades": (
        "range",
        [
            {"Alpha": 1, "Beta": 2, "Gamma": 3},
            {"Alpha": 4, "Beta": 5, "Gamma": 6},
            {"Alpha": 7, "Beta": 8, "Gamma": 9},
            {"Alpha": 10, "Beta": 0, "Gamma": 10},
        ],
        "Alpha: 10\nBeta: 0\nGamma: 10",
        ["Alpha: 1\nBeta: 2\nGamma: 3", "Alpha: 7\nBeta: 8\nGamma: 9", BLANK_GRADES],
    ),
    "ranking": (
        "borda",
        [
            _ranking("Alpha", "Beta", "Gamma"),
            _ranking("Beta", "Gamma", "Alpha"),
            _ranking("Gamma", "Alpha", "Beta"),
            _ranking("Gamma", "Beta", "Alpha"),
        ],
        "3 > 2 > 1",
        ["1 > 2 > 3", "3 > 1 > 2", ""],
    ),
}


def _setup(tmp_path, monkeypatch, kind, *, already_cast):
    rule_key, (own, theirs, cast, _), _, _ = KINDS[kind]
    store = Store(str(tmp_path / "elections.json"))
    election = _election(
        store, rule_key=rule_key, ballot_kind=kind, candidates=["Alpha", "Beta", "Gamma"]
    )
    election.ballots = {HOLDER: own, VOTER: theirs}
    election.procurations = {VOTER: HOLDER}
    if already_cast:
        election.proxy_ballots = {HOLDER: {VOTER: cast}}
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    return store, election


async def _open_menu(election):
    interaction = _interaction(int(HOLDER))
    await bot.VoteButton(election.id).callback(interaction)
    return interaction.followup.send.await_args.kwargs["view"]


async def _choose(menu, choice):
    """Pick a ballot in the menu and return the view or modal that it opens."""
    assert choice in [option.value for option in menu.select.options]
    menu.select._values = [choice]
    interaction = _interaction(int(HOLDER))
    interaction.response.send_modal = AsyncMock()
    await menu.on_select(interaction)
    if interaction.response.send_modal.called:
        return interaction.response.send_modal.call_args.args[0]
    view = interaction.response.send_message.await_args.kwargs["view"]
    if isinstance(view, bot.RankingView):
        return await _type_instead(view)
    return view


async def _type_instead(view):
    """Press **Type it instead** and return the form that opens."""
    interaction = _interaction(int(HOLDER))
    interaction.response.send_modal = AsyncMock()
    await view.on_type(interaction)
    return interaction.response.send_modal.call_args.args[0]


def _contents(form):
    if isinstance(form, (bot.GradesModal, bot.RankingModal)):
        return form.field.default
    assert [option.label for option in form.select.options] == ["Alpha", "Beta", "Gamma"]
    return [option.label for option in form.select.options if option.default]


async def _submit(form, entry):
    interaction = _interaction(int(HOLDER))
    if isinstance(form, (bot.GradesModal, bot.RankingModal)):
        form.field._value = entry
        await form.on_submit(interaction)
    else:
        form.select._values = entry
        await form.on_select(interaction)
    return interaction


def _assert_saved(interaction, form):
    """A menu is edited in place; a modal gets a new message."""
    # The form opened from the ranking menu answers in that menu's message.
    if isinstance(form, discord.ui.Modal) and getattr(form, "opener", None) is None:
        reply = interaction.response.send_message.await_args.args[0]
    else:
        reply = interaction.response.edit_message.await_args.kwargs["content"]
    name = f"Ballot for User {VOTER} saved." if form.ballot_owner else "Ballot saved."
    assert reply.startswith(name)


@pytest.mark.parametrize("already_cast", [False, True])
@pytest.mark.parametrize("kind", KINDS)
def test_own_ballot_is_shown_and_saved_as_the_holders(tmp_path, monkeypatch, kind, already_cast):
    store, election = _setup(tmp_path, monkeypatch, kind, already_cast=already_cast)
    _, (_, theirs, cast, new), entry, (own_shown, _, _) = KINDS[kind]

    async def run():
        form = await _choose(await _open_menu(election), "self")
        assert form.ballot_owner is None
        assert _contents(form) == own_shown
        _assert_saved(await _submit(form, entry), form)

    asyncio.run(run())

    persisted = Store(store.path).get(election.id)
    assert persisted.ballots == {HOLDER: new, VOTER: theirs}
    assert persisted.proxy_ballots == ({HOLDER: {VOTER: cast}} if already_cast else {})


@pytest.mark.parametrize("already_cast", [False, True])
@pytest.mark.parametrize("kind", KINDS)
def test_proxy_ballot_is_saved_for_the_voter_without_showing_theirs(
    tmp_path, monkeypatch, kind, already_cast
):
    store, election = _setup(tmp_path, monkeypatch, kind, already_cast=already_cast)
    _, (own, theirs, _, new), entry, (_, cast_shown, blank) = KINDS[kind]

    async def run():
        form = await _choose(await _open_menu(election), VOTER)
        assert form.ballot_owner == VOTER
        # What the holder cast for them may come back; what they cast themselves must not.
        assert _contents(form) == (cast_shown if already_cast else blank)
        _assert_saved(await _submit(form, entry), form)

    asyncio.run(run())

    persisted = Store(store.path).get(election.id)
    assert persisted.proxy_ballots == {HOLDER: {VOTER: new}}
    assert persisted.ballots == {HOLDER: own, VOTER: theirs}


@pytest.mark.parametrize("revoked", ["before choosing", "after choosing"])
@pytest.mark.parametrize("kind", KINDS)
def test_open_menu_cannot_save_once_the_proxy_is_taken_back(tmp_path, monkeypatch, kind, revoked):
    store, election = _setup(tmp_path, monkeypatch, kind, already_cast=True)
    _, (own, theirs, _, _), entry, _ = KINDS[kind]

    async def take_back():
        await bot.revoke_proxy.callback(_interaction(int(VOTER)), election.id)
        assert election.procurations == {}

    async def run():
        menu = await _open_menu(election)
        if revoked == "before choosing":
            await take_back()
        form = await _choose(menu, VOTER)
        if revoked == "after choosing":
            await take_back()
        return await _submit(form, entry)

    interaction = asyncio.run(run())

    interaction.response.send_message.assert_awaited_once_with(
        "You no longer have this person's proxy.", ephemeral=True
    )
    interaction.response.edit_message.assert_not_awaited()
    persisted = Store(store.path).get(election.id)
    assert persisted.proxy_ballots == {}
    assert persisted.ballots == {HOLDER: own, VOTER: theirs}
