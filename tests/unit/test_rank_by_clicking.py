"""Ranking options by clicking instead of typing (#181)."""

import asyncio
import random
from unittest.mock import AsyncMock

import pytest
from test_election_features import _election, _interaction
from test_proxy_ballots import HOLDER, VOTER, _choose, _setup

import bot
import voting as v
from store import Store

RANKING_RULES = [key for key, spec in v.RULES.items() if spec.ballot == "ranking"]
NAMES = ["Alpha", "Beta", "Gamma", "Delta"]
EXPIRED = "This menu has expired: the ranking on it wasn't saved. Open it again to vote."


def _random_ranking(rng, candidates, strict):
    """Return the tiers of a random ranking, in the order in which they are picked."""
    order = rng.sample(candidates, len(candidates) if strict else rng.randint(1, len(candidates)))
    tiers = [[order[0]]]
    for option in order[1:]:
        if not strict and rng.random() < 0.3:
            tiers[-1].append(option)
        else:
            tiers.append([option])
    return tiers


def _click_in(draft, rng, tiers):
    """Rank these tiers one click at a time, with some mistakes that are taken back."""
    for level in tiers:
        for i, option in enumerate(level):
            if not draft.missing:
                return  # the last option was added by itself
            if rng.random() < 0.2:
                draft.add(rng.choice(draft.missing))
                draft.undo()
            assert draft.add(option)
            assert not draft.add(option)  # a second click changes nothing
            if i:
                draft.tie()
                draft.tie()


@pytest.mark.parametrize("version", [0, v.CURRENT_RULES])
@pytest.mark.parametrize("rule", RANKING_RULES)
def test_clicked_ballots_are_the_typed_ones(rule, version):
    rng = random.Random(f"{rule}-{version}")
    spec = v.RULES[rule]
    how = {"strict_only": spec.strict_only, "listed_only": version >= 1}
    for _ in range(200):
        candidates = [f"Option {c}" for c in rng.sample("ABCDEFGH", rng.randint(2, 8))]
        tiers = _random_ranking(rng, candidates, spec.strict_only)
        typed = " > ".join(" = ".join(level) for level in tiers)
        expected = v.parse_ranking(typed, candidates, spec.strict_only, how["listed_only"])

        draft = v.RankingDraft(candidates, **how)
        _click_in(draft, rng, tiers)

        assert draft.can_save and draft.ballot() == expected
        # Starting again from the saved ballot gives the same one.
        assert v.RankingDraft(candidates, expected, **how).ballot() == expected


def test_draft_can_be_undone_and_started_over():
    draft = v.RankingDraft(NAMES)
    assert not (draft.can_save or draft.can_undo or draft.can_tie)
    with pytest.raises(ValueError):
        draft.ballot()

    draft.add("Gamma")
    assert draft.can_save and not draft.can_tie
    draft.add("Alpha")
    draft.tie()
    assert draft.ranking == [["Alpha", "Gamma"]] and draft.missing == ["Beta", "Delta"]
    draft.undo()
    assert draft.ranking == [["Gamma"], ["Alpha"]]
    draft.start_over()
    assert draft.ranking == [] and not draft.can_undo


def test_only_methods_that_need_every_option_add_the_last_one():
    free = v.RankingDraft(NAMES[:2], listed_only=True)
    free.add("Beta")
    # Leaving an option out isn't the same as ranking it last, so it is left to the voter.
    assert free.missing == ["Alpha"] and free.added_for_voter is None
    assert free.ballot() == [["Beta"]]

    strict = v.RankingDraft(NAMES[:3], strict_only=True, listed_only=True)
    strict.add("Gamma")
    assert not strict.can_save
    strict.add("Alpha")
    assert strict.added_for_voter == "Beta" and not strict.can_tie
    assert strict.ballot() == [["Gamma"], ["Alpha"], ["Beta"]]
    strict.undo()  # both at once: the voter picked only one
    assert strict.ranking == [["Gamma"]] and strict.added_for_voter is None


# ----------------------------------------------------------------------------
# The menu
# ----------------------------------------------------------------------------
@pytest.fixture
def poll(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)

    def create(rule="borda", candidates=NAMES, **changes):
        return _election(
            store,
            rule_key=rule,
            ballot_kind="ranking",
            candidates=list(candidates),
            rules_version=changes.pop("rules_version", v.CURRENT_RULES),
            **changes,
        )

    create.store = store
    return create


def _click(user_id=100):
    interaction = _interaction(user_id)
    interaction.response.send_modal = AsyncMock()
    interaction.response.defer = AsyncMock()
    return interaction


async def _vote(election, user_id=100):
    """Press **Vote**. Return the menu and the text above it."""
    click = _click(user_id)
    await bot.VoteButton(election.id).callback(click)
    click.response.send_modal.assert_not_awaited()
    call = click.response.send_message.await_args
    assert call.kwargs["ephemeral"]
    return call.kwargs["view"], call.args[0]


async def _pick(view, name, user_id=100):
    view.select._values = [str(view.draft.candidates.index(name))]
    click = _click(user_id)
    await view.on_select(click)
    return click.response.edit_message.await_args.kwargs["content"]


async def _press(callback, user_id=100):
    click = _click(user_id)
    await callback(click)
    return click


def _content(click):
    return click.response.edit_message.await_args.kwargs["content"]


async def _form(view, user_id=100):
    return (await _press(view.on_type, user_id)).response.send_modal.await_args.args[0]


async def _submit(form, text, user_id=100):
    click = _click(user_id)
    form.field._value = text
    await form.on_submit(click)
    return click


def _buttons(view):
    return {item.label: item for item in view.children if hasattr(item, "label")}


def test_ranking_by_clicking_saves_only_at_save(poll):
    election = poll()

    async def run():
        view, text = await _vote(election)
        assert "Nothing is saved until you press **Save**." in text
        assert view.select.placeholder == "Your next choice"
        assert view.save_button.disabled
        await _pick(view, "Gamma")
        await _pick(view, "Delta")
        click = await _press(view.on_tie)
        assert "1\\. **Gamma** = **Delta**" in _content(click)
        text = await _pick(view, "Alpha")
        assert "3\\. **Alpha**" in text and "Options you don't rank come last." in text
        assert [o.label for o in view.select.options] == ["Beta"]
        assert election.ballots == {}
        click = await _press(view.on_save)
        assert view.is_finished()
        return click

    click = asyncio.run(run())

    edit = click.response.edit_message.await_args.kwargs
    assert edit["view"] is None and edit["content"].startswith("Ballot saved. ")
    stored = Store(poll.store.path).get(election.id).ballots["100"]
    assert stored == v.parse_ranking("3 = 4 > 1", NAMES, listed_only=True)


@pytest.mark.parametrize("rule", RANKING_RULES)
def test_buttons_follow_the_method(poll, rule):
    election = poll(rule, options={"k": 2, "points": [3, 2, 1, 0]})
    strict = v.RULES[rule].strict_only

    async def run():
        view, _ = await _vote(election)
        assert ("Tie with the previous one" in _buttons(view)) != strict
        assert {"Undo", "Start over", "Save", "Type it instead"} <= set(_buttons(view))
        await _pick(view, "Beta")
        assert view.save_button.disabled == strict
        await _pick(view, "Alpha")
        text = await _pick(view, "Delta")
        if strict:
            assert "**Gamma** was added last, as the only option left." in text
            assert view.select not in view.children and not view.save_button.disabled
            click = await _press(view.on_undo)
            assert view.select in view.children and view.save_button.disabled
            assert "Still to rank: 2." in _content(click)

    asyncio.run(run())


def test_menu_fits_on_a_phone_and_in_a_message(poll):
    names = [f"{i:02}: 🎬" + "_" * 54 for i in range(25)]
    election = poll("kapproval", names, options={"k": 2}, procurations={"200": "100"})

    async def run():
        view = bot.RankingView(election, [[name] for name in names[:23]], "200")
        assert len(view.content(election)) < 2000
        assert "By option number:" in view.content(election)
        assert [(o.value, o.label[:7]) for o in view.select.options] == [
            ("23", "24. 23:"),
            ("24", "25. 24:"),
        ]
        text = await _pick(view, names[24])
        assert len(text) < 2000 and "**24** was added last" in text
        rows = [item["components"] for item in view.to_components()]
        assert len(rows) <= 5

        empty = bot.RankingView(election, None, "200")
        assert len(empty.content(election)) < 2000
        assert len(empty.select.options) == 25
        assert all(len(o.label) <= 100 for o in empty.select.options)
        assert all(len(label) <= 80 for label in _buttons(empty))

    asyncio.run(run())


def test_voting_again_starts_from_the_saved_ballot(poll):
    election = poll(ballots={"100": [["Beta"], ["Alpha", "Delta"]]})

    async def run():
        view, text = await _vote(election)
        assert view.draft.ranking == election.ballots["100"]
        assert "The saved ballot doesn't change until you press **Save**." in text
        await _press(view.on_start_over)
        await _pick(view, "Gamma")
        assert election.ballots["100"] == [["Beta"], ["Alpha", "Delta"]]
        await _press(view.on_save)

    asyncio.run(run())

    assert election.ballots["100"] == [["Gamma"]]


def test_test_poll_says_that_saving_adds_a_ballot(poll):
    election = poll(dummy=True, ballots={"100": [[["Beta"]]]})

    async def run():
        view, text = await _vote(election)
        assert "which adds another ballot." in text
        # Two quick clicks on **Save** add one ballot, not two.
        clicks = _click(), _click()
        await asyncio.gather(*(view.on_save(click) for click in clicks))
        return clicks

    first, second = asyncio.run(run())

    assert _content(first).endswith("\nVote again to add another ballot.")
    second.response.defer.assert_awaited_once()
    assert election.ballots["100"] == [[["Beta"]], [["Beta"]]]


def test_two_quick_clicks_add_each_option_once(poll):
    election = poll()

    async def run():
        view, _ = await _vote(election)
        await _pick(view, "Beta")
        await _pick(view, "Beta")  # the menu still showed it
        await _pick(view, "Alpha")
        assert view.draft.ranking == [["Beta"], ["Alpha"]]

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["closed", "database"])
def test_failed_save_keeps_the_draft(poll, monkeypatch, failure):
    election = poll()

    async def run():
        view, _ = await _vote(election)
        await _pick(view, "Beta")
        if failure == "closed":
            election.status = "closed"
        else:
            monkeypatch.setattr(poll.store, "save", AsyncMock(side_effect=OSError))
        click = await _press(view.on_save)
        click.response.edit_message.assert_not_awaited()
        click.response.send_message.assert_awaited_once()
        assert not view.is_finished() and view.draft.ranking == [["Beta"]]
        await _pick(view, "Alpha")  # still usable
        assert view.draft.ranking == [["Beta"], ["Alpha"]]

    asyncio.run(run())

    assert election.ballots == {}


def test_expired_menu_says_that_the_ranking_was_not_saved(poll):
    election = poll()

    async def run():
        view, _ = await _vote(election)
        view.edit_message = AsyncMock()
        await view.on_timeout()
        view.edit_message.assert_awaited_once_with(content=EXPIRED, view=None)

    asyncio.run(run())


def test_typing_instead_starts_from_the_draft_and_replaces_the_menu(poll):
    election = poll()

    async def run():
        view, _ = await _vote(election)
        await _pick(view, "Gamma")
        await _pick(view, "Alpha")
        form = await _form(view)
        assert form.field.default == "3 > 1"
        click = await _submit(form, "2 > 3")
        edit = click.response.edit_message.await_args.kwargs
        assert edit["view"] is None and edit["content"].startswith("Ballot saved. ")
        assert view.is_finished()
        late = await _press(view.on_save)
        late.response.defer.assert_awaited_once()

    asyncio.run(run())

    assert election.ballots["100"] == [["Beta"], ["Gamma"]]


def test_a_corrected_ballot_also_replaces_the_menu(poll):
    election = poll()

    async def run():
        view, _ = await _vote(election)
        view.edit_message = None
        await _pick(view, "Gamma")
        refused = await _submit(await _form(view), "Betta")
        correct = refused.response.send_message.await_args.kwargs["view"]
        assert [b.label for b in correct.children] == ["Correct my ballot"]
        assert not view.is_finished()
        press = await _press(correct.on_correct)
        form = press.response.send_modal.await_args.args[0]
        view.edit_message = AsyncMock()
        done = await _submit(form, "Beta")
        assert done.response.edit_message.await_args.kwargs["content"].startswith("Ballot saved.")
        assert view.is_finished()
        replaced = view.edit_message.await_args.kwargs
        assert replaced["view"] is None and replaced["content"].startswith("Ballot saved.")

    asyncio.run(run())

    assert election.ballots["100"] == [["Beta"]]


@pytest.mark.parametrize("already_cast", [False, True])
def test_proxy_menu_names_the_voter_without_showing_their_ballot(
    tmp_path, monkeypatch, already_cast
):
    _, election = _setup(tmp_path, monkeypatch, "ranking", already_cast=already_cast)
    cast = [["Gamma"], ["Alpha"], ["Beta"]]

    async def run():
        click = _click(int(HOLDER))
        await bot.VoteButton(election.id).callback(click)
        menu = click.followup.send.await_args.kwargs["view"]
        menu.first_edit = AsyncMock()
        menu.select._values = [VOTER]
        choose = _click(int(HOLDER))
        await menu.on_select(choose)
        view = choose.response.send_message.await_args.kwargs["view"]
        text = choose.response.send_message.await_args.args[0]
        assert text.startswith(f"Ballot for User {VOTER}\n")
        assert view.draft.ranking == (cast if already_cast else [])
        if not already_cast:
            await _pick(view, "Beta", int(HOLDER))
        saved = await _press(view.on_save, int(HOLDER))
        assert _content(saved).startswith(f"Ballot for User {VOTER} saved.")
        menu.first_edit.assert_awaited_once()

    asyncio.run(run())

    typed = "3 > 1 > 2" if already_cast else "2"
    listed_only = election.rules_version >= 1
    assert election.proxy_ballots[HOLDER][VOTER] == v.parse_ranking(
        typed, election.candidates, listed_only=listed_only
    )
    assert election.ballots[VOTER] == [["Beta"], ["Gamma"], ["Alpha"]]


def test_form_of_a_proxy_ballot_is_still_titled_with_the_voter(tmp_path, monkeypatch):
    _, election = _setup(tmp_path, monkeypatch, "ranking", already_cast=False)

    async def run():
        click = _click(int(HOLDER))
        await bot.VoteButton(election.id).callback(click)
        return await _choose(click.followup.send.await_args.kwargs["view"], VOTER)

    form = asyncio.run(run())

    assert form.title.startswith(f"For User {VOTER}: ") and form.ballot_owner == VOTER
    assert form.opener is not None
