"""Private answers follow the member's Discord language, public messages the server's (#212)."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from test_election_features import _interaction

import bot
import services
from store import Store

ENGLISH, FRENCH = discord.Locale.british_english, discord.Locale.french


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A French server."""
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "_close_locks", {})
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    return store


def _poll(store, rule="plurality", **settings):
    e = asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Lunch", rule_key=rule,
        **({"candidates": "Alpha, Beta"} | settings),
    ))
    e.message_id = 500
    return e


def _member(user_id=100, locale=ENGLISH, channel=None):
    interaction = _interaction(user_id, channel)
    interaction.locale = locale
    interaction.response.send_modal = AsyncMock()
    interaction.response.is_done = lambda: False
    return interaction


async def _click(menu, item, interaction):
    """Click like Discord does: the menu first checks the interaction."""
    assert await menu.interaction_check(interaction)
    await item.callback(interaction)


async def _command(interaction, command, *arguments, **settings):
    assert await bot.bot.tree.interaction_check(interaction)
    await command.callback(interaction, *arguments, **settings)


@pytest.fixture
def shown(monkeypatch):
    """Everything posted or edited in the poll's channel."""
    texts = []

    async def post(content=None, *, embed=None, view=None, **_):
        texts.append(" ".join([
            content or "", str(embed.to_dict()) if embed else "",
            *(item.item.label if isinstance(item, discord.ui.DynamicItem) else item.label
              for item in (view.children if view else [])),
        ]))
        return SimpleNamespace(id=700)

    channel = MagicMock(send=post)
    channel.get_partial_message = MagicMock(return_value=SimpleNamespace(edit=post))
    real_sleep = asyncio.sleep
    monkeypatch.setattr(bot.asyncio, "sleep", lambda _: real_sleep(0))
    return SimpleNamespace(channel=channel, texts=texts)


async def _settle():
    while bot._refresh_tasks:
        await asyncio.gather(*bot._refresh_tasks.values())


def test_an_english_member_votes_on_a_french_server(store, shown):
    e = _poll(store)

    async def vote():
        opened = _member(channel=shown.channel)
        await bot.VoteButton(e.id).callback(opened)
        reply = opened.response.send_message.await_args
        assert reply.args[0] == "Pick one:"
        menu = reply.kwargs["view"]
        assert menu.select.placeholder == "Vote for an option…"
        menu.select._values = ["0"]
        clicked = _member(channel=shown.channel)
        await _click(menu, menu.select, clicked)
        assert "Ballot saved" in clicked.response.edit_message.await_args.kwargs["content"]
        await _settle()  # the refresh was started while answering in English

    asyncio.run(vote())
    assert "Bulletins : 1" in shown.texts[-1] and "Voter" in shown.texts[-1]
    assert "Vote for one" not in shown.texts[-1]


@pytest.mark.parametrize(
    ("locale", "server", "answer"),
    [
        (ENGLISH, "fr", "This poll is closed."),
        (discord.Locale.american_english, "fr", "This poll is closed."),
        (FRENCH, "en", "Ce sondage est clôturé."),
        (discord.Locale.german, "fr", "Ce sondage est clôturé."),
        (discord.Locale.german, "en", "This poll is closed."),
        (None, "fr", "Ce sondage est clôturé."),
    ],
)
def test_which_language_answers(store, locale, server, answer):
    asyncio.run(store.set_guild_setting(1, "language", server))
    e = _poll(store)
    services.close_election(e)
    interaction = _member(locale=locale)
    asyncio.run(bot.VoteButton(e.id).callback(interaction))
    text = interaction.response.send_message.await_args.args[0]
    assert text == answer


def test_one_answer_does_not_change_the_language_of_the_next(store):
    e = _poll(store)
    services.close_election(e)

    async def both():
        members = [_member(locale=ENGLISH), _member(101, locale=FRENCH), _member(102, None)]
        # Discord's library runs each interaction in its own task.
        await asyncio.gather(*(
            asyncio.create_task(bot.VoteButton(e.id).callback(member)) for member in members
        ))
        return [m.response.send_message.await_args.args[0] for m in members]

    english, french, other = asyncio.run(both())
    assert english == "This poll is closed." and french == other != english


def test_forms_and_their_refusals(store):
    e = _poll(store, "range")

    async def run():
        opened = _member()
        await bot.VoteButton(e.id).callback(opened)
        form = opened.response.send_modal.await_args.args[0]
        assert form.title.startswith("Grade:")
        form.field._value = "nonsense"
        sent = _member()
        assert await form.interaction_check(sent)
        await form.on_submit(sent)
        return sent.response.send_message.await_args

    reply = asyncio.run(run())
    assert reply.args[0].startswith("Couldn't read")
    assert reply.kwargs["view"].children[0].label == "Correct my ballot"


def test_a_failure_is_explained_in_the_language_of_the_member(store, monkeypatch):
    e = _poll(store)
    monkeypatch.setattr(services, "accepts_votes", MagicMock(side_effect=RuntimeError))
    interaction = _member()
    asyncio.run(bot.VoteButton(e.id).callback(interaction))
    assert interaction.response.send_message.await_args.args[0].startswith("Something went wrong")


def test_a_menu_expires_in_the_language_it_was_opened_in(store):
    e = _poll(store)

    async def open_menu():
        opened = _member()
        await bot.VoteButton(e.id).callback(opened)
        menu = opened.response.send_message.await_args.kwargs["view"]
        menu.edit_message = AsyncMock()
        return menu

    async def run():
        menu = await asyncio.create_task(open_menu())
        await menu.on_timeout()  # from another task, without a member
        assert menu.select.placeholder == "This menu has expired. Open it again."

    asyncio.run(run())


def test_what_others_read_stays_in_the_language_of_the_server(store, shown):
    e = _poll(store, public_ballots=True)
    e.ballots = {"100": "Alpha"}

    async def run():
        creator = _member(99, channel=shown.channel)
        await _command(creator, bot.close, e.id)
        assert creator.followup.send.await_args.args[0].startswith("Poll closed.")

        for command in (bot.results, bot.ballots):  # in the poll's channel: public
            creator = _member(99, channel=shown.channel)
            await _command(creator, command, e.id)
            calls = [*creator.followup.send.await_args_list,
                     *creator.response.send_message.await_args_list]
            assert not any(call.kwargs["ephemeral"] for call in calls)
            shown.texts.extend(
                str(call.kwargs["embed"].to_dict()) if "embed" in call.kwargs else call.args[0]
                for call in calls
            )

    asyncio.run(run())
    assert len(shown.texts) >= 4
    for text in shown.texts:
        assert any(word in text for word in ("Ce sondage est", "Résultat", "Bulletin 1"))
        assert "Result:" not in text and "Ballot 1" not in text and "Full ranking" not in text


def test_private_results_follow_the_member(store, monkeypatch):
    e = _poll(store)
    e.ballots = {"100": "Alpha"}
    services.close_election(e)
    monkeypatch.setattr(bot, "_is_elsewhere", lambda *_: True)
    interaction = _member()
    asyncio.run(_command(interaction, bot.results, e.id))
    reply = interaction.followup.send.await_args.kwargs
    assert reply["ephemeral"] and "Result: **Alpha**" in reply["embed"].description


def test_a_new_poll_and_a_suggestion_are_posted_in_the_language_of_the_server(store, shown):
    async def run():
        interaction = _member(99, channel=shown.channel)
        interaction.response.send_message.return_value = SimpleNamespace(message_id=5)
        await _command(
            interaction, bot.create, title="Films", rule=SimpleNamespace(value="plurality"),
            open_submissions=True,
        )
        poll = interaction.response.send_message.await_args.kwargs["embed"]
        assert "Proposez des options" in poll.description
        (e,) = store.elections.values()
        member = _member(channel=shown.channel)
        await _command(member, bot.suggest, e.id, "Dune")
        assert "sent for approval" in member.followup.send.await_args.args[0]

    asyncio.run(run())
    assert "Un membre" in shown.texts[0] and "A member" not in shown.texts[0]
    assert "Accept" not in shown.texts[0].replace("Accepter", "")


def test_direct_messages_keep_the_language_of_the_server(store, monkeypatch):
    e = _poll(store)
    monkeypatch.setattr(bot, "_member_can_see", AsyncMock(return_value=True))

    async def run():
        interaction = _member(100)
        bot._answer_in_language_of(interaction)
        holder = MagicMock(spec=discord.Member, id=200, bot=False)
        await bot._change_proxy(interaction, e, holder)
        assert "now has your proxy" in interaction.followup.send.await_args.args[0]
        await bot._change_proxy(interaction, e, None)
        (gave, took) = interaction.direct_messages[200]
        assert "vous a donné sa procuration" in gave and "a repris sa procuration" in took

        e.procurations = {"300": "200"}
        client = interaction.client
        bot._schedule_proxy_notices(client, e)  # started while answering in English
        await asyncio.gather(*bot._notice_tasks)
        assert "Le vote est ouvert" in interaction.direct_messages[200][-1]

        interaction = _member(200)
        bot._answer_in_language_of(interaction)
        await bot._decline_proxy(interaction, e, "300")
        assert "a refusé votre procuration" in interaction.direct_messages[300][0]

    asyncio.run(run())


def test_dates_are_named_in_the_language_of_the_server(store, shown):
    year = time.gmtime().tm_year + 1
    e = _poll(store, "approval", candidates=None, time_zone="Europe/Paris", manual_start=True,
              option_lines=f"{year}-03-09 20:00\n{year}-03-10 20:00")
    before = e.candidates[0]

    async def run():
        interaction = _member(99, channel=shown.channel)
        menu = bot.CorrectOptionsView(e)
        form = bot.RenameOptionForm(menu, before)
        form.field._value = f"{year}-03-11 20:00"
        assert await form.interaction_check(interaction)
        await form.on_submit(interaction)
        assert "renamed to" in interaction.followup.send.await_args.args[0]

    asyncio.run(run())
    assert "mars" in e.candidates[0] and e.candidates[0] != before


def test_the_answer_to_close_is_private(store, shown):
    e = _poll(store)
    creator = _member(99, channel=shown.channel)
    asyncio.run(_command(creator, bot.close, e.id))
    creator.response.defer.assert_awaited_once_with(ephemeral=True)


def test_a_failure_of_public_results_is_told_in_the_language_of_the_server(store, monkeypatch):
    e = _poll(store)
    services.close_election(e)
    monkeypatch.setattr(bot, "count_closed", AsyncMock(side_effect=RuntimeError))
    interaction = _member(99)
    interaction.response.is_done = lambda: True
    asyncio.run(_command(interaction, bot.results, e.id))
    assert interaction.followup.send.await_args.args[0].startswith("Un problème est survenu")


@pytest.mark.parametrize(("locale", "accepted"), [(FRENCH, True), (None, True), (ENGLISH, False)])
def test_a_date_that_reads_differently_in_english_is_refused(store, locale, accepted):
    year = time.gmtime().tm_year + 1
    poll = {
        "title": "Party", "rule_key": "approval", "open_submissions": False,
        "eligible_role_id": None, "time_zone": "Europe/Paris",
    }

    async def run():
        interaction = _member(99, locale)
        interaction.response.send_message.return_value = SimpleNamespace(message_id=5)
        bot._answer_in_language_of(interaction)
        return await bot._create_poll(
            interaction, **poll, option_lines=f"03/04/{year} 20:00\n25/04/{year} 20:00"
        )

    refusal = asyncio.run(run())
    assert (refusal is None) is accepted is bool(store.elections)
    if not accepted:
        assert "can be read two ways" in refusal
