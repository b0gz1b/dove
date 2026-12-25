"""Who suggested each option (#198), and refusals when creating a poll (#200, #188)."""

import asyncio

import pytest
from test_election_features import _election, _interaction

import bot
import services
from store import Store


@pytest.mark.parametrize(
    ("language", "colon", "erased"), [("en", ": ", "*erased*"), ("fr", " : ", "*effacé*")]
)
def test_candidates_names_who_suggested_each_option(tmp_path, monkeypatch, language, colon, erased):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    asyncio.run(store.set_guild_setting(1, "language", language))
    election = _election(
        store,
        option_submitters={"Alpha": "201", "Beta": services.ERASED_PREFIX + "0123456789abcdef"},
    )
    interaction = _interaction(99)

    asyncio.run(bot.candidates.callback(interaction, election.id))

    reply = interaction.response.send_message.await_args
    assert reply.args[0] == f"**Alpha**{colon}<@201>\n**Beta**{colon}{erased}"
    assert reply.kwargs["allowed_mentions"].to_dict() == {"parse": []}
