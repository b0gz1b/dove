"""
Copy the database while the bot runs, and delete the old copies.

Run:  python backup.py        (in the container: docker compose exec dove python backup.py)

Copies go to `backups/`, next to the database. They contain ballots and identities.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

KEEP = 3
MAX_AGE = 7 * 24 * 3600  # PRIVACY.md and deploy/dove-update.sh give the same limit


def remove_old(folder: Path, now: float) -> None:
    """Keep the last copies only, and none that is too old."""
    copies = sorted(folder.glob("elections-*.sqlite3"), reverse=True)  # their names sort by date
    for index, path in enumerate(copies):
        if index >= KEEP or now - path.stat().st_mtime > MAX_AGE:
            path.unlink(missing_ok=True)


def back_up(database: Path, now: float) -> Path | None:
    """Copy the database and return the path of the copy, or None if there is no database yet."""
    if not database.exists():
        return None
    folder = database.absolute().parent / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    for unfinished in folder.glob("elections-*.tmp*"):
        unfinished.unlink(missing_ok=True)
    name = time.strftime("elections-%Y%m%dT%H%M%SZ", time.gmtime(now))
    temporary = folder / f"{name}.tmp"
    os.close(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        # mode=rw: never create an empty database by mistake.
        source_uri = f"{database.absolute().as_uri()}?mode=rw"
        with (
            closing(sqlite3.connect(source_uri, uri=True, timeout=30)) as source,
            closing(sqlite3.connect(temporary)) as target,
        ):
            source.backup(target)
            # One complete file, without -wal and -shm files beside it.
            target.execute("PRAGMA journal_mode = DELETE")
        os.utime(temporary, (now, now))
        copy = folder / f"{name}.sqlite3"
        os.replace(temporary, copy)
    finally:
        temporary.unlink(missing_ok=True)
    remove_old(folder, now)
    return copy


def main() -> None:
    with contextlib.suppress(ImportError):
        from dotenv import load_dotenv

        load_dotenv()
    database = Path(os.environ.get("BALLOTBOT_DB", "elections.json"))
    try:
        copy = back_up(database, time.time())
    except (OSError, sqlite3.Error) as exc:
        sys.exit(f"Couldn't back up the database: {exc}")
    print(f"Saved {copy}" if copy else "No database to back up yet")


if __name__ == "__main__":
    main()
