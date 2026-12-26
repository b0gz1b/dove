"""Word grades for Majority Judgment (issue #210)."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_election_features import _interaction

import bot
import services
import voting as v
from store import Store

NAMES = ["Alpha", "Beta", "Gamma"]


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    return store


def _poll(store, rule="majority_judgment", names=NAMES, **settings):
    return asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Lunch", rule_key=rule,
        **({"option_lines": "\n".join(names)} | settings),
    ))


def _voter(user_id=100):
    interaction = _interaction(user_id)
    interaction.response.send_modal = AsyncMock()
    return interaction


def _menu(e, user_id=100):
    interaction = _voter(user_id)
    asyncio.run(bot.VoteButton(e.id).callback(interaction))
    reply = interaction.response.send_message.await_args
    assert reply.args[0] == reply.kwargs["view"].content(e)
    return reply.kwargs["view"]


def _press(menu, label):
    interaction = _voter()
    (button,) = [b for b in menu.children if getattr(b, "label", None) == label]
    asyncio.run(button.callback(interaction))
    return interaction.response.edit_message.await_args.kwargs


def _fields(embed):
    return {field.name: field.value for field in embed.fields}


def _french(store):
    asyncio.run(store.set_guild_setting(1, "language", "fr"))


@pytest.mark.parametrize(
    ("rule", "max_grade", "options"),
    [
        ("majority_judgment", None, {"max_grade": 5, "grade_words": True}),
        ("majority_judgment", 10, {"max_grade": 10}),
        ("majority_judgment", 5, {"max_grade": 5}),
        ("range", None, {"max_grade": 10}),
    ],
)
@pytest.mark.parametrize("collecting", [False, True])
def test_words_are_the_default_and_numbers_stay_available(
    store, rule, max_grade, options, collecting
):
    e = _poll(store, rule, max_grade=max_grade, open_submissions=collecting)
    if collecting:
        numbers = None if options.get("grade_words") else options["max_grade"]
        assert services.copy_poll(e)[0]["max_grade"] == numbers
        services.start_election(e)
    assert e.options == options
    settings, names, _ = services.copy_poll(e)
    copy = asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=1, **(settings | {
            "option_lines": "\n".join(names), "open_submissions": False})
    ))
    assert copy.options == options


def test_a_poll_from_before_the_words_keeps_its_numbers(store):
    e = _poll(store, max_grade=10, open_submissions=True)
    assert e.options["pending_max_grade"] == 10 and "grade_words" not in e.options
    services.start_election(e)
    assert "from **0** (worst) to **10**" in bot.poll_embed(e).description
    interaction = _voter()
    asyncio.run(bot.VoteButton(e.id).callback(interaction))
    assert isinstance(interaction.response.send_modal.await_args.args[0], bot.GradesModal)


def test_grade_by_clicking_then_change_a_grade(store):
    e = _poll(store)
    assert "from **Reject** to **Excellent**" in bot.poll_embed(e).description
    menu = _menu(e)
    assert menu.save_button.disabled and "Choose a grade for **Alpha**" in menu.content(e)
    _press(menu, "Good")
    text = _press(menu, "Reject")["content"]
    assert "Alpha: **Good**" in text and "Beta: **Reject**" in text
    assert "for **Gamma**" in text and menu.save_button.disabled
    text = _press(menu, "Excellent")["content"]
    assert "Every option has a grade" in text and not menu.save_button.disabled

    menu.select._values = ["1"]
    asyncio.run(menu.on_select(_voter()))
    _press(menu, "Fairly good")
    assert not e.ballots
    saved = _press(menu, "Save")
    assert saved["view"] is None and "Beta: **Fairly good**" in saved["content"]
    assert Store(store.path).get(e.id).ballots == {"100": {"Alpha": 3, "Beta": 2, "Gamma": 5}}

    again = _menu(e)  # starts from the saved ballot
    assert "Gamma: **Excellent**" in again.content(e) and not again.save_button.disabled


def test_an_unfinished_ballot_cannot_be_saved(store):
    e = _poll(store)
    menu = _menu(e)
    asyncio.run(menu.on_save(_voter()))
    assert not e.ballots and not menu.is_finished()


def test_a_proxy_ballot_and_a_blank_one(store):
    e = _poll(store, blank_ballots=True)
    e.procurations = {"200": "100"}
    menu = bot.ProxyBallotView(e, ["200"], include_own=True)
    menu.select._values = ["200"]
    interaction = _voter()
    asyncio.run(menu.on_select(interaction))
    grades = interaction.response.send_message.await_args.kwargs["view"]
    assert "Ballot for" in grades.content(e)
    for _ in NAMES:
        _press(grades, "Poor")
    _press(grades, "Save")
    assert e.proxy_ballots == {"100": {"200": dict.fromkeys(NAMES, 1)}}
    _press(_menu(e, 300), "Cast a blank ballot")
    assert v.blank_ballot() in e.ballots.values()


BALLOTS = {
    "1": {"Alpha": 5, "Beta": 3, "Gamma": 0},
    "2": {"Alpha": 3, "Beta": 3, "Gamma": 5},
    "3": {"Alpha": 5, "Beta": 0, "Gamma": 0},
    "4": v.blank_ballot(),
}


def test_results_show_medians_and_how_many_gave_each_grade(store):
    e = _poll(store, public_ballots=True)
    e.ballots = dict(BALLOTS)
    services.close_election(e)
    outcome = bot.tally(e)
    numbers = v.evaluate("majority_judgment", "grades", list(BALLOTS.values())[:3], NAMES,
                         {"max_grade": 5}, seed=e.tie_break_seed)
    assert outcome == numbers  # the words change nothing in the count

    fields = _fields(bot.results_embed(e, outcome))
    assert fields["Full ranking"].splitlines()[:3] == [
        "`1.` **Alpha** — median grade: Excellent", "`2.` **Beta** — median grade: Good",
        "`3.` **Gamma** — median grade: Reject"]
    assert "Excellent" in fields["Median grade"] and "/" not in fields["Median grade"]
    assert fields["Grades given"].splitlines() == [
        "**Alpha**: Excellent (2), Good (1)", "**Beta**: Good (2), Reject (1)",
        "**Gamma**: Excellent (1), Reject (2)"]

    data = json.loads(json.dumps(bot.export_data(e, outcome, identified=False)))
    assert data["poll"]["grade_words"][5] == "Excellent"
    publisher = _voter(99)
    asyncio.run(bot.ballots.callback(publisher, e.id))
    assert "Alpha: **Excellent**" in publisher.response.send_message.await_args.args[0]


def test_french(store):
    _french(store)
    e = _poll(store)
    menu = _menu(e)
    labels = [b.label for b in menu.children if getattr(b, "label", None)]
    assert labels[:6] == ["Excellent", "Très bien", "Bien", "Assez bien", "Passable", "À rejeter"]
    e.ballots = dict(BALLOTS)
    services.close_election(e)
    fields = _fields(bot.results_embed(e, bot.tally(e)))
    assert "mention médiane : Bien" in fields["Classement complet"]
    assert "**Beta** : Bien (2), À rejeter (1)" in fields["Mentions attribuées"]


@pytest.mark.parametrize("language", ["en", "fr"])
def test_everything_fits_with_25_long_names(store, language):
    if language == "fr":
        _french(store)
    names = [f"{chr(97 + i)}" + "_*" * 29 for i in range(25)]
    e = _poll(store, names=names)
    menu = _menu(e)
    for grade in [4] * 25:
        asyncio.run(menu.on_grade(_voter(), grade=grade))
        assert len(menu.content(e)) <= 2000
    asyncio.run(menu.on_save(_voter()))
    assert len(e.ballots) == 1
    for row in range(4):
        assert sum(item.row == row for item in menu.children) <= 5
    e.ballots = {str(n): {c: n for c in names} for n in range(6)}
    services.close_election(e)
    for page in bot._result_pages(bot.results_embed(e, bot.tally(e)), 1):
        assert len(page) <= 6000 and all(len(f.value) <= 1024 for f in page.fields)


@pytest.mark.parametrize("rule", ["majority_judgment", "range"])
def test_learn_explains_the_grades(store, rule):
    interaction = _voter()
    asyncio.run(bot.learn.callback(interaction, SimpleNamespace(value=rule)))
    text = str(interaction.response.send_message.await_args.kwargs["embed"].to_dict())
    assert ("Option A: Very good" in text) is (rule == "majority_judgment")


def test_both_languages_have_the_same_scale():
    english, french = v.GRADE_WORDS["en"], v.GRADE_WORDS["fr"]
    assert len(english) == len(french) == len(set(english)) == len(set(french)) == 6


def test_a_double_click_does_not_grade_the_next_option(store):
    e = _poll(store)
    menu = _menu(e)
    good = menu.word_buttons[3]
    click = _voter()
    click.data = {"custom_id": good.custom_id}
    second = _voter()
    second.data = dict(click.data)  # sent before the menu was updated
    asyncio.run(good.callback(click))
    asyncio.run(good.callback(second))
    assert menu.grades == {"Alpha": 3} and menu.option == "Beta"
    second.response.edit_message.assert_awaited_once()  # shows the current buttons

    third = _voter()
    third.data = {"custom_id": good.custom_id}
    asyncio.run(good.callback(third))
    assert menu.grades == {"Alpha": 3, "Beta": 3}
