"""Apps > Turn into a DOVE poll, on one of Discord's own polls (issue #220)."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import discord
import pytest
from test_copy_poll import _caller, _form, _reply, store  # noqa: F401

import bot
import i18n
import services
import voting as v


def _native(*answers, question="Where do we eat?"):
    poll = discord.Poll(question=question, duration=timedelta(hours=1))
    for text, emoji in answers or (("Pizza", None), ("Sushi", None)):
        poll.add_answer(text=text, emoji=emoji)
    return SimpleNamespace(id=700, poll=poll)


def _convert(message, interaction=None):
    interaction = interaction or _caller()
    asyncio.run(bot.convert_poll.callback(interaction, message))
    return interaction


def _submit(form, rule_key, *, title=None, options=None):
    interaction = _caller()
    form.title_field._value = form.title_field.default if title is None else title
    form.field._value = form.field.default if options is None else options
    form.method._values = [rule_key]
    asyncio.run(form.on_submit(interaction))
    return interaction


@pytest.mark.parametrize("rule_key", v.RULES_WITHOUT_SETTINGS)
def test_every_offered_method_creates_a_poll(store, rule_key):  # noqa: F811
    form = _form(_convert(_native(("Pizza, or pasta", None), ("Sushi: raw", "🍣"), ("Tacos", None))))
    assert form.title == "Turn into a DOVE poll"
    submitted = _submit(form, rule_key)

    (e,) = store.elections.values()
    assert (e.title, e.rule_key, e.status) == ("Where do we eat?", rule_key, "open")
    assert e.candidates == ["Pizza, or pasta", "Sushi: raw", "Tacos"]
    assert (e.creator_id, e.channel_id, e.message_id, e.closes_at) == (300, 10, 600, None)
    assert not e.ballots and not e.dummy and not e.public_ballots
    submitted.followup.send.assert_not_awaited()


def test_methods_that_need_a_setting_are_not_offered(store):  # noqa: F811
    form = _form(_convert(_native()))
    offered = {option.value for option in form.method.options}
    assert set(v.RULES) - offered == {"kapproval", "phragmen", "positional"}
    assert len(offered) <= 25 and form.method.required
    assert not any(option.default for option in form.method.options)


def test_the_form_says_that_votes_are_not_copied(store):  # noqa: F811
    form = _form(_convert(_native()))
    (note,) = [item for item in form.children if isinstance(item, discord.ui.TextDisplay)]
    assert "not copied" in note.content and len(form.children) <= 5


def test_a_refused_option_can_be_corrected_without_losing_the_rest(store):  # noqa: F811
    form = _form(_convert(_native(("A > B", None), ("C", None))))
    refused = _submit(form, "irv", title="My title")
    assert not store.elections
    view = refused.response.send_message.await_args.kwargs["view"]

    again = _caller()
    asyncio.run(view.on_edit(again))
    form = again.response.send_modal.await_args.args[0]
    assert (form.title_field.default, form.field.default) == ("My title", "A > B\nC")
    assert [option.value for option in form.method.options if option.default] == ["irv"]
    _submit(form, "schulze", options="A or B\nC")
    (e,) = store.elections.values()
    assert (e.title, e.rule_key, e.candidates) == ("My title", "schulze", ["A or B", "C"])


def test_long_questions_and_answers_without_text():
    settings, names = services.poll_from_discord("Why\n" + "x" * 296, [" a \n b ", "", "🍣"])
    assert settings["title"] == "Why " + "x" * 146 and names == ["a b", "🍣"]


def test_an_answer_with_only_an_emoji(store):  # noqa: F811
    form = _form(_convert(_native(("", "🍕"), ("Sushi", "🍣"))))
    assert form.field.default == "🍕\nSushi"


def test_other_messages_are_refused(store):  # noqa: F811
    assert "no Discord poll" in _reply(_convert(SimpleNamespace(id=1, poll=None)))


def test_someone_who_cannot_write_here_is_refused(store):  # noqa: F811
    assert "can't create polls" in _reply(_convert(_native(), _caller(send_messages=False)))


def test_permissions_are_checked_again_when_the_form_is_sent(store):  # noqa: F811
    form = _form(_convert(_native()))
    form.title_field._value, form.field._value = "Lunch", "Pizza\nSushi"
    form.method._values = ["approval"]
    late = _caller(send_messages=False)
    asyncio.run(form.on_submit(late))
    assert not store.elections
    assert "Pizza\nSushi" in late.response.send_message.await_args.kwargs["content"]


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_form_fits_discord_limits(store, language):  # noqa: F811
    asyncio.run(store.set_guild_setting(1, "language", language))
    form = _form(_convert(_native(*[("x" * 54 + str(n), None) for n in range(10)])))
    assert len(form.title) <= 45
    for option in form.method.options:
        assert 1 <= len(option.label) <= 100 and 1 <= len(option.description) <= 100
    if language == "fr":
        assert form.title == i18n._FR["Turn into a DOVE poll"]
