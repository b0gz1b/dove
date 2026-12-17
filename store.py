"""Tiny JSON-file persistence for elections (survives bot restarts)."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field


@dataclass
class OptionSubmission:
    id: int
    name: str
    description: str
    user_id: str


@dataclass
class Election:
    id: int
    guild_id: int
    channel_id: int
    creator_id: int
    title: str
    rule_key: str
    ballot_kind: str
    candidates: list[str]
    options: dict = field(default_factory=dict)
    option_descriptions: dict[str, str] = field(default_factory=dict)
    option_submitters: dict[str, str] = field(default_factory=dict)  # accepted option -> user ID
    pending_options: list[OptionSubmission] = field(default_factory=list)
    next_option_submission_id: int = 1
    candidate_users: dict[str, str] = field(default_factory=dict)  # legacy nominee name -> user ID
    ballots: dict[str, object] = field(default_factory=dict)  # user_id (str) -> ballot data
    status: str = "open"            # submitting | nominating (legacy) | open | closed | cancelled
    public_ballots: bool = False
    message_id: int | None = None
    created_at: float = field(default_factory=time.time)
    closes_at: float | None = None

    @property
    def is_open(self) -> bool:
        return self.status == "open"


class Store:
    def __init__(self, path: str):
        self.path = path
        self._lock = asyncio.Lock()
        self.next_id = 1
        self.elections: dict[int, Election] = {}
        self.guild_settings: dict[str, dict[str, object]] = {}
        self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return
        with open(self.path, encoding="utf-8") as f:
            raw = json.load(f)
        self.next_id = raw.get("next_id", 1)
        self.guild_settings = raw.get("guild_settings", {})
        for d in raw.get("elections", {}).values():
            if "pending_options" in d:
                d["pending_options"] = [
                    OptionSubmission(**submission) for submission in d["pending_options"]
                ]
            e = Election(**d)
            self.elections[e.id] = e

    async def save(self):
        async with self._lock:
            payload = {"next_id": self.next_id, "guild_settings": self.guild_settings,
                       "elections": {str(i): asdict(e) for i, e in self.elections.items()}}
            directory = os.path.dirname(os.path.abspath(self.path))
            fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, self.path)  # atomic

    async def create(self, **kwargs) -> Election:
        e = Election(id=self.next_id, **kwargs)
        self.next_id += 1
        self.elections[e.id] = e
        await self.save()
        return e

    def get(self, election_id: int, guild_id: int | None = None) -> Election | None:
        e = self.elections.get(election_id)
        if e and guild_id is not None and e.guild_id != guild_id:
            return None  # never leak elections across servers
        return e

    def open_elections(self) -> list[Election]:
        return [e for e in self.elections.values()
                if e.status in ("submitting", "nominating", "open")]

    def in_guild(self, guild_id: int) -> list[Election]:
        return sorted((e for e in self.elections.values() if e.guild_id == guild_id),
                      key=lambda e: e.id, reverse=True)

    def guild_setting(self, guild_id: int, key: str, default=None):
        return self.guild_settings.get(str(guild_id), {}).get(key, default)

    async def set_guild_setting(self, guild_id: int, key: str, value):
        self.guild_settings.setdefault(str(guild_id), {})[key] = value
        await self.save()
