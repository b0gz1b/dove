"""Drives the real UI classes with mock interactions (no network)."""
import asyncio
import os
import tempfile
import time
from fractions import Fraction
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

os.environ["BALLOTBOT_DB"] = os.path.join(tempfile.mkdtemp(), "db.json")
import bot as B
import voting as v
from store import Store


proposal_message = MagicMock()
proposal_message.id = 500
proposal_message.embeds = [MagicMock()]
proposal_message.edit = AsyncMock()
proposal_message.delete = AsyncMock()
proposal_channel = MagicMock()
proposal_channel.send = AsyncMock(return_value=proposal_message)
proposal_channel.fetch_message = AsyncMock(return_value=proposal_message)
proposal_channel.get_partial_message.return_value = proposal_message


def fake_interaction(uid, guild=1):
    i = MagicMock()
    i.user = SimpleNamespace(id=uid, display_name=f"Candidate {uid}")
    i.guild_id = guild
    i.channel_id = 10
    i.permissions = SimpleNamespace(manage_guild=False, read_message_history=True)
    i.client = MagicMock()
    i.client.get_channel.return_value = proposal_channel
    i.response.send_message = AsyncMock()
    i.response.edit_message = AsyncMock()
    i.response.send_modal = AsyncMock()
    i.response.defer = AsyncMock()
    i.followup.send = AsyncMock()
    return i


def last_text(i):
    c = i.followup.send.call_args or i.response.send_message.call_args
    return c.args[0] if c.args else c.kwargs.get("content", "")


async def open_ranking_form(uid, election_id):
    """Press Vote, then "Type it instead"."""
    i = fake_interaction(uid)
    await B.VoteButton(election_id).callback(i)
    click = fake_interaction(uid)
    await i.response.send_message.call_args.kwargs["view"].on_type(click)
    return click.response.send_modal.call_args.args[0]


def test_ranking_modal_prefills_numeric_rankings():
    long_candidates = [
        f"Option {i:02} " + "x" * (60 - len(f"Option {i:02} ")) for i in range(25)
    ]
    cases = [
        (long_candidates, [[candidate] for candidate in long_candidates]),
        (["Alpha", "Beta", "Gamma"], [["Beta"], ["Alpha", "Gamma"]]),
        (["A", "B", "C"], [["B"], ["A"], ["C"]]),
    ]
    for candidates, ranking in cases:
        election = SimpleNamespace(id=1, guild_id=1, title="Test", candidates=candidates)
        modal = B.RankingModal(election, ranking)
        default = modal.field.default

        assert len(default) <= modal.field.max_length
        assert v.parse_ranking(default, candidates) == ranking

    original_name_default = " > ".join(" = ".join(level) for level in cases[0][1])
    assert len(original_name_default) == 1572


async def main():
    test_ranking_modal_prefills_numeric_rankings()
    ch = ["Memphis", "Nashville", "Chattanooga", "Knoxville"]
    # ---------- ranking election (IRV)
    e = await B.store.create(
        guild_id=1,
        channel_id=10,
        creator_id=99,
        title="Capital?",
        rule_key="irv",
        ballot_kind="ranking",
        candidates=ch,
        options={},
    )
    e.message_id = 555
    B.poll_view(e)  # DynamicItems construct inside a View
    assert "1." in str(B.poll_embed(e).fields[0].value)

    # ---------- create a prepared election and start it later
    draft_creator = fake_interaction(99)
    draft_creator.response.send_message.return_value = SimpleNamespace(message_id=502)
    await B.create.callback(
        draft_creator,
        title="Manual start",
        rule=B.app_commands.Choice(name="Plurality", value="plurality"),
        candidates="Alpha, Beta",
        manual_start=True,
    )
    draft = B.store.get(B.store.next_id - 1)
    assert draft.status == "draft"
    assert "isn't open yet" in B.poll_embed(draft).description
    start_interaction = fake_interaction(99)
    await B.start.callback(start_interaction, draft.id)
    assert draft.status == "open"
    assert "Voting is open" in start_interaction.followup.send.call_args.args[0]

    # A maximum-size valid candidate list must fit Discord's per-field limit.
    long_candidates = [f"Option {i:02} " + "x" * (60 - len(f"Option {i:02} ")) for i in range(25)]
    long_election = await B.store.create(
        guild_id=1,
        channel_id=10,
        creator_id=99,
        title="Long candidate names",
        rule_key="plurality",
        ballot_kind="single",
        candidates=long_candidates,
        options={},
    )
    long_embed = B.poll_embed(long_election)
    candidate_fields = [
        field
        for field in long_embed.fields
        if field.name in ("Options", "Options (continued)")
    ]
    assert len(candidate_fields) > 1
    assert all(len(field.value) <= 1024 for field in candidate_fields)
    assert [
        line.split("` ", 1)[1] for field in candidate_fields for line in field.value.splitlines()
    ] == long_candidates

    long_election.ballots = {"1000": long_candidates[0]}
    long_outcome = v.Outcome(
        "plurality",
        [long_candidates[0]],
        [[long_candidates[0]], *[[candidate] for candidate in long_candidates[1:]]],
        None,
    )
    long_results = B.results_embed(long_election, long_outcome)
    result_lines = [line for field in long_results.fields for line in field.value.splitlines()]
    assert all(candidate in "\n".join(result_lines) for candidate in long_candidates)
    assert all(len(field.value) <= 1024 for field in long_results.fields)
    long_election.ballots.clear()

    async def vote_ranking(uid, text):
        modal = await open_ranking_form(uid, e.id)
        modal.field._value = text
        i2 = fake_interaction(uid)
        await modal.on_submit(i2)
        if i2.response.edit_message.called:  # saved: the confirmation replaces the menu
            return i2.response.edit_message.call_args.kwargs["content"]
        return last_text(i2)

    print(await vote_ranking(1, "1 > 2 > 3 > 4"))
    print(await vote_ranking(2, "Nash > mem"))
    print(await vote_ranking(3, "3 > 3"))  # error: duplicate
    print(await vote_ranking(4, "zzz"))  # error: unknown
    print(await vote_ranking(1, "2 = 1 > 4"))  # re-vote w/ tie + partial
    assert len(e.ballots) == 2, e.ballots
    ranking_results = B.results_embed(e, B.tally(e))
    first_choice_chart = next(
        field for field in ranking_results.fields if field.name.startswith("First choices")
    )
    # This poll has rules version 0, in which a ballot with a tie for first counts for no option.
    assert "Nashville" in first_choice_chart.value and "1 / 2 (50%)" in first_choice_chart.value
    assert "Memphis" in first_choice_chart.value and "0 / 2 (0%)" in first_choice_chart.value

    # ---------- public option submissions with poller approval and private authorship
    creator = fake_interaction(99)
    creator.response.send_message.return_value = SimpleNamespace(message_id=501)
    submission_election_id = B.store.next_id
    await B.create.callback(
        creator,
        "Community alternatives",
        B.app_commands.Choice(name="k-Approval", value="kapproval"),
        None,
        True,
        2,
        None,
        None,
        10,
        False,
    )
    options_election = B.store.get(submission_election_id)
    assert options_election.status == "submitting"
    not_started_view = creator.response.send_message.call_args.kwargs["view"]
    assert [button.item.label for button in not_started_view.children] == [
        "Suggest an option", "Give my proxy"
    ]
    assert options_election.options["pending_k"] == 2
    assert options_election.options["duration_minutes"] == 10
    assert "Suggest options with" in B.poll_embed(options_election).description
    assert not options_election.candidates

    proposal_descriptions = [
        "A shared green space for the neighborhood.",
        "https://example.org/night-market",
        "",
    ]
    for uid, name, desc in [
        (201, "Community garden", proposal_descriptions[0]),
        (202, "Night market", proposal_descriptions[1]),
    ]:
        i = fake_interaction(uid)
        await B.suggest.callback(i, options_election.id, name, desc or None)
        assert "sent for approval" in last_text(i)
    assert not options_election.candidates
    assert all(
        name not in B.poll_embed(options_election).fields[0].value
        for name in ("Community garden", "Night market")
    )

    duplicate = fake_interaction(203)
    await B.suggest.callback(duplicate, options_election.id, "community garden", None)
    assert "already in the poll or waiting for approval" in last_text(duplicate)

    i = fake_interaction(1)
    await B.review_options.callback(i, options_election.id)
    public_review = last_text(i)
    assert "Community garden" in public_review and "A member" in public_review
    assert "<@201>" not in public_review
    i = fake_interaction(99)
    await B.review_options.callback(i, options_election.id)
    pending_text = last_text(i)
    assert "Community garden" in pending_text and "Night market" in pending_text
    assert "<@201>" in pending_text and "<@202>" in pending_text
    assert proposal_descriptions[0] in pending_text
    mentions = i.response.send_message.call_args.kwargs["allowed_mentions"]
    assert (
        not mentions.everyone
        and not mentions.users
        and not mentions.roles
        and not mentions.replied_user
    )
    persisted_submissions = Store(B.store.path).get(options_election.id)
    assert [item.name for item in persisted_submissions.pending_options] == [
        "Community garden",
        "Night market",
    ]
    assert persisted_submissions.next_option_submission_id == 3

    i = fake_interaction(99)
    await B.close.callback(i, options_election.id)
    assert "Voting isn't open yet" in last_text(i)
    i = fake_interaction(1)
    await B.results.callback(i, options_election.id)
    assert "still collecting options" in last_text(i)

    denied = fake_interaction(201)
    await B.approve_option.callback(denied, options_election.id, 1)
    assert "Manage Server" in last_text(denied)

    i = fake_interaction(99)
    await B.approve_option.callback(i, options_election.id, 1)
    assert options_election.candidates == ["Community garden"]
    assert "Community garden" in B.poll_embed(options_election).fields[0].value
    assert "201" not in str(B.poll_embed(options_election).to_dict())
    assert options_election.option_submitters == {"Community garden": "201"}
    assert options_election.option_descriptions["Community garden"] == proposal_descriptions[0]

    i = fake_interaction(99)
    await B.start.callback(i, options_election.id)
    assert options_election.status == "submitting"
    assert "Approve or reject every suggestion" in last_text(i)
    i = fake_interaction(203)
    await B.suggest.callback(i, options_election.id, "Local arts fund", proposal_descriptions[2])
    i = fake_interaction(99)
    await B.approve_option.callback(i, options_election.id, 2)
    i = fake_interaction(99)
    await B.start.callback(i, options_election.id)
    assert "Approve or reject every suggestion" in last_text(i)
    i = fake_interaction(99)
    await B.reject_option.callback(i, options_election.id, 3)
    i = fake_interaction(99)
    original_proposal_message_ids = options_election.proposal_message_ids.copy()
    await B.start.callback(i, options_election.id)
    assert "must be smaller" in i.followup.send.await_args.args[0]
    i.client.get_channel.assert_not_called()
    assert options_election.proposal_message_ids == original_proposal_message_ids
    i = fake_interaction(203)
    await B.suggest.callback(i, options_election.id, "Local arts fund", proposal_descriptions[2])
    assert "already rejected" in last_text(i)
    i = fake_interaction(99)
    await B.suggest.callback(i, options_election.id, "Local arts fund", proposal_descriptions[2])
    i = fake_interaction(204)
    await B.suggest.callback(i, options_election.id, "Free transit", None)
    i = fake_interaction(99)
    await B.approve_option.callback(i, options_election.id, 4)
    assert options_election.candidates == ["Community garden", "Night market", "Local arts fund"]
    assert "Community garden" in B.poll_embed(options_election).fields[0].value
    assert "201" not in B.poll_embed(options_election).description

    i = fake_interaction(99)
    await B.candidates.callback(i, options_election.id)
    private_submitters = last_text(i)
    assert (
        "201" in private_submitters and "202" in private_submitters and "<@99>" in private_submitters
    )

    i = fake_interaction(205)
    await B.option_info.callback(i, options_election.id, 1)
    assert i.response.send_message.call_args.kwargs["embed"].description == proposal_descriptions[0]
    mentions = i.response.send_message.call_args.kwargs["allowed_mentions"]
    assert (
        not mentions.everyone
        and not mentions.users
        and not mentions.roles
        and not mentions.replied_user
    )
    i = fake_interaction(99)
    await B.describe_option.callback(i, options_election.id, 3, "This fund supports local artists.")
    assert "Description of" in last_text(i)
    assert (
        options_election.option_descriptions["Local arts fund"]
        == "This fund supports local artists."
    )
    i = fake_interaction(205)
    await B.option_info.callback(i, options_election.id, 3)
    assert (
        i.response.send_message.call_args.kwargs["embed"].description
        == "This fund supports local artists."
    )
    i = fake_interaction(201)
    await B.describe_option.callback(i, options_election.id, 1, "Unauthorized edit")
    assert "Manage Server" in last_text(i)

    i = fake_interaction(1)
    await B.reject_option.callback(i, options_election.id, 5)
    assert "Manage Server" in last_text(i)
    i = fake_interaction(99)
    await B.start.callback(i, options_election.id)
    assert "Approve or reject every suggestion" in last_text(i)
    i = fake_interaction(99)
    await B.reject_option.callback(i, options_election.id, 5)
    assert "rejected" in last_text(i)

    i = fake_interaction(99)
    msg = MagicMock()
    msg.edit = AsyncMock()
    msg.delete = AsyncMock()
    chan = MagicMock()
    order = []
    deferred = asyncio.Event()

    async def defer(**kwargs):
        order.append("defer")
        deferred.set()

    async def fetch_message(message_id):
        await asyncio.wait_for(deferred.wait(), timeout=1)
        order.append("fetch")
        return msg

    async def delete():
        order.append("delete")

    i.response.defer = AsyncMock(side_effect=defer)
    chan.fetch_message = AsyncMock(side_effect=fetch_message)
    chan.get_partial_message.return_value = msg
    msg.edit = AsyncMock(side_effect=lambda **kwargs: order.append("edit"))
    msg.delete = AsyncMock(side_effect=delete)
    i.client.get_channel.return_value = chan
    proposal_message_ids_before_success = options_election.proposal_message_ids.copy()
    await B.start.callback(i, options_election.id)
    assert options_election.status == "open"
    assert options_election.options == {"k": 2, "planned_duration": 10}
    assert options_election.closes_at > time.time()
    assert order[0] == "defer"
    # The poll message gets its Vote button before the suggestion messages go.
    assert order[1:] == ["edit"] + ["fetch", "delete"] * len(proposal_message_ids_before_success)
    i.response.defer.assert_awaited_once_with(ephemeral=True)
    i.response.send_message.assert_not_awaited()
    assert "Voting is open" in i.followup.send.call_args.args[0]
    assert i.followup.send.call_args.kwargs["ephemeral"] is True
    assert msg.edit.call_args.kwargs["view"] is not None
    assert "/election option_info" in msg.edit.call_args.kwargs["embed"].description
    i = fake_interaction(206)
    await B.suggest.callback(i, options_election.id, "Late option", None)
    assert "isn't taking suggestions" in last_text(i)
    reloaded_options = Store(B.store.path).get(options_election.id)
    assert reloaded_options.option_submitters == options_election.option_submitters
    assert reloaded_options.option_descriptions == options_election.option_descriptions
    i = fake_interaction(99)
    await B.describe_option.callback(i, options_election.id, 1, "Changed after voting started")
    assert "Description of" in last_text(i)
    assert (
        options_election.option_descriptions["Community garden"] == "Changed after voting started"
    )

    # Descriptions cannot be edited once a ballot has been cast.
    options_election.ballots["207"] = "Community garden"
    i = fake_interaction(99)
    await B.describe_option.callback(i, options_election.id, 1, "Too late")
    assert "once someone has voted" in last_text(i)
    options_election.ballots.clear()

    long_option_names = [
        f"Option {number:02} " + "x" * (60 - len(f"Option {number:02} ")) for number in range(25)
    ]
    many_options = await B.store.create(
        guild_id=1,
        channel_id=10,
        creator_id=99,
        title="Many options",
        rule_key="plurality",
        ballot_kind="single",
        candidates=long_option_names,
        option_submitters={
            name: str(10**19 + index) for index, name in enumerate(long_option_names)
        },
        options={},
        status="open",
    )
    i = fake_interaction(99)
    await B.candidates.callback(i, many_options.id)
    submitter_messages = [i.response.send_message.call_args.args[0]]
    submitter_messages.extend(call.args[0] for call in i.followup.send.call_args_list)
    assert len(submitter_messages) > 1
    assert all(len(message) <= 1800 for message in submitter_messages)
    assert all(str(10**19 + index) in "\n".join(submitter_messages) for index in range(25))

    # modal is prefilled with the previous ballot on re-vote
    print("prefill:", (await open_ranking_form(1, e.id)).field.default)

    # "My ballot"
    i = fake_interaction(2)
    await B.MyBallotButton(e.id).callback(i)
    print(last_text(i))
    i = fake_interaction(77)
    await B.MyBallotButton(e.id).callback(i)
    print(last_text(i))

    # non-creator can't close
    i = fake_interaction(5)
    await B.CloseButton(e.id).callback(i)
    print(last_text(i))
    # wrong guild can't see it
    i = fake_interaction(5, guild=2)
    await B.VoteButton(e.id).callback(i)
    print("other guild:", last_text(i))

    # creator closes; poll message edit is attempted with results embed
    msg = MagicMock()
    msg.edit = AsyncMock()
    chan = MagicMock()
    chan.get_partial_message.return_value = msg
    chan.send = AsyncMock()
    bot_mock = MagicMock()
    bot_mock.get_channel.return_value = chan
    await B.close_election(bot_mock, e)
    poll = msg.edit.call_args.kwargs["embed"]
    result = chan.send.call_args.kwargs["embed"]
    assert "embeds" not in msg.edit.call_args.kwargs
    print("closed ->", poll.title, "|", result.description, "|", result.fields[0].value.replace("\n", " ; "))
    i = fake_interaction(1)
    await B.VoteButton(e.id).callback(i)
    print("after close:", last_text(i))

    # compare
    res = v.compare_rankings(list(e.ballots.values()), e.candidates)
    ce = B.compare_embed(e, res)
    print(ce.description, [f.name for f in ce.fields])

    # ---------- other ballot kinds
    for rule, kind, opts in [
        ("plurality", "single", {}),
        ("veto", "veto", {}),
        ("approval", "approval", {}),
        ("range", "grades", {"max_grade": 10}),
        ("majority_judgment", "grades", {"max_grade": 10}),
        ("kapproval", "ranking", {"k": 2}),
        ("positional", "ranking", {"points": [3, 2, 1]}),
    ]:
        x = await B.store.create(
            guild_id=1,
            channel_id=10,
            creator_id=99,
            title=rule,
            rule_key=rule,
            ballot_kind=kind,
            candidates=ch[:3],
            options=opts,
        )
        if kind in ("single", "veto"):
            for uid, idx in [(1, 0), (2, 1), (3, 1)]:
                i = fake_interaction(uid)
                await B.VoteButton(x.id).callback(i)
                view = i.response.send_message.call_args.kwargs["view"]
                view.select._values = [str(idx)]
                i2 = fake_interaction(uid)
                await view.on_select(i2)
        elif kind == "approval":
            for uid, idxs in [(1, [0, 1]), (2, [1]), (3, [])]:
                i = fake_interaction(uid)
                await B.VoteButton(x.id).callback(i)
                view = i.response.send_message.call_args.kwargs["view"]
                view.select._values = [str(j) for j in idxs]
                await view.on_select(fake_interaction(uid))
        elif rule in ("range", "majority_judgment"):
            for uid, g in [
                (1, "Memphis: 9\nNashville: 2\nChattanooga: 5"),
                (2, "Memphis: 3\nNashville: 8\nChattanooga: 5"),
                (3, "Memphis: 7, Nashville: 7, Chattanooga: 1"),
            ]:
                i = fake_interaction(uid)
                await B.VoteButton(x.id).callback(i)
                m = i.response.send_modal.call_args.args[0]
                m.field._value = g
                i2 = fake_interaction(uid)
                await m.on_submit(i2)
                assert "Ballot saved" in last_text(i2), last_text(i2)
        else:
            for uid, r in [(1, "1>2>3"), (2, "2>3>1"), (3, "2>1>3")]:
                m = await open_ranking_form(uid, x.id)
                m.field._value = r
                i2 = fake_interaction(uid)
                await m.on_submit(i2)
                saved = i2.response.edit_message.call_args.kwargs["content"]
                assert "Ballot saved" in saved, saved
        # strict-only rules reject ties
        if kind == "ranking":
            m = await open_ranking_form(9, x.id)
            m.field._value = "1 = 2 > 3"
            i2 = fake_interaction(9)
            await m.on_submit(i2)
            assert "doesn't allow ties" in last_text(i2)
        out = B.tally(x)
        print(f"{rule:18s}", out.winners, out.scores, out.error or "")
        result_embed = B.results_embed(x, out)
        chart_fields = [
            field
            for field in result_embed.fields
            if "ballots)" in field.name
            or "better)" in field.name
            or "Average grade" in field.name
            or "Median grade" in field.name
        ]
        assert len(chart_fields) == 1, [field.name for field in result_embed.fields]
        assert all(candidate in chart_fields[0].value for candidate in x.candidates)
        assert "█" in chart_fields[0].value
        assert all(len(field.value) <= 1024 for field in result_embed.fields)
        if kind == "approval":
            assert "Approvals" in chart_fields[0].name
        elif kind == "veto":
            assert "fewer is better" in chart_fields[0].name
        elif kind == "ranking":
            assert "First choices" in chart_fields[0].name

    # ---------- persistence across a "restart"
    reloaded = Store(B.store.path)
    assert len(reloaded.elections) == len(B.store.elections)
    assert reloaded.get(e.id).status == "closed" and len(reloaded.get(e.id).ballots) == 2
    print("persistence OK;", len(reloaded.elections), "elections reloaded")

    # auto-close
    y = await B.store.create(
        guild_id=1,
        channel_id=10,
        creator_id=99,
        title="t",
        rule_key="plurality",
        ballot_kind="single",
        candidates=ch,
        options={},
        closes_at=time.time() - 1,
    )
    for z in B.store.open_elections():
        if z.closes_at and z.closes_at <= time.time():
            await B.close_election(bot_mock, z)
    assert y.status == "closed"
    print("auto-close OK")

    # ---------- server language, learn command, and anonymous ballot release
    await B.store.set_guild_setting(1, "language", "fr")
    assert B.i18n.language_for(B.store, 1) == "fr"
    french_long_embed = B.poll_embed(long_election)
    assert [
        field.name for field in french_long_embed.fields if field.name == "Options (suite)"
    ]
    assert "publiés sans les noms" in french_long_embed.footer.text
    french_poll = B.poll_embed(e)
    assert french_poll.description == "Ce sondage est clôturé."
    assert "Wikipédia" in french_poll.fields[1].value
    french_results = B.results_embed(e, B.tally(e))
    assert any("Premiers choix" in field.name for field in french_results.fields)
    assert B.VoteButton(e.id).item.label == "Voter"
    veto_election = await B.store.create(
        guild_id=1,
        channel_id=10,
        creator_id=99,
        title="Veto",
        rule_key="veto",
        ballot_kind="veto",
        candidates=ch[:2],
        options={},
    )
    assert B.PickOneView(veto_election).select.placeholder == "Votez contre une option…"
    assert all(
        spec.wikipedia_url.startswith("https://en.wikipedia.org/wiki/") for spec in v.RULES.values()
    )
    assert "median Borda score" in v.RULES["bucklin_instant"].blurb
    assert "score de Borda médian" in v.RULES["bucklin_instant"].blurb_fr
    assert "exceeds 50%" in v.RULES["bucklin_rounds"].blurb
    assert "dépasse 50\u00a0%" in v.RULES["bucklin_rounds"].blurb_fr
    assert v._fmt_score(5000.5) == "5000.5"
    assert v._fmt_score(Fraction(1, 3)) == "1/3"
    for key, spec in v.RULES.items():
        if spec.ballot == "single":
            ballots = ["A"] * 3
        elif spec.ballot == "veto":
            ballots = ["C"] * 3
        elif spec.ballot == "approval":
            ballots = [["A"]] * 3
        elif spec.ballot == "grades":
            ballots = [{"A": 10, "B": 5, "C": 0}] * 3
        else:
            ballots = [[["A"], ["B"], ["C"]]] * 3
        outcome = v.evaluate(
            key, spec.ballot, ballots, ["A", "B", "C"],
            {"k": 2, "points": [3, 2, 1], "max_grade": 10})
        expected = ["A", "B"] if key in ("veto", "kapproval") else ["A"]
        assert outcome.error is None and outcome.winners == expected, (key, outcome)
    try:
        v.parse_ranking("1 ~ 2 > 3", ch[:3], strict_only=True)
    except v.BallotError as err:
        assert "doesn't allow ties" in str(err)
        assert "n'accepte pas les ex æquo" in B.i18n.ballot_error(err, "fr")
    else:
        raise AssertionError("Strict rankings must reject both supported tie markers.")

    i = fake_interaction(1)
    assert B.bot.tree.get_command("election").get_command("learn") is not None
    election_commands = B.bot.tree.get_command("election")
    assert all(
        election_commands.get_command(name) is not None
        for name in (
            "suggest",
            "review_options",
            "approve_option",
            "reject_option",
            "candidates",
            "option_info",
            "describe_option",
            "start",
        )
    )
    assert B.bot.tree.get_command("settings").get_command("language") is not None
    assert [c.name for c in B.bot.tree.get_command("method").commands] == ["choose"]
    opened = fake_interaction(1)
    await B.choose_method.callback(opened)
    form = opened.response.send_modal.call_args.args[0]
    for group, answer in zip(form.answers.values(), ("rank", "duels", "yes")):
        group._value = answer
    submitted = fake_interaction(1)
    await form.on_submit(submitted)
    sent = submitted.response.send_message.call_args.kwargs
    assert sent["ephemeral"] and "Copeland" in sent["embed"].fields[0].name
    for menu in ("Copy this poll", "Turn into a DOVE poll"):
        assert B.bot.tree.get_command(menu, type=B.discord.AppCommandType.message)
    await B.learn.callback(i, B.app_commands.Choice(name="Vote alternatif", value="irv"))
    learn_embed = i.response.send_message.call_args.kwargs["embed"]
    assert "élimine" in learn_embed.description
    assert "https://en.wikipedia.org/wiki/Instant-runoff_voting" in learn_embed.fields[-1].value
    i = fake_interaction(1)
    await B.results.callback(i, y.id, compare=True)
    assert i.followup.send.await_count == 2
    comparison = i.followup.send.call_args.kwargs["embed"]
    assert comparison.description == "Aucun bulletin à comparer."
    i = fake_interaction(1)
    await B.rules.callback(i)
    rules_embed = i.response.send_message.call_args.kwargs["embed"]
    assert len(rules_embed.fields) == len(v.RULES) == 24
    assert all(
        spec.wikipedia_url in field.value
        for spec, field in zip(v.RULES.values(), rules_embed.fields)
    )
    embed_characters = (
        len(rules_embed.title)
        + len(rules_embed.description)
        + sum(len(field.name) + len(field.value) for field in rules_embed.fields)
    )
    assert embed_characters <= 6000

    public = await B.store.create(
        guild_id=1,
        channel_id=10,
        creator_id=99,
        title="Public ballot release",
        rule_key="plurality",
        ballot_kind="single",
        candidates=ch[:2],
        options={},
        public_ballots=True,
    )
    public.status = "closed"
    public.ballots = {"10001": ch[0], "10002": ch[1]}
    await B.store.save()
    i = fake_interaction(42)
    await B.ballots.callback(i, public.id)
    assert "créateur" in last_text(i)

    i = fake_interaction(99)
    public.status = "open"
    await B.ballots.callback(i, public.id)
    assert "qu'après" in last_text(i)
    public.status = "closed"
    await B.store.save()
    i = fake_interaction(99)
    await B.ballots.callback(i, public.id, identified=True)
    identified_publication = last_text(i)
    assert "Bulletins du sondage" in identified_publication
    assert "<@10001>" in identified_publication and "<@10002>" in identified_publication
    mentions = i.response.send_message.call_args.kwargs["allowed_mentions"]
    assert (
        not mentions.everyone
        and not mentions.users
        and not mentions.roles
        and not mentions.replied_user
    )
    i = fake_interaction(99)
    await B.ballots.callback(i, public.id)
    public_anonymous = last_text(i)
    assert ch[0] in public_anonymous and "<@10001>" not in public_anonymous

    private = await B.store.create(
        guild_id=1,
        channel_id=10,
        creator_id=99,
        title="Private ballot",
        rule_key="plurality",
        ballot_kind="single",
        candidates=ch[:2],
        options={},
    )
    private.status = "closed"
    private.ballots = {"10003": ch[0]}
    i = fake_interaction(99)
    await B.ballots.callback(i, private.id, identified=True)
    assert "n'autorise pas la publication des noms" in last_text(i)
    i = fake_interaction(99)
    await B.ballots.callback(i, private.id)
    anonymous_publication = last_text(i)
    assert "Bulletins du sondage" in anonymous_publication
    assert ch[0] in anonymous_publication and "<@10003>" not in anonymous_publication

    reloaded = Store(B.store.path)
    assert reloaded.guild_setting(1, "language") == "fr"
    assert reloaded.get(public.id).public_ballots is True
    assert reloaded.get(private.id).public_ballots is False
    print("French localization, learn links, and anonymous/identified ballot release OK")

    # ---------- prefilled options and open submissions work together
    creator = fake_interaction(99)
    creator.response.send_message.return_value = SimpleNamespace(message_id=777)
    combined_id = B.store.next_id
    await B.create.callback(
        creator, "Prefilled alternatives",
        B.app_commands.Choice(name="Plurality", value="plurality"),
        "Keep current policy, Build a park", True, None, None, None, None, False)
    combined = B.store.get(combined_id)
    assert combined.status == "submitting"
    assert combined.candidates == ["Keep current policy", "Build a park"]
    assert all(name in B.poll_embed(combined).fields[0].value for name in combined.candidates)

    proposer = fake_interaction(303)
    await B.suggest.callback(proposer, combined.id, "Community garden", "A shared green space.")
    assert combined.candidates == ["Keep current policy", "Build a park"]
    assert "Community garden" not in B.poll_embed(combined).fields[0].value
    manager = fake_interaction(99)
    await B.approve_option.callback(manager, combined.id, 1)
    assert combined.candidates == ["Keep current policy", "Build a park", "Community garden"]
    assert "Community garden" in B.poll_embed(combined).fields[0].value
    manager = fake_interaction(99)
    await B.reject_option.callback(manager, combined.id, 2)
    assert not combined.pending_options
    manager = fake_interaction(99)
    combined_message = MagicMock()
    combined_message.edit = AsyncMock()
    combined_message.delete = AsyncMock()
    combined_channel = MagicMock()
    combined_channel.fetch_message = AsyncMock(return_value=combined_message)
    combined_channel.get_partial_message.return_value = combined_message
    manager.client.get_channel.return_value = combined_channel
    await B.start.callback(manager, combined.id)
    assert combined.status == "open"
    assert combined.candidates == ["Keep current policy", "Build a park", "Community garden"]
    print("Prefilled options and open member submissions work together")

asyncio.run(main())
