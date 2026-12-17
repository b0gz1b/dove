"""Drives the real UI classes with mock interactions (no network)."""
import asyncio, os, tempfile, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

os.environ["BALLOTBOT_DB"] = os.path.join(tempfile.mkdtemp(), "db.json")
import bot as B
import voting as v
from store import Store


def fake_interaction(uid, guild=1):
    i = MagicMock()
    i.user = SimpleNamespace(id=uid, display_name=f"Candidate {uid}")
    i.guild_id = guild
    i.channel_id = 10
    i.permissions = SimpleNamespace(manage_guild=False)
    i.client = MagicMock()
    i.response.send_message = AsyncMock(); i.response.edit_message = AsyncMock()
    i.response.send_modal = AsyncMock(); i.response.defer = AsyncMock()
    i.followup.send = AsyncMock()
    return i


def last_text(i):
    c = i.response.send_message.call_args
    return (c.args[0] if c.args else c.kwargs.get("content", ""))


async def main():
    ch = ["Memphis", "Nashville", "Chattanooga", "Knoxville"]
    # ---------- ranking election (IRV)
    e = await B.store.create(guild_id=1, channel_id=10, creator_id=99, title="Capital?",
                             rule_key="irv", ballot_kind="ranking", candidates=ch, options={})
    e.message_id = 555
    B.poll_view(e)                       # DynamicItems construct inside a View
    assert "1." in str(B.poll_embed(e).fields[0].value)

    # A maximum-size valid candidate list must fit Discord's per-field limit.
    long_candidates = [f"Option {i:02} " + "x" * (60 - len(f"Option {i:02} "))
                       for i in range(25)]
    long_election = await B.store.create(
        guild_id=1, channel_id=10, creator_id=99, title="Long candidate names",
        rule_key="plurality", ballot_kind="single", candidates=long_candidates, options={})
    long_embed = B.poll_embed(long_election)
    candidate_fields = [field for field in long_embed.fields
                        if field.name in ("Candidates", "Candidates (continued)")]
    assert len(candidate_fields) > 1
    assert all(len(field.value) <= 1024 for field in candidate_fields)
    assert [line.split("` ", 1)[1] for field in candidate_fields
            for line in field.value.splitlines()] == long_candidates

    async def vote_ranking(uid, text):
        i = fake_interaction(uid)
        await B.VoteButton(e.id).callback(i)
        modal = i.response.send_modal.call_args.args[0]
        modal.field._value = text
        i2 = fake_interaction(uid)
        await modal.on_submit(i2)
        return last_text(i2)

    print(await vote_ranking(1, "1 > 2 > 3 > 4"))
    print(await vote_ranking(2, "Nash > mem"))
    print(await vote_ranking(3, "3 > 3"))                # error: duplicate
    print(await vote_ranking(4, "zzz"))                  # error: unknown
    print(await vote_ranking(1, "2 = 1 > 4"))            # re-vote w/ tie + partial
    assert len(e.ballots) == 2, e.ballots

    # ---------- member nomination phase with admin-only identity review
    creator = fake_interaction(99)
    creator.original_response = AsyncMock(return_value=SimpleNamespace(id=501))
    nomination_id = B.store.next_id
    await B.create.callback(
        creator, "Nomination poll",
        B.app_commands.Choice(name="k-Approval", value="kapproval"),
        None, True, 2, None, 10, 10, False)
    nomination = B.store.get(nomination_id)
    assert nomination.status == "nominating"
    assert nomination.options["pending_k"] == 2
    assert nomination.options["duration_minutes"] == 10
    assert "Nominations are open" in B.poll_embed(nomination).description
    for uid in (201, 202):
        i = fake_interaction(uid)
        await B.nominate.callback(i, nomination.id)
        assert "nominated" in last_text(i)
    assert nomination.candidates == ["Candidate 201", "Candidate 202"]
    assert nomination.candidate_users == {"Candidate 201": "201", "Candidate 202": "202"}
    renamed = fake_interaction(201)
    renamed.user.display_name = "Different Name"
    await B.nominate.callback(renamed, nomination.id)
    assert "already nominated" in last_text(renamed)

    i = fake_interaction(1)
    await B.candidates.callback(i, nomination.id)
    assert "Manage Server" in last_text(i)
    i = fake_interaction(99)
    await B.close.callback(i, nomination.id)
    assert "Voting has not started" in last_text(i)
    i = fake_interaction(1)
    await B.results.callback(i, nomination.id)
    assert "Nominations are still open" in last_text(i)
    i = fake_interaction(99)
    await B.candidates.callback(i, nomination.id)
    nominee_ids = last_text(i)
    assert "201" in nominee_ids and "202" in nominee_ids
    assert "<@" not in nominee_ids

    i = fake_interaction(99)
    await B.start.callback(i, nomination.id)
    assert nomination.status == "nominating"
    assert "k must be smaller" in last_text(i)
    i = fake_interaction(203)
    await B.nominate.callback(i, nomination.id)
    assert "nominated" in last_text(i)
    i = fake_interaction(99)
    msg = MagicMock(); msg.edit = AsyncMock()
    chan = MagicMock(); chan.fetch_message = AsyncMock(return_value=msg)
    i.client.get_channel.return_value = chan
    await B.start.callback(i, nomination.id)
    assert nomination.status == "open"
    assert nomination.options == {"k": 2}
    assert nomination.closes_at > time.time()
    assert "started" in i.followup.send.call_args.args[0]
    assert msg.edit.call_args.kwargs["view"] is not None
    i = fake_interaction(204)
    await B.nominate.callback(i, nomination.id)
    assert "not accepting nominations" in last_text(i)
    assert Store(B.store.path).get(nomination.id).candidate_users == nomination.candidate_users

    long_nominee_names = [
        f"Nominee {number:02} " + "x" * (60 - len(f"Nominee {number:02} "))
        for number in range(25)
    ]
    large_nomination = await B.store.create(
        guild_id=1, channel_id=10, creator_id=99, title="Large nominations",
        rule_key="plurality", ballot_kind="single", candidates=long_nominee_names,
        candidate_users={name: str(10**19 + index)
                         for index, name in enumerate(long_nominee_names)},
        options={}, status="nominating")
    i = fake_interaction(99)
    await B.candidates.callback(i, large_nomination.id)
    nominee_messages = [i.response.send_message.call_args.args[0]]
    nominee_messages.extend(call.args[0] for call in i.followup.send.call_args_list)
    assert len(nominee_messages) > 1
    assert all(len(message) <= 1800 for message in nominee_messages)
    assert all(str(10**19 + index) in "\n".join(nominee_messages) for index in range(25))

    # modal is prefilled with the previous ballot on re-vote
    i = fake_interaction(1); await B.VoteButton(e.id).callback(i)
    print("prefill:", i.response.send_modal.call_args.args[0].field.default)

    # "My ballot"
    i = fake_interaction(2); await B.MyBallotButton(e.id).callback(i); print(last_text(i))
    i = fake_interaction(77); await B.MyBallotButton(e.id).callback(i); print(last_text(i))

    # non-creator can't close
    i = fake_interaction(5); await B.CloseButton(e.id).callback(i); print(last_text(i))
    # wrong guild can't see it
    i = fake_interaction(5, guild=2); await B.VoteButton(e.id).callback(i); print("other guild:", last_text(i))

    # creator closes; poll message edit is attempted with results embed
    msg = MagicMock(); msg.edit = AsyncMock()
    chan = MagicMock(); chan.fetch_message = AsyncMock(return_value=msg)
    bot_mock = MagicMock(); bot_mock.get_channel.return_value = chan
    await B.close_election(bot_mock, e)
    emb = msg.edit.call_args.kwargs["embeds"]
    print("closed ->", emb[-1].description, "|", emb[-1].fields[0].value.replace("\n", " ; "))
    i = fake_interaction(1); await B.VoteButton(e.id).callback(i); print("after close:", last_text(i))

    # compare
    res = v.compare_rankings(list(e.ballots.values()), e.candidates)
    ce = B.compare_embed(e, res); print(ce.description, [f.name for f in ce.fields])

    # ---------- other ballot kinds
    for rule, kind, opts in [("plurality","single",{}),("veto","veto",{}),("approval","approval",{}),
                             ("range","grades",{"max_grade":10}),("majority_judgment","grades",{"max_grade":10}),
                             ("kapproval","ranking",{"k":2}),("positional","ranking",{"points":[3,2,1]})]:
        x = await B.store.create(guild_id=1, channel_id=10, creator_id=99, title=rule, rule_key=rule,
                                 ballot_kind=kind, candidates=ch[:3], options=opts)
        if kind in ("single","veto"):
            for uid, idx in [(1,0),(2,1),(3,1)]:
                i = fake_interaction(uid); await B.VoteButton(x.id).callback(i)
                view = i.response.send_message.call_args.kwargs["view"]
                view.select._values = [str(idx)]
                i2 = fake_interaction(uid); await view.on_select(i2)
        elif kind == "approval":
            for uid, idxs in [(1,[0,1]),(2,[1]),(3,[])]:
                i = fake_interaction(uid); await B.VoteButton(x.id).callback(i)
                view = i.response.send_message.call_args.kwargs["view"]
                view.select._values = [str(j) for j in idxs]
                await view.on_select(fake_interaction(uid))
        elif rule in ("range","majority_judgment"):
            for uid, g in [(1,"Memphis: 9\nNashville: 2\nChattanooga: 5"),(2,"Memphis: 3\nNashville: 8\nChattanooga: 5"),(3,"Memphis: 7, Nashville: 7, Chattanooga: 1")]:
                i = fake_interaction(uid); await B.VoteButton(x.id).callback(i)
                m = i.response.send_modal.call_args.args[0]; m.field._value = g
                i2 = fake_interaction(uid); await m.on_submit(i2)
                assert "Recorded" in last_text(i2), last_text(i2)
        else:
            for uid, r in [(1,"1>2>3"),(2,"2>3>1"),(3,"2>1>3")]:
                i = fake_interaction(uid); await B.VoteButton(x.id).callback(i)
                m = i.response.send_modal.call_args.args[0]; m.field._value = r
                i2 = fake_interaction(uid); await m.on_submit(i2)
                assert "Recorded" in last_text(i2), last_text(i2)
        # strict-only rules reject ties
        if kind == "ranking":
            i = fake_interaction(9); await B.VoteButton(x.id).callback(i)
            m = i.response.send_modal.call_args.args[0]; m.field._value = "1 = 2 > 3"
            i2 = fake_interaction(9); await m.on_submit(i2); assert "strict" in last_text(i2)
        out = B.tally(x)
        print(f"{rule:18s}", out.winners, out.scores, out.error or "")

    # ---------- persistence across a "restart"
    reloaded = Store(B.store.path)
    assert len(reloaded.elections) == len(B.store.elections)
    assert reloaded.get(e.id).status == "closed" and len(reloaded.get(e.id).ballots) == 2
    print("persistence OK;", len(reloaded.elections), "elections reloaded")

    # auto-close
    y = await B.store.create(guild_id=1, channel_id=10, creator_id=99, title="t", rule_key="plurality",
                             ballot_kind="single", candidates=ch, options={}, closes_at=time.time()-1)
    for z in B.store.open_elections():
        if z.closes_at and z.closes_at <= time.time(): await B.close_election(bot_mock, z)
    assert y.status == "closed"; print("auto-close OK")

    # ---------- server language, learn command, and anonymous ballot release
    await B.store.set_guild_setting(1, "language", "fr")
    assert B.i18n.language_for(B.store, 1) == "fr"
    french_long_embed = B.poll_embed(long_election)
    assert [field.name for field in french_long_embed.fields
            if field.name == "Options (suite)"]
    french_poll = B.poll_embed(e)
    assert "Classez les options par ordre de préférence" in french_poll.description
    assert "Wikipédia" in french_poll.fields[1].value
    assert B.poll_view(e).children[0].item.label == "Voter"
    veto_election = await B.store.create(
        guild_id=1, channel_id=10, creator_id=99, title="Veto", rule_key="veto",
        ballot_kind="veto", candidates=ch[:2], options={})
    assert B.PickOneView(veto_election).select.placeholder == "Choisissez une option à écarter…"
    assert all(spec.wikipedia_url.startswith("https://en.wikipedia.org/wiki/")
               for spec in v.RULES.values())

    i = fake_interaction(1)
    assert B.bot.tree.get_command("election").get_command("learn") is not None
    election_commands = B.bot.tree.get_command("election")
    assert all(election_commands.get_command(name) is not None
               for name in ("nominate", "candidates", "start"))
    assert B.bot.tree.get_command("settings").get_command("language") is not None
    await B.learn.callback(i, B.app_commands.Choice(name="Vote alternatif", value="irv"))
    learn_embed = i.response.send_message.call_args.kwargs["embed"]
    assert "élimine" in learn_embed.description
    assert "https://en.wikipedia.org/wiki/Instant-runoff_voting" in learn_embed.fields[-1].value
    i = fake_interaction(1)
    await B.results.callback(i, y.id, compare=True)
    comparison = i.followup.send.call_args.kwargs["embeds"][1]
    assert comparison.description == "Aucun bulletin à comparer."
    i = fake_interaction(1)
    await B.rules.callback(i)
    rules_embed = i.response.send_message.call_args.kwargs["embed"]
    assert len(rules_embed.fields) == len(v.RULES) == 23
    assert all(spec.wikipedia_url in field.value for spec, field in zip(v.RULES.values(), rules_embed.fields))
    embed_characters = (len(rules_embed.title) + len(rules_embed.description)
                        + sum(len(field.name) + len(field.value) for field in rules_embed.fields))
    assert embed_characters <= 6000

    public = await B.store.create(guild_id=1, channel_id=10, creator_id=99, title="Public ballot release",
                                  rule_key="plurality", ballot_kind="single", candidates=ch[:2],
                                  options={}, public_ballots=True)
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
    assert "Bulletins publics" in identified_publication
    assert "<@10001>" in identified_publication and "<@10002>" in identified_publication
    mentions = i.response.send_message.call_args.kwargs["allowed_mentions"]
    assert not mentions.everyone and not mentions.users and not mentions.roles and not mentions.replied_user
    i = fake_interaction(99)
    await B.ballots.callback(i, public.id)
    public_anonymous = last_text(i)
    assert ch[0] in public_anonymous and "<@10001>" not in public_anonymous

    private = await B.store.create(guild_id=1, channel_id=10, creator_id=99, title="Private ballot",
                                   rule_key="plurality", ballot_kind="single", candidates=ch[:2],
                                   options={})
    private.status = "closed"
    private.ballots = {"10003": ch[0]}
    i = fake_interaction(99)
    await B.ballots.callback(i, private.id, identified=True)
    assert "autorisée à la création" in last_text(i)
    i = fake_interaction(99)
    await B.ballots.callback(i, private.id)
    anonymous_publication = last_text(i)
    assert "Bulletins publics" in anonymous_publication
    assert ch[0] in anonymous_publication and "<@10003>" not in anonymous_publication

    reloaded = Store(B.store.path)
    assert reloaded.guild_setting(1, "language") == "fr"
    assert reloaded.get(public.id).public_ballots is True
    assert reloaded.get(private.id).public_ballots is False
    print("French localization, learn links, and anonymous/identified ballot release OK")

asyncio.run(main())
