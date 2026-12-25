# DOVE

English | [Français](README.fr.md)

[![CI](https://github.com/b0gz1b/dove/actions/workflows/release.yml/badge.svg?branch=main)](https://github.com/b0gz1b/dove/actions/workflows/release.yml) [![License](https://img.shields.io/github/license/b0gz1b/dove?label=License)](LICENSE)

**Discord Options & Voting Engine** is a Discord bot that runs polls with 23 voting methods, from plurality to Schulze. Members vote through buttons and forms, and ballots stay private unless they are published after the poll closes. Tallies are computed locally by [whalrus](https://github.com/francois-durand/whalrus). Messages are available in English and French, per server.

**[Add DOVE to your server](https://discord.com/oauth2/authorize?client_id=1582733083214483588)**, or [host it yourself](#running-the-bot).

![An open poll called "Saturday outing" with four options to rank and buttons to vote, next to its results: Cinema wins by instant-runoff, although Board games had the most first choices.](docs/poll-en.png)

*Drawn from the bot's real messages, with made-up ballots. Discord's display may differ slightly.*

DOVE is in use but still young: until version 1.0, an update may change how it works.

- [Voting methods](#voting-methods)
- [Usage](#usage)
- [Running the bot](#running-the-bot)
- [Data and privacy](#data-and-privacy)
- [Development](#development)
- [Help and contributing](#help-and-contributing)

## Voting methods

| Ballot | Methods |
|---|---|
| Pick one | Plurality |
| One vote against | Veto (anti-plurality) |
| Approve any number | Approval |
| Grade every option | Range voting, Majority Judgment |
| Rank the options | **Positional:** Borda, k-Approval, custom points, Bucklin (instant), Bucklin (by rounds)<br>**Elimination:** Instant-Runoff, Two-round, Coombs, Baldwin, Nanson, Kim-Roush<br>**Condorcet:** Condorcet, Copeland, Maximin, Schulze, Ranked Pairs, Black, Simplified Dodgson |

`/election learn` explains each method in Discord.

**Ranking syntax.** `2 > 1 = 3` ranks option 2 first and ties options 1 and 3. Options can be written by number or by name, and `~` also marks a tie. Options left out are tied for last, except in Bucklin (by rounds), where they get no support from that ballot. k-Approval and custom points need every option ranked, without ties.

**Ties.** If a method ends with several winners, they are announced as tied. Instant-Runoff, Two-round, Coombs, Baldwin and Ranked Pairs may also have to break ties during the count. For these, DOVE draws a random seed when the poll closes and favours options in ascending order of `sha256(seed + "\0" + name)`, encoded in UTF-8. The seed is saved, so the result is stable, and it is published with the ballots, so anyone can check the tie-break. The results say when such a tie-break decided the winner.

**Tied ranks in a ballot.** In Instant-Runoff and Two-round, a ballot with several remaining options tied first splits its vote equally between them. In Coombs and Kim-Roush, a ballot with several options tied for last splits its vote against equally between them.

## Usage

Create a poll with `/election create`: give a title, a method and 2 to 25 options separated by commas. Voting opens immediately unless you choose otherwise. Members use the buttons on the poll to vote, check their ballot or give a proxy, and can change their ballot until the poll closes.

Optional settings of `/election create`:

| Setting | Effect |
|---|---|
| `k`, `points`, `max_grade` | Parameters of k-Approval, custom points, and the graded methods |
| `duration_minutes` | Closes the poll automatically, up to 30 days after voting opens |
| `reminder_minutes` | Posts a reminder this long before closing |
| `start_at` | Opens voting at an ISO 8601 time with a timezone, such as `2030-01-31T18:00+00:00` |
| `manual_start` | Keeps the poll as a draft until `/election start` |
| `open_submissions`, `max_suggestions` | Lets members suggest options for approval before voting opens, with a limit on pending suggestions per member (5 by default) |
| `eligible_role` | Only members with this role can vote or give a proxy. The role is checked when a ballot is cast, including by proxy; ballots already cast stay valid |
| `public_ballots` | Allows ballots to be published with names |
| `dummy` | Test poll: one person can cast several ballots, up to 100 including those cast by proxy |

### Commands

Commands marked with * are limited to the poll creator and members with **Manage Server**. All `/settings` commands require **Manage Server**. Commands only find polls in channels you can see.

| Purpose | Commands |
|---|---|
| Run a poll | `/election create`, `start`\*, `edit`\*, `close`\*, `cancel`\*, `delete`\* |
| Collect options | `/election suggest`, `review_options`, `approve_option`\*, `reject_option`\*, `option_recap`, `candidates`\* |
| Describe options | `/election option_info`, `describe_option`\* |
| Delegate a vote | `/election proxy`, `revoke_proxy`, `decline_proxy`, `proxies`\* |
| Read results | `/election results`, `ballots`\*, `export`\* |
| Browse | `/election list`, `rules`, `learn` |
| Configure the server | `/settings language`, `proxies`, `retention` |
| Manage your data | `/privacy export`, `erase` |

- **Editing:** once voting is open, only the closing time and the reminder can change.
- **Results:** they appear only after closing. For ranked ballots, `compare` shows what the other applicable methods would have given. When a method changes, existing polls keep the rules they were created with; `recompute` counts a poll again with the current rules, without changing its official result.
- **Publishing:** `ballots` posts the ballots when used in the poll's channel; anywhere else, only you see them. `results` follows the same rule, except that the poll creator and people with **Manage Server** can post results anywhere. Finally, `export` sends a JSON file with everything needed to count them again. Both omit names unless `identified` is set, which the poll must allow through `public_ballots`.
- **Proxies:** the holder casts a separate ballot for each person they represent, and must be able to see the poll. By default, a person can hold only one proxy per poll, and a voter who revokes or changes theirs cannot give another. `/settings proxies` changes both limits.

## Running the bot

### Hosted bot

The [hosted bot](https://discord.com/oauth2/authorize?client_id=1582733083214483588) is open to everyone and is run by the maintainer, [@b0gz1b](https://github.com/b0gz1b). See its [privacy policy](https://paste.ononoki.org/?c3e77baf7e322d19#D6dpX15M9zkHFfWs87Z6jF4kSbKhTUojoY9F6Ew62ZmN) and [terms of service](https://paste.ononoki.org/?856c8e4e03583400#H2NfJzQcKqaTiUwJ1gsys8uBfUtcpNufjxZph82E255m). It always runs the latest code from `main`.

To run your own instead, follow the steps below.

### Discord application

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications) and copy its bot token.
2. Invite it with the `bot` and `applications.commands` scopes and these permissions: **View Channel**, **Send Messages**, **Embed Links**, **Read Message History**, and **Send Messages in Threads** if you use polls in threads. No privileged intent is needed.

### Configuration

Set these as environment variables or in a `.env` file:

| Variable | Description |
|---|---|
| `DISCORD_TOKEN` | Bot token (required) |
| `BALLOTBOT_DB` | Path of the SQLite database. Default: `elections.json`; the container uses `/data/elections.json` |
| `DEV_GUILD_ID` | Syncs commands to this server only, for development. Otherwise they are synced globally, which can take time to appear |

### From source

Requires Python 3.13.

```bash
git clone https://github.com/b0gz1b/dove.git
cd dove
python -m venv .venv && . .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env   # then set DISCORD_TOKEN
python bot.py
```

### With Docker

`compose.yaml` runs `ghcr.io/b0gz1b/dove:latest`, reads `.env` from its own directory and stores data in `../dove`. The container runs as UID/GID 10001, which must be able to write to the data directory.

```bash
sudo install -d -o "$(id -u)" -g "$(id -g)" -m 0750 /opt/appdata/compose
sudo install -d -o 10001 -g 10001 -m 0750 /opt/appdata/dove
cp compose.yaml /opt/appdata/compose/
cp .env.example /opt/appdata/compose/.env   # then set DISCORD_TOKEN
chmod 600 /opt/appdata/compose/.env
cd /opt/appdata/compose
docker compose up -d
```

To update, run `docker compose pull && docker compose up -d --wait`: it fails if the bot doesn't get ready. To stay on a fixed version, set it in `.env`, for example `DOVE_IMAGE=ghcr.io/b0gz1b/dove:0.1.0`. The [releases](https://github.com/b0gz1b/dove/releases) list what changed. Until 1.0, a new middle number (0.**2**.0) may need action from you, and a new last number (0.1.**1**) only brings fixes.

**Going back to an earlier version** is possible, but only to versions released after 0.1.0. [Back up the database](#data-and-privacy) first. The earlier version keeps the saved information it doesn't know, but ignores it: newer settings of a poll have no effect, `/privacy` doesn't cover them, and a poll that uses a newer voting method or newer counting rules may not work or may be counted differently. Version 0.1.0 may not start with a database used by a later version: restore a backup made with 0.1.0 instead.

### Continuous deployment

The [release workflow](.github/workflows/release.yml) runs the checks and the live Discord tests, then publishes the image:

- a push to `main`, or a manual run on `main`, publishes `latest`, which the production host then **deploys by itself**;
- a `vX.Y.Z` tag publishes a versioned image and creates a GitHub release, without moving `latest`. Check that its run finished: a merge at the same moment can cancel its live tests, and nothing is then published. If so, run it again.

GitHub has no access to the host. A systemd timer on the host looks for a new image every 5 minutes and updates the bot when there is one. With the directories and `.env` set up as above, install it from a copy of this repository:

```bash
sudo install -m 0755 deploy/dove-update.sh /usr/local/sbin/dove-update
sudo cp deploy/dove-update.service deploy/dove-update.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dove-update.timer
```

Before each update, it copies the database to `/opt/appdata/dove/backups`. It keeps the last 3 copies, and none older than 7 days. If the copy fails, the bot isn't updated. Versions up to 0.1.1 can't make copies: to move from one of them to another, run `docker compose up -d` by hand.

After an update, it waits up to 2 minutes for the bot to connect to Discord. If the bot doesn't, `systemctl status dove-update` shows a failure, and nothing goes back by itself. `journalctl -u dove-update` shows what was done, including the commit of the version before and after.

**To go back to an older version**, read [what to expect](#with-docker), then set `DOVE_IMAGE` in `.env` to a release or to any build of `main`, for example `ghcr.io/b0gz1b/dove:sha-<full commit>`. The timer keeps to it until you remove the line. Builds of `main` up to 0.1.1 have no `sha-` tag.

Changes to `compose.yaml` and to the files in `deploy/` must be copied to the host by hand. Don't register a self-hosted runner on this repository: it is public, so a pull request could run code on that machine.

The live tests need the `TEST_BOT_TOKEN` and `TEST_GUILD_ID` secrets, described in [README_TESTING.md](README_TESTING.md).

## Data and privacy

Polls, voter IDs, ballots, suggestions and proxies are stored unencrypted in one SQLite database.

- **Erased data:** what is deleted is overwritten in the file. If you ran an older version from source, stop the bot and run `sqlite3 elections.json VACUUM` once to clean up what was left before.
- **Backups:** the database uses WAL mode. With Docker, run `docker compose exec dove python backup.py`, and from source `python backup.py`: they save a copy in `backups/`, next to the database, and delete the copies beyond the last 3 or older than 7 days. You can also stop the bot and copy the file together with its `-wal` and `-shm` files. Copies contain ballots and identities, including those erased since.
- **Damaged polls:** a poll that can't be read when the bot starts is ignored, and its number is written in the log. Its data stays in the file, out of reach of the commands and of automatic deletion: `/privacy` and `/settings retention` don't cover it. Repair it or restore a backup.
- **Retention:** finished polls are kept unless `/settings retention` sets a number of days or someone deletes them. When a server removes the bot, its polls are deleted after 30 days unless the bot is invited back.
- **Personal data:** `/privacy export` sends you your data. `/privacy erase` removes your identity from finished polls without changing their results.
- **Anonymity:** publishing without names omits voter IDs, but choices may still be guessed from context. The operator can read the database.

[PRIVACY.md](PRIVACY.md) and [TERMS.md](TERMS.md) are templates: complete them before offering the bot to others.

## Development

Contributors and participants are expected to follow the [code of conduct](CODE_OF_CONDUCT.md).

```bash
python -m pip install -r requirements-dev.txt
make check   # lint, randomized voting checks, unit tests, simulated Discord flows
make build   # build the container image as dove:local
```

| File | Role |
|---|---|
| `voting.py` | Voting method registry, ballot parsing and tallying |
| `services.py` | Poll workflows, independent of Discord |
| `store.py` | Data model and SQLite persistence |
| `bot.py` | Discord commands, views and embeds |
| `i18n.py` | English and French messages |

Dependencies are pinned with hashes. To change one, edit the matching `.in` file and run `make lock`, which requires [uv](https://docs.astral.sh/uv/). See [README_TESTING.md](README_TESTING.md) for the live Discord tests and [ROADMAP.md](ROADMAP.md) for planned work.

## Help and contributing

- [Getting help](SUPPORT.md): questions, ideas and bugs.
- [Contributing](CONTRIBUTING.md): setup, code rules and pull requests.
- [Security policy](SECURITY.md): report vulnerabilities privately.
- [Governance](GOVERNANCE.md): who decides.

## License

[GNU General Public License v3.0](LICENSE). whalrus is distributed separately under its own license.

The dove in the repository's [preview image](.github/social-preview.png) comes from [OpenMoji](https://openmoji.org/), under the [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) license.
