import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
from store import Store

WORDS = {
    "submitting": ("collecting options", "collecte des options"),
    "nominating": ("collecting options", "collecte des options"),
    "draft": ("draft", "brouillon"),
    "scheduled": ("scheduled", "programmé"),
    "open": ("open", "ouvert"),
    "closed": ("closed", "clôturé"),
    "cancelled": ("cancelled", "annulé"),
}


def _store(tmp_path, monkeypatch, language, status):
    store = Store(str(tmp_path / "elections.json"))
    asyncio.run(
        store.create(
            guild_id=1, channel_id=10, creator_id=99, title="x" * 200, rule_key="borda",
            ballot_kind="ranking", candidates=["Milk", "Tea"], options={}, status=status,
        )
    )
    store.guild_settings["1"] = {"language": language}
    monkeypatch.setattr(bot, "store", store)
    interaction = MagicMock()
    interaction.guild_id = 1
    interaction.channel_id = 10
    interaction.user = SimpleNamespace(id=99)
    interaction.response.send_message = AsyncMock()
    return interaction


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("status", WORDS)
def test_the_list_says_the_state_of_each_poll(tmp_path, monkeypatch, status, language):
    interaction = _store(tmp_path, monkeypatch, language, status)

    asyncio.run(bot.list_.callback(interaction))

    word = WORDS[status][language == "fr"]
    assert f" · {word} · " in interaction.response.send_message.await_args.args[0]


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("status", WORDS)
def test_suggestions_keep_the_state_of_polls_with_long_titles(
    tmp_path, monkeypatch, status, language
):
    interaction = _store(tmp_path, monkeypatch, language, status)

    (choice,) = asyncio.run(bot._polls()(interaction, ""))

    word = WORDS[status][language == "fr"]
    assert choice.name.startswith(f"#1 · {word} · xxx")
    assert len(choice.name) == 100
