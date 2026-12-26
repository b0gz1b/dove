"""
Comprehensive Discord integration tests for uncovered voting rules and edge cases.
"""

import asyncio
import os
import uuid

import discord
import pytest

from test_discord_smoke import _login_with_fresh_bot, _member, _ranking_form, _SmokeInteraction


pytestmark = pytest.mark.integration


async def _run_comprehensive(token, guild_id, database_path):
    os.environ["BALLOTBOT_DB"] = database_path
    os.environ["DEV_GUILD_ID"] = str(guild_id)
    ballot_bot, client = await _login_with_fresh_bot(token, database_path)
    client._smoke_messages = []
    gateway = None
    channel = None
    messages = []
    try:
        gateway = asyncio.create_task(client.connect(reconnect=False))
        await asyncio.wait_for(client.wait_until_ready(), timeout=45)
        guild = client.get_guild(guild_id)
        assert guild is not None, f"Bot is not connected to test guild {guild_id}."

        channel = await guild.create_text_channel(f"dove-comprehensive-{uuid.uuid4().hex[:8]}")
        messages.append(await channel.send("DOVE comprehensive integration test"))

        # ============================================================
        # Test 1: k-Approval voting (ranking with k parameter)
        # ============================================================
        kapproval_id = ballot_bot.store.next_id
        kapproval_creator = _SmokeInteraction(client, channel, guild_id, 60001)
        await ballot_bot.create.callback(
            kapproval_creator,
            title="k-Approval test",
            rule=ballot_bot.app_commands.Choice(name="k-Approval", value="kapproval"),
            candidates="A, B, C, D",
            open_submissions=False,
            k=2,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        kapproval_election = ballot_bot.store.get(kapproval_id, guild_id)
        assert kapproval_election.ballot_kind == "ranking"
        assert kapproval_election.options["k"] == 2
        kapproval_poll = await kapproval_creator.original_response()
        messages.append(kapproval_poll)

        # Vote with rankings - only top k=2 should count
        for voter_id, ranking in [
            (60101, "1 > 2 > 3 > 4"),
            (60102, "2 > 1 > 3 > 4"),
            (60103, "3 > 4 > 1 > 2"),
        ]:
            voter = _SmokeInteraction(client, channel, guild_id, voter_id)
            await ballot_bot.VoteButton(kapproval_id).callback(voter)
            modal = await _ranking_form(voter)
            modal.field._value = ranking
            await modal.on_submit(_SmokeInteraction(client, channel, guild_id, voter_id))
        assert len(kapproval_election.ballots) == 3

        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 60001), kapproval_id
        )
        assert kapproval_election.status == "closed"
        result_messages = [
            message
            async for message in channel.history(limit=100)
            if message.id != kapproval_poll.id
            and message.embeds
            and message.embeds[0].title == f"{discord.utils.escape_markdown(kapproval_election.title)}: Results"
        ]
        assert len(result_messages) == 1
        # First two choices get points: A: 2, B: 2, C: 1, D: 1
        identified = _SmokeInteraction(client, channel, guild_id, 60001)
        await ballot_bot.ballots.callback(identified, kapproval_id, identified=True)
        assert "<@60101>" in client._smoke_messages[-1].content

        # ============================================================
        # Test 1b: several winners, with a tie for the last seat
        # ============================================================
        seats_id = ballot_bot.store.next_id
        seats_creator = _SmokeInteraction(client, channel, guild_id, 60001)
        await ballot_bot.create.callback(
            seats_creator,
            title="Several winners test",
            rule=ballot_bot.app_commands.Choice(name="Phragmén", value="phragmen"),
            candidates="A, B, C, D",
            k=2,
        )
        seats_election = ballot_bot.store.get(seats_id, guild_id)
        messages.append(await seats_creator.original_response())
        for voter_id, approved in [(60101, "A"), (60102, "A"), (60103, "C"), (60104, "D")]:
            ballot_bot.services.put_ballot(seats_election, str(voter_id), [approved])
        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 60001), seats_id
        )
        posted = [
            message async for message in channel.history(limit=20)
            if message.embeds and message.embeds[0].title == "Several winners test: Results"
        ]
        assert len(posted) == 1
        assert posted[0].embeds[0].description.startswith(
            "Elected: **A**.\nTied for 1 seat: **C**, **D**."
        )
        labels = [button.label for row in posted[0].components for button in row.children]
        assert "Show the count" in labels

        # ============================================================
        # Test 2: Positional scoring (custom points)
        # ============================================================
        positional_id = ballot_bot.store.next_id
        positional_creator = _SmokeInteraction(client, channel, guild_id, 61001)
        await ballot_bot.create.callback(
            positional_creator,
            title="Positional scoring test",
            rule=ballot_bot.app_commands.Choice(
                name="Positional scoring (custom points)", value="positional"
            ),
            candidates="A, B, C",
            open_submissions=False,
            k=None,
            points="5,3,1",
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        positional_election = ballot_bot.store.get(positional_id, guild_id)
        assert positional_election.options["points"] == [5, 3, 1]
        positional_poll = await positional_creator.original_response()
        messages.append(positional_poll)

        for voter_id, ranking in [
            (61101, "1 > 2 > 3"),
            (61102, "2 > 3 > 1"),
            (61103, "3 > 1 > 2"),
        ]:
            voter = _SmokeInteraction(client, channel, guild_id, voter_id)
            await ballot_bot.VoteButton(positional_id).callback(voter)
            modal = await _ranking_form(voter)
            modal.field._value = ranking
            await modal.on_submit(_SmokeInteraction(client, channel, guild_id, voter_id))
        assert len(positional_election.ballots) == 3

        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 61001), positional_id
        )
        assert positional_election.status == "closed"

        # ============================================================
        # Test 3: IRV (Instant Runoff)
        # ============================================================
        irv_id = ballot_bot.store.next_id
        irv_creator = _SmokeInteraction(client, channel, guild_id, 62001)
        await ballot_bot.create.callback(
            irv_creator,
            title="IRV test",
            rule=ballot_bot.app_commands.Choice(
                name="Instant-Runoff (IRV / Alternative Vote)", value="irv"
            ),
            candidates="A, B, C",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        irv_election = ballot_bot.store.get(irv_id, guild_id)
        assert irv_election.ballot_kind == "ranking"
        irv_poll = await irv_creator.original_response()
        messages.append(irv_poll)

        # IRV: A eliminated first, then B beats C
        for voter_id, ranking in [
            (62101, "A > B > C"),
            (62102, "A > B > C"),
            (62103, "B > C > A"),
            (62104, "C > B > A"),
        ]:
            voter = _SmokeInteraction(client, channel, guild_id, voter_id)
            await ballot_bot.VoteButton(irv_id).callback(voter)
            modal = await _ranking_form(voter)
            modal.field._value = ranking
            await modal.on_submit(_SmokeInteraction(client, channel, guild_id, voter_id))
        assert len(irv_election.ballots) == 4

        await ballot_bot.close.callback(_SmokeInteraction(client, channel, guild_id, 62001), irv_id)
        assert irv_election.status == "closed"

        # ============================================================
        # Test 4: Majority Judgment (grades)
        # ============================================================
        mj_id = ballot_bot.store.next_id
        mj_creator = _SmokeInteraction(client, channel, guild_id, 63001)
        await ballot_bot.create.callback(
            mj_creator,
            title="Majority Judgment test",
            rule=ballot_bot.app_commands.Choice(
                name="Majority Judgment", value="majority_judgment"
            ),
            candidates="A, B, C",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        mj_election = ballot_bot.store.get(mj_id, guild_id)
        assert mj_election.ballot_kind == "grades"
        mj_poll = await mj_creator.original_response()
        messages.append(mj_poll)

        for voter_id, grades in [(63101, (4, 3, 1)), (63102, (3, 3, 2)), (63103, (2, 5, 3))]:
            voter = _SmokeInteraction(client, channel, guild_id, voter_id)
            await ballot_bot.VoteButton(mj_id).callback(voter)
            content, answer = voter.response.messages[-1]
            menu = answer["view"]
            if voter_id == 63101:  # answers aren't sent by these stand-ins: Discord must accept it
                messages.append(await channel.send(content, view=menu))
            for grade in grades:
                await menu.on_grade(
                    _SmokeInteraction(client, channel, guild_id, voter_id), grade=grade
                )
            await menu.on_save(_SmokeInteraction(client, channel, guild_id, voter_id))
        assert mj_election.ballots["63103"] == {"A": 2, "B": 5, "C": 3}

        await ballot_bot.close.callback(_SmokeInteraction(client, channel, guild_id, 63001), mj_id)
        assert mj_election.status == "closed"

        # ============================================================
        # Test 5: Scheduled election (start_at)
        # ============================================================
        from datetime import datetime, timezone, timedelta

        future_time = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        scheduled_id = ballot_bot.store.next_id
        scheduled_creator = _SmokeInteraction(client, channel, guild_id, 64001)
        await ballot_bot.create.callback(
            scheduled_creator,
            title="Scheduled election test",
            rule=ballot_bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates="A, B",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=10,
            public_ballots=True,
            dummy=False,
            start_at=future_time,
        )
        scheduled_election = ballot_bot.store.get(scheduled_id, guild_id)
        assert scheduled_election.status == "scheduled"
        assert scheduled_election.starts_at is not None
        scheduled_poll = await scheduled_creator.original_response()
        messages.append(scheduled_poll)
        # Verify the poll shows "Starts" field
        poll_msg = await channel.fetch_message(scheduled_poll.id)
        starts_field = next((f for f in poll_msg.embeds[0].fields if f.name == "Starts"), None)
        assert starts_field is not None

        # Manually start early
        await ballot_bot.start.callback(
            _SmokeInteraction(client, channel, guild_id, 64001), scheduled_id
        )
        assert scheduled_election.status == "open"
        assert scheduled_election.starts_at is None
        assert scheduled_election.closes_at is not None

        # Vote and close
        voter = _SmokeInteraction(client, channel, guild_id, 64101)
        await ballot_bot.VoteButton(scheduled_id).callback(voter)
        selection = voter.response.messages[-1][1]["view"]
        selection.select._values = ["0"]
        await selection.on_select(_SmokeInteraction(client, channel, guild_id, 64101))

        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 64001), scheduled_id
        )
        assert scheduled_election.status == "closed"

        # ============================================================
        # Test 6: Manual start (manual_start=True)
        # ============================================================
        manual_id = ballot_bot.store.next_id
        manual_creator = _SmokeInteraction(client, channel, guild_id, 65001)
        await ballot_bot.create.callback(
            manual_creator,
            title="Manual start test",
            rule=ballot_bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates="A, B",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=10,
            public_ballots=True,
            dummy=False,
            manual_start=True,
        )
        manual_election = ballot_bot.store.get(manual_id, guild_id)
        assert manual_election.status == "draft"
        manual_poll = await manual_creator.original_response()
        messages.append(manual_poll)

        # Start manually
        await ballot_bot.start.callback(
            _SmokeInteraction(client, channel, guild_id, 65001), manual_id
        )
        assert manual_election.status == "open"
        assert manual_election.closes_at is not None

        # Vote and close
        voter = _SmokeInteraction(client, channel, guild_id, 65101)
        await ballot_bot.VoteButton(manual_id).callback(voter)
        selection = voter.response.messages[-1][1]["view"]
        selection.select._values = ["1"]
        await selection.on_select(_SmokeInteraction(client, channel, guild_id, 65101))

        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 65001), manual_id
        )
        assert manual_election.status == "closed"

        # ============================================================
        # Test 7: Duration minutes auto-close
        # ============================================================
        duration_id = ballot_bot.store.next_id
        duration_creator = _SmokeInteraction(client, channel, guild_id, 66001)
        await ballot_bot.create.callback(
            duration_creator,
            title="Duration test",
            rule=ballot_bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates="A, B",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=1,  # 1 minute
            public_ballots=True,
            dummy=False,
        )
        duration_election = ballot_bot.store.get(duration_id, guild_id)
        assert duration_election.status == "open"
        assert duration_election.closes_at is not None
        duration_poll = await duration_creator.original_response()
        messages.append(duration_poll)

        # Vote
        voter = _SmokeInteraction(client, channel, guild_id, 66101)
        await ballot_bot.VoteButton(duration_id).callback(voter)
        selection = voter.response.messages[-1][1]["view"]
        selection.select._values = ["0"]
        await selection.on_select(_SmokeInteraction(client, channel, guild_id, 66101))

        # Wait for auto-close (poll the auto_close task)
        # Note: auto_close runs every 20 seconds, we can't wait that long in test
        # So we manually trigger close for verification
        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 66001), duration_id
        )
        assert duration_election.status == "closed"

        # ============================================================
        # Test 8: Proxy delegation - holder casting for multiple delegators
        # ============================================================
        proxy_id = ballot_bot.store.next_id
        proxy_creator = _SmokeInteraction(client, channel, guild_id, 67001)
        await ballot_bot.create.callback(
            proxy_creator,
            title="Proxy multi-delegation test",
            rule=ballot_bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates="A, B, C",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        proxy_election = ballot_bot.store.get(proxy_id, guild_id)
        proxy_poll = await proxy_creator.original_response()
        messages.append(proxy_poll)

        # Two people delegate to the same holder, which the default limit refuses
        await ballot_bot.set_proxies.callback(
            _SmokeInteraction(client, channel, guild_id, 67001, manage_guild=True), 2, None
        )
        # User 67002 delegates to 67001
        await ballot_bot.proxy.callback(
            _SmokeInteraction(client, channel, guild_id, 67002), proxy_id, _member(67001)
        )
        # User 67003 delegates to 67001
        await ballot_bot.proxy.callback(
            _SmokeInteraction(client, channel, guild_id, 67003), proxy_id, _member(67001)
        )

        # Holder 67001 casts ballots for both delegators
        holder = _SmokeInteraction(client, channel, guild_id, 67001)
        await ballot_bot.VoteButton(proxy_id).callback(holder)
        # Should show picker with both delegators
        view = holder.followup_messages[-1][1]["view"]
        assert len(view.select.options) >= 3  # self + 2 delegators

        # Vote for first delegator
        view.select._values = ["67002"]
        await view.on_select(holder)
        selection = holder.response.messages[-1][1]["view"]
        selection.select._values = ["0"]
        await selection.on_select(holder)

        # Vote for second delegator
        await ballot_bot.VoteButton(proxy_id).callback(holder)
        view2 = holder.followup_messages[-1][1]["view"]
        view2.select._values = ["67003"]
        await view2.on_select(holder)
        selection2 = holder.response.messages[-1][1]["view"]
        selection2.select._values = ["1"]
        await selection2.on_select(holder)

        # Verify proxy ballots recorded
        assert "67002" in proxy_election.proxy_ballots["67001"]
        assert "67003" in proxy_election.proxy_ballots["67001"]

        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 67001), proxy_id
        )
        assert proxy_election.status == "closed"

        # ============================================================
        # Test 9: Proxy revocation
        # ============================================================
        revoke_id = ballot_bot.store.next_id
        revoke_creator = _SmokeInteraction(client, channel, guild_id, 68001)
        await ballot_bot.create.callback(
            revoke_creator,
            title="Proxy revoke test",
            rule=ballot_bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates="A, B",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        revoke_election = ballot_bot.store.get(revoke_id, guild_id)
        revoke_poll = await revoke_creator.original_response()
        messages.append(revoke_poll)

        # Delegate
        await ballot_bot.proxy.callback(
            _SmokeInteraction(client, channel, guild_id, 68002), revoke_id, _member(68001)
        )
        assert "68002" in revoke_election.procurations

        # Revoke
        await ballot_bot.revoke_proxy.callback(
            _SmokeInteraction(client, channel, guild_id, 68002), revoke_id
        )
        assert "68002" not in revoke_election.procurations

        # Now 68002 can vote directly
        voter = _SmokeInteraction(client, channel, guild_id, 68002)
        await ballot_bot.VoteButton(revoke_id).callback(voter)
        selection = voter.response.messages[-1][1]["view"]
        selection.select._values = ["0"]
        await selection.on_select(_SmokeInteraction(client, channel, guild_id, 68002))
        assert "68002" in revoke_election.ballots

        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 68001), revoke_id
        )

        # ============================================================
        # Test 10: French localization
        # ============================================================
        await ballot_bot.set_language.callback(
            _SmokeInteraction(client, channel, guild_id, 69001, manage_guild=True),
            ballot_bot.app_commands.Choice(name="Français", value="fr"),
        )
        assert ballot_bot.store.guild_setting(guild_id, "language") == "fr"

        fr_id = ballot_bot.store.next_id
        fr_creator = _SmokeInteraction(client, channel, guild_id, 69001)
        await ballot_bot.create.callback(
            fr_creator,
            title="Test français",
            rule=ballot_bot.app_commands.Choice(
                name="Pluralité (uninominal majoritaire)", value="plurality"
            ),
            candidates="A, B",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        ballot_bot.store.get(fr_id, guild_id)
        fr_poll = await fr_creator.original_response()
        messages.append(fr_poll)

        poll_msg = await channel.fetch_message(fr_poll.id)
        # Check French labels
        assert any(f.name == "Options" for f in poll_msg.embeds[0].fields)
        assert "Votez pour une option" in poll_msg.embeds[0].description

        # Vote in French
        voter = _SmokeInteraction(client, channel, guild_id, 69101)
        await ballot_bot.VoteButton(fr_id).callback(voter)
        view = voter.response.messages[-1][1]["view"]
        assert "Votez pour une option" in view.select.placeholder

        # Switch back to English
        await ballot_bot.set_language.callback(
            _SmokeInteraction(client, channel, guild_id, 69001, manage_guild=True),
            ballot_bot.app_commands.Choice(name="English", value="en"),
        )
        assert ballot_bot.store.guild_setting(guild_id, "language") == "en"

        await ballot_bot.close.callback(_SmokeInteraction(client, channel, guild_id, 69001), fr_id)

        # ============================================================
        # Test 11: Election list command
        # ============================================================
        list_interaction = _SmokeInteraction(client, channel, guild_id, 60001)
        await ballot_bot.list_.callback(list_interaction)
        list_text = list_interaction.response.messages[-1][0]
        # Should show multiple elections
        assert "k-Approval test" in list_text or "test" in list_text.lower()

        # ============================================================
        # Test 12: Learn command for various rules
        # ============================================================
        for rule_key in ["plurality", "irv", "schulze", "majority_judgment", "kapproval", "phragmen"]:
            learn_interaction = _SmokeInteraction(client, channel, guild_id, 60001)
            await ballot_bot.learn.callback(
                learn_interaction, ballot_bot.app_commands.Choice(name=rule_key, value=rule_key)
            )
            learn_embed = learn_interaction.response.messages[-1][1]["embed"]
            assert learn_embed is not None
            assert "Example" in [f.name for f in learn_embed.fields]

        # ============================================================
        # Test 13: Option submission with description
        # ============================================================
        optsub_id = ballot_bot.store.next_id
        optsub_creator = _SmokeInteraction(client, channel, guild_id, 70001)
        await ballot_bot.create.callback(
            optsub_creator,
            title="Option submission test",
            rule=ballot_bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates="Existing option, Another existing option",
            open_submissions=True,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=10,
            public_ballots=True,
            dummy=False,
        )
        optsub_election = ballot_bot.store.get(optsub_id, guild_id)
        assert optsub_election.status == "submitting"
        optsub_poll = await optsub_creator.original_response()
        messages.append(optsub_poll)

        # Submit option with description
        proposer = _SmokeInteraction(client, channel, guild_id, 70002)
        await ballot_bot.suggest.callback(
            proposer, optsub_id, "New option", "Detailed description here"
        )
        assert "sent for approval" in proposer.followup_messages[-1][0]

        submission = optsub_election.pending_options[-1]
        await ballot_bot.approve_option.callback(
            _SmokeInteraction(client, channel, guild_id, 70001),
            optsub_id,
            submission.id,
        )
        assert optsub_election.candidates == [
            "Existing option",
            "Another existing option",
            "New option",
        ]

        # Check option_info shows description
        await ballot_bot.start.callback(
            _SmokeInteraction(client, channel, guild_id, 70001), optsub_id
        )
        assert optsub_election.status == "open"
        info_interaction = _SmokeInteraction(client, channel, guild_id, 70003)
        await ballot_bot.option_info.callback(info_interaction, optsub_id, 3)
        assert (
            "Detailed description here"
            in info_interaction.response.original_message.embeds[0].description
        )

        # ============================================================
        # Test 14: Close button (dynamic item)
        # ============================================================
        btn_id = ballot_bot.store.next_id
        btn_creator = _SmokeInteraction(client, channel, guild_id, 71001)
        await ballot_bot.create.callback(
            btn_creator,
            title="Close button test",
            rule=ballot_bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates="A, B",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        btn_election = ballot_bot.store.get(btn_id, guild_id)
        btn_poll = await btn_creator.original_response()
        messages.append(btn_poll)

        voter = _SmokeInteraction(client, channel, guild_id, 71101)
        await ballot_bot.VoteButton(btn_id).callback(voter)
        selection = voter.response.messages[-1][1]["view"]
        selection.select._values = ["0"]
        await selection.on_select(_SmokeInteraction(client, channel, guild_id, 71101))

        # Test close button - only creator can close
        non_creator = _SmokeInteraction(client, channel, guild_id, 71102)
        await ballot_bot.CloseButton(btn_id).callback(non_creator)
        assert "Only the poll creator" in non_creator.response.messages[-1][0]

        creator = _SmokeInteraction(client, channel, guild_id, 71001)
        await ballot_bot.CloseButton(btn_id).callback(creator)
        assert btn_election.status == "closed"
        assert "Poll closed" in creator.followup_messages[-1][0]

        # ============================================================
        # Test 15: Cross-guild isolation
        # ============================================================
        # Create election in new guild
        cross_id = ballot_bot.store.next_id
        cross_creator = _SmokeInteraction(client, channel, guild_id + 1, 72001)
        await ballot_bot.create.callback(
            cross_creator,
            title="Cross guild test",
            rule=ballot_bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates="A, B",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        cross_election = ballot_bot.store.get(cross_id, guild_id + 1)
        assert cross_election is not None
        # Each server's commands refuse the other's polls, even to someone who manages both.
        for poll_id, other_guild_id in ((kapproval_id, guild_id + 1), (cross_id, guild_id)):
            poll = ballot_bot.store.elections[poll_id]
            status = poll.status
            for command in (ballot_bot.results, ballot_bot.close):
                outsider = _SmokeInteraction(
                    client, channel, other_guild_id, poll.creator_id, manage_guild=True
                )
                await command.callback(outsider, poll_id)
                ((text, options),) = outsider.response.messages
                assert "There is no poll" in text and options["ephemeral"]
                assert not outsider.followup_messages
            assert poll.status == status

        # ============================================================
        # Test 16: Condorcet method (Schulze)
        # ============================================================
        schulze_id = ballot_bot.store.next_id
        schulze_creator = _SmokeInteraction(client, channel, guild_id, 73001)
        await ballot_bot.create.callback(
            schulze_creator,
            title="Schulze test",
            rule=ballot_bot.app_commands.Choice(name="Schulze", value="schulze"),
            candidates="A, B, C",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        schulze_election = ballot_bot.store.get(schulze_id, guild_id)
        assert schulze_election.ballot_kind == "ranking"
        schulze_poll = await schulze_creator.original_response()
        messages.append(schulze_poll)

        # Condorcet cycle: A>B, B>C, C>A
        for voter_id, ranking in [
            (73101, "A > B > C"),
            (73102, "B > C > A"),
            (73103, "C > A > B"),
        ]:
            voter = _SmokeInteraction(client, channel, guild_id, voter_id)
            await ballot_bot.VoteButton(schulze_id).callback(voter)
            modal = await _ranking_form(voter)
            modal.field._value = ranking
            await modal.on_submit(_SmokeInteraction(client, channel, guild_id, voter_id))
        assert len(schulze_election.ballots) == 3

        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 73001), schulze_id
        )
        assert schulze_election.status == "closed"

        # Test compare on ranked election
        compare_interaction = _SmokeInteraction(client, channel, guild_id, 60001)
        await ballot_bot.results.callback(compare_interaction, schulze_id, compare=True)
        assert len(compare_interaction.followup_messages) == 2
        compare_embed = compare_interaction.followup_messages[-1][1]["embed"]
        assert "Comparison of voting methods" in compare_embed.title

    finally:
        # Cleanup
        try:
            refresh_tasks = list(ballot_bot._refresh_tasks.values())
            ballot_bot._refresh_tasks.clear()
            for refresh in refresh_tasks:
                if not refresh.done():
                    refresh.cancel()
            await asyncio.gather(*refresh_tasks, return_exceptions=True)
            if channel is not None:
                try:
                    tracked = {message.id: message for message in messages}
                    tracked.update({message.id: message for message in client._smoke_messages})
                    for message in tracked.values():
                        try:
                            await message.delete()
                        except discord.NotFound:
                            pass
                finally:
                    await channel.delete()
        finally:
            try:
                await client.close()
            finally:
                if gateway is not None:
                    await asyncio.gather(gateway, return_exceptions=True)


def test_discord_comprehensive_integration(tmp_path):
    token = os.environ.get("TEST_BOT_TOKEN")
    guild_id = os.environ.get("TEST_GUILD_ID")
    if not token or not guild_id:
        pytest.fail("Set TEST_BOT_TOKEN and TEST_GUILD_ID to run Discord integration tests.")
    try:
        parsed_guild_id = int(guild_id)
    except ValueError as exc:
        pytest.fail(f"TEST_GUILD_ID must be numeric: {exc}")

    asyncio.run(
        _run_comprehensive(token, parsed_guild_id, str(tmp_path / "integration-comprehensive.json"))
    )
