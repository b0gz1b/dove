"""Menus, forms and buttons explain their failures, and say when they have expired."""

import asyncio
import logging
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from test_election_features import _election, _interaction

import bot
import i18n
from store import Store

FAILURE = "Something went wrong. Please try again."
SECRET = "Alpha > Beta"


@pytest.fixture
def election(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", MagicMock())
    return _election(store, procurations={"200": "100"})


def _click(user_id=100, *, answered=False):
    interaction = _interaction(user_id)
    interaction.response.is_done = MagicMock(return_value=answered)
    interaction.message = SimpleNamespace(id=77)
    interaction.followup.edit_message = AsyncMock()
    return interaction


def _menus(election):
    async def nothing(_):
        return ""

    return {
        "one": bot.PickOneView(election),
        "approval": bot.ApprovalView(election, None),
        "ballots": bot.ProxyBallotView(election, ["200"]),
        "proxy": bot.ProxyView(election, "200"),
        "confirm": bot.ConfirmView(1, "Do it", nothing),
    }


def _subclasses(cls):
    return {found for child in cls.__subclasses__() for found in {child, *_subclasses(child)}}


@pytest.mark.parametrize("answered", [False, True])
@pytest.mark.parametrize("name", ["one", "approval", "ballots", "proxy", "confirm"])
def test_failing_menu_says_so_without_logging_what_was_chosen(election, caplog, name, answered):
    async def run():
        menu, click = _menus(election)[name], _click(answered=answered)
        item = menu.children[0]
        item.callback = AsyncMock(side_effect=RuntimeError(SECRET))
        item._run_checks = AsyncMock(return_value=True)
        item._refresh_state = MagicMock()
        await menu._scheduled_task(item, click)
        return click

    with caplog.at_level(logging.DEBUG):
        click = asyncio.run(run())
    answer = click.followup.send if answered else click.response.send_message
    answer.assert_awaited_once_with(FAILURE, ephemeral=True)
    assert "RuntimeError" in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("form", ["RankingModal", "GradesModal", "SuggestModal"])
def test_failing_form_says_so_without_logging_what_was_typed(election, caplog, form):
    async def run():
        args = (election,) if form == "SuggestModal" else (election, None)
        modal, submit = getattr(bot, form)(*args), _click()
        modal.on_submit = AsyncMock(side_effect=RuntimeError(SECRET))
        modal._refresh = MagicMock()
        await modal._scheduled_task(submit, [], {})
        return submit

    with caplog.at_level(logging.DEBUG):
        submit = asyncio.run(run())
    submit.response.send_message.assert_awaited_once_with(FAILURE, ephemeral=True)
    assert "RuntimeError" in caplog.text and SECRET not in caplog.text


def test_every_menu_form_and_persistent_button_explains_its_failures():
    ours = {cls for cls in _subclasses(discord.ui.View) if cls.__module__ == "bot"}
    assert ours - {bot._Menu} and all(issubclass(cls, bot._Menu) for cls in ours)
    forms = {cls for cls in _subclasses(discord.ui.Modal) if cls.__module__ == "bot"}
    assert forms - {bot._Form} and all(issubclass(cls, bot._Form) for cls in forms)
    buttons = {cls for cls in _subclasses(discord.ui.DynamicItem) if cls.__module__ == "bot"}
    assert len(buttons) == 12 and all(hasattr(cls.callback, "__wrapped__") for cls in buttons)


def test_failing_vote_button_says_so(election, monkeypatch):
    monkeypatch.setattr(bot.services, "accepts_votes", MagicMock(side_effect=RuntimeError(SECRET)))
    click = _click()
    asyncio.run(bot.VoteButton(election.id).callback(click))
    click.response.send_message.assert_awaited_once_with(FAILURE, ephemeral=True)


def test_failing_answer_does_not_raise_again(election, monkeypatch):
    click = _click()
    click.response.send_message.side_effect = ConnectionResetError()
    asyncio.run(bot._report_failure(click, RuntimeError(), "A test"))


def test_failing_command_keeps_its_answer_and_names_itself_in_the_log(caplog):
    click = _click()
    click.command = SimpleNamespace(qualified_name="election close")
    error = bot.app_commands.CommandInvokeError(MagicMock(), RuntimeError(SECRET))
    error.__cause__ = RuntimeError(SECRET)
    asyncio.run(bot.on_tree_error(click, error))
    click.response.send_message.assert_awaited_once_with(FAILURE, ephemeral=True)
    assert "/election close failed: RuntimeError" in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("name", ["one", "approval", "ballots", "proxy"])
@pytest.mark.parametrize("clicked", [False, True])
def test_expired_menu_is_disabled(election, name, clicked):
    async def run():
        opened, click = _click(), _click()
        menu = _menus(election)[name].sent_by(opened)
        if clicked:
            assert await menu.interaction_check(click)
        await menu.on_timeout()
        if clicked:
            opened.edit_original_response.assert_not_awaited()
            click.followup.edit_message.assert_awaited_once_with(77, view=menu)
        else:
            opened.edit_original_response.assert_awaited_once_with(view=menu)
        assert all(item.disabled for item in menu.children)
        assert menu.children[0].placeholder == "This menu has expired. Open it again."

    asyncio.run(run())


def test_expired_menu_explains_itself_whatever_it_shows(election):
    async def run():
        chosen = bot.ApprovalView(election, ["Alpha"])
        assert any(option.default for option in chosen.select.options)
        chosen.expire()
        assert not any(option.default for option in chosen.select.options)
        # Only a button, which has no room for a text
        assert bot.ProxyView(election, "100", can_give=False).expire() == {
            "content": "This menu has expired. Open it again.", "view": None,
        }

    asyncio.run(run())


def test_log_says_what_the_disk_refused_and_which_command_is_gone(caplog):
    click = _click()
    asyncio.run(bot._report_failure(click, sqlite3.OperationalError("database is locked"), "X"))
    assert "database is locked" in caplog.text
    asyncio.run(bot.on_tree_error(click, bot.app_commands.CommandNotFound("old", ["election"])))
    assert "/election old failed: CommandNotFound" in caplog.text


def test_expired_confirmation_says_that_nothing_changed(election):
    async def run():
        opened = _click()
        await _menus(election)["confirm"].sent_by(opened).on_timeout()
        return opened.edit_original_response.await_args.kwargs

    assert asyncio.run(run()) == {
        "content": "This confirmation has expired. Nothing was changed.",
        "view": None,
    }


def test_failing_confirmation_says_so_and_loses_its_button(election):
    async def run():
        click = _click(answered=True)
        view = bot.ConfirmView(1, "Do it", AsyncMock(side_effect=RuntimeError(SECRET)))
        await view.children[0].callback(click)
        assert view.is_finished()
        click.followup.send.assert_awaited_once_with(FAILURE, ephemeral=True)
        click.edit_original_response.assert_awaited_once_with(view=None)

    asyncio.run(run())


def test_menu_that_did_its_job_does_not_come_back(election):
    async def run():
        one = bot.PickOneView(election)
        one.select._values = ["0"]
        await one.on_select(_click())
        election.ballot_kind, election.ballots = "approval", {}
        approval = bot.ApprovalView(election, None)
        approval.select._values = ["0"]
        click = _click()
        await approval.on_select(click)
        proxy = bot.ProxyView(election, "100")
        await proxy.on_revoke(_click(200))
        assert one.is_finished() and approval.is_finished() and proxy.is_finished()
        # The new approval menu can still be used, and expires in turn.
        new = click.response.edit_message.await_args.kwargs["view"]
        assert not new.is_finished() and new.edit_message is click.edit_original_response

    asyncio.run(run())


def test_refused_proxy_change_leaves_the_menu_usable(election, monkeypatch):
    monkeypatch.setattr(bot, "_is_eligible", MagicMock(return_value=False))

    async def run():
        view = bot.ProxyView(election, None)
        view.select._values = [SimpleNamespace(id=5)]
        await view.on_select(_click(300))
        assert not view.is_finished()

    asyncio.run(run())


def test_every_menu_sent_can_be_edited_when_it_expires(election):
    async def run():
        for user_id, button in ((300, bot.VoteButton), (300, bot.ProxyButton), (100, bot.VoteButton)):
            click = _click(user_id)
            await button(election.id).callback(click)
            call = click.followup.send.await_args or click.response.send_message.await_args
            assert call.kwargs["view"].edit_message is not None

    asyncio.run(run())


def test_messages_are_translated():
    for text in ("This menu has expired. Open it again.",
                 "This confirmation has expired. Nothing was changed."):
        assert text in i18n._FR
