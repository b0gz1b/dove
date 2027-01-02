"""Blank ballots: taking part in a poll without choosing (issue #185)."""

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
from result_facts import facts_of
from store import Store

NAMES = ["Alpha", "Beta", "Gamma"]
BLANK = v.blank_ballot()
BALLOTS = {
    "single": "Beta", "veto": "Beta", "approval": ["Beta"],
    "grades": {"Alpha": 1, "Beta": 3, "Gamma": 0}, "ranking": [["Beta"], ["Alpha"], ["Gamma"]],
}
KINDS = {"plurality": "single", "veto": "veto", "approval": "approval", "range": "grades",
         "borda": "ranking", "kapproval": "ranking"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    return store


def _poll(store, rule="borda", **settings):
    settings = {"blank_ballots": True} | settings
    return asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Lunch", rule_key=rule,
        option_lines="\n".join(NAMES), **settings,
    ))


def _voter(user_id=100):
    interaction = _interaction(user_id)
    interaction.response.send_modal = AsyncMock()
    return interaction


def _screen(e, user_id=100):
    """Press Vote, and return the menu or the form that opens."""
    interaction = _voter(user_id)
    asyncio.run(bot.VoteButton(e.id).callback(interaction))
    if interaction.response.send_modal.await_count:
        return interaction.response.send_modal.await_args.args[0]
    return interaction.response.send_message.await_args.kwargs["view"]


def _abstain_button(view):
    return next((b for b in view.children if getattr(b, "label", "") == "Cast a blank ballot"), None)


def _abstain(screen, user_id=100):
    """Return the message that confirms a blank ballot."""
    interaction = _voter(user_id)
    if isinstance(screen, bot.GradesModal):
        screen.field._value, screen.abstain._value = screen.field.default, True
        asyncio.run(screen.on_submit(interaction))
        return interaction.response.send_message.await_args.args[0]
    asyncio.run(_abstain_button(screen).callback(interaction))
    edit = interaction.response.edit_message.await_args.kwargs
    assert edit["view"] is None
    return edit["content"]


def _fields(embed):
    return {field.name: field.value for field in embed.fields}


@pytest.mark.parametrize("rule", KINDS)
def test_vote_blank_then_change_it(store, rule):
    e = _poll(store, rule)
    assert e.ballot_kind == KINDS[rule]
    assert "Blank ballot" in _abstain(_screen(e))
    assert Store(store.path).get(e.id).ballots == {"100": BLANK}

    mine = _voter()
    asyncio.run(bot.MyBallotButton(e.id).callback(mine))
    assert "Blank ballot" in mine.response.send_message.await_args.args[0]

    screen = _screen(e)  # opens with nothing chosen
    if isinstance(screen, bot.GradesModal):
        assert not screen.abstain.default and screen.field.default == "Alpha: \nBeta: \nGamma: "
        screen.field._value, screen.abstain._value = "Alpha: 1\nBeta: 3\nGamma: 0", False
        asyncio.run(screen.on_submit(_voter()))
        assert e.ballots == {"100": BALLOTS["grades"]}


@pytest.mark.parametrize("rule", KINDS)
def test_offered_only_where_the_organiser_allows_it(store, rule):
    e = _poll(store, rule, blank_ballots=False)
    screen = _screen(e)
    if isinstance(screen, bot.GradesModal):
        assert screen.abstain is None and screen.field.required
    else:
        assert _abstain_button(screen) is None
    assert "blank" not in bot.poll_embed(e).description
    e.blank_ballots = True
    assert "blank ballot" in bot.poll_embed(e).description


@pytest.mark.parametrize("rule", v.RULES)
def test_blank_ballots_never_reach_the_method(store, rule):
    settings = {"k": 2} if rule in ("kapproval", "phragmen") else {}
    if rule == "positional":
        settings = {"points": "3,1"}
    e = _poll(store, rule, **settings)
    e.ballots = {str(n): BALLOTS[e.ballot_kind] for n in range(1, 4)}
    services.close_election(e)
    expected, chart = bot.tally(e), facts_of(e, bot.tally(e)).chart
    e.ballots = {"50": BLANK} | dict(e.ballots) | {"51": BLANK}

    for recompute in (False, True):
        assert bot.tally(e, recompute=recompute) == expected
    embed = bot.results_embed(e, bot.tally(e))
    assert facts_of(e, bot.tally(e)).chart == chart
    assert _fields(embed)["Ballots"] == "5, including 2 blank ones"


def test_the_poll_does_not_reveal_blank_ballots_during_the_vote(store):
    e = _poll(store)
    e.ballots = {"1": BLANK, "2": BALLOTS["ranking"]}
    embed = bot.poll_embed(e)
    assert "Ballots: 2" in embed.footer.text and "including" not in str(embed.to_dict())


def test_only_blank_ballots(store):
    e = _poll(store)
    e.ballots = {"1": BLANK, "2": BLANK}
    services.close_election(e)
    outcome = bot.tally(e)
    embed = bot.results_embed(e, outcome)
    assert embed.description == "Every ballot is blank. Ballots: 2."
    assert bot._results_view(e, outcome) == {}


@pytest.mark.parametrize("rule", KINDS)
def test_a_proxy_holder_can_cast_a_blank_ballot(store, rule):
    e = _poll(store, rule)
    e.procurations = {"200": "100"}
    menu = bot.ProxyBallotView(e, ["200"], include_own=True)
    menu.select._values = ["200"]
    interaction = _voter()
    asyncio.run(menu.on_select(interaction))
    if interaction.response.send_modal.await_count:
        screen = interaction.response.send_modal.await_args.args[0]
    else:
        screen = interaction.response.send_message.await_args.kwargs["view"]
    assert "Ballot for" in _abstain(screen)
    assert e.proxy_ballots == {"100": {"200": BLANK}} and not e.ballots
    assert bot.effective_ballots(e) == [("200", BLANK)]


@pytest.mark.parametrize("rule", KINDS)
def test_publication_export_and_personal_data(store, rule):
    e = _poll(store, rule, public_ballots=True, **({"k": 2} if rule == "kapproval" else {}))
    e.ballots = {"100": BLANK, "101": BALLOTS[e.ballot_kind]}
    services.close_election(e)

    data = bot.export_data(e, bot.tally(e), identified=True)
    exported = {entry["voter_id"]: entry["ballot"] for entry in json.loads(json.dumps(data))["ballots"]}
    assert exported["100"] == {"blank": True} and data["poll"]["blank_ballots"]
    table = services.ballots_csv(data, labels=("Ballot", "Voter", "By proxy")).decode("utf-8-sig")
    (row,) = [line for line in table.splitlines() if "<@100>" in line]
    assert row.endswith(",<@100>,0,,,")

    publisher = _voter(99)
    asyncio.run(bot.ballots.callback(publisher, e.id, True))
    assert "<@100>: **Blank ballot**" in publisher.response.send_message.await_args.args[0]
    (mine,) = services.member_data(store, "100")["polls"]
    assert mine["ballot"] == {"blank": True} and len(mine["published_ballot_numbers"]) == 1


def test_blank_ballots_of_a_test_poll_add_up(store):
    e = _poll(store, dummy=True)
    e.ballots = {"100": [BALLOTS["ranking"], BLANK, BLANK]}
    assert len(bot.effective_ballots(e)) == 3
    assert _screen(e).draft.ranking == []
    services.close_election(e)
    assert bot.tally(e).winners == ["Beta"]


@pytest.mark.parametrize("rule", ["plurality", "approval", "borda"])
def test_a_double_click_casts_one_ballot(store, rule):
    e = _poll(store, rule, dummy=True)
    menu = _screen(e)

    async def twice():
        await asyncio.gather(menu.on_abstain(_voter()), menu.on_abstain(_voter()))

    asyncio.run(twice())
    assert e.ballots == {"100": [BLANK]}


def test_set_in_the_form_and_copied(store):
    interaction = _voter(99)
    interaction.response.send_message.return_value = SimpleNamespace(message_id=5)
    asyncio.run(bot.create.callback(
        interaction, title="Lunch", rule=SimpleNamespace(value="borda"), more_settings=True
    ))
    form = interaction.response.send_modal.await_args.args[0]
    form.field._value, form.switches._values = "A\nB", ["blank_ballots"]
    asyncio.run(form.on_submit(interaction))
    assert store.elections[1].blank_ballots
    assert services.copy_poll(store.elections[1])[0]["blank_ballots"]


def test_french(store):
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    e = _poll(store)
    e.ballots = {"1": BLANK, "2": BALLOTS["ranking"]}
    services.close_election(e)
    embed = bot.results_embed(e, bot.tally(e))
    assert _fields(embed)[i18n.tr(store, 1, "Ballots")] == "2, dont 1 blanc"


def test_no_real_ballot_looks_blank():
    for ballot in [*BALLOTS.values(), [], "blank", ["blank"], {"blank": 1, "Other": 0}]:
        assert not v.is_blank(ballot)
    assert v.is_blank(json.loads(json.dumps(v.blank_ballot())))
    assert v.blank_ballot() is not v.blank_ballot()  # each ballot is its own object


def test_the_tick_survives_a_failed_save(store, monkeypatch):
    e = _poll(store, "range")
    form = _screen(e)
    form.field._value = "nonsense"
    refused = _voter()
    asyncio.run(form.on_submit(refused))
    menu = refused.response.send_message.await_args.kwargs["view"]

    def correct():
        opened = _voter()
        asyncio.run(menu.on_correct(opened))
        return opened.response.send_modal.await_args.args[0]

    form = correct()
    assert not form.abstain.default
    form.field._value, form.abstain._value = "nonsense", True
    with monkeypatch.context() as patch:
        patch.setattr(store, "save", AsyncMock(side_effect=OSError("disk full")))
        asyncio.run(form.on_submit(_voter()))
    assert not e.ballots
    form = correct()
    assert form.abstain.default and form.field.default == "nonsense"
