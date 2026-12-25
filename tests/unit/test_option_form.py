"""Option names with commas, semicolons and colons, typed one per line (issue #183)."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_election_features import _interaction

import bot
import i18n
import services
import voting as v
from store import Store

DUNE = "Dune: Part Two"
UGLY = "The Good, the Bad and the Ugly"
NAMES = [DUNE, UGLY, "Alien"]
TYPED = "\n".join(NAMES)


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    return store


def _caller(user_id=99):
    interaction = _interaction(user_id)
    interaction.response.send_modal = AsyncMock()
    interaction.response.send_message.return_value = SimpleNamespace(message_id=500)
    return interaction


def _command(rule="borda", **arguments):
    interaction = _caller()
    asyncio.run(bot.create.callback(
        interaction, title="Films", rule=SimpleNamespace(value=rule), **arguments
    ))
    return interaction


def _fill(form, text):
    """Submit a form with this text."""
    interaction = _caller()
    form.field._value = text
    asyncio.run(form.on_submit(interaction))
    return interaction


def _form(interaction):
    interaction.response.send_message.assert_not_awaited()
    return interaction.response.send_modal.await_args.args[0]


def _reply(interaction):
    reply = interaction.response.send_message.await_args
    assert reply.kwargs["ephemeral"]
    return reply


@pytest.mark.parametrize("rule", ["range", "borda"])
def test_create_vote_close_and_export(store, rule):
    form = _form(_command(rule))
    assert store.elections == {}
    submitted = _fill(form, f"  {DUNE}\n\n{UGLY}  \nAlien\n")

    (e,) = store.elections.values()
    assert e.candidates == NAMES and e.message_id == 500 and e.is_open
    embed = submitted.response.send_message.await_args.kwargs["embed"]
    assert all(name in embed.fields[0].value for name in NAMES)

    async def vote(user_id):
        if rule == "range":
            ballot = bot.GradesModal(e, None)
            ballot.field._value = f"{DUNE}: 7\n{UGLY}: 9\nAlien: 2"
        else:
            ballot = bot.RankingModal(e, None)
            ballot.field._value = f"{UGLY} > {DUNE} > 3"
        click = _caller(user_id)
        await ballot.on_submit(click)
        return click

    for user_id in (201, 202):
        assert "Ballot saved." in _reply(asyncio.run(vote(user_id))).args[0]
    services.close_election(e)
    outcome = bot.tally(e)
    assert outcome.winners == [UGLY]

    data = json.loads(json.dumps(bot.export_data(e, outcome, identified=False)))
    assert data["poll"]["options"] == NAMES
    assert data["results"]["winners"] == [UGLY]
    assert data["ballots"][0]["ballot"] == (
        {DUNE: 7, UGLY: 9, "Alien": 2} if rule == "range" else [[UGLY], [DUNE], ["Alien"]]
    )
    assert Store(store.path).get(e.id).candidates == NAMES


def test_the_form_keeps_every_setting(store):
    role = SimpleNamespace(id=5)
    form = _form(_command(
        "range", max_grade=5, duration_minutes=60, reminder_minutes=10, manual_start=True,
        public_ballots=True, dummy=True, eligible_role=role, max_suggestions=3,
    ))
    _fill(form, TYPED)

    (e,) = store.elections.values()
    assert e.status == "draft" and e.options == {"max_grade": 5, "duration_minutes": 60}
    assert (e.reminder_minutes, e.eligible_role_id, e.max_suggestions) == (10, 5, 3)
    assert e.public_ballots and e.dummy


@pytest.mark.parametrize(
    ("rule", "settings", "start"),
    [
        ("borda", {"reminder_minutes": 5}, "A reminder needs a duration"),
        ("borda", {"max_grade": 5}, "`max_grade` only applies"),
        ("positional", {}, "This method needs `points`"),
        ("positional", {"points": "1,2"}, "Points can't be negative or go up"),
        ("borda", {"start_at": "2000-01-01T00:00+00:00"}, "The start time must be in the future"),
    ],
)
def test_settings_are_refused_before_the_form_opens(store, rule, settings, start):
    interaction = _command(rule, **settings)

    assert _reply(interaction).args[0].startswith(start)
    interaction.response.send_modal.assert_not_awaited()
    assert store.elections == {}


def _retry(refusal):
    """Press the button of a refusal and return the form that opens."""
    view = _reply(refusal).kwargs["view"]
    click = _caller()

    async def press():
        await view.children[0].callback(click)

    asyncio.run(press())
    return view, click.response.send_modal.await_args.args[0]


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("Tea", "Give between 2 and 25 options, one per line."),
        ("Tea\ntea", "**tea** is listed twice."),
        (f"{DUNE}\nA > B", "“A > B” contains a character used for ranking (>). "
                           "Options can't contain `> = ~`."),
    ],
)
def test_refused_options_can_be_corrected(store, text, error):
    refusal = _fill(_form(_command()), text)
    assert _reply(refusal).args[0] == error
    assert store.elections == {}

    view, form = _retry(refusal)
    assert form.field.default == text

    async def resubmit():
        view.edit_message = AsyncMock()
        form.field._value = TYPED
        await form.on_submit(_caller())

    asyncio.run(resubmit())
    assert [e.candidates for e in store.elections.values()] == [NAMES]
    assert view.is_finished()
    view.edit_message.assert_awaited_once_with(view=None)


def test_settings_that_depend_on_the_options_keep_the_text(store):
    refusal = _fill(_form(_command("kapproval", k=3)), TYPED)

    assert _reply(refusal).args[0] == "`k` must be smaller than the number of options (3)."
    assert _retry(refusal)[1].field.default == TYPED


def test_a_role_deleted_while_typing_is_refused(store):
    form = _form(_command(eligible_role=SimpleNamespace(id=5)))
    interaction = _caller()
    interaction.guild.get_role.return_value = None
    form.field._value = TYPED
    asyncio.run(form.on_submit(interaction))

    reply = _reply(interaction).kwargs["content"]
    assert "no longer exists" in reply and TYPED in reply
    assert store.elections == {}


def test_french_texts(store):
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    form = _form(_command())

    assert (form.title, form.field.label) == ("Nouveau sondage", "Options, une par ligne")
    refusal = _fill(form, "Thé")
    assert _reply(refusal).args[0] == "Indiquez de 2 à 25 options, une par ligne."
    assert _reply(refusal).kwargs["view"].children[0].label == "Modifier les options"


@pytest.mark.parametrize("name", [DUNE, "Red; Green", "Yes, and"])
def test_suggested_options_accept_separators(name):
    assert v.parse_candidate_name(name) == name


def test_the_candidates_setting_works_as_before():
    assert v.parse_candidates(f"{UGLY},Alien") == [
        "The Good", "the Bad and the Ugly", "Alien"
    ]
    with pytest.raises(v.BallotError) as refusal:
        v.parse_candidates(f"{DUNE},Alien")

    assert str(refusal.value).endswith(
        "For names with `: ; ,`, leave `candidates` out and type one option per line."
    )
    assert "laissez `candidates` vide" in i18n.ballot_error(refusal.value, "fr")
    with pytest.raises(v.BallotError) as refusal:
        v.parse_candidates(DUNE, minimum=0)
    assert "leave `candidates` out" not in str(refusal.value)


@pytest.mark.parametrize(
    ("names", "text", "grades"),
    [
        (["Dune", DUNE], f"{DUNE}: 7\nDune: 2", {"Dune": 2, DUNE: 7}),
        (["Dune", DUNE], f"{DUNE} : 7, Dune = 2", {"Dune": 2, DUNE: 7}),
        ([UGLY, "Alien"], f"{UGLY}: 7,\nAlien: 2;", {UGLY: 7, "Alien": 2}),
        (["2: 5", "Alien"], "2: 5: 7\nAlien: 2", {"2: 5": 7, "Alien": 2}),
        (["Dune", "Dune: 2"], "Dune: 2: 7\nDune: 2", {"Dune": 2, "Dune: 2": 7}),
    ],
)
def test_grades(names, text, grades):
    assert v.parse_grades(text, names, 10) == grades


@pytest.mark.parametrize(
    ("names", "text"),
    [
        (["Alien", "2: 5"], "2: 5\nAlien: 2"),  # a name without a grade, not option 2 graded 5
        (["Dune: 2", "Alien"], "Dune: 2\nAlien: 2"),
        ([UGLY, "Alien"], f"{UGLY}: 7, Alien: 2"),
        ([UGLY, "Alien"], f"{UGLY}\nAlien: 2"),
    ],
)
def test_unreadable_grades(names, text):
    with pytest.raises(v.BallotError, match="Couldn't read") as refusal:
        v.parse_grades(text, names, 10)

    assert i18n.ballot_error(refusal.value, "fr").startswith("Impossible de lire")


def test_lists_of_names_with_commas_show_where_each_ends():
    with pytest.raises(v.BallotError) as refusal:
        v.parse_grades(f"{DUNE}: 7", NAMES, 10)

    assert str(refusal.value) == f"Grade every option. Missing: “{UGLY}”, “Alien”"


def test_numbers_and_separators_in_rankings():
    names = ["Alien", "2: 5", "1,5 km"]
    assert v.parse_ranking("2: 5 > 1,5 km > 1", names) == [["2: 5"], ["1,5 km"], ["Alien"]]
    with pytest.raises(v.BallotError, match="option number or the start"):
        v.parse_ranking("2", ["Alien", "Heat", "2: 5"])


def test_the_grade_form_says_to_keep_one_per_line(store):
    _fill(_form(_command("range")), TYPED)
    (e,) = store.elections.values()

    async def label():
        return bot.GradesModal(e, None).field.label

    assert asyncio.run(label()) == "One per line, grades 0 to 10"


def test_an_expired_refusal_gives_the_options_back(store):
    form = _form(_command("kapproval", k=3))
    menu = _reply(_fill(form, "Alien\nHeat")).kwargs["view"]
    shown = menu.expire()
    assert "Alien\nHeat" in shown["content"] and shown["view"] is None

    menu.text = "x" * 3000
    shown = menu.expire()
    assert shown["attachments"][0].filename == "options.txt" and "file" not in shown


def test_a_form_opened_twice_creates_one_poll(store):
    async def run():
        menu = bot.RetryOptionsView(1, submit, "Alien")
        forms = []
        for _ in range(2):
            click = _caller()
            await menu.on_edit(click)
            forms.append(click.response.send_modal.await_args.args[0])
        answers = []
        for form in forms:
            form.field._value = "Alien\nHeat"
            answers.append(_caller())
        await asyncio.gather(*(form.on_submit(a) for form, a in zip(forms, answers)))
        return answers

    sent = []

    async def submit(interaction, text):
        await asyncio.sleep(0)
        sent.append(text)

    answers = asyncio.run(run())
    assert sent == ["Alien\nHeat"]
    assert _reply(answers[1]).args[0] == "You already sent these options."


def test_options_can_be_sent_again_after_a_failure(store):
    async def run():
        submit = AsyncMock(side_effect=[OSError("no network"), None])
        menu = bot.RetryOptionsView(1, submit, "Alien")
        with pytest.raises(OSError):
            await menu.on_resubmit(_caller(), "Alien\nHeat")
        assert menu.text == "Alien\nHeat"
        await menu.on_resubmit(_caller(), "Alien\nHeat")
        assert submit.await_count == 2

    asyncio.run(run())


@pytest.mark.parametrize("name, typed", [
    ("Rocky: 4", "Rocky:4"), ("Rocky : 4", "Rocky: 4"),
    ("Good, Bad: 3", "Good, Bad : 3"), ("B: 2;", "B: 2;"),
])
def test_a_name_without_its_grade_is_never_read_as_one(name, typed):
    with pytest.raises(v.BallotError, match="Couldn't read"):
        v.parse_grades(f"{typed}\nAlien: 2", [name, "Alien"], 10)
    assert v.parse_grades(f"{name}: 7\nAlien: 2", [name, "Alien"], 10) == {name: 7, "Alien": 2}


def test_links_are_repeated_as_typed():
    links = ["https://youtu.be/a_b", "https://youtu.be/c_d"]
    with pytest.raises(v.BallotError, match="Missing: https://youtu.be/c_d$"):
        v.parse_grades("https://youtu.be/a_b: 3", links, 10)
