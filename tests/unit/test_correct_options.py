"""Correcting options before voting opens (issue #208)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from test_election_features import _interaction

import bot
import services
import voting as v
from store import Store


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())
    return store


def _caller(user_id=99):
    interaction = _interaction(user_id)
    interaction.response.send_modal = AsyncMock()
    return interaction


def _poll(store, **settings):
    settings = {
        "rule_key": "plurality", "option_lines": "Dnue\nAlien\nHeat", "manual_start": True,
    } | settings
    return asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Films", **settings
    ))


def _suggested(store, message_id=900):
    """A collecting poll with one approved suggestion, "Dnue"."""
    e = _poll(store, option_lines=None, open_submissions=True, manual_start=False)
    proposal = services.suggest_option(e, "100", "Dnue", "Sand")
    e.candidates.append("Dnue")
    e.option_submitters["Dnue"] = e.candidate_users["Dnue"] = "100"
    e.option_descriptions["Dnue"] = "Sand"
    e.pending_options = []
    proposal.review_status, proposal.reviewed_by = "approved", "99"
    proposal.message_id = message_id
    asyncio.run(store.save(e))
    return e, proposal


def _state(e):
    return (
        list(e.candidates), dict(e.option_descriptions), dict(e.option_submitters),
        dict(e.candidate_users), dict(e.options),
        [(s.name, s.review_status, s.reviewed_by) for s in e.option_submissions],
    )


def test_a_rename_is_followed_everywhere(store):
    e, proposal = _suggested(store)

    undo, changed = services.rename_option(e, "Dnue", "Dune")

    assert changed == [proposal] and proposal.name == "Dune"
    assert e.candidates == ["Dune"] and e.option_descriptions == {"Dune": "Sand"}
    assert e.option_submitters == e.candidate_users == {"Dune": "100"}
    undo()
    assert proposal.name == "Dnue" and e.option_submitters == {"Dnue": "100"}


def test_a_removal_keeps_the_record_of_the_suggestion(store):
    e, proposal = _suggested(store)

    services.remove_option(e, "Dnue", "99")

    assert e.candidates == [] and e.option_descriptions == e.option_submitters == {}
    assert e.candidate_users == {}
    assert (proposal.review_status, proposal.description, proposal.user_id) == (
        "rejected", "Sand", "100"
    )


@pytest.mark.parametrize("new", ["alien", "Waiting", "", "12", "a > b"])
def test_a_new_name_is_checked(store, new):
    e = _poll(store, option_lines=None, open_submissions=True, manual_start=False)
    e.candidates = ["Dnue", "Alien"]
    services.suggest_option(e, "100", "Waiting")
    before = _state(e)

    with pytest.raises(v.BallotError):
        services.rename_option(e, "Dnue", new)

    assert _state(e) == before


def test_only_the_case_can_change(store):
    e = _poll(store)

    services.rename_option(e, "Dnue", "DNUE")

    assert e.candidates[0] == "DNUE"


@pytest.mark.parametrize(
    ("rule", "settings", "options"),
    [
        ("positional", {"points": "3,1"}, {"points": [3, 1]}),
        ("kapproval", {"k": 1}, {"k": 1}),
    ],
)
def test_a_removal_adjusts_points(store, rule, settings, options):
    e = _poll(store, rule_key=rule, **settings)

    services.remove_option(e, "Heat", "99")

    assert e.options == options | {"duration_minutes": None}


@pytest.mark.parametrize(
    ("rule", "settings", "message"),
    [
        ("positional", {"points": "3,2,1"}, "more point values than options"),
        ("kapproval", {"k": 2}, "`k` must be smaller"),
        ("plurality", {"option_lines": "A1\nHeat"}, "at least two options"),
    ],
)
def test_a_removal_that_voting_could_not_open_with(store, rule, settings, message):
    e = _poll(store, rule_key=rule, **settings)
    before = _state(e)

    with pytest.raises(v.BallotError, match=message):
        services.remove_option(e, "Heat", "99")

    assert _state(e) == before


@pytest.mark.parametrize("change", ["open", "closed", "cancelled", "ballot", "proxy ballot"])
def test_too_late(store, change):
    e = _poll(store)
    if change == "ballot":
        e.ballots["1"] = "Alien"
    elif change == "proxy ballot":
        e.proxy_ballots["1"] = {"2": "Alien"}
    else:
        e.status = change

    for correct in (
        lambda: services.rename_option(e, "Dnue", "Dune"),
        lambda: services.remove_option(e, "Dnue", "99"),
        lambda: services.remove_description(e, "Dnue"),
    ):
        with pytest.raises(v.BallotError):
            correct()
    assert e.candidates[0] == "Dnue"


def _open_menu(e, user_id=99):
    """Press the poll's button and return the menu, with the first option chosen."""
    click = _caller(user_id)

    async def press():
        await bot.CorrectButton(e.id).callback(click)
        view = click.response.send_message.await_args.kwargs.get("view")
        if view:
            view.select._values = ["0"]
            await view.on_select(_caller(user_id))
        return view

    return asyncio.run(press()), click


def _rename(view, new, user_id=99):
    async def submit():
        click = _caller(user_id)
        await view.on_rename(click)
        form = click.response.send_modal.await_args.args[0]
        assert form.field.default == view.name
        form.field._value = new
        answer = _caller(user_id)
        await form.on_submit(answer)
        return answer.followup.send.await_args.args[0]

    return asyncio.run(submit())


def test_the_button_is_on_polls_that_are_not_open(store):
    def labels(e):
        async def build():
            return [button.item.label for button in bot.poll_view(e).children]

        return asyncio.run(build())

    e = _poll(store)
    assert "Correct options" in labels(e)
    services.start_election(e)
    assert "Correct options" not in labels(e)


def test_renaming_from_the_menu(store):
    e, proposal = _suggested(store)
    message = MagicMock()
    message.edit = AsyncMock()
    embed = discord.Embed(description="old")
    embed.add_field(name="Suggested by", value="A member")
    embed.add_field(name="Decision", value="Approved by someone")
    message.embeds = [embed]
    channel = MagicMock()
    channel.fetch_message = AsyncMock(return_value=message)
    view, _ = _open_menu(e)

    async def rename():
        click = _caller()
        await view.on_rename(click)
        form = click.response.send_modal.await_args.args[0]
        form.field._value = "Dune"
        answer = _caller()
        answer.client.get_channel.return_value = channel
        await form.on_submit(answer)
        return answer.followup.send.await_args.args[0]

    assert asyncio.run(rename()) == "**Dnue** renamed to **Dune**."
    assert view.is_finished()
    bot._refresh_poll_message.assert_awaited_once()
    shown = message.edit.await_args.kwargs["embed"]
    assert shown.description.startswith("**Dune**")
    assert [field.name for field in shown.fields] == ["Suggested by", "Decision"]
    assert Store(store.path).get(e.id).candidates == ["Dune"]


def test_removing_from_the_menu_asks_first(store):
    e = _poll(store)
    view, _ = _open_menu(e)

    async def remove():
        click = _caller()
        await view.on_remove(click)
        confirm = click.response.edit_message.await_args.kwargs["view"]
        assert e.candidates == ["Dnue", "Alien", "Heat"]
        answer = _caller()
        await confirm.on_confirm(answer)
        return answer.edit_original_response.await_args.kwargs["content"]

    assert asyncio.run(remove()) == "**Dnue** removed from the poll."
    assert e.candidates == ["Alien", "Heat"]


def test_removing_a_description_from_the_menu(store):
    e = _poll(store)
    e.option_descriptions = {"Dnue": "Sand"}
    view, _ = _open_menu(e)
    assert not view.buttons[2].disabled

    asyncio.run(view.on_remove_description(_caller()))

    assert e.option_descriptions == {} and e.candidates[0] == "Dnue"


@pytest.mark.parametrize("action", ["rename", "remove", "description"])
def test_a_failed_save_changes_nothing(store, monkeypatch, action):
    e, _ = _suggested(store)
    before = _state(e)
    view, _ = _open_menu(e)
    monkeypatch.setattr(store, "_write_snapshot", MagicMock(side_effect=OSError("disk full")))

    async def run():
        if action == "description":
            click = _caller()
            await view.on_remove_description(click)
            return click.edit_original_response.await_args.kwargs["content"]
        click = _caller()
        await view.on_remove(click)
        confirm = click.response.edit_message.await_args.kwargs["view"]
        answer = _caller()
        await confirm.on_confirm(answer)
        return answer.edit_original_response.await_args.kwargs["content"]

    text = _rename(view, "Dune") if action == "rename" else asyncio.run(run())

    assert "couldn't be saved" in text
    assert _state(e) == before


def test_voting_opened_while_the_form_was_filled(store):
    e = _poll(store)
    view, _ = _open_menu(e)

    async def submit():
        click = _caller()
        await view.on_rename(click)
        form = click.response.send_modal.await_args.args[0]
        services.start_election(e)
        form.field._value = "Dune"
        answer = _caller()
        await form.on_submit(answer)
        return answer.followup.send.await_args.args[0]

    assert "before voting opens" in asyncio.run(submit())
    assert e.candidates[0] == "Dnue"


def test_the_submit_waits_for_an_opening(store):
    e = _poll(store)
    view, _ = _open_menu(e)

    async def submit():
        click = _caller()
        await view.on_rename(click)
        form = click.response.send_modal.await_args.args[0]
        form.field._value = "Dune"
        async with bot._close_locks.setdefault(e.id, asyncio.Lock()):
            task = asyncio.create_task(form.on_submit(_caller()))
            await asyncio.sleep(0.05)
            assert e.candidates[0] == "Dnue"
            services.start_election(e)
        await task

    asyncio.run(submit())
    assert e.candidates[0] == "Dnue"


def test_only_managers(store):
    e = _poll(store)

    view, click = _open_menu(e, user_id=5)

    assert view is None
    assert "Manage Server" in click.response.send_message.await_args.args[0]

    menu, _ = _open_menu(e)
    refused = _caller(5)
    asyncio.run(menu.on_remove(refused))
    assert "Manage Server" in refused.response.send_message.await_args.args[0]
    assert e.candidates[0] == "Dnue"
