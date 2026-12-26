"""SQLite persistence for elections (survives bot restarts)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field, fields
from typing import get_args, get_origin, get_type_hints

log = logging.getLogger("ballotbot")

FINISHED = ("closed", "cancelled")
# How long the ballots of a finished poll stay in memory after it ended or they were last read
# from the database.
KEEP_BALLOTS = 300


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


@dataclass
class OptionSubmission:
    id: int
    name: str
    description: str
    user_id: str
    reviewed_by: str | None = None
    review_status: str | None = None
    message_id: int | None = None
    # Saved fields that only newer versions know. Kept for the next save.
    _unknown: dict = field(default_factory=dict, init=False, repr=False, compare=False)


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
    # Suggestions one member can have waiting for approval. None: no limit.
    max_suggestions: int | None = None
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
    closed_at: float | None = None
    # Next results page to post in the channel. None: nothing left to post.
    pending_results_page: int | None = None
    proposal_message_ids: list[int] = field(default_factory=list)
    dummy: bool = False
    procurations: dict[str, str] = field(default_factory=dict)
    # How many times each voter revoked or changed their proxy.
    proxy_revocations: dict[str, int] = field(default_factory=dict)
    # Voters whose proxy each member declined, and who can't give it to them again.
    proxy_declines: dict[str, list[str]] = field(default_factory=dict)
    # Post a reminder this long before the poll closes. None: no reminder.
    reminder_minutes: int | None = None
    # The closing time the last reminder was about, so that a new one gets its own.
    reminded_for: float | None = None
    # Only members with this role can vote. None: everyone.
    eligible_role_id: int | None = None
    # Mention that role when voting opens and with the reminder.
    mention_role: bool = False
    # Let people take part without choosing. Their ballot is then `voting.blank_ballot()`.
    blank_ballots: bool = False
    # Ballots needed for the result to be valid, blank ones included. None: no minimum.
    quorum: int | None = None
    # Members who had the poll's role when it closed. None: no role, or Discord didn't say.
    role_members: int | None = None
    # Version of the voting rules that counts this poll (voting.CURRENT_RULES when it was created).
    rules_version: int = 0
    # Ballots cast by proxy holders: {holder: {voter: ballot}}. Saved with the poll's metadata.
    proxy_ballots: dict[str, dict[str, object]] = field(default_factory=dict)
    # For a poll about dates: {"zone": "Europe/Paris", "times": {option name: timestamp}}.
    date_options: dict = field(default_factory=dict)
    _dirty_ballots: set[str] = field(default_factory=set, init=False, repr=False, compare=False)
    # Counts of a closed poll, never saved. Kept here so that they go away with the poll.
    _counts: dict = field(default_factory=dict, init=False, repr=False, compare=False)
    # Saved fields that only newer versions know. Kept for the next save.
    _unknown: dict = field(default_factory=dict, init=False, repr=False, compare=False)
    # Where the ballots are saved. None: they only exist in memory yet.
    _store: Store | None = field(default=None, init=False, repr=False, compare=False)
    _ballots_read_at: float = field(default=0.0, init=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "_dirty_ballots", set())
        object.__setattr__(self, "ballots", _TrackedBallots(self.ballots, self._dirty_ballots.add))
        self._dirty_ballots.update(self.ballots)

    def __setattr__(self, name, value):
        if name == "ballots" and hasattr(self, "_dirty_ballots"):
            previous = getattr(self, "ballots", {})
            tracked = _TrackedBallots(value, self._dirty_ballots.add)
            for key in previous.keys() | tracked.keys():
                self._dirty_ballots.add(key)
            value = tracked
        object.__setattr__(self, name, value)

    def __getattr__(self, name):
        """Read the ballots again after `forget_ballots`. Python only calls this for a name that
        isn't there."""
        store = self.__dict__.get("_store")
        if name != "ballots" or store is None:
            raise AttributeError(name)
        self.put_back_ballots(store.read_ballots(self.id))
        return self.__dict__["ballots"]

    def put_back_ballots(self, saved: dict):
        object.__setattr__(self, "ballots", _TrackedBallots(saved, self._dirty_ballots.add))
        self._ballots_read_at = time.time()

    @property
    def has_ballots_in_memory(self) -> bool:
        return "ballots" in self.__dict__

    @property
    def ballot_count(self) -> int:
        """How many people have a ballot of their own, without reading these ballots."""
        if self.has_ballots_in_memory:
            return len(self.ballots)
        return self._store.count_ballots(self.id)

    def forget_ballots(self):
        """Take the ballots out of memory. They must all be saved."""
        self.__dict__.pop("ballots", None)

    @property
    def is_open(self) -> bool:
        return self.status == "open"


def _has_type(value, kind) -> bool:
    """Tell whether a saved value has the type declared for its field."""
    args = get_args(kind)
    if get_origin(kind) is dict:
        return isinstance(value, dict) and all(_has_type(v, args[1]) for v in value.values())
    if get_origin(kind) is list:
        return isinstance(value, list) and all(_has_type(v, args[0]) for v in value)
    if args:  # such as `int | None`
        return any(_has_type(value, arg) for arg in args)
    return isinstance(value, (int, float) if kind is float else kind)


def _from_saved(kind, data: dict):
    """Build a poll or a suggestion, setting aside the fields that only newer versions know.

    Raises TypeError if a value has the wrong type: it would fail later, for other polls too.
    """
    known = {item.name for item in fields(kind) if item.init}
    result = kind(**{name: value for name, value in data.items() if name in known})
    result._unknown = {name: value for name, value in data.items() if name not in known}
    for name in known & data.keys():
        if not _has_type(data[name], _FIELD_TYPES[kind][name]):
            raise TypeError(name)
    return result


def _to_save(item) -> dict:
    """Return the fields of a poll or a suggestion, with those that only newer versions know.

    Ballots are left out: they have their own table, and may not be in memory."""
    return item._unknown | {
        f.name: getattr(item, f.name) for f in fields(item) if f.init and f.name != "ballots"
    }


def _decode_ballots(rows) -> dict:
    return {str(user_id, "utf-8"): json.loads(ballot) for user_id, ballot in rows}


def _create_tables(connection):
    # Databases made before formats had a number already have them.
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS elections (
            id INTEGER PRIMARY KEY,
            metadata TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS ballots (
            election_id INTEGER NOT NULL REFERENCES elections(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            ballot TEXT NOT NULL,
            PRIMARY KEY (election_id, user_id)
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )


# Each one changes the tables from the format before to its own: the first makes format 1, saved
# in `PRAGMA user_version`. Only add to the end, never change one that was released, and don't
# use `executescript`, which commits halfway. An older DOVE refuses a newer format, so going back
# then needs a backup: add one only if older versions would misread the data. New fields of
# `Election` don't need one, nor does an index made with IF NOT EXISTS.
_MIGRATIONS = [_create_tables]


_SELECT_BALLOTS = "SELECT user_id, ballot FROM ballots WHERE election_id = ? ORDER BY rowid"


class Store:
    def __init__(self, path: str):
        self.path = path
        self._lock = asyncio.Lock()
        # Not asyncio's shared threads: a vote must never wait for something slow to free one.
        self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="store")
        self.next_id = 1
        self.elections: dict[int, Election] = {}
        self.guild_settings: dict[str, dict[str, object]] = {}
        self._metadata_cache: dict[int, str] = {}
        self._unsaved: set[int] = set()  # polls whose last save failed
        self._next_id_cache = ""
        self._guild_settings_cache = ""
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._migrate_json_file()
        with closing(self._connect()) as connection:
            self._migrate(connection)
            self._load(connection)

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        # Overwrite what is removed: a ballot must not stay readable beside an erased identity.
        connection.execute("PRAGMA secure_delete = ON")
        return connection

    @staticmethod
    def _migrate(connection):
        """Bring the tables up to date, one version at a time."""
        ((version,),) = connection.execute("PRAGMA user_version")
        if version > len(_MIGRATIONS):
            raise RuntimeError(
                f"This database was made by a newer version of DOVE (format {version}, and this "
                f"one reads up to {len(_MIGRATIONS)}). Nothing was changed. Use the newer "
                "version, or restore the backup made before the upgrade."
            )
        for number, migration in enumerate(_MIGRATIONS[version:], version + 1):
            with connection:  # all of this version or nothing
                connection.execute("BEGIN IMMEDIATE")
                migration(connection)
                connection.execute(f"PRAGMA user_version = {number}")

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
                self._migrate(connection)
                self._write_legacy_data(connection, raw)
            os.replace(temporary_path, self.path)
        finally:
            if os.path.exists(temporary_path):
                os.unlink(temporary_path)

    @staticmethod
    def _metadata(election: Election) -> str:
        data = _to_save(election)
        for name in ("pending_options", "option_submissions"):
            data[name] = [_to_save(submission) for submission in data[name]]
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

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

    def _load_next_id(self, connection, saved):
        """Read the number of the next poll, which must be above those of all saved polls."""
        try:
            next_id = json.loads(saved or b"1")
        except ValueError:
            next_id = None
        # Ballots without a poll count too: a new poll must not get them.
        (highest,) = connection.execute(
            "SELECT MAX(id) FROM (SELECT id FROM elections UNION ALL SELECT election_id "
            "FROM ballots WHERE typeof(election_id) = 'integer')"
        ).fetchone()
        lowest = max(highest or 0, 0) + 1
        self.next_id = max(next_id, lowest) if type(next_id) is int else lowest
        if self.next_id != next_id:
            log.warning("The saved number of the next election was wrong: using %d", self.next_id)
        self._next_id_cache = json.dumps(next_id)  # so that the next save corrects it

    @staticmethod
    def _read_election(election_id: int, metadata: str, ballots) -> Election:
        """Build a poll from its saved rows. Raises any exception if they are damaged."""
        data = json.loads(metadata)
        if data["id"] != election_id:
            raise ValueError("wrong number")
        data["ballots"] = _decode_ballots(ballots)
        # Older versions saved the holder's ID as typed, so "010" never matched user 10.
        data["procurations"] = {
            giver: str(int(holder)) if holder.isdecimal() else holder
            for giver, holder in data.get("procurations", {}).items()
        }
        submissions = [
            _from_saved(OptionSubmission, submission)
            for submission in data.get("option_submissions", [])
        ]
        by_id = {submission.id: submission for submission in submissions}
        pending = []
        for submission in data.get("pending_options", []):
            item = by_id.get(submission["id"])
            if item is None:
                item = _from_saved(OptionSubmission, submission)
                submissions.append(item)
                by_id[item.id] = item
            pending.append(item)
        data["pending_options"] = pending
        data["option_submissions"] = submissions
        election = _from_saved(Election, data)
        election._dirty_ballots.clear()  # they come from the database
        return election

    def _load(self, connection):
        # Text is decoded below, so that a damaged one only affects its own poll.
        connection.text_factory = bytes
        settings = {
            str(key, "utf-8", "replace"): value
            for key, value in connection.execute("SELECT key, value FROM settings")
        }
        self.guild_settings = json.loads(settings.get("guild_settings", "{}"))
        self._guild_settings_cache = json.dumps(
            self.guild_settings, ensure_ascii=False, separators=(",", ":")
        )
        self._load_next_id(connection, settings.get("next_id"))
        for election_id, metadata in connection.execute("SELECT id, metadata FROM elections"):
            ballots = connection.execute(_SELECT_BALLOTS, (election_id,)).fetchall()
            try:
                metadata = str(metadata, "utf-8")
                election = self._read_election(election_id, metadata, ballots)
            except Exception as exc:
                # Its rows stay as they are: only polls in `elections` are saved or deleted.
                # The error itself could quote a ballot, so it isn't logged.
                log.error(
                    "Couldn't read election %d, so it is ignored: %s",
                    election_id,
                    type(exc).__name__,
                )
                continue
            election._store = self
            if election.status in FINISHED:
                election.forget_ballots()  # reading them above only showed that they aren't damaged
            self.elections[election_id] = election
            self._metadata_cache[election_id] = metadata
        unknown = {
            name
            for election in self.elections.values()
            for item in (election, *election.option_submissions)
            for name in item._unknown
        }
        if unknown:
            log.warning(
                "Saved polls have fields that this version ignores but keeps: %s", sorted(unknown)
            )

    def read_ballots(self, election_id: int) -> dict:
        with closing(self._connect()) as connection:
            connection.text_factory = bytes
            return _decode_ballots(connection.execute(_SELECT_BALLOTS, (election_id,)))

    def count_ballots(self, election_id: int) -> int:
        with closing(self._connect()) as connection:
            ((count,),) = connection.execute(
                "SELECT COUNT(*) FROM ballots WHERE election_id = ?", (election_id,)
            )
        return count

    async def load_ballots(self, election: Election):
        """Bring the ballots of a poll back into memory without blocking the bot.

        Without this, they are read when first used, which takes a moment in a very large poll.
        """
        if election.has_ballots_in_memory:
            return
        saved = await asyncio.to_thread(self.read_ballots, election.id)
        if not election.has_ballots_in_memory:  # otherwise, they may have changed since
            election.put_back_ballots(saved)

    def ballots_of(self, user_id: str, among: list[Election] | None = None) -> set[int]:
        """Return the numbers of the finished polls where someone has a saved ballot.

        `among` limits the search to some polls.

        Reading the ballots of each poll to find out would take them all back into memory.
        """
        polls = self.elections.values() if among is None else among
        finished = [e.id for e in polls if e.status in FINISHED]
        with closing(self._connect()) as connection:
            return {
                election_id
                for (election_id,) in connection.execute(
                    "SELECT value FROM json_each(?) WHERE EXISTS (SELECT 1 FROM ballots "
                    "WHERE election_id = value AND user_id = ?)",
                    (json.dumps(finished), user_id),
                )
            }

    async def forget_ballots(self, now: float):
        """Take the ballots of finished polls out of memory when nobody read them lately."""
        async with self._lock:  # a save in progress may still fail, and need them
            for e in self.elections.values():
                if (
                    e.status in FINISHED
                    and e.has_ballots_in_memory
                    and e._store is self
                    and not e._dirty_ballots
                    and e.id not in self._unsaved
                    and e.pending_results_page is None
                    and now - max(e.closed_at or 0, e._ballots_read_at) > KEEP_BALLOTS
                ):
                    e.forget_ballots()

    async def _write(self, function, *args):
        await asyncio.get_running_loop().run_in_executor(self._writer, function, *args)

    async def save(self, *elections: Election):
        """Save the given polls, or every poll if none is given, and the server settings.

        Finding what changed reads the whole poll, so pass the ones you changed.
        """
        await self._save({e.id for e in elections} if elections else set(self.elections))

    async def save_unsaved(self):
        """Try again to save what the last saves couldn't."""
        await self._save(set())

    async def save_settings(self):
        """Save the server settings, without reading the polls to look for changes."""
        await self._save(set())

    async def _save(self, election_ids: set[int]):
        async with self._lock:
            # A poll deleted in the meantime must not come back.
            chosen = {
                election_id: self.elections[election_id]
                for election_id in sorted(election_ids | self._unsaved)
                if election_id in self.elections
            }
            metadata = {
                election_id: self._metadata(election) for election_id, election in chosen.items()
            }
            dirty = {
                election_id: set(election._dirty_ballots)
                for election_id, election in chosen.items()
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
            if (
                not changed_metadata
                and not ballots
                and next_id == self._next_id_cache
                and guild_settings == self._guild_settings_cache
            ):
                # Another save already wrote the change: opening the database could only fail.
                self._unsaved.clear()
                return
            try:
                await self._write(
                    self._write_snapshot,
                    changed_metadata,
                    ballots,
                    next_id if next_id != self._next_id_cache else None,
                    guild_settings if guild_settings != self._guild_settings_cache else None,
                )
            except Exception:
                for election_id, user_ids in dirty.items():
                    self.elections[election_id]._dirty_ballots.update(user_ids)
                self._unsaved.update(chosen)
                raise
            self._unsaved.clear()
            for election in chosen.values():
                election._store = self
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
        try:
            await self.save(e)
        except Exception:
            self.elections.pop(e.id, None)  # nobody will see it
            raise
        return e

    async def delete(self, *elections: Election):
        """Erase polls and their ballots. Nothing is removed from memory if this fails."""
        ids = [(e.id,) for e in elections]
        async with self._lock:
            await self._write(self._delete_rows, ids)
            for (election_id,) in ids:
                self.elections.pop(election_id, None)
                self._metadata_cache.pop(election_id, None)

    def _delete_rows(self, ids):
        with closing(self._connect()) as connection:
            with connection:
                connection.executemany("DELETE FROM ballots WHERE election_id = ?", ids)
                connection.executemany("DELETE FROM elections WHERE id = ?", ids)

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

    def unpublished_elections(self) -> list[Election]:
        return [
            e
            for e in self.elections.values()
            if e.status == "closed" and e.pending_results_page is not None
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
        await self.save_settings()


_FIELD_TYPES = {kind: get_type_hints(kind) for kind in (Election, OptionSubmission)}
