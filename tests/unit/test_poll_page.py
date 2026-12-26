"""The page of a poll on the web dashboard, with the same imitation of Discord as its lists."""

import asyncio
import itertools
import random
import re
import time

import discord
import pytest
from test_dashboard import CREATOR, HIDDEN, ME, ROLE, _error, _guild, _own_locks, _poll, _run
from yarl import URL

import bot
import counting
import dashboard
import i18n
import poll_page
import result_facts
import sign_in
import voting as v
import web

__all__ = ["_own_locks"]  # a fixture that applies by itself

PAGE = "/servers/1/polls/1"
OPTIONS = ["Dune", "Emma", "Ulysses", "Kim"]
SETTINGS = {"kapproval": {"k": 2}, "positional": {"points": [3, 1, 0, 0]}, "phragmen": {"k": 2},
            "range": {"max_grade": 10}, "majority_judgment": {"max_grade": 5, "grade_words": True}}


def _ballot(kind, rng):
    order = rng.sample(OPTIONS, len(OPTIONS))
    return {
        "single": order[0], "veto": order[0], "approval": sorted(order[:rng.randint(1, 3)]),
        "ranking": [[option] for option in order],
        "grades": {option: rng.randint(0, 5) for option in OPTIONS},
    }[kind]


def _closed(rule_key, ballots=None, *, seed=1, voters=15, **fields):
    """Return the fields of a closed poll, with made-up ballots unless some are given."""
    kind, rng = v.RULES[rule_key].ballot, random.Random(seed)
    if ballots is None:
        ballots = [_ballot(kind, rng) for _ in range(voters)]
    return {
        "status": "closed", "rule_key": rule_key, "ballot_kind": kind, "candidates": OPTIONS,
        "options": dict(SETTINGS.get(rule_key, {})), "rules_version": v.CURRENT_RULES,
        "tie_break_seed": "ab12", "ballots": {str(100 + i): b for i, b in enumerate(ballots)},
    } | fields


def _text(page):
    """Return what people read on a page, without its tags."""
    page = re.sub(r"<svg.*?</svg>", " ", page.partition("<main>")[2].partition("</main>")[0], flags=re.S)
    text = " ".join(re.sub(r"<[^>]*>", " ", page).split())
    return re.sub(r" ([,.])", r"\1", text)


def _top(page):
    return _text("<main>" + page.partition('<div class="outcome')[2].partition("</div>")[0].partition(">")[2])


def _see(tmp_path, guild=None, path=PAGE, **fields):
    """Return the page of a poll with these fields."""
    pages = []

    async def scenario(site):
        await _poll(site.store, "Next book", **fields)
        pages.append(await site.page(path))

    _run(tmp_path, scenario, guild or _guild())
    return pages[0]


# ---- who sees it ------------------------------------------------------------
@pytest.mark.parametrize("status", ["open", "closed", "cancelled", "submitting"])
def test_a_hidden_poll_looks_like_a_missing_one(tmp_path, status):
    async def scenario(site):
        await _poll(site.store, "Hidden", channel=HIDDEN, status=status)
        await _poll(site.store, "Elsewhere", guild=2, status=status)
        missing = await site.page("/servers/1/polls/999", 404)
        assert "This page doesn't exist" in missing
        for path in (PAGE, "/servers/1/polls/2", "/servers/1/polls/x", "/servers/3/polls/1",
                     "/servers/1/polls/" + "9" * 30):
            assert await site.page(path, 404) == missing, path

    # Managing the server isn't enough.
    _run(tmp_path, scenario, _guild(manager=True), _guild(2), _guild(3), member_of={1, 2})


@pytest.mark.parametrize("silent", ["fetch_member", "fetch_channel"])
def test_nothing_shows_when_discord_does_not_answer(tmp_path, silent):
    guild = _guild()
    getattr(guild, silent).side_effect = OSError

    async def scenario(site):
        await _poll(site.store, "Next book", channel=200)
        page = await site.page(PAGE, 503)
        assert "Discord isn't answering" in page and "Next book" not in page

    _run(tmp_path, scenario, guild)


def test_someone_who_left_the_server_sees_nothing(tmp_path):
    guild = _guild()
    guild.fetch_member.side_effect = _error(discord.NotFound, 10007)

    async def scenario(site):
        await _poll(site.store, "Next book")
        assert "Next book" not in await site.page(PAGE, 404)

    _run(tmp_path, scenario, guild)


def test_signing_in_returns_to_the_poll(tmp_path):
    async def scenario(site):
        async def account(*args):
            return sign_in.Account(ME, "Milo", "en", frozenset({1}))

        await _poll(site.store, "Next book")
        site.app[web._DISCORD].account = account
        page = await site.page(PAGE)
        assert "Next book" not in page
        assert page.replace("poll=1", "poll=9").replace("polls/1", "polls/9") == (
            await site.page("/servers/1/polls/9"))
        address = re.search(r'href="(/sign-in[^"]*)"', page)[1]
        for link, expected in (
            (address, PAGE), (address.replace("poll=1", "poll=//evil.example"), "/servers/1"),
            (address.replace("server=1", "server=2"), "/"),
        ):
            response = await site.client.get(link, allow_redirects=False)
            state = URL(response.headers["Location"]).query["state"]
            response = await site.client.get(
                "/callback", params={"state": state, "code": "c"}, allow_redirects=False
            )
            assert response.headers["Location"] == expected
            await site.client.get("/")

    _run(tmp_path, scenario, _guild(), signed_in=False)


# ---- polls without a result -------------------------------------------------
def test_an_open_poll_shows_how_many_voted_and_nothing_else_about_the_votes(tmp_path):
    fields = {"quorum": 10, "closes_at": time.time() + 8 * 86400 + 60, "eligible_role_id": ROLE,
              "option_descriptions": {"Emma": "By Jane Austen"}, "blank_ballots": True}
    guild = _guild(roles=[ROLE])
    guild.get_role.return_value.name = "Readers"

    one, other = (
        _see(tmp_path / name, guild, ballots={"8": choice, "9": choice}, **fields)
        for name, choice in (("a", "Dune"), ("b", "Emma"))
    )

    assert _text(one) == _text(other)  # so the page can't tell who is ahead
    text = _text(one)
    for said in ("You haven't voted yet", "Closes in 8 days", "2 ballots so far, 10 needed.",
                 "Emma By Jane Austen", "Only members with the role Readers can vote.",
                 "Blank ballots are allowed", "Each ballot names one option"):
        assert said in text
    assert re.search(r'href="https://discord.com/channels/1/100/900">Vote in Discord<', one)


@pytest.mark.parametrize("fields, said", [
    ({"status": "submitting", "candidates": [], "rule_key": "kapproval", "ballot_kind": "ranking",
      "options": {"pending_k": None, "pending_points": None}}, "Collecting options"),
    ({"status": "submitting", "candidates": [], "rule_key": "positional", "ballot_kind": "ranking",
      "options": {"pending_k": None, "pending_points": "5,3,1"}}, "first to last: 5, 3, 1."),
    ({"status": "draft"}, "Voting isn't open yet"),
    ({"status": "scheduled", "starts_at": time.time() + 3600}, "Voting opens: "),
    ({"closes_at": time.time() - 5}, "Closed, the result is on its way"),
    ({"status": "cancelled"}, "Called off, no result"),
    # Until its results are posted, a closure can still be undone.
    ({"status": "closed", "pending_results_page": 0}, "Closed, the result is on its way"),
])
def test_polls_that_have_no_result_yet(tmp_path, fields, said):
    text = _text(_see(tmp_path, **({"ballots": {str(ME): "Dune"}} | fields)))

    assert said in text
    assert "Vote in Discord" not in text and "won" not in text.split()


def test_a_slow_count_goes_on_for_the_next_visit(tmp_path, monkeypatch):
    monkeypatch.setattr(poll_page, "COUNT_TIMEOUT", 0.05)
    count, calls = counting.count_closed, []

    async def scenario(site):
        release = asyncio.Event()

        async def slow(e):
            calls.append(e.id)
            await release.wait()
            return await count(e)

        monkeypatch.setattr(counting, "count_closed", slow)
        await _poll(site.store, "Next book", status="closed", ballots={"8": "Dune"})
        for _ in range(2):
            assert "The result isn't ready yet" in await site.page(PAGE)
        release.set()
        await asyncio.sleep(0.1)
        for _ in range(2):
            assert "Dune won" in await site.page(PAGE)
        assert calls == [1]

    _run(tmp_path, scenario, _guild())


def test_a_failed_count_is_logged_without_its_message(tmp_path, monkeypatch, caplog):
    async def fail(e):
        raise ValueError("secret ballot")

    monkeypatch.setattr(counting, "count_closed", fail)
    page = _see(tmp_path, status="closed", ballots={"8": "Dune"})

    assert "The count failed" in page
    assert "Couldn't count election 1" in caplog.text and "secret ballot" not in caplog.text


# ---- results ----------------------------------------------------------------
@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("rule_key", v.RULES)
def test_the_page_and_the_discord_message_give_the_same_facts(
    tmp_path, monkeypatch, rule_key, language
):
    async def scenario(site):
        monkeypatch.setattr(bot, "store", site.store)
        await site.store.set_guild_setting(1, "language", language)
        for seed in range(6):
            fields = _closed(rule_key, seed=seed, voters=(15, 4)[seed % 2])
            fields["ballots"] |= {"1": v.blank_ballot()}
            e = await _poll(site.store, "Next book", quorum=(None, 9)[seed % 2], **fields)
            page = await site.page(f"/servers/1/polls/{e.id}?lang={language}")
            text, top = _text(page), _top(page)
            outcome = counting.tally(e)
            facts = result_facts.facts_of(e, outcome)
            embed = bot.results_embed(e, outcome)

            assert all(option in top for option in outcome.winners)
            assert ("wins" if language == "en" else "gagne") in top or rule_key != "plurality"
            # Every number of the message, except the shares of its text bars, is on the page.
            for field in embed.fields:
                if field.name.startswith(("`", "Publi")):
                    continue
                for line in field.value.splitlines():
                    line = re.sub(r"\([\d,.]+\s?%\)|[█▏▎▍▌▋▊▉░]+|/ \d+|`", " ", line)
                    for number in re.findall(r"\d+(?:[.,]\d+)?", line):
                        assert re.search(rf"(?<![\d.,]){re.escape(number)}(?![\d])", text), (field.name, line)
            for place in facts.ranking:
                for option in place.options:
                    assert f"{place.rank}. " in text and option in text
            if facts.missed_quorum:
                quorum = i18n.translate(language, "Not enough ballots")
                assert quorum.lower() in top.lower() and "outcome won" not in page

    _run(tmp_path, scenario, _guild())


RANK = [[option] for option in OPTIONS]
REVERSED = RANK[::-1]
CYCLE = [[["Dune"], ["Emma"], ["Ulysses"], ["Kim"]], [["Emma"], ["Ulysses"], ["Dune"], ["Kim"]],
         [["Ulysses"], ["Dune"], ["Emma"], ["Kim"]]]
# Dune leads, then the ballots of Ulysses go to Emma.
MOVES = [RANK] * 4 + [[["Emma"], ["Dune"], ["Ulysses"], ["Kim"]]] * 3 + [
    [["Ulysses"], ["Emma"], ["Dune"], ["Kim"]]] * 2


@pytest.mark.parametrize("fields, said", [
    (_closed("plurality", ["Dune", "Dune", "Emma"]), "Dune won 2 of 3 ballots, against 1 for Emma."),
    (_closed("plurality", ["Dune"]), "Dune won 1 of 1 ballots."),
    (_closed("plurality", ["Dune", "Emma"]), "A tie Tied for first: Dune, Emma"),
    (_closed("veto", ["Emma", "Kim", "Ulysses"]), "The fewest ballots against it: 0 of 3."),
    (_closed("approval", [["Dune", "Emma"], ["Dune"]]), "2 of 2 ballots, against 1 for Emma."),
    (_closed("borda", [RANK]), "Dune won 3 points, against 2 for Emma."),
    (_closed("range", [{"Dune": 9, "Emma": 6, "Ulysses": 1, "Kim": 0}] * 2),
     "Average grade: 9.00 out of 10, against 6.00 for Emma."),
    (_closed("majority_judgment", [{"Dune": 5, "Emma": 4, "Ulysses": 1, "Kim": 0}]),
     "Middle grade: “Excellent”, against “Very good” for Emma."),
    (_closed("majority_judgment", [{"Dune": 5, "Emma": 4, "Ulysses": 1, "Kim": 0},
                                   {"Dune": 4, "Emma": 4, "Ulysses": 1, "Kim": 0}]),
     "Middle grade: “Very good”, the same as Emma."),
    (_closed("irv", MOVES), "Emma won 5 of 9 ballots, against 4 for Dune."),
    (_closed("irv", MOVES), "At first, Dune was ahead, 4 to 3. Then ballots moved"),
    (_closed("two_round", MOVES), "Emma won 5 of 9 ballots, against 4 for Dune."),
    (_closed("coombs", [RANK] * 3), "In the last round, 3 of 3 ballots put it first: more than half."),
    (_closed("baldwin", [RANK] * 3), "Dune won It is the last option left."),
    (_closed("schulze", [RANK] * 3), "Against each of the other options, more ballots prefer it."),
    (_closed("schulze", [[["Dune"], ["Kim"]]] * 2 + [[["Kim"], ["Dune"]]], candidates=["Dune", "Kim"]),
     "More ballots prefer it to Kim: 2 to 1."),
    (_closed("schulze", [*CYCLE, CYCLE[0], CYCLE[0], CYCLE[1]]),
     "No option wins all its duels. This one wins 2 of 3."),
    (_closed("condorcet", CYCLE), "A tie Tied for first: Dune, Emma, Kim, Ulysses"),
    (_closed("irv", [RANK, REVERSED]), "A random draw settled it."),
    (_closed("irv", [RANK, REVERSED], tie_break_seed=None), "It was settled by alphabetical order."),
    (_closed("plurality", ["Dune"], dummy=True), "Test poll: one person can vote several times."),
    (_closed("plurality", ["Dune"], quorum=3),
     "Not enough ballots 1 ballot, and this poll needed 3. The result below is only indicative. First: Dune"),
    (_closed("plurality", ["Dune", "Emma"], quorum=3), "A tie, and not enough ballots"),
    (_closed("plurality", []), "No result Nobody voted."),
    (_closed("plurality", [v.blank_ballot()] * 2), "No result Every ballot is blank. Ballots: 2."),
    (_closed("phragmen", [["Dune"], ["Dune", "Emma"], ["Emma"]]), "Elected: Dune, Emma"),
    (_closed("phragmen", [["Dune"], ["Emma"], ["Kim"]], options={"k": 1}),
     "A tie Tied for 1 seat: Dune, Emma, Kim If you need to decide now, the random draw gives"),
    (_closed("phragmen", [["Dune"]]), "1 seat stays empty, as no other option was approved."),
    (_closed("phragmen", [[]]), "Nobody is elected No option was approved."),
])
def test_the_top_of_the_page_says_what_won_and_why(tmp_path, fields, said):
    assert said in _top(_see(tmp_path, **fields))


def test_what_follows_the_result(tmp_path):
    guild = _guild()
    guild.get_role.return_value.name = "Readers"
    text = _text(_see(tmp_path, guild, **_closed(
        "bucklin_rounds", [RANK] * 3, rules_version=0, role_members=4, eligible_role_id=ROLE,
        option_descriptions={"Emma": "By Jane Austen"},
    )))

    assert "The poll keeps its original rules." in text
    assert "3 of 4 members with the role Readers (75%)" in text
    assert "Emma By Jane Austen" in text


def test_a_count_shows_no_voter(tmp_path):
    fields = _closed("schulze", creator_id=CREATOR, public_ballots=True)
    fields["ballots"] = {str(10**17 + i): b for i, b in enumerate(fields["ballots"].values())}
    page = _see(tmp_path, **fields)

    assert not any(voter in page for voter in fields["ballots"])


def test_typed_texts_are_escaped(tmp_path):
    bad = "<script>alert(1)</script>"

    async def scenario(site):
        for rule_key in ("plurality", "irv", "schulze", "phragmen", "majority_judgment"):
            fields = _closed(rule_key)
            e = await _poll(site.store, bad, **fields)
            e.candidates = [bad, *OPTIONS[1:]]
            e.option_descriptions = {bad: bad}
            e.ballots = {voter: _renamed(ballot, bad) for voter, ballot in e.ballots.items()}
            response = await site.client.get(f"/servers/1/polls/{e.id}")
            text = await response.text()
            assert "<script" not in text and text.count("&lt;script&gt;alert(1)") > 4

    _run(tmp_path, scenario, _guild(1, bad))


def _renamed(ballot, new):
    if isinstance(ballot, dict):
        return {_renamed(option, new): grade for option, grade in ballot.items()}
    if isinstance(ballot, list):
        return [_renamed(item, new) for item in ballot]
    return new if ballot == "Dune" else ballot


def test_no_style_is_written_in_the_page_since_browsers_would_ignore_it(tmp_path):
    assert "style-src 'self'" in web.HEADERS["Content-Security-Policy"]
    assert not any(" style=" in page.read_text(encoding="utf-8") for page in web.PAGES.glob("*.html"))


# ---- duels ------------------------------------------------------------------
def test_duels_count_equal_options_and_those_left_out():
    rankings = [[["Dune"], ["Emma"]], [["Emma", "Dune"], ["Kim"]], [["Kim"]], [["Ulysses"], ["Dune"]]]

    assert v.duels("Dune", rankings, OPTIONS) == {"Emma": (2, 0), "Ulysses": (2, 1), "Kim": (3, 1)}


def test_a_winner_that_loses_a_duel_means_that_no_option_wins_them_all():
    # The page says so. It holds for every method that compares options two by two.
    for seed, rule_key in itertools.product(range(40), filter(v.compares_pairs, v.RULES)):
        rng = random.Random(seed)
        ballots = [_ballot("ranking", rng) for _ in range(rng.randint(3, 9))]
        winners = v.evaluate(rule_key, "ranking", ballots, OPTIONS, seed="a").winners
        unbeaten = [
            option for option in OPTIONS
            if all(ahead > behind for ahead, behind in v.duels(option, ballots, OPTIONS).values())
        ]
        assert not unbeaten or winners == unbeaten


def test_the_lists_link_to_the_poll(tmp_path):
    async def scenario(site):
        await _poll(site.store, "Open one")
        await _poll(site.store, "Closed one", status="closed")
        page = await site.page()
        for number in (1, 2):
            assert f'<a href="/servers/1/polls/{number}">' in page
        assert dashboard.is_published(site.store.get(2))

    _run(tmp_path, scenario, _guild())
