"""Plurals, French numbers and long titles in results and messages (issue #199)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
import i18n
import services
import voting
from store import Store
from test_i18n import _arguments

NBSP = "\u00a0"


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.sqlite3"))
    monkeypatch.setattr(bot, "store", store)
    return store


def _election(store, ballots, *, rule_key="plurality", language="en", title="Poll",
              candidates=("A", "B")):
    asyncio.run(store.set_guild_setting(1, "language", language))
    election = asyncio.run(
        store.create(
            guild_id=1,
            channel_id=10,
            creator_id=99,
            title=title,
            rule_key=rule_key,
            ballot_kind=voting.RULES[rule_key].ballot,
            candidates=list(candidates),
            options={},
            closes_at=None,
        )
    )
    election.rules_version = voting.CURRENT_RULES
    election.status = "closed"
    election.ballots = {str(100 + i): ballot for i, ballot in enumerate(ballots)}
    return election


def _results(election):
    return bot.results_embed(election, bot.tally(election))


def _interaction():
    interaction = MagicMock(guild_id=1, channel_id=10)
    interaction.user.id = 99
    interaction.permissions.manage_guild = True
    interaction.response.send_message = AsyncMock()
    return interaction


def _sent(interaction):
    return interaction.response.send_message.await_args


def _confirm(interaction):
    """Press the confirmation button, and return the reply."""
    view = _sent(interaction).kwargs["view"]
    return asyncio.run(view.action(interaction))


CHARTS = [
    ("plurality", "A", "Votes ({}", "Votes ({}", ")"),
    ("approval", ["A"], "Approvals ({}", "Approbations ({}", ")"),
    ("veto", "B", "Votes against ({}", "Votes contre ({}",
     (", fewer is better)", ", moins il y en a, mieux c'est)")),
    ("borda", [["A"], ["B"]], "First choices ({}", "Premiers choix ({}", ")"),
]


# A poll without ballots has no chart, so charts only need 1 and 2.
@pytest.mark.parametrize("rule_key, ballot, english, french, end", CHARTS)
@pytest.mark.parametrize(
    "count, language, words",
    [(1, "en", "1 ballot"), (2, "en", "2 ballots"), (1, "fr", "1 bulletin"),
     (2, "fr", "2 bulletins")],
)
def test_chart_labels_count_ballots(
    store, rule_key, ballot, english, french, end, count, language, words
):
    election = _election(store, [ballot] * count, rule_key=rule_key, language=language)

    names = [field.name for field in _results(election).fields]

    if isinstance(end, tuple):
        end = end[language == "fr"]
    assert (english if language == "en" else french).format(words) + end in names


@pytest.mark.parametrize(
    "count, language, words",
    [
        (0, "en", "0 ballots"), (1, "en", "1 ballot"), (2, "en", "2 ballots"),
        (0, "fr", "0 bulletin"), (1, "fr", "1 bulletin"), (2, "fr", "2 bulletins"),
    ],
)
def test_the_list_of_polls_counts_ballots(store, count, language, words):
    _election(store, ["A"] * count, language=language)
    interaction = _interaction()

    asyncio.run(bot.list_.callback(interaction))

    assert _sent(interaction).args[0].endswith(f"· {words}")


@pytest.mark.parametrize(
    "days, language, words",
    [(1, "en", "1 day "), (2, "en", "2 days "), (1, "fr", "1 jour "), (2, "fr", "2 jours ")],
)
def test_retention_counts_days(store, days, language, words):
    asyncio.run(store.set_guild_setting(1, "language", language))
    interaction = _interaction()

    asyncio.run(bot.set_retention.callback(interaction, days))

    assert words in _sent(interaction).args[0]
    assert words in _confirm(interaction)


@pytest.mark.parametrize(
    "count, language, words",
    [
        (1, "en", "from 1 finished poll."), (2, "en", "from 2 finished polls."),
        (1, "fr", "de 1 sondage terminé."), (2, "fr", "de 2 sondages terminés."),
    ],
)
def test_erasure_counts_polls(store, monkeypatch, count, language, words):
    asyncio.run(store.set_guild_setting(1, "language", language))
    monkeypatch.setattr(services, "erase_member", lambda store, user: [MagicMock()] * count)
    monkeypatch.setattr(store, "save", AsyncMock())
    interaction = _interaction()

    asyncio.run(bot.privacy_erase.callback(interaction))

    assert _confirm(interaction).endswith(words)


def test_every_singular_and_plural_has_a_french_translation():
    texts = [text for position in (2, 3) for _, text in _arguments("_tn", position)]

    assert len(texts) >= 16
    assert [text for text in texts if text not in i18n._FR] == []


@pytest.mark.parametrize(
    "count, english, french", [(0, False, True), (1, True, True), (2, False, False)]
)
def test_which_counts_are_singular(count, english, french):
    assert (voting.is_singular(count, "en"), voting.is_singular(count, "fr")) == (english, french)


@pytest.mark.parametrize(
    "language, chart",
    [("en", "2 / 3 (67%)"), ("fr", f"2 / 3 (67{NBSP}%)")],
)
def test_percentages(store, language, chart):
    embed = _results(_election(store, ["A", "A", "B"], language=language))

    assert chart in "\n".join(field.value for field in embed.fields)


def test_french_first_choices_and_scores_use_a_comma(store):
    ballots = [[["A", "B"]], [["A"], ["B"]]]
    election = _election(
        store, ballots, rule_key="two_round", language="fr", candidates=("A", "B", "C")
    )

    values = "\n".join(field.value for field in _results(election).fields)

    assert f"1,5 / 2 (75{NBSP}%)" in values
    assert "1,5 voix" in values and "1.5" not in values


def test_french_averages_use_a_comma(store):
    ballots = [{"A": 4, "B": 0}, {"A": 3, "B": 0}]
    election = _election(store, ballots, rule_key="range", language="fr")

    values = "\n".join(field.value for field in _results(election).fields)

    assert "moyenne 3,50" in values and "3,50 / 10" in values
    assert "3.50" not in values


def test_french_descriptions_keep_the_percent_sign_with_its_number():
    assert f"50{NBSP}%" in voting.RULES["bucklin_rounds"].blurb_fr


def test_exports_keep_machine_readable_numbers(store):
    ballots = [[["A", "B"]], [["A"], ["B"]]]
    election = _election(store, ballots, rule_key="borda", language="fr")

    data = bot.export_data(election, bot.tally(election), identified=False)

    assert data["results"]["scores"] == {"A": "3/2", "B": "1/2"}


@pytest.mark.parametrize(
    "language, ending", [("en", ": Results"), ("fr", " : Résultats")]
)
@pytest.mark.parametrize("title", ["*" * 150, "x" * 300])
def test_a_long_title_keeps_the_words_after_it(store, language, ending, title):
    embed = _results(_election(store, ["A"], language=language, title=title))

    assert len(embed.title) <= 256
    assert embed.title.endswith("…" + ending) and "\\…" not in embed.title


def test_a_long_title_without_result(store):
    embed = _results(_election(store, [], title="*" * 150))

    assert len(embed.title) <= 256 and embed.title.endswith("…: no result")


def test_a_continued_page_shows_that_its_title_is_cut(store):
    embed = _results(_election(store, ["A"], title="x" * 300))
    for i in range(30):
        embed.add_field(name=str(i), value="v")

    titles = [page.title for page in bot._result_pages(embed, 1)]

    assert len(titles) == 2 and len(titles[1]) <= 256
    assert titles[1].endswith("…: Results (continued)")


def test_a_second_page_keeps_the_words_after_a_long_title(store):
    e = _election(store, ["A"], title="*" * 150)
    embed = _results(e)
    for i in range(30):
        embed.add_field(name=str(i), value="x")
    first, second = bot._result_pages(embed, e.guild_id)[:2]
    assert first.title.endswith("…: Results")
    assert second.title.endswith("…: Results (continued)") and len(second.title) <= 256


def test_a_long_title_is_not_cut_inside_an_escape_on_the_poll(store):
    title = bot.poll_embed(_election(store, [], title="a" + "*" * 149)).title
    assert len(title) <= 256 and title.endswith("\\*…")
