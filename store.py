"""SQLite persistence for elections (survives bot restarts)."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from dataclasses import asdict, dataclass, field, fields


class _TrackedBallots(dict):
    def __init__(self, values, changed):
        super().__init__(values)
        self._changed = changed

    def __setitem__(self, key, value):
        self._changed(key)
        super().__setitem__(key, value)

    def __delitem__(self, key):
        self._changed(key)
        super().__delitem__(key)

    def clear(self):
        for key in self:
            self._changed(key)
        super().clear()

    def pop(self, key, *default):
        if key in self:
            self._changed(key)
        return super().pop(key, *default)

    def popitem(self):
        if not self:
            raise KeyError("popitem(): dictionary is empty")
        key = next(reversed(self))
        self._changed(key)
        return super().popitem()

    def setdefault(self, key, default=None):
        if key not in self:
            self._changed(key)
        return super().setdefault(key, default)

    def update(self, *args, **kwargs):
        for key in dict(*args, **kwargs):
            self._changed(key)
        super().update(*args, **kwargs)


class _TrackedProxyBallots(dict):
    """Track changes to nested proxy_ballots dict: {holder: {giver: ballot}}."""
    def __init__(self, values, changed):
        super().__init__(values)
        self._changed = changed

    def _tracked_inner(self, holder):
        """Return a tracked inner dict for a holder."""
        inner = super().get(holder)
        if inner is None:
            inner = {}
            super().__setitem__(holder, inner)
        # Wrap the inner dict if not already wrapped
        if not hasattr(inner, '_holder'):
            inner = _TrackedInnerProxyBallots(inner, holder, self._changed)
            super().__setitem__(holder, inner)
        return inner

    def __setitem__(self, holder, inner_dict):
        # Replace entire inner dict for a holder
        if not isinstance(inner_dict, _TrackedInnerProxyBallots):
            inner_dict = _TrackedInnerProxyBallots(inner_dict, holder, self._changed)
        super().__setitem__(holder, inner_dict)

    def __getitem__(self, holder):
        return self._tracked_inner(holder)

    def setdefault(self, holder, default=None):
        if holder not in self:
            if default is None:
                default = {}
            if not isinstance(default, _TrackedInnerProxyBallots):
                default = _TrackedInnerProxyBallots(default, holder, self._changed)
            super().__setitem__(holder, default)
        return self[holder]

    def clear(self):
        for holder in list(self):
            inner = super().__getitem__(holder)
            for giver in list(inner):
                self._changed((holder, giver))
        super().clear()

    def pop(self, holder, *default):
        if holder in self:
            inner = super().__getitem__(holder)
            for giver in list(inner):
                self._changed((holder, giver))
        return super().pop(holder, *default)

    def popitem(self):
        if not self:
            raise KeyError("popitem(): dictionary is empty")
        holder = next(reversed(self))
        inner = super().__getitem__(holder)
        for giver in list(inner):
            self._changed((holder, giver))
        return super().popitem()

    def update(self, *args, **kwargs):
        for holder, inner_dict in dict(*args, **kwargs).items():
            if holder in self:
                inner = super().__getitem__(holder)
                for giver in list(inner):
                    self._changed((holder, giver))
            self[holder] = inner_dict


class _TrackedInnerProxyBallots(dict):
    """Track changes to inner proxy_ballots dict: {giver: ballot}."""
    def __init__(self, values, holder, changed):
        super().__init__(values)
        self._holder = holder
        self._changed = changed

    def __setitem__(self, giver, value):
        self._changed((self._holder, giver))
        super().__setitem__(giver, value)

    def __delitem__(self, giver):
        self._changed((self._holder, giver))
        super().__delitem__(giver)

    def clear(self):
        for giver in list(self):
            self._changed((self._holder, giver))
        super().clear()

    def pop(self, giver, *default):
        if giver in self:
            self._changed((self._holder, giver))
        return super().pop(giver, *default)

    def popitem(self):
        if not self:
            raise KeyError("popitem(): dictionary is empty")
        giver = next(reversed(self))
        self._changed((self._holder, giver))
        return super().popitem()

    def setdefault(self, giver, default=None):
        if giver not in self:
            self._changed((self._holder, giver))
        return super().setdefault(giver, default)

    def update(self, *args, **kwargs):
        for giver in dict(*args, **kwargs):
            self._changed((self._holder, giver))
        super().update(*args, **kwargs)


@dataclass
class OptionSubmission:
    id: int
    name: str
    description: str
    user_id: str
    reviewed_by: str | None = None
    review_status: str | None = None
    message_id: int | None = None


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
    option_submitters: dict[str, str] = field(default_factory=dict)
    pending_options: list[OptionSubmission] = field(default_factory=list)
    option_submissions: list[OptionSubmission] = field(default_factory=list)
    next_option_submission_id: int = 1
    candidate_users: dict[str, str] = field(default_factory=dict)
    ballots: dict[str, object] = field(default_factory=dict)
    ballot_order: list[str] | None = None
    status: str = "open"
    public_ballots: bool = False
    message_id: int | None = None
    created_at: float = field(default_factory=time.time)
    starts_at: float | None = None
    closes_at: float | None = None
    # Drawn when the poll closes. None: still open, or closed before seeds existed.
    tie_break_seed: str | None = None
    proposal_message_ids: list[int] = field(default_factory=list)
    dummy: bool = False
    procurations: dict[str, str] = field(default_factory=dict)
    # How many times each voter revoked or changed their proxy.
    proxy_revocations: dict[str, int] = field(default_factory=dict)
    proxy_ballots: _TrackedProxyBallots = field(
        default_factory=lambda: _TrackedProxyBallots({}, lambda _: None)
    )
    _dirty_ballots: set[str] = field(default_factory=set, init=False, repr=False, compare=False)
    _dirty_proxy_ballots: set[tuple[int, str]] = field(
        default_factory=set, init=False, repr=False, compare=False
    )

    def __post_init__(self):
        object.__setattr__(self, "_dirty_ballots", set())
        object.__setattr__(self, "ballots", _TrackedBallots(self.ballots, self._dirty_ballots.add))
        object.__setattr__(
            self,
            "proxy_ballots",
            _TrackedProxyBallots(self.proxy_ballots, self._dirty_proxy_ballots.add),
        )

    def __setattr__(self, name, value):
        if name == "ballots" and hasattr(self, "_dirty_ballots"):
            previous = getattr(self, "ballots", {})
            tracked = _TrackedBallots(value, self._dirty_ballots.add)
            for key in previous.keys() | tracked.keys():
                self._dirty_ballots.add(key)
            value = tracked
        if name == "proxy_ballots" and hasattr(self, "_dirty_proxy_ballots"):
            previous = getattr(self, "proxy_ballots", {})
            tracked = _TrackedProxyBallots(value, self._dirty_proxy_ballots.add)
            for holder in previous:
                for giver in previous[holder]:
                    self._dirty_proxy_ballots.add((holder, giver))
            for holder in tracked:
                for giver in tracked[holder]:
                    self._dirty_proxy_ballots.add((holder, giver))
            value = tracked
        object.__setattr__(self, name, value)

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
        self._metadata_cache: dict[int, str] = {}
        self._next_id_cache = ""
        self._guild_settings_cache = ""
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._migrate_json_file()
        with closing(self._connect()) as connection:
            self._create_schema(connection)
            self._load(connection)

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        return connection

    @staticmethod
    def _create_schema(connection):
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS elections (
                id INTEGER PRIMARY KEY,
                metadata TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ballots (
                election_id INTEGER NOT NULL REFERENCES elections(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL,
                ballot TEXT NOT NULL,
                PRIMARY KEY (election_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )

    def _migrate_json_file(self):
        if not os.path.exists(self.path) or os.path.getsize(self.path) == 0:
            return
        with open(self.path, "rb") as source:
            if source.read(16).startswith(b"SQLite format 3"):
                return
        with open(self.path, encoding="utf-8") as source:
            raw = json.load(source)
        fd, temporary_path = tempfile.mkstemp(
            dir=os.path.dirname(os.path.abspath(self.path)), suffix=".sqlite3"
        )
        os.close(fd)
        try:
            with closing(sqlite3.connect(temporary_path)) as connection, connection:
                self._create_schema(connection)
                self._write_legacy_data(connection, raw)
            os.replace(temporary_path, self.path)
        finally:
            if os.path.exists(temporary_path):
                os.unlink(temporary_path)

    @staticmethod
    def _metadata(election: Election) -> str:
        return json.dumps(
            {
                item.name: [asdict(submission) for submission in getattr(election, item.name)]
                if item.name in ("pending_options", "option_submissions")
                else getattr(election, item.name)
                for item in fields(election)
                if item.name not in ("ballots", "_dirty_ballots", "_dirty_proxy_ballots")
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @staticmethod
    def _write_legacy_data(connection, raw):
        for data in raw.get("elections", {}).values():
            submissions = data.get("option_submissions", [])
            by_id = {submission["id"]: submission for submission in submissions}
            for pending in data.get("pending_options", []):
                if pending["id"] not in by_id:
                    submissions.append(pending)
                    by_id[pending["id"]] = pending
            metadata = dict(data)
            metadata.pop("ballots", None)
            metadata["pending_options"] = [
                by_id[item["id"]] for item in data.get("pending_options", [])
            ]
            metadata["option_submissions"] = submissions
            connection.execute(
                "INSERT INTO elections (id, metadata) VALUES (?, ?)",
                (metadata["id"], json.dumps(metadata, ensure_ascii=False)),
            )
            connection.executemany(
                "INSERT INTO ballots (election_id, user_id, ballot) VALUES (?, ?, ?)",
                [
                    (metadata["id"], user_id, json.dumps(ballot, ensure_ascii=False))
                    for user_id, ballot in data.get("ballots", {}).items()
                ],
            )
        connection.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            (
                ("next_id", json.dumps(raw.get("next_id", 1))),
                ("guild_settings", json.dumps(raw.get("guild_settings", {}))),
            ),
        )

    def _load(self, connection):
        settings = dict(connection.execute("SELECT key, value FROM settings"))
        self.next_id = json.loads(settings.get("next_id", "1"))
        self.guild_settings = json.loads(settings.get("guild_settings", "{}"))
        self._next_id_cache = json.dumps(self.next_id)
        self._guild_settings_cache = json.dumps(
            self.guild_settings, ensure_ascii=False, separators=(",", ":")
        )
        ballot_rows: dict[int, dict[str, object]] = {}
        for election_id, user_id, ballot in connection.execute(
            "SELECT election_id, user_id, ballot FROM ballots"
        ):
            ballot_rows.setdefault(election_id, {})[user_id] = json.loads(ballot)
        for election_id, metadata in connection.execute("SELECT id, metadata FROM elections"):
            data = json.loads(metadata)
            data["ballots"] = ballot_rows.get(election_id, {})
            # Older versions saved the holder's ID as typed, so "010" never matched user 10.
            data["procurations"] = {
                giver: str(int(holder)) if holder.isdecimal() else holder
                for giver, holder in data.get("procurations", {}).items()
            }
            submissions = [
                OptionSubmission(**submission) for submission in data.get("option_submissions", [])
            ]
            by_id = {submission.id: submission for submission in submissions}
            pending = []
            for submission in data.get("pending_options", []):
                item = by_id.get(submission["id"])
                if item is None:
                    item = OptionSubmission(**submission)
                    submissions.append(item)
                    by_id[item.id] = item
                pending.append(item)
            data["pending_options"] = pending
            data["option_submissions"] = submissions
            election = Election(**data)
            self.elections[election.id] = election
            self._metadata_cache[election_id] = metadata

    async def save(self):
        async with self._lock:
            metadata = {
                election_id: self._metadata(election)
                for election_id, election in self.elections.items()
            }
            dirty = {
                election_id: set(election._dirty_ballots)
                for election_id, election in self.elections.items()
                if election._dirty_ballots
            }
            ballots = {
                (election_id, user_id): (
                    json.dumps(election.ballots[user_id], ensure_ascii=False, separators=(",", ":"))
                    if user_id in election.ballots
                    else None
                )
                for election_id, user_ids in dirty.items()
                for user_id in user_ids
                for election in (self.elections[election_id],)
            }
            for election_id, user_ids in dirty.items():
                self.elections[election_id]._dirty_ballots.difference_update(user_ids)
            changed_metadata = {
                election_id: value
                for election_id, value in metadata.items()
                if self._metadata_cache.get(election_id) != value
            }
            next_id = json.dumps(self.next_id)
            guild_settings = json.dumps(
                self.guild_settings, ensure_ascii=False, separators=(",", ":")
            )
            try:
                await asyncio.to_thread(
                    self._write_snapshot,
                    changed_metadata,
                    ballots,
                    next_id if next_id != self._next_id_cache else None,
                    guild_settings if guild_settings != self._guild_settings_cache else None,
                )
            except Exception:
                for election_id, user_ids in dirty.items():
                    self.elections[election_id]._dirty_ballots.update(user_ids)
                raise
            self._metadata_cache.update(changed_metadata)
            if next_id != self._next_id_cache:
                self._next_id_cache = next_id
            if guild_settings != self._guild_settings_cache:
                self._guild_settings_cache = guild_settings

    def _write_snapshot(self, metadata, ballots, next_id, guild_settings):
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                connection.executemany(
                    "INSERT INTO elections (id, metadata) VALUES (?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET metadata = excluded.metadata",
                    metadata.items(),
                )
                connection.executemany(
                    "DELETE FROM ballots WHERE election_id = ? AND user_id = ?",
                    [key for key, ballot in ballots.items() if ballot is None],
                )
                connection.executemany(
                    "INSERT INTO ballots (election_id, user_id, ballot) VALUES (?, ?, ?) "
                    "ON CONFLICT(election_id, user_id) DO UPDATE SET ballot = excluded.ballot",
                    [
                        (election_id, user_id, ballot)
                        for (election_id, user_id), ballot in ballots.items()
                        if ballot is not None
                    ],
                )
                if next_id is not None:
                    connection.execute(
                        "INSERT INTO settings (key, value) VALUES ('next_id', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (next_id,),
                    )
                if guild_settings is not None:
                    connection.execute(
                        "INSERT INTO settings (key, value) VALUES ('guild_settings', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (guild_settings,),
                    )

    async def create(self, **kwargs) -> Election:
        dummy = kwargs.pop("dummy", False)
        e = Election(id=self.next_id, **kwargs)
        e.dummy = dummy
        self.next_id += 1
        self.elections[e.id] = e
        await self.save()
        return e

    def get(self, election_id: int, guild_id: int | None = None) -> Election | None:
        e = self.elections.get(election_id)
        if e and guild_id is not None and e.guild_id != guild_id:
            return None
        return e

    def open_elections(self) -> list[Election]:
        return [
            e
            for e in self.elections.values()
            if e.status in ("submitting", "nominating", "scheduled", "open")
        ]

    def in_guild(self, guild_id: int) -> list[Election]:
        return sorted(
            (e for e in self.elections.values() if e.guild_id == guild_id),
            key=lambda e: e.id,
            reverse=True,
        )

    def guild_setting(self, guild_id: int, key: str, default=None):
        return self.guild_settings.get(str(guild_id), {}).get(key, default)

    async def set_guild_setting(self, guild_id: int, key: str, value):
        self.guild_settings.setdefault(str(guild_id), {})[key] = value
        await self.save()
