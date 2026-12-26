"""Look-alike, invisible and number-like option names (issue #194)."""

import asyncio
import unicodedata
from types import SimpleNamespace

import pytest

import bot
import i18n
import services
import voting as v
from store import Election, OptionSubmission, Store

NFC = "Café"
NFD = unicodedata.normalize("NFD", NFC)
FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
RAINBOW = "\U0001f3f3\ufe0f\u200d\U0001f308"
SCOTLAND = "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f"
PRICES = ["12 €", "10 €", "2 €"]


def _poll(candidates, **values):
    return Election(
        id=1,
        guild_id=1,
        channel_id=10,
        creator_id=99,
        title="Names",
        rule_key="borda",
        ballot_kind="ranking",
        candidates=list(candidates),
        **values,
    )


@pytest.mark.parametrize(
    "typed, saved",
    [
        (NFD, NFC),
        ("\u200bTea\u2060", "Tea"),
        ("Te\u00ada\ufeff", "Tea"),
        ("\u202eTea\u202c \u2067now\u2069\u200f", "Tea now"),
        ("Te\u200da", "Tea"),  # a joiner outside an emoji does nothing
        ("Tea\u200c \u200dtime", "Tea time"),
        ("Tea\ufe0f", "Tea"),
        ("Tea\U000e0061", "Tea"),
        ("Green\ttea", "Green tea"),
    ],
)
def test_new_names_are_cleaned(typed, saved):
    assert v.parse_candidate_name(typed) == saved
    assert v.parse_candidates(f"{typed},Other") == [saved, "Other"]


@pytest.mark.parametrize(
    "name",
    [
        FAMILY,
        RAINBOW,
        SCOTLAND,
        "\U0001f469\U0001f3fd\u200d\U0001f4bb",
        "\u2764\ufe0f",
        "1\ufe0f\u20e3",
        "می\u200cروم",  # Persian
        "क्\u200dष",  # Devanagari
        "क्\u200d",
        "葛\U000e0100",
    ],
)
def test_joiners_and_selectors_that_change_the_drawing_are_kept(name):
    assert v.parse_candidate_name(name) == name


@pytest.mark.parametrize(
    "name", ["\u200b", "\u200d", "\ufe0f", "\u202e \u202c", "\u3164", "\u2800", "\U000e0061"]
)
def test_a_name_with_nothing_to_show_is_refused(name):
    with pytest.raises(v.BallotError, match="no name"):
        v.parse_candidate_name(name)
    with pytest.raises(v.BallotError, match="no name"):
        v.parse_candidates(f"Tea,{name}")


def test_checks_apply_to_the_cleaned_name():
    with pytest.raises(v.BallotError, match="purely numeric"):
        v.parse_candidate_name("12\u200b")
    with pytest.raises(v.BallotError, match="ranking"):
        v.parse_candidates("Tea\u037e,Other")  # NFC turns this Greek mark into ";"


@pytest.mark.parametrize(
    "names",
    [
        f"{NFC},{NFD}",
        "Straße,STRASSE",
        "Tea,T\u200bea",
        "می\u200cروم,میروم",
        "\u2764,\u2764\ufe0f",
    ],
)
def test_names_that_look_the_same_are_duplicates(names):
    with pytest.raises(v.BallotError, match="listed twice"):
        v.parse_candidates(names)


def test_different_emoji_are_not_duplicates():
    apart = FAMILY.replace("\u200d", "")
    assert v.parse_candidates(f"{FAMILY},{apart}") == [FAMILY, apart]


def test_suggestions_are_cleaned_and_compared_like_options():
    e = _poll([NFC], status="submitting")

    with pytest.raises(v.BallotError, match="already in the poll"):
        services.suggest_option(e, "1", NFD.upper())
    assert services.suggest_option(e, "1", "\u202eStraße").name == "Straße"
    with pytest.raises(v.BallotError, match="already in the poll"):
        services.suggest_option(e, "2", "strasse")
    with pytest.raises(v.BallotError, match="no name"):
        services.suggest_option(e, "2", "\u200b")

    e.pending_options[0].review_status = "rejected"
    e.pending_options = []
    with pytest.raises(v.BallotError, match="already rejected"):
        services.suggest_option(e, "2", "STRAS\u200bSE")


def test_approval_checks_suggestions_saved_by_older_versions(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(bot, "store", Store(str(tmp_path / "db")))
        monkeypatch.setattr(bot, "can_manage", lambda interaction, e: True)
        waiting = [
            OptionSubmission(id=i, name=name, description="", user_id="5")
            for i, name in enumerate([f"\u200b{NFD}", "\u200b", "TEA\u200b"], 1)
        ]
        e = await bot.store.create(
            guild_id=1,
            channel_id=10,
            creator_id=99,
            title="Drinks",
            rule_key="borda",
            ballot_kind="ranking",
            candidates=["Tea"],
            options={},
            status="submitting",
        )
        e.pending_options = waiting
        interaction = SimpleNamespace(user=SimpleNamespace(id=99))

        async def approve(number):
            return await bot._apply_option_review(interaction, e, number, accept=True)

        assert (await approve(1))[1] is None
        assert e.candidates == ["Tea", NFC]
        assert e.option_submitters == {NFC: "5"}
        assert "no name" in (await approve(2))[1]
        assert "already in the poll" in (await approve(3))[1]
        assert e.candidates == ["Tea", NFC]
        assert [item.id for item in e.pending_options] == [2, 3]

    asyncio.run(scenario())


@pytest.mark.parametrize("saved, typed", [(NFC, NFD), (NFD, NFC), ("Straße", "STRASSE")])
def test_voters_can_type_either_form(saved, typed):
    names = [saved, "Tea"]
    assert v.parse_ranking(f"{typed} > tea", names) == [[saved], ["Tea"]]
    assert v.parse_grades(f"{typed}: 3\nTEA: 1", names, 10) == {saved: 3, "Tea": 1}
    assert v.parse_ranking(typed[:3] + "\u200f", names) == [[saved], ["Tea"]]


@pytest.mark.parametrize("text", ["2", "2 > 12 € > 10 €", "\u200f2"])
def test_a_number_that_starts_another_name_is_refused(text):
    with pytest.raises(v.BallotError) as error:
        v.parse_ranking(text, PRICES)

    assert str(error.value) == (
        "“2” could be an option number or the start of a name. Write the full name: 10 €, 2 €."
    )
    assert i18n.ballot_error(error.value, "fr").startswith("« 2 » peut être le numéro")
    with pytest.raises(v.BallotError, match="full name"):
        v.parse_grades("2: 5, 1: 3, 3: 1", PRICES, 10)


def test_the_full_name_and_clear_numbers_still_work():
    assert v.parse_ranking("2 € > 1 > 10 €", PRICES) == [["2 €"], ["12 €"], ["10 €"]]


@pytest.mark.parametrize("name", ["2€", "2nd try", "2-3 pm", "02 h"])
def test_names_that_start_with_the_number(name):
    with pytest.raises(v.BallotError, match="full name"):
        v.parse_ranking("2", ["Tea", "Coffee", name])


@pytest.mark.parametrize("name", ["20 km", "2.5 km", "2.000 €", "Route 2"])
def test_names_that_start_with_another_number(name):
    assert v.parse_ranking("2", ["Tea", "Coffee", name])[0] == ["Coffee"]


def test_a_number_pointing_at_the_only_name_starting_with_it_is_clear():
    assert v.parse_ranking("1 > 2", ["1 pm", "2 pm"]) == [["1 pm"], ["2 pm"]]


@pytest.mark.parametrize(
    "candidates",
    [PRICES, ["2 pm", "2 am", "Never"], [f"{i} " + "x" * 57 for i in range(25, 0, -1)]],
)
def test_the_prefilled_ranking_is_accepted_unchanged(candidates):
    ranking = [[name] for name in candidates[::-1]]
    e = _poll(candidates)

    modal = bot.RankingModal(e, ranking)

    assert v.parse_ranking(modal.field.default, candidates, strict_only=True) == ranking
    assert len(modal.field.default) <= modal.field.max_length
    assert modal.field.placeholder is None
    v.parse_ranking(bot._example_ranking(e), candidates, strict_only=True)


def test_the_prefilled_ranking_keeps_numbers_where_they_are_clear():
    assert bot.describe_plain_ranking([["2 €", "12 €"], ["10 €"]], PRICES) == "3 = 1 > 10 €"
    modal = bot.RankingModal(_poll(["Tea", "Coffee"]), None)
    assert modal.field.placeholder is not None


# Saved by an older version: none of these names would be accepted as they are today.
OLD = [NFC, NFD, "\u200b", "Tea\u200b", "Tea", "\u202eMilk", "Straße", "STRASSE"]


def test_saved_names_are_not_changed_and_keep_their_results(tmp_path):
    async def scenario():
        ballots = {str(i): [[name]] for i, name in enumerate(OLD)}
        store = Store(str(tmp_path / "db"))
        e = await store.create(
            guild_id=1, channel_id=10, creator_id=99, title="Names", rule_key="borda",
            ballot_kind="ranking", candidates=list(OLD), options={}, status="closed",
        )
        e.ballots, e.tie_break_seed = dict(ballots), "seed"
        await store.save(e)

        saved = Store(store.path).get(e.id)

        assert saved.candidates == OLD
        assert saved.ballots == ballots
        assert bot.tally(saved).winners == sorted(OLD)
        assert bot.tally(saved).tie_broken_to == v.tie_break_order(OLD, "seed")[0]

    asyncio.run(scenario())


def test_saved_polls_accept_ballots_for_every_option():
    for i, name in enumerate(OLD):
        assert v.parse_ranking(name, OLD)[0] == [name]
        assert v.parse_ranking(str(i + 1), OLD)[0] == [name]
    ranking = [[name] for name in OLD]
    assert v.parse_ranking(bot.describe_plain_ranking(ranking, OLD), OLD) == ranking
    grades = {name: i for i, name in enumerate(OLD)}
    form = "\n".join(f"{name}: {grade}" for name, grade in grades.items())
    assert v.parse_grades(form, OLD, 10) == grades


def test_saved_look_alikes_are_refused_rather_than_guessed():
    for name in ("Tea", "STRASSE", "Straße"):  # only an exact match wins
        assert v.parse_ranking(f" {name} ", OLD)[0] == [name]
    for typed in ("tea", "TEA", "T\u200cea", "strasse", "Stra\u200bße", "caf"):
        with pytest.raises(v.BallotError, match="ambiguous"):
            v.parse_ranking(typed, OLD)
    with pytest.raises(v.BallotError, match="ambiguous"):
        v.parse_ranking("Tea", ["\u200bTea", "tea", "Milk"])
    with pytest.raises(v.BallotError, match="no name"):
        v.parse_ranking("\u2060", OLD)
    assert v.parse_ranking("milk", OLD)[0] == ["\u202eMilk"]


def test_a_saved_poll_without_look_alikes_accepts_any_case():
    assert v.parse_ranking("GREEN TEA > milk", ["Green Tea", "Milk"]) == [["Green Tea"], ["Milk"]]


@pytest.mark.parametrize(
    "names", ["Green tea,Green\u00a0tea", "12 €,12\u00a0€", "Green tea,Green  tea", "a b,a\u2800b"]
)
def test_all_kinds_of_space_are_equal(names):
    with pytest.raises(v.BallotError, match="listed twice"):
        v.parse_candidates(names)


def test_typed_spaces_find_saved_names_and_forms_still_work():
    names = ["12\u202f€", "10\u00a0€", "Green tea", "Green\u00a0tea"]
    assert v.parse_ranking("12 €", names)[0] == ["12\u202f€"]
    ranking = [[name] for name in names]
    assert v.parse_ranking(bot.describe_plain_ranking(ranking, names), names) == ranking
    grades = {name: i for i, name in enumerate(names)}
    form = "\n".join(f"{name}: {grade}" for name, grade in grades.items())
    assert v.parse_grades(form, names, 10) == grades


@pytest.mark.parametrize(
    "name", ["\u2800\ufe0f", "\u2800\u00a0\u2800", "\u2800 \u200b\u2800", "\u00a0\u2800\ufe0f "]
)
def test_blanks_and_selectors_alone_are_no_name(name):
    with pytest.raises(v.BallotError, match="no name"):
        v.parse_candidate_name(name)


def test_blank_braille_cells_are_trimmed_but_kept_inside():
    assert v.parse_candidate_name("\u2800 \u2800\ufe0fTea\u2800") == "Tea"
    assert v.parse_candidate_name("⠞\u2800⠁") == "⠞\u2800⠁"


def test_a_leading_blank_does_not_hide_a_number():
    names = ["12 €", "10 €", "\u28002 €"]
    with pytest.raises(v.BallotError, match="full name"):
        v.parse_ranking("2", names)
    assert v.parse_ranking("2 €", names)[0] == ["\u28002 €"]


def test_the_ranking_form_takes_names_counted_in_utf16():
    names = [f"{i} " + "\U0001f375" * 57 for i in range(25, 0, -1)]
    modal = bot.RankingModal(_poll(names), [[name] for name in names])

    assert len(modal.field.default.encode("utf-16-le")) // 2 <= modal.field.max_length
