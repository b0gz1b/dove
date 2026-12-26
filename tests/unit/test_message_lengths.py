"""Private replies fit in a Discord message, and names don't format them."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_election_features import _election, _interaction

import bot
import i18n
import voting
from store import Store

LONGEST = [("_" * 57 + f"{i:03}") for i in range(1, 26)]  # doubled when they are escaped
RULES = {"single": "plurality", "veto": "veto", "approval": "approval", "grades": "range",
         "ranking": "borda"}


@pytest.fixture(params=["en", "fr"])
def store(tmp_path, monkeypatch, request):
    store = Store(str(tmp_path / "elections.db"))
    asyncio.run(store.set_guild_setting(1, "language", request.param))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", MagicMock())
    return store


def _poll(store, kind, **changes):
    options = {"max_grade": 10} if kind == "grades" else {}
    return _election(store, candidates=LONGEST, ballot_kind=kind, rule_key=RULES[kind],
                     options=options, **changes)


def _ballots():
    return {
        "single": LONGEST[0],
        "veto": LONGEST[0],
        "approval": LONGEST,
        "grades": dict.fromkeys(LONGEST, 10),
        "ranking": [[c] for c in LONGEST],
    }


@pytest.mark.parametrize("by_proxy", [False, True])
@pytest.mark.parametrize("kind", RULES)
def test_longest_ballot_fits_in_my_ballot(store, kind, by_proxy):
    ballot = _ballots()[kind]
    e = _poll(store, kind, **(
        {"procurations": {"100": "200"}, "proxy_ballots": {"200": {"100": ballot}}}
        if by_proxy else {"ballots": {"100": ballot}}
    ))
    interaction = _interaction(100)
    asyncio.run(bot.MyBallotButton(e.id).callback(interaction))
    text = interaction.response.send_message.await_args.args[0]
    assert len(text) <= 2000
    if kind == "ranking":
        assert "**1** > **2** > " in text and text.endswith("**25**")


@pytest.mark.parametrize("name", [None, "_" * 32])
@pytest.mark.parametrize("kind", ["ranking", "grades"])
def test_confirmation_of_the_longest_ballot_fits(store, kind, name):
    assert len(bot._form_saved_text(_poll(store, kind), _ballots()[kind], name)) <= 2000


def test_ordinary_ballot_is_shown_with_names(store):
    e = _election(store, ballot_kind="ranking", rule_key="borda")
    assert bot._own_ballot(e, [["Alpha"], ["Beta"]]).startswith("**Alpha** > **Beta**")


@pytest.mark.parametrize("typed", ["x" * 4000, "9" * 4000, "_" * 4000, "9" * 3990 + ": 1"])
@pytest.mark.parametrize("read", [
    lambda text: voting.parse_grades(text, LONGEST, 10),
    lambda text: voting.parse_ranking(text, LONGEST),
])
def test_long_line_is_repeated_in_part(store, read, typed):
    with pytest.raises(voting.BallotError) as refused:
        read(typed)
    text = i18n.ballot_error(refused.value, i18n.language_for(store, 1))
    assert len(text) < 300 and "…" in text


@pytest.mark.parametrize("refused_ballot", [
    lambda: voting.parse_ranking("1", LONGEST, strict_only=True),
    lambda: voting.parse_grades("1: 3", LONGEST, 10),
    lambda: voting.parse_ranking("_", LONGEST),
])
def test_errors_that_list_options_fit(store, refused_ballot):
    with pytest.raises(voting.BallotError) as refused:
        refused_ballot()
    text = i18n.ballot_error(refused.value, i18n.language_for(store, 1))
    assert len(text) < 1500 and "valide" not in text


def test_names_and_typed_text_do_not_format_errors(store):
    names = ["*x*", "__y__"]
    for text in ("1 > 1", "[a](https://b.c)", "~~z~~: 2", "*x*: 99"):
        for read in (lambda t: voting.parse_ranking(t, names),
                     lambda t: voting.parse_grades(t, names, 10)):
            with pytest.raises(voting.BallotError) as refused:
                read(text)
            shown = i18n.ballot_error(refused.value, i18n.language_for(store, 1))
            assert "valide" not in shown
            for raw in ("***x*", "“*", "~~z", "“[a]", " __y"):
                assert raw not in shown


def test_representative_sees_the_ballot_they_cast_in_a_test_poll(store):
    e = _election(store, dummy=True, ballot_kind="approval", rule_key="approval",
                  procurations={"200": "100"}, proxy_ballots={"100": {"200": ["Alpha"]}})

    async def run():
        view = bot.ProxyBallotView(e, ["200"])
        view.select._values = ["200"]
        click = _interaction(100)
        click.message = SimpleNamespace(id=1)
        click.response.send_message = AsyncMock()
        await view.on_select(click)
        menu = click.response.send_message.await_args.kwargs["view"]
        return [option.label for option in menu.select.options if option.default]

    assert asyncio.run(run()) == ["Alpha"]
