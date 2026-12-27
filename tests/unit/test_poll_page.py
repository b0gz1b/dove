"""The page of a poll on the web dashboard, with the same imitation of Discord as its lists."""

import asyncio
import itertools
import random
import re
import threading
import time

import discord
import pytest
from test_dashboard import CREATOR, HIDDEN, ME, ROLE, _error, _guild, _own_locks, _poll, _run
from yarl import URL

import access
import bot
import counting
import dashboard
import i18n
import poll_page
import result_facts
import services
import sign_in
import voting as v
import web
from store import Store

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


def test_nothing_shows_when_discord_does_not_answer(tmp_path):
    guild = _guild()
    guild.fetch_member.side_effect = OSError

    async def scenario(site):
        await _poll(site.store, "Next book")
        page = await site.page(PAGE, 503)
        assert "Discord isn't answering" in page and "Next book" not in page
        assert await site.page("/servers/1/polls/999", 503) == page

    _run(tmp_path, scenario, guild)


@pytest.mark.parametrize("problem", ["no answer", "too many requests"])
def test_a_poll_that_could_not_be_checked_looks_missing_too(tmp_path, monkeypatch, problem):
    guild = _guild()
    guild.fetch_channel.side_effect = OSError

    async def scenario(site):
        await _poll(site.store, "Next book", channel=200, creator_id=ME, **_closed("irv"))
        missing = await site.page("/servers/1/polls/999", 404)
        assert "try again in a minute" in missing
        if problem == "too many requests":
            monkeypatch.setattr(access.Answers, "MAX_PER_PERSON", 1)
        for path in ("", "/methods", "/ballots", "/files/csv"):
            assert await site.page(PAGE + path, 404) == missing
        assert guild.fetch_channel.await_count == (4 if problem == "no answer" else 0)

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


def test_the_website_makes_one_count_at_a_time_after_those_of_the_bot(tmp_path, monkeypatch):
    monkeypatch.setattr(poll_page, "COUNT_TIMEOUT", 0.05)
    monkeypatch.setattr(dashboard, "COUNT_TIMEOUT", 0.05)
    release, started = asyncio.Event(), []

    def slow(count):
        async def counted(e, *args, **options):
            started.append(e.id)
            await release.wait()
            return await count(e, *args, **options)
        return counted

    for name in ("count_closed", "compare_methods"):
        monkeypatch.setattr(counting, name, slow(getattr(counting, name)))

    async def scenario(site):
        for number in range(1, 5):
            await _poll(site.store, f"Poll {number}", **_closed("schulze"))
        paths = [
            "/servers/1",
            *(f"/servers/1/polls/{number}{page}" for number in range(1, 5) for page in ("", "/methods")),
        ]
        waiting = "The result isn't ready yet"
        # A poll of another server closes: its count comes first.
        async with counting._count_locks.setdefault(9, asyncio.Lock()):
            assert all(waiting in page for page in await asyncio.gather(*map(site.page, paths)))
        assert started == []
        assert all(waiting in page for page in await asyncio.gather(*map(site.page, paths)))
        assert len(started) == 1
        release.set()
        monkeypatch.setattr(poll_page, "COUNT_TIMEOUT", 5)
        monkeypatch.setattr(dashboard, "COUNT_TIMEOUT", 5)
        assert not any(waiting in page for page in await asyncio.gather(*map(site.page, paths)))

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
     "Dune won More ballots prefer it to Kim. "),
    (_closed("schulze", [[["Dune"], ["Kim"]]] * 4 + [[["Kim"], ["Dune"]]], candidates=["Dune", "Kim"]),
     "More ballots prefer it to Kim: 4 to 1."),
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


DUELS = ("Dune against each option", "Against Kim", "4 to 0", "3 to 0", "wins 2 of 3")
FEW = "Few people voted. The votes of each duel aren't shown"


@pytest.mark.parametrize("rule_key", [key for key in v.RULES if v.compares_pairs(key)])
@pytest.mark.parametrize("ballots", [[RANK] * 4, [*CYCLE, CYCLE[0]], [RANK] * 4 + [v.blank_ballot()] * 3])
def test_duels_of_few_people_are_for_organisers(tmp_path, rule_key, ballots):
    fields = _closed(rule_key, ballots)
    shown = _text(_see(tmp_path / "member", **fields))
    assert not [said for said in DUELS if said in shown]
    if " won " not in shown:  # a tie has no duels to show
        return
    assert FEW in shown
    shown = _text(_see(tmp_path / "organiser", _guild(manager=True), **fields))
    assert "Dune against each option Against" in shown and FEW not in shown


def test_duels_of_enough_people_are_for_everyone(tmp_path):
    shown = _text(_see(tmp_path, **_closed("schulze", [RANK] * 5)))
    assert "Dune against each option Against" in shown and FEW not in shown


def test_the_votes_of_one_person_for_others_do_not_make_duels_public(tmp_path):
    ballots = {str(number): RANK for number in range(100, 104)}
    shown = _text(_see(tmp_path, **_closed("schulze", []) | {
        "ballots": ballots, "procurations": {"200": "100", "201": "100"},
        "proxy_ballots": {"100": {"200": RANK, "201": RANK}},
    }))
    assert "Dune won" in shown and FEW in shown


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


# ---- someone's own ballot ---------------------------------------------------
def _own(page):
    return _text("<main>" + page.partition('<section class="panel">')[2].partition("</section>")[0])


@pytest.mark.parametrize("rule_key, ballot, said", [
    ("plurality", "Emma", "You chose Emma."),
    ("veto", "Emma", "You voted against Emma."),
    ("approval", ["Dune", "Emma"], "You chose: Dune, Emma"),
    ("approval", [], "You chose no option."),
    ("range", {"Dune": 7, "Emma": 2, "Ulysses": 0, "Kim": 1}, "Dune: 7 · Emma: 2"),
    ("majority_judgment", {"Dune": 5, "Emma": 1, "Ulysses": 0, "Kim": 2}, "Dune: Excellent · Emma: Poor"),
    ("borda", [["Emma"], ["Dune", "Kim"]], "Your ranking: Emma > Dune = Kim Left out: Ulysses"),
    ("plurality", v.blank_ballot(), "It is blank"),
])
def test_people_find_their_own_ballot(tmp_path, rule_key, ballot, said):
    fields = _closed(rule_key)
    fields["ballots"][str(ME)] = ballot
    own = _own(_see(tmp_path, **fields))

    assert "Your ballot was counted" in own and said in own and "Only you see this." in own


def test_nobody_gets_the_ballot_of_someone_else(tmp_path):
    async def scenario(site):
        me, holder = str(ME), "8"
        # (ballots, proxies, ballots cast by proxy) and what I read
        cases = [
            (({"9": "Emma"}, {}, {}), "No ballot is recorded as yours"),
            (({"9": "Emma", me: "Kim"}, {}, {}), "Your ballot was counted You chose Kim."),
            # My proxy voted, or didn't. I also hold someone's proxy, whose ballot isn't mine.
            (({"8": "Emma", me: "Kim"}, {me: holder}, {holder: {me: "Dune"}}),
             "Your proxy's ballot was counted for you You chose Dune."),
            (({"8": "Emma", me: "Kim"}, {me: holder}, {}), "Your ballot was counted You chose Kim."),
            (({"8": "Emma"}, {"9": me}, {me: {"9": "Dune"}}), "No ballot is recorded as yours"),
        ]
        for (ballots, procurations, proxy_ballots), said in cases:
            e = await _poll(site.store, "Next book", **_closed(
                "plurality", ballots=[]) | {"ballots": ballots, "procurations": procurations,
                                            "proxy_ballots": proxy_ballots})
            own = _own(await site.page(f"/servers/1/polls/{e.id}"))
            assert own.startswith(said), said
            assert "Emma" not in own

    _run(tmp_path, scenario, _guild())


def test_the_number_of_a_ballot_is_that_of_the_published_list(tmp_path):
    async def scenario(site):
        fields = _closed("plurality") | {"dummy": True}
        fields["ballots"] = {"8": ["Dune", "Dune"], str(ME): ["Emma", "Kim"]}
        e = await _poll(site.store, "Next book", **fields)
        own = _own(await site.page(PAGE))
        assert "Your ballots were counted" in own and "Number" not in own
        assert e.ballot_order is None  # a visit draws nothing
        counting.ensure_ballot_order(e)
        exported = counting.export_data(e, counting.tally(e), identified=False)["ballots"]
        own = _own(await site.page(PAGE))
        found = re.findall(r"You chose (\w+)\. Number (\d+)", own)
        assert sorted(option for option, _ in found) == ["Emma", "Kim"]
        assert all(exported[int(number) - 1]["ballot"] == option for option, number in found)

    _run(tmp_path, scenario, _guild())


def test_erasing_data_also_hides_whose_ballot_it_was(tmp_path):
    async def scenario(site):
        fields = _closed("plurality")
        fields["ballots"][str(ME)] = "Emma"
        await _poll(site.store, "Next book", **fields)
        assert "Your ballot was counted" in await site.page(PAGE)
        await site.store.save(*services.erase_member(site.store, str(ME)))
        assert "No ballot is recorded as yours" in await site.page(PAGE)

    _run(tmp_path, scenario, _guild())


# ---- rounds -----------------------------------------------------------------
def test_earlier_rounds_say_who_was_removed_and_where_ballots_went(tmp_path):
    text = _text(_see(tmp_path, **_closed("irv", MOVES)))

    assert "Round 1: Kim removed" in text and "Round 2: Ulysses removed" in text
    assert "Round 3" not in text  # the last one is shown first, as the final round
    assert "Emma 5 (+2) Winner Dune 4" in text


def test_the_seats_of_phragmen(tmp_path):
    ballots = [["Dune", "Emma"]] * 3 + [["Kim"]] * 2
    text = _text(_see(tmp_path, **_closed("phragmen", ballots)))

    assert "Seat 1: " in text and "Seat 2: Kim" in text
    assert "A tie for this seat. The random draw is followed here." in text


@pytest.mark.parametrize("rule_key", filter(v.shows_count, v.RULES))
def test_every_round_is_shown(tmp_path, rule_key):
    async def scenario(site):
        for seed in range(5):
            e = await _poll(site.store, "Next book", **_closed(rule_key, seed=seed, voters=7))
            text = _text(await site.page(f"/servers/1/polls/{e.id}"))
            rounds = await counting.count_rounds(e)
            word = "Seat" if rule_key == "phragmen" else "Round"
            shown = len(re.findall(rf"{word} \d+: ", text))
            assert shown == len(rounds) - (word == "Round")
            for count in rounds:
                for score in count.scores.values():
                    assert v.format_number(score) in text

    _run(tmp_path, scenario, _guild())


# ---- comparison of methods --------------------------------------------------
def test_the_comparison_gives_the_winners_of_every_method(tmp_path):
    async def scenario(site):
        e = await _poll(site.store, "Next book", **_closed("irv", MOVES))
        assert f'href="{PAGE}/methods"' in await site.page(PAGE)
        page = await site.page(PAGE + "/methods")
        text = _text(page)
        assert "The result is Emma, with the method announced for this poll" in text
        listed = []
        for section in re.findall(r"<section>(.*?)</section>", page, re.S):
            heading = re.search(r"<h2>(.*?)</h2>", section)[1]
            labels = [re.sub(r"\s*<.*", "", item) for item in re.findall(r"<li>(.*?)</li>", section)]
            listed += [(label, heading) for label in labels]
        found = await counting.compare_methods(e)
        assert len(listed) == len(found) - 1
        for label, heading in listed:
            winners = found[label].winners
            assert "Same result" in heading if winners == ["Emma"] else all(w in heading for w in winners)
        assert "Pluralité (premier choix uniquement)" in await site.page(PAGE + "/methods?lang=fr")

    _run(tmp_path, scenario, _guild())


@pytest.mark.parametrize("fields, status", [
    ({"status": "open", "rule_key": "irv", "ballot_kind": "ranking"}, 303),
    (_closed("plurality"), 303),
    (_closed("irv", []), 303),
    (_closed("irv") | {"channel": HIDDEN}, 404),
])
def test_polls_without_a_comparison(tmp_path, fields, status):
    async def scenario(site):
        await _poll(site.store, "Next book", **fields)
        response = await site.client.get(PAGE + "/methods", allow_redirects=False)
        assert (response.status, response.headers.get("Location")) == (
            status, PAGE if status == 303 else None)

    _run(tmp_path, scenario, _guild())


def test_the_comparison_waits_until_the_result_is_posted(tmp_path):
    text = _text(_see(tmp_path, path=PAGE + "/methods", **_closed("irv", MOVES, pending_results_page=0)))

    assert "The result isn't ready yet" in text and "Emma" not in text


# ---- for organisers ---------------------------------------------------------
VOTERS = [str(4_000_000_000 + number) for number in range(6)]
FILES = ("/files/csv", "/files/json")


def _voted(rule_key="plurality", **fields):
    """A closed poll where the voters' IDs can be recognised, one of them by proxy."""
    fields = _closed(rule_key, voters=len(VOTERS), **fields)
    ballots = dict(zip(VOTERS, fields["ballots"].values()))
    return fields | {
        "ballots": ballots, "procurations": {VOTERS[0]: VOTERS[1]},
        "proxy_ballots": {VOTERS[1]: {VOTERS[0]: ballots.pop(VOTERS[0])}},
    }


async def _get(site, path, status=200):
    response = await site.client.get(PAGE + path, allow_redirects=False)
    assert response.status == status, path
    return response, await response.read()


@pytest.mark.parametrize("public", [False, True])
@pytest.mark.parametrize("rule_key", v.RULES)
def test_no_voter_appears_unless_the_poll_allowed_it(tmp_path, rule_key, public):
    async def scenario(site):
        e = await _poll(site.store, "Next book", **_voted(rule_key, public_ballots=public))
        for path in ("", "/methods", "/ballots", *FILES):
            if path == "/methods" and not poll_page.can_compare(e):
                continue
            response, content = await _get(site, path)
            seen = content.decode() + str(response.headers)
            assert not [voter for voter in VOTERS if voter in seen], path
            assert "voter_id" not in seen and "by_proxy" not in seen and "By proxy" not in seen
        assert ("?voters" in await site.page(PAGE)) == public
        for path in FILES:
            for query in ("?voters", "?voters=", "?voters=yes"):
                _, content = await _get(site, path + query, 200 if public else 404)
                assert [voter for voter in VOTERS if voter in content.decode()] == VOTERS * public
        _, page = await _get(site, "/ballots?voters")
        assert not [voter for voter in VOTERS if voter in page.decode()]

    _run(tmp_path, scenario, _guild(manager=True))


@pytest.mark.parametrize("creator, manager, status", [
    (CREATOR, False, 403), (ME, False, 200), (CREATOR, True, 200),
])
def test_only_organisers_get_the_ballots(tmp_path, creator, manager, status):
    async def scenario(site):
        await _poll(site.store, "Next book", **_voted(creator_id=creator, public_ballots=True))
        assert ("For organisers" in await site.page(PAGE)) == (status == 200)
        for path in ("/ballots", *FILES, "/files/csv?voters", "/files/json?voters"):
            _, content = await _get(site, path, status)
            assert (b"This page is for organisers" in content) == (status == 403)
            assert status == 200 or b"Dune" not in content

    _run(tmp_path, scenario, _guild(manager=manager))


def test_organisers_get_nothing_from_a_hidden_poll(tmp_path):
    async def scenario(site):
        await _poll(site.store, "Hidden", channel=HIDDEN, **_voted(creator_id=ME))
        missing = await site.page("/servers/1/polls/999", 404)
        for path in ("/ballots", *FILES, "/files/exe"):
            assert await site.page(PAGE + path, 404) == missing

    _run(tmp_path, scenario, _guild(manager=True))


@pytest.mark.parametrize("fields", [
    {"status": "open"}, {"status": "cancelled"}, {"status": "scheduled"},
    {"status": "closed", "pending_results_page": 0},
])
def test_organisers_wait_for_the_result(tmp_path, fields):
    async def scenario(site):
        e = await _poll(site.store, "Next book", **_voted(public_ballots=True) | fields)
        shown = await site.page(PAGE)
        assert "/ballots" not in shown and "/files" not in shown
        for path in ("/ballots", *FILES, "/files/json?voters"):
            response, _ = await _get(site, path, 303)
            assert response.headers["Location"] == PAGE
        assert e.ballot_order is None

    _run(tmp_path, scenario, _guild(manager=True))


def test_the_files_are_those_of_discord(tmp_path):
    async def scenario(site):
        e = await _poll(site.store, "Next book", **_voted("irv", public_ballots=True))
        for language, identified in itertools.product(("en", "fr"), (False, True)):
            query = f"?lang={language}" + "&voters" * identified
            expected = counting.export_files(
                e, counting.tally(e), identified=identified, language=language)
            for kind in ("csv", "json"):
                response, content = await _get(site, f"/files/{kind}{query}")
                assert content == expected[f"dove-poll-1.{kind}"]
                assert response.headers["Content-Disposition"] == (
                    f'attachment; filename="dove-poll-1.{kind}"')
                assert response.content_type == {"csv": "text/csv", "json": "application/json"}[kind]
                assert response.headers["Cache-Control"] == "no-store"

    _run(tmp_path, scenario, _guild(manager=True))


def test_the_order_of_the_ballots_is_kept_before_it_is_shown(tmp_path, caplog):
    """Closed polls of older versions have no order yet."""
    async def scenario(site):
        e = await _poll(site.store, "Next book", **_voted())
        save = site.store._write

        async def fail(*args):
            raise OSError("Dune")

        site.store._write = fail
        for path in ("/ballots", "/ballots", *FILES):
            _, content = await _get(site, path, 503)
            assert b"be shown yet" in content and b"Emma" not in content
        assert "OSError" in caplog.text and "Dune" not in caplog.text
        site.store._write = save
        shown = re.findall(r"<li><strong>(\w+)", (await site.page(PAGE + "/ballots")).replace("\n", ""))
        again = Store(str(tmp_path / "polls.db")).get(1, 1)
        assert again.ballot_order == e.ballot_order and len(shown) == len(VOTERS)
        exported = counting.export_data(again, counting.tally(again), identified=False)["ballots"]
        assert [entry["ballot"] for entry in exported] == shown

    _run(tmp_path, scenario, _guild(manager=True))


@pytest.mark.parametrize("rule_key, ballot, said", [
    ("plurality", "Dune", "Dune"),
    ("veto", "Dune", "Against Dune"),
    ("approval", ["Dune", "Kim"], "Dune, Kim"),
    ("approval", [], "No option chosen"),
    ("irv", [["Emma"], ["Dune", "Kim"]], "Emma > Dune = Kim Left out: Ulysses"),
    ("range", {"Dune": 3, "Emma": 0}, "Dune: 3 · Emma: 0"),
    ("majority_judgment", {"Dune": 5}, "Dune: Excellent"),
    ("irv", {"blank": True}, "Blank ballot"),
])
def test_what_a_ballot_says(tmp_path, rule_key, ballot, said):
    page = _see(tmp_path, _guild(manager=True), PAGE + "/ballots", **_closed(rule_key, [ballot]))
    assert _text("<main>" + page.partition('<ol class="ballots"')[2].partition(">")[2]) == said


def test_long_lists_of_ballots_are_cut_into_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "BALLOTS_ON_A_PAGE", 4)

    async def scenario(site):
        e = await _poll(site.store, "Next book", **_closed("plurality", voters=10))
        found = []
        for number, address in enumerate(("", "?page=2", "?page=3"), 1):
            page = await site.page(PAGE + "/ballots" + address)
            assert f'start="{4 * number - 3}"' in page and f"Page {number} of 3" in page
            found += re.findall(r"<strong>(\w+)</strong>", page.partition('<ol class="ballots"')[2].partition("</ol>")[0])
        assert found == [
            entry["ballot"] for entry in counting.export_data(e, counting.tally(e), identified=False)["ballots"]
        ]
        for wrong in ("0", "-1", "x", "", "9" * 30):
            assert "Page 1 of 3" in await site.page(PAGE + "/ballots?page=" + wrong)
        assert "Page 3 of 3" in await site.page(PAGE + "/ballots?page=99")

    _run(tmp_path, scenario, _guild(manager=True))


def test_files_are_written_one_at_a_time_away_from_the_bot(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "FILE_TIMEOUT", 0.05)
    write, go, threads = counting._write_export, threading.Event(), []

    def slow(*args):
        threads.append(threading.current_thread())
        go.wait(5)
        return write(*args)

    monkeypatch.setattr(counting, "_write_export", slow)

    async def scenario(site):
        await _poll(site.store, "Next book", **_voted())
        first = asyncio.create_task(_get(site, "/files/json"))
        while not threads:
            await asyncio.sleep(0.01)
        _, content = await _get(site, "/files/csv", 503)
        assert b"DOVE is preparing other files" in content
        assert "won" in await site.page(PAGE)  # the bot goes on
        go.set()
        await first
        await _get(site, "/files/csv")
        assert len(threads) == 2 and threading.main_thread() not in threads

    _run(tmp_path, scenario, _guild(manager=True))


@pytest.mark.parametrize("public", [False, True])
def test_voters_are_told_if_organisers_can_publish_names(tmp_path, public):
    own = _own(_see(tmp_path, **_closed("plurality", ["Dune"]) | {
        "ballots": {str(ME): "Dune"}, "public_ballots": public}))
    assert "Only you see this." in own and ("publish ballots with names" in own) == public
