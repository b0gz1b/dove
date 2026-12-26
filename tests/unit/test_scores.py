"""Scores are shown as readable numbers with a unit (issue #167)."""

import asyncio
import random
import re

import pytest

import bot
import i18n
import voting
from store import Store

OPTIONS = ["A", "B", "C"]
SETTINGS = {"k": 2, "points": [5, 3, 1]}
# Invented ballots: 5 × A > B > C and 2 × B > A > C
RANKINGS = [[["A"], ["B"], ["C"]]] * 5 + [[["B"], ["A"], ["C"]]] * 2
BALLOTS = {
    "single": ["A", "A", "B"],
    "veto": ["A", "B", "B"],
    "approval": [["A"], ["A", "B"], []],
    "grades": [{"A": 7, "B": 1, "C": 0}, {"A": 6, "B": 1, "C": 0}, {"A": 4, "B": 1, "C": 0}],
    "ranking": RANKINGS,
}

# Scores of A, B and C in the full ranking, worked out by hand. Methods left out show none.
ENGLISH = {
    "plurality": ("2 votes", "1 vote", "0 votes"),
    "veto": ("1 vote against", "2 votes against", "0 votes against"),
    "approval": ("2 approvals", "1 approval", "0 approvals"),  # the empty ballot counts
    "range": ("average 5.67", "average 1.00", "average 0.00"),
    "majority_judgment": ("median grade 6", "median grade 1", "median grade 0"),
    "borda": ("12 points", "9 points", "0 points"),  # 5×2 + 2×1, 5×1 + 2×2
    "kapproval": ("7 points", "7 points", "0 points"),
    "positional": ("31 points", "25 points", "7 points"),  # 5×5 + 2×3, 5×3 + 2×5, 7×1
    "bucklin_instant": ("median 2, 5 voters", "median 1, 7 voters", "median 0, 7 voters"),
    "bucklin_rounds": ("5 votes", "2 votes", "0 votes"),
    "copeland": ("2 points", "1 point", "0 points"),
    "maximin": ("worst duel: 5 votes", "worst duel: 2 votes", "worst duel: 0 votes"),
    # B loses to A by 5 to 2; C loses both duels by 7 to 0.
    "dodgson": (
        "0 votes behind in lost duels",
        "3 votes behind in lost duels",
        "14 votes behind in lost duels",
    ),
    "ranked_pairs": ("above 2 options", "above 1 option", "above 0 options"),
}
FRENCH = {
    "plurality": ("2 voix", "1 voix", "0 voix"),
    "veto": ("1 voix contre", "2 voix contre", "0 voix contre"),
    "approval": ("2 approbations", "1 approbation", "0 approbation"),
    "range": ("moyenne 5,67", "moyenne 1,00", "moyenne 0,00"),
    "majority_judgment": ("note médiane 6", "note médiane 1", "note médiane 0"),
    "borda": ("12 points", "9 points", "0 point"),
    "kapproval": ("7 points", "7 points", "0 point"),
    "positional": ("31 points", "25 points", "7 points"),
    "bucklin_instant": ("médiane 2, 5 votants", "médiane 1, 7 votants", "médiane 0, 7 votants"),
    "bucklin_rounds": ("5 voix", "2 voix", "0 voix"),
    "copeland": ("2 points", "1 point", "0 point"),
    "maximin": ("pire duel : 5 voix", "pire duel : 2 voix", "pire duel : 0 voix"),
    "dodgson": tuple(f"{n} voix de retard dans les duels perdus" for n in (0, 3, 14)),
    "ranked_pairs": ("devant 2 options", "devant 1 option", "devant 0 option"),
}
LINE = re.compile(r"`\d+\.` (?P<names>.+?)(?: — (?P<score>.+))?")


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.sqlite3"))
    monkeypatch.setattr(bot, "store", store)
    return store


def _election(store, rule_key, ballots, *, language="en", options=OPTIONS, version=voting.CURRENT_RULES):
    asyncio.run(store.set_guild_setting(1, "language", language))
    election = asyncio.run(
        store.create(
            guild_id=1,
            channel_id=10,
            creator_id=99,
            title="Scores",
            rule_key=rule_key,
            ballot_kind=voting.RULES[rule_key].ballot,
            candidates=list(options),
            options=dict(SETTINGS),
            closes_at=None,
        )
    )
    election.rules_version = version
    election.status = "closed"
    election.ballots = {str(100 + i): ballot for i, ballot in enumerate(ballots)}
    return election


def _results(election):
    return bot.results_embed(election, bot.tally(election))


def _field(embed, name):
    return next(field.value for field in embed.fields if field.name == name)


def _scores(embed, name="Full ranking"):
    """Read {option: score shown} from a field of ranked options."""
    scores = {}
    for line in _field(embed, name).splitlines():
        match = LINE.fullmatch(line)
        if not match:  # the sentence under a ranking
            continue
        for option in re.findall(r"\*\*(.+?)\*\*", match["names"]):
            scores[option] = match["score"]
    return scores


@pytest.mark.parametrize("language, expected", [("en", ENGLISH), ("fr", FRENCH)])
@pytest.mark.parametrize("rule_key", [key for key in voting.RULES if key != "phragmen"])
def test_every_method_shows_scores_with_a_unit(store, rule_key, language, expected):
    ballots = BALLOTS[voting.RULES[rule_key].ballot]

    embed = _results(_election(store, rule_key, ballots, language=language))

    name = "Full ranking" if language == "en" else "Classement complet"
    scores = expected.get(rule_key, (None, None, None))
    assert _scores(embed, name) == dict(zip(OPTIONS, scores))
    assert "Fraction" not in str(embed.to_dict())
    assert not re.search(r"\d/\d", _field(embed, name))


def test_every_method_is_covered():
    assert len(voting.RULES) == 24
    assert ENGLISH.keys() == FRENCH.keys() <= voting.RULES.keys()


@pytest.mark.parametrize(
    "rule_key, ballots, expected",
    [
        # The examples of issue #167
        (
            "bucklin_instant",
            [[["A", "B"]], [["A"], ["B"]]],
            {"A": "median 0.5, 2 voters", "B": "median 0, 2 voters"},
        ),
        ("range", [{"A": 7}, {"A": 6}, {"A": 4}], {"A": "average 5.67"}),
        ("borda", RANKINGS, {"A": "12 points", "B": "9 points", "C": "0 points"}),
        (
            "veto",
            ["A", "B", "B"],
            {"A": "1 vote against", "B": "2 votes against", "C": "0 votes against"},
        ),
        # Fractional totals: A = B = C gives 1 point each, A = B > C gives 1.5, 1.5 and 0.
        (
            "borda",
            [[["A", "B", "C"]]] * 2 + [[["A", "B"], ["C"]]],
            {"A": "3.5 points", "B": "3.5 points", "C": "2 points"},
        ),
        # Options left out get no support, but their ballots still count.
        ("bucklin_rounds", [[["A"]], [["B"]], [["C"]]], dict.fromkeys(OPTIONS, "1 vote")),
    ],
)
def test_examples(store, rule_key, ballots, expected):
    options = [option for option in OPTIONS if option in expected]

    embed = _results(_election(store, rule_key, ballots, options=options))

    assert _scores(embed) == expected


def test_range_score_and_chart_agree(store):
    ballots = [{"A": 7}, {"A": 6}, {"A": 4}]

    embed = _results(_election(store, "range", ballots, options=["A"]))

    assert _field(embed, "Average grade (out of 10)").endswith("5.67 / 10")


@pytest.mark.parametrize(
    "language, unit, one_and_a_half",
    [("en", "0.5 votes", "1.5 votes"), ("fr", "0,5 voix", "1,5 voix")],
)
def test_two_round_shows_fractions_of_votes(store, language, unit, one_and_a_half):
    ballots = [[["A", "B"], ["C"]], [["A"], ["B"], ["C"]]]
    first_round = "Round 1: first choices" if language == "en" else "Tour 1 : premiers choix"

    split = _results(_election(store, "two_round", ballots[:1], language=language))
    more = _results(_election(store, "two_round", ballots, language=language))

    assert _scores(split, first_round)["A"] == unit
    assert _scores(more, first_round)["A"] == one_and_a_half


def test_first_choices_chart_has_at_most_two_decimals(store):
    ballots = [[["A", "B", "C"]]] * 2 + [[["A", "B"], ["C"]]]

    embed = _results(_election(store, "borda", ballots))

    chart = _field(embed, "First choices (3 ballots)")
    assert "1.17 / 3 (39%)" in chart
    assert "0.67 / 3 (22%)" in chart


@pytest.mark.parametrize(
    "value, language, template",
    [
        ("1", "en", "{n} point"),
        ("0", "en", "{n} points"),
        ("3/2", "en", "{n} points"),
        ("3/2", "fr", "{n} point"),
        ("2", "fr", "{n} points"),
    ],
)
def test_singular_and_plural(value, language, template):
    assert voting.score_message("points", value, language)[0] == template


@pytest.mark.parametrize(
    "rule_key, ballots, expected",
    [
        ("bucklin_instant", [[["A", "B"]], [["A"], ["B"]]], {"A": "(1/2, 2)", "B": "(0, 2)"}),
        ("range", [{"A": 7, "B": 0}, {"A": 6, "B": 0}, {"A": 4, "B": 0}], {"A": "17/3", "B": "0"}),
        ("borda", [[["A", "B"]], [["A"], ["B"]]], {"A": "3/2", "B": "1/2"}),
        ("veto", ["A", "B", "B"], {"A": "1", "B": "2"}),
    ],
)
def test_export_keeps_exact_values(store, rule_key, ballots, expected):
    election = _election(store, rule_key, ballots, options=["A", "B"])

    data = bot.export_data(election, bot.tally(election), identified=False)

    assert data["results"]["scores"] == expected


def test_export_keeps_exact_rounds(store):
    election = _election(store, "two_round", [[["A", "B"], ["C"]]])

    data = bot.export_data(election, bot.tally(election), identified=False)

    assert data["results"]["rounds"][0]["scores"] == {"A": "1/2", "B": "1/2", "C": "0"}


# The example of issue #196: A = B = C twice, and A = B > C once
TIES = [[["A", "B", "C"]]] * 2 + [[["A", "B"], ["C"]]]


def _chart_votes(embed):
    """Read {option: votes} from the first-choices chart."""
    lines = _field(embed, "First choices (3 ballots)").splitlines()
    return {line.split()[0]: line.split(" / ")[0].split()[-1] for line in lines}


# Before version 1, a ballot with a tie for first counted for no option.
@pytest.mark.parametrize(
    "version, votes",
    [(0, dict.fromkeys(OPTIONS, "0")), (voting.CURRENT_RULES, {"A": "0.5", "B": "0.5", "C": "0"})],
)
@pytest.mark.parametrize("rule_key", ["two_round", "irv"])
def test_first_choices_chart_agrees_with_round_one(store, rule_key, version, votes):
    embed = _results(_election(store, rule_key, TIES, version=version))

    assert _chart_votes(embed) == votes
    if rule_key == "two_round":
        first_round = _scores(embed, "Round 1: first choices")
        assert {option: score.split()[0] for option, score in first_round.items()} == votes


def test_first_choices_chart_follows_a_recount(store):
    election = _election(store, "two_round", TIES, version=0)

    embed = bot.results_embed(election, bot.tally(election, recompute=True), recompute=True)

    assert _chart_votes(embed) == {"A": "0.5", "B": "0.5", "C": "0"}
    first_round = _scores(embed, "Round 1: first choices")
    assert first_round["A"] == "0.5 votes"


# 101 ballots: the averages of A and B are 354/101 and 353/101, both 3.50 with two decimals
CLOSE = [{"A": 4, "B": 3}] * 51 + [{"A": 3, "B": 4}] * 50


@pytest.mark.parametrize("language, unit", [("en", "average"), ("fr", "moyenne")])
def test_close_averages_get_the_decimals_that_tell_them_apart(store, language, unit):
    election = _election(store, "range", CLOSE, language=language, options=["A", "B"])

    embed = _results(election)

    ranking, chart = [field.value for field in embed.fields][:2]
    higher, lower = (("3.505", "3.495") if language == "en" else ("3,505", "3,495"))
    assert f"**A** — {unit} {higher}\n" in ranking and f"**B** — {unit} {lower}" in ranking
    assert f"{higher} / 10\n" in chart and f"{lower} / 10" in chart


def test_close_round_scores_get_the_decimals_that_tell_them_apart():
    round_result = voting.RoundResult("runoff", [["A"], ["B"]], {"A": "354/101", "B": "353/101"})

    assert bot._round_lines(round_result, None) == [
        "`1.` **A** — 3.505 votes",
        "`2.` **B** — 3.495 votes",
    ]


def test_equal_scores_keep_two_decimals():
    assert voting.decimals_needed(["17/3", "17/3", "1"]) == 2


# Issue #168: B wins with a median of 5, although A has the better average (5.80 against 4.00).
MEDIANS = [{"A": a, "B": b} for a, b in zip([10, 10, 3, 3, 3], [5, 5, 5, 5, 0])]
VERSIONS = [0, voting.CURRENT_RULES]
REMOVAL = "Options with the same median grade are ordered by removing median grades one at a time."
SHARES = (
    "Options with the same median grade are ordered by their shares of grades above and below it."
)


def _majority_judgment(store, ballots, **settings):
    return _election(store, "majority_judgment", ballots, options=sorted(ballots[0]), **settings)


def _chart(embed, name="Median grade (out of 10)"):
    """Read [(option, grade shown)] from the chart of grades, in order."""
    lines = _field(embed, name).splitlines()
    return [(line.split()[0], line.split(" / ")[0].split()[-1]) for line in lines]


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize(
    "language, ranking, label, median",
    [
        ("en", "Full ranking", "Median grade (out of 10)", "median grade"),
        ("fr", "Classement complet", "Note médiane (sur 10)", "note médiane"),
    ],
)
def test_majority_judgment_shows_medians_and_no_average(
    store, version, language, ranking, label, median
):
    embed = _results(_majority_judgment(store, MEDIANS, language=language, version=version))

    assert _field(embed, ranking) == f"`1.` **B** — {median} 5\n`2.` **A** — {median} 3"
    assert _chart(embed, label) == [("B", "5"), ("A", "3")]
    text = str(embed.to_dict()).lower()
    assert not any(word in text for word in ("average", "moyenne", "5.80", "4.00"))


# Both have a median of 5, and B is ahead. Alphabetical order would put A first.
EQUAL_MEDIANS = [{"A": 5, "B": 5}, {"A": 5, "B": 5}, {"A": 2, "B": 8}]


@pytest.mark.parametrize("version, sentence", list(zip(VERSIONS, [SHARES, REMOVAL])))
@pytest.mark.parametrize("language, ranking", [("en", "Full ranking"), ("fr", "Classement complet")])
def test_equal_medians_say_how_they_were_told_apart(store, version, sentence, language, ranking):
    election = _majority_judgment(store, EQUAL_MEDIANS, language=language, version=version)

    embed = _results(election)

    shown = i18n.tr(store, 1, sentence)
    assert (shown == sentence) == (language == "en")
    assert _field(embed, ranking).startswith("`1.` **B**")
    assert _field(embed, ranking).endswith("\n" + shown)
    label = "Median grade (out of 10)" if language == "en" else "Note médiane (sur 10)"
    assert _chart(embed, label) == [("B", "5"), ("A", "5")]


def test_a_recount_describes_the_current_rules(store):
    election = _majority_judgment(store, EQUAL_MEDIANS, version=0)

    embed = bot.results_embed(election, bot.tally(election, recompute=True), recompute=True)

    assert _field(embed, "Full ranking").endswith(REMOVAL)


@pytest.mark.parametrize("version", VERSIONS)
def test_options_that_stay_tied_are_not_said_to_be_told_apart(store, version):
    embed = _results(_majority_judgment(store, [{"A": 5, "B": 5}], version=version))

    assert _field(embed, "Full ranking") == "`1.` **A**, **B** *(tied)* — median grade 5"


@pytest.mark.parametrize("version", VERSIONS)
def test_an_even_number_of_ballots_shows_the_lower_median(store, version):
    embed = _results(_majority_judgment(store, [{"A": 2}, {"A": 8}], version=version))

    assert _scores(embed) == {"A": "median grade 2"}
    assert _chart(embed) == [("A", "2")]


def test_an_ungraded_option_shows_the_median_that_was_counted(store):
    # Only rules version 0 counts such a ballot: it takes the median of the grades given.
    ballots = [{"A": 3, "B": 4}, {"A": 3, "B": 8}, {"A": 3}]

    embed = _results(_majority_judgment(store, ballots, version=0))

    assert _chart(embed) == [("B", "4"), ("A", "3")]


@pytest.mark.parametrize("version", VERSIONS)
def test_medians_never_contradict_the_ranking(version):
    draw = random.Random(168)
    for _ in range(200):
        ballots = [{c: draw.randint(0, 4) for c in OPTIONS} for _ in range(draw.randint(1, 8))]

        outcome = voting.evaluate(
            "majority_judgment", "grades", ballots, OPTIONS, {"max_grade": 4},
            rules_version=version,
        )

        medians = [int(outcome.scores[c]) for level in outcome.order for c in level]
        assert medians == sorted(medians, reverse=True)
        assert medians == sorted(
            (sorted(b[c] for b in ballots)[(len(ballots) - 1) // 2] for c in OPTIONS), reverse=True
        )


@pytest.mark.parametrize("version", VERSIONS)
def test_export_holds_the_median(store, version):
    election = _majority_judgment(store, MEDIANS, version=version)

    data = bot.export_data(election, bot.tally(election), identified=False)

    assert data["results"]["scores"] == {"A": "3", "B": "5"}
