"""Run deploy/dove-update.sh with a fake `docker` that records what it is asked."""

import os
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "deploy" / "dove-update.sh"
FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$CALLS"
case "$*" in
    "compose pull"*) exit "${PULL:-0}" ;;
    "compose config"*) echo dove:latest ;;
    "compose ps"*) echo container ;;
    "inspect"*) echo "$RUNNING" ;;
    "image inspect"*) echo new ;;
    "compose run"*) if [ -n "$DOVE_IMAGE" ]; then exit "${RUN_OLD:-0}"; else exit "${RUN:-0}"; fi ;;
    "compose up"*) exit "${UP:-0}" ;;
esac
"""


@pytest.fixture
def update(tmp_path):
    for name in ("bin", "compose", "dove/backups"):
        (tmp_path / name).mkdir(parents=True)
    docker = tmp_path / "bin" / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    (tmp_path / "dove" / "elections.json").touch()
    calls = tmp_path / "calls"

    def run(running="old", **codes):
        calls.write_text("")
        env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "CALLS": str(calls)}
        env |= {"RUNNING": running} | {name: str(code) for name, code in codes.items()}
        result = subprocess.run(
            ["sh", str(SCRIPT)], cwd=tmp_path / "compose", env=env, capture_output=True
        )
        verbs = [line.split()[1] for line in calls.read_text().splitlines()]
        return result.returncode, [v for v in verbs if v in ("run", "up", "prune")]

    return run


def test_new_image_is_started_after_a_backup(update):
    assert update() == (0, ["run", "up", "prune"])


def test_no_backup_without_a_new_image(update):
    """Otherwise the good copies would be replaced within minutes."""
    assert update(running="new") == (0, ["up", "prune"])


def test_image_without_backup_command_uses_the_previous_one(update):
    assert update(RUN=2) == (0, ["run", "run", "up", "prune"])


def test_failed_backup_leaves_the_bot_alone(update):
    assert update(RUN=1, RUN_OLD=1) == (1, ["run", "run"])


def test_first_start_needs_no_backup(update, tmp_path):
    (tmp_path / "dove" / "elections.json").unlink()
    assert update(running="", RUN=2) == (0, ["up", "prune"])


def test_missing_container_does_not_skip_the_backup(update):
    assert update(running="", RUN=2) == (1, ["run"])


def test_bot_that_does_not_get_ready_is_a_failure(update):
    assert update(UP=1) == (1, ["run", "up"])


def test_old_backups_are_deleted_even_if_the_download_fails(update, tmp_path):
    folder = tmp_path / "dove" / "backups"
    old, recent = folder / "elections-1.sqlite3", folder / "elections-2.sqlite3"
    for path, days in ((old, 7), (recent, 6)):
        path.touch()
        os.utime(path, (time.time() - days * 86400,) * 2)
    assert update(PULL=1) == (1, [])
    assert list(folder.iterdir()) == [recent]
