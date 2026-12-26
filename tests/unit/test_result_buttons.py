"""Buttons under posted results: the rounds of a count, and counting again without options."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from test_count_details import EXAMPLE
from test_election_features import _election, _interaction

import bot
import counting
import i18n
from store import Store


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    return store


def _closed(store, ballots=EXAMPLE, **kwargs):
    defaults = {"rule_key": "irv", "ballot_kind": "ranking", "candidates": ["A", "B", "C"],
                "status": "closed"}
    e = _election(store, **{**defaults, **kwargs})
    e.ballots = {str(100 + i): ballot for i, ballot in enumerate(ballots)}
    e.tie_break_seed, e.rules_version = "seed", 1
    return e


def _click(user_id=100, **kwargs):
    interaction = _interaction(user_id, **kwargs)
    interaction.response.is_done = MagicMock(return_value=True)
    return interaction


def _labels(call):
    view = call.kwargs.get("view")
    return [item.item.label for item in view.children] if view else []


def _post(e):
    channel = MagicMock()
    channel.send = AsyncMock()
    client = MagicMock()
    client.get_channel.return_value = channel
    asyncio.run(bot._publish_results(client, e, bot.tally(e)))
    return channel.send.await_args_list


def _show_count(e, click):
    asyncio.run(bot.CountButton(e.id).callback(click))
    return click.followup.send.await_args


def _text(embed):
    return "\n".join([embed.title or "", embed.description or "",
                      *(f"{f.name}\n{f.value}" for f in embed.fields)])


@pytest.mark.parametrize("rule_key", ["irv", "coombs", "baldwin", "nanson", "kim_roush"])
def test_posted_results_have_the_count_button(store, rule_key):
    (call,) = _post(_closed(store, rule_key=rule_key))
    assert "Show the count" in _labels(call)


def test_other_methods_have_no_count_button(store):
    (call,) = _post(_closed(store, rule_key="borda"))
    assert "Show the count" not in _labels(call)


def test_buttons_go_on_the_last_page_and_resumed_pages_keep_them(store, monkeypatch):
    e = _closed(store)
    e.message_id = 1234567890123456789
    pages = [discord.Embed(title=str(n)) for n in range(3)]
    monkeypatch.setattr(bot, "_result_pages", lambda *_: pages)
    calls = _post(e)
    assert [bool(_labels(call)) for call in calls] == [False, False, True]
    assert [call.kwargs["nonce"] for call in calls] == [f"r{e.message_id}-{n}" for n in (1, 2, 3)]
    e.pending_results_page = 2
    (call,) = _post(e)
    assert _labels(call) and call.kwargs["nonce"] == f"r{e.message_id}-3"
    assert len(call.kwargs["nonce"]) <= 25  # Discord's limit


def test_results_command_has_the_buttons_except_for_a_recount(store):
    e = _closed(store)
    for recompute in (False, True):
        click = _click()
        asyncio.run(bot.results.callback(click, e.id, recompute=recompute))
        assert bool(_labels(click.followup.send.await_args)) is not recompute


def test_count_is_shown_privately_round_by_round(store):
    e = _closed(store)
    click = _click()
    call = _show_count(e, click)
    assert call.kwargs["ephemeral"] is True
    first = _text(call.kwargs["embed"])
    assert "Round 1 of 2" in first and "✖ **C**: 2" in first and "**C** is eliminated." in first
    assert "100" not in first and "<@" not in first

    view = call.kwargs["view"]
    turn = _click()
    asyncio.run(view.next_button.callback(turn))
    second = _text(turn.edit_original_response.await_args.kwargs["embed"])
    assert "**B**: 5" in second and "**B** wins." in second
    assert view.next_button.disabled and not view.previous_button.disabled


def test_count_in_french(store):
    e = _closed(store)
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    text = _text(_show_count(e, _click()).kwargs["embed"])
    assert "Tour 1 sur 2" in text and "**C** est éliminée." in text


@pytest.mark.parametrize("seed", ["seed", None])
def test_settled_ties_are_said(store, seed):
    e = _closed(store, ballots=[[["A"], ["B"]], [["B"], ["A"]]], candidates=["A", "B"])
    e.tie_break_seed = seed
    text = _text(_show_count(e, _click()).kwargs["embed"])
    assert ("random draw (seed `seed`)" if seed else "alphabetical order") in text


@pytest.mark.parametrize("rule_key", ["irv", "coombs", "baldwin", "nanson", "kim_roush"])
def test_largest_rounds_fit_in_a_message(store, rule_key):
    candidates = [f"{n:02}" + "*" * 58 for n in range(25)]
    ballots = [[[c] for c in candidates[n:] + candidates[:n]] for n in range(0, 25, 3)]
    e = _closed(store, ballots=ballots, rule_key=rule_key, candidates=candidates, title="*" * 200)
    rounds = bot.v.count_rounds(rule_key, ballots, candidates, seed="seed")
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    for page in range(len(rounds)):
        embed = bot.round_embed(e, rounds, page)
        assert len(embed) <= 6000 and len(embed.title) <= 256 and len(embed.fields) <= 25
        assert all(len(f.value) <= 1024 for f in embed.fields)


def test_deleted_or_hidden_poll_gives_nothing_away(store):
    e = _closed(store)
    hidden = _click()
    hidden.channel_id = 11
    channel = MagicMock()
    channel.permissions_for.return_value = discord.Permissions.none()
    hidden.guild.get_channel_or_thread.return_value = channel
    call = _show_count(e, hidden)
    assert call.args[0] == f"There is no poll #{e.id} on this server."

    button = bot.CountButton(e.id)
    asyncio.run(store.delete(e))
    gone = _click()
    asyncio.run(button.callback(gone))
    assert gone.followup.send.await_args.args[0] == "Poll not found."


def _open_withdrawal(e, click):
    asyncio.run(bot.WithdrawButton(e.id).callback(click))
    return click.followup.send.await_args


def _choose(view, *numbers, click=None):
    click = click or _click(99)
    view.select._values = [str(n) for n in numbers]
    asyncio.run(view.on_select(click))
    return click.edit_original_response.await_args


def _publish(view, click, channel):
    click.client.get_channel.return_value = channel
    asyncio.run(view.on_publish(click))


@pytest.mark.parametrize("rule_key, offered", [
    ("irv", True), ("borda", True), ("kapproval", False), ("positional", False),
    ("plurality", False), ("veto", False), ("approval", True), ("range", True),
])
def test_withdrawal_is_offered_when_ballots_allow_it(store, rule_key, offered):
    e = _closed(store, rule_key=rule_key)
    view = bot._results_view(e, bot.v.Outcome(rule_key, ["A"], [["A"]], None)).get("view")
    labels = [item.item.label for item in view.children] if view else []
    assert ("An option is no longer possible" in labels) is offered


@pytest.mark.parametrize("user_id, manage_guild, allowed", [
    (99, False, True), (100, True, True), (100, False, False),
])
def test_withdrawal_is_for_people_who_can_publish_ballots(store, user_id, manage_guild, allowed):
    e = _closed(store)
    call = _open_withdrawal(e, _click(user_id, manage_guild=manage_guild))
    assert call.kwargs["ephemeral"] is True
    assert ("view" in call.kwargs) is allowed
    if not allowed:
        assert "Only the poll creator" in call.args[0]


def test_rights_are_checked_again_at_each_click(store):
    e = _closed(store)
    view = _open_withdrawal(e, _click(99)).kwargs["view"]
    assert _choose(view, 1, click=_click(100)) is None
    _choose(view, 1)
    channel = MagicMock()
    channel.send = AsyncMock()
    _publish(view, _click(100), channel)
    channel.send.assert_not_awaited()


def test_preview_then_publish(store):
    e = _closed(store)
    before = bot.tally(e)
    view = _open_withdrawal(e, _click(99)).kwargs["view"]
    assert view.publish_button.disabled

    shown = _choose(view, 1)
    assert shown.kwargs["embed"].description == "Without **B**, the winner is **C**."
    assert not view.publish_button.disabled

    channel = MagicMock()
    channel.send = AsyncMock()
    click = _click(99)
    _publish(view, click, channel)
    posted = channel.send.await_args.kwargs["embed"]
    assert ("**B** was withdrawn after the vote. Counted again without it, with the same "
            "ballots and the same method.") in posted.description
    assert "Result: **C**" in posted.description
    assert "not a new vote" in posted.description
    assert view.is_finished() and click.edit_original_response.await_args.kwargs["view"] is None
    assert e.candidates == ["A", "B", "C"] and bot.tally(e).winners == before.winners == ["B"]


def test_failed_publication_can_be_tried_again(store):
    e = _closed(store)
    view = _open_withdrawal(e, _click(99)).kwargs["view"]
    _choose(view, 1)
    channel = MagicMock()
    channel.send = AsyncMock(side_effect=[OSError("down"), None])
    failed = _click(99)
    _publish(view, failed, channel)
    assert "couldn't be posted" in failed.followup.send.await_args.args[0]
    _publish(view, _click(99), channel)
    assert channel.send.await_count == 2 and view.is_finished()


def test_nothing_to_count_with_one_option_left(store):
    e = _closed(store)
    view = _open_withdrawal(e, _click(99)).kwargs["view"]
    assert view.select.max_values == 2
    text = _choose(view, 0, 1).kwargs["embed"].description
    assert text == "Only **C** would be left, so there is nothing to count again."
    assert view.publish_button.disabled


def test_deleted_poll_cannot_be_counted_again(store):
    e = _closed(store)
    view = _open_withdrawal(e, _click(99)).kwargs["view"]
    asyncio.run(store.delete(e))
    click = _click(99)
    assert _choose(view, 1, click=click) is None
    assert click.followup.send.await_args.args[0] == "Poll not found."


def test_longest_new_count_fits(store):
    candidates = [f"{n:02}" + "*" * 58 for n in range(25)]
    e = _closed(store, ballots=[[candidates]], candidates=candidates, title="*" * 200)
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    for split in (1, 12, 23):
        removed, winners = candidates[:split], candidates[split:]
        outcome = bot.v.Outcome("irv", winners, [winners], None, tie_break_decided=True)
        for embed in (bot.withdrawal_preview(e, removed, outcome),
                      bot.withdrawal_embed(e, removed, outcome)):
            assert len(embed) <= 6000 and len(embed.description) <= 4096


def test_new_buttons_are_registered_and_translated():
    assert bot.WithdrawButton.__discord_ui_compiled_template__.fullmatch("results:without:12")
    assert bot.CountButton.__discord_ui_compiled_template__.fullmatch("results:count:12")
    assert "Show the count" in i18n._FR


def _withdraw_view(e, removed):
    view = bot.WithdrawView(e)
    view.selected = view.previewed = removed
    view.nonce = "abc"
    return view


def test_second_click_that_arrives_late_does_not_publish_again(store):
    e = _closed(store)

    async def run():
        view, channel = _withdraw_view(e, ["B"]), MagicMock()
        channel.send = AsyncMock()
        first, late = _click(99), _click(99)
        for click in (first, late):
            click.client.get_channel = MagicMock(return_value=channel)

        async def slow_defer():
            await view.on_publish(first)

        late.response.defer = slow_defer  # the first click is handled in the meantime
        await view.on_publish(late)
        channel.send.assert_awaited_once()
        assert channel.send.await_args.kwargs["nonce"] == "abc"

    asyncio.run(run())


def test_outdated_choices_are_not_counted(store, monkeypatch):
    e = _closed(store, candidates=["A", "B", "C", "D"], ballots=[[["A"], ["B"], ["C"], ["D"]]])
    counted = []
    evaluate = bot.v.evaluate

    def spy(rule, kind, ballots, names, *args, **kwargs):
        counted.append(names)
        return evaluate(rule, kind, ballots, names, *args, **kwargs)

    monkeypatch.setattr(bot.v, "evaluate", spy)

    async def run():
        view = bot.WithdrawView(e)
        lock = counting._count_locks.setdefault(e.guild_id, asyncio.Lock())
        async with lock:  # another count is running
            tasks = []
            for index in "012":
                view.select._values = [index]
                tasks.append(asyncio.create_task(view.on_select(_click(99))))
                for _ in range(5):
                    await asyncio.sleep(0)
        await asyncio.gather(*tasks)
        return view.previewed

    assert asyncio.run(run()) == ["C"]
    assert counted == [["A", "B", "D"]]
