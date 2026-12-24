#!/bin/sh
# Update DOVE to the image published last. Run by dove-update.service, next to compose.yaml.
set -eu

# Copies of the database contain ballots: none may be older than 7 days, even without updates.
# 10 minutes less, because this runs every 5 minutes.
if [ -d ../dove/backups ]; then
    find ../dove/backups -type f -name 'elections-*' -mmin +10070 -delete
fi

# If the download fails, the running container is left alone.
docker compose pull --quiet

describe() {
    commit=$(docker image inspect --format \
        '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$1" 2>/dev/null) || commit=
    echo "$1 (commit ${commit:-unknown})"
}

wanted=$(docker image inspect --format '{{.Id}}' "$(docker compose config --images dove)")
# The image of the bot's container, even stopped. `ps` also lists those of `docker compose run`.
running=$(docker compose ps --all --quiet dove | xargs -r docker inspect --format \
    '{{if eq (index .Config.Labels "com.docker.compose.oneoff") "False"}}{{.Image}}{{end}}' |
    sed '/^$/d')

back_up() {
    docker compose run --rm --no-deps -T dove python backup.py
}

if [ "$running" != "$wanted" ]; then
    [ -z "$running" ] || echo "Running: $(describe "$running")"
    echo "Updating to: $(describe "$wanted")"
    # Before the new code opens the database. Images up to 0.1.1 have no backup.py: when going
    # back to one of them, the image in use until now makes the copy, even if its bot crashed.
    if [ -e ../dove/elections.json ] && ! back_up &&
        ! { [ -n "$running" ] && (export DOVE_IMAGE="$running" && back_up); }; then
        echo "The database couldn't be backed up, so DOVE wasn't updated." >&2
        exit 1
    fi
fi

# Restarts the bot only if the image or compose.yaml changed, and fails if it doesn't get ready.
if ! docker compose up --detach --remove-orphans --wait --wait-timeout 120; then
    echo "DOVE isn't ready. Read 'docker compose logs dove'. To go back, see the README." >&2
    exit 1
fi

# Old DOVE images only, once they are a week old. They can be downloaded again by commit.
docker image prune --all --force --filter until=168h \
    --filter label=org.opencontainers.image.source=https://github.com/b0gz1b/dove || true
