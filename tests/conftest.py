"""Keep tests away from the real ballot database, which `bot` opens on import."""

import os
import tempfile

# Overwrite rather than setdefault: the shell may already point at a real database.
_database_directory = tempfile.TemporaryDirectory(prefix="dove-tests-")
os.environ["BALLOTBOT_DB"] = os.path.join(_database_directory.name, "elections.db")
