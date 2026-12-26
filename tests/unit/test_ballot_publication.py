import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import bot
import counting
from store import Store


def _election(store, ballots):
    async def create():
        election = await store.create(
            guild_id=1,
            channel_id=2,
            creator_id=3,
            title="Choose",
            rule_key="plurality",
            ballot_kind="single",
            candidates=["Alpha", "Beta", "Gamma"],
            public_ballots=True,
        )
        election.status = "closed"
        election.ballots.update(ballots)
        await store.save()
        return election

    return asyncio.run(create())


def _interaction():
    return SimpleNamespace(
        guild_id=1,
        channel_id=2,
        user=SimpleNamespace(id=3),
        permissions=SimpleNamespace(manage_guild=False),
        response=SimpleNamespace(send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _publish(store, election, identified=False):
    async def publish():
        interaction = _interaction()
        await bot.ballots.callback(interaction, election.id, identified=identified)
        return interaction.response.send_message.call_args.args[0]

    bot.store = store
    return asyncio.run(publish())


def test_anonymous_publication_uses_and_persists_randomized_order(tmp_path, monkeypatch):
    class ControlledRandom:
        def shuffle(self, values):
            desired = ["v2", "v3", "v1"]
            values[:] = [user_id for user_id in desired if user_id in values] + [
                user_id for user_id in values if user_id not in desired
            ]

    monkeypatch.setattr(counting.secrets, "SystemRandom", ControlledRandom)
    store = Store(str(tmp_path / "elections.db"))
    forward = _election(store, {"v1": "Alpha", "v2": "Beta", "v3": "Gamma"})
    reverse = _election(store, {"v3": "Gamma", "v2": "Beta", "v1": "Alpha"})

    first = _publish(store, forward)
    second = _publish(store, reverse)

    expected_order = ["Vote: **Beta**", "Vote: **Gamma**", "Vote: **Alpha**"]
    for publication in (first, second):
        assert [publication.index(ballot) for ballot in expected_order] == sorted(
            publication.index(ballot) for ballot in expected_order
        )
        assert not any(user_id in publication for user_id in ("v1", "v2", "v3"))
    assert first.splitlines()[1:] == second.splitlines()[1:]

    stored_order = forward.ballot_order
    reloaded = Store(store.path)
    reloaded_forward = reloaded.get(forward.id)
    assert reloaded_forward.ballot_order == stored_order
    assert _publish(reloaded, reloaded_forward) == first


def test_closing_persists_order_and_identified_export_requires_public_setting(
    tmp_path, monkeypatch
):
    class ControlledRandom:
        def shuffle(self, values):
            values.reverse()

    monkeypatch.setattr(counting.secrets, "SystemRandom", ControlledRandom)
    store = Store(str(tmp_path / "elections.db"))
    election = _election(store, {"v1": "Alpha", "v2": "Beta"})
    election.status = "open"
    bot.store = store
    monkeypatch.setattr(bot, "tally", lambda election: None)
    monkeypatch.setattr(bot, "results_embed", lambda election, outcome: None)
    monkeypatch.setattr(bot, "_refresh_poll_message", AsyncMock())
    monkeypatch.setattr(bot, "_publish_results", AsyncMock())

    asyncio.run(bot.close_election(None, election))

    assert election.ballot_order == ["v2", "v1"]
    anonymous = _publish(store, election)
    identified = _publish(store, election, identified=True)
    assert anonymous.index("Vote: **Beta**") < anonymous.index("Vote: **Alpha**")
    assert "<@v2>" not in anonymous and "<@v1>" not in anonymous
    assert identified.index("<@v2>") < identified.index("<@v1>")

    election.public_ballots = False
    interaction = _interaction()
    asyncio.run(bot.ballots.callback(interaction, election.id, identified=True))
    assert "doesn't allow publishing names" in interaction.response.send_message.call_args.args[0]


def test_publication_includes_the_tie_break_seed(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)  # restored afterwards; _publish() doesn't
    election = _election(store, {"v1": "Alpha"})

    assert "seed" not in _publish(store, election)
    election.tie_break_seed = "4821"
    assert "Tie-break seed: `4821`" in _publish(store, election)
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    assert "Graine du tirage au sort : `4821`" in _publish(store, election)
